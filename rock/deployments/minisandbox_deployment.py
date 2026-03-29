"""
MiniSandbox Deployment Implementation for ROCK.

This module provides the actual deployment implementation that wraps
SWE-MiniSandbox's namespace-based isolation into ROCK's AbstractDeployment.
"""

import asyncio
import os
import shlex
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self

from rock.actions import (
    AbstractSandbox,
    BashObservation,
    CloseBashSessionResponse,
    CloseResponse,
    CommandResponse,
    CreateBashSessionResponse,
    EnvCloseRequest,
    EnvCloseResponse,
    EnvListResponse,
    EnvMakeRequest,
    EnvMakeResponse,
    EnvResetRequest,
    EnvResetResponse,
    EnvStepRequest,
    EnvStepResponse,
    IsAliveResponse,
    ReadFileResponse,
    UploadRequest,
    UploadResponse,
    WriteFileResponse,
)
from rock.admin.proto.request import SandboxAction as Action
from rock.admin.proto.request import SandboxCloseSessionRequest as CloseSessionRequest
from rock.admin.proto.request import SandboxCommand as Command
from rock.admin.proto.request import SandboxCreateBashSessionRequest as CreateBashSessionRequest
from rock.admin.proto.request import SandboxCreateSessionRequest as CreateSessionRequest
from rock.admin.proto.request import SandboxReadFileRequest as ReadFileRequest
from rock.admin.proto.request import SandboxWriteFileRequest as WriteFileRequest
from rock.deployments.abstract import AbstractDeployment
from rock.deployments.hooks.abstract import CombinedDeploymentHook, DeploymentHook
from rock.deployments.config import MiniSandboxDeploymentConfig
from rock.logger import init_logger
from rock.rocklet.exceptions import (
    CommandTimeoutError,
    DeploymentNotStartedError,
    DeploymentStartupError,
    NonZeroExitCodeError,
    SessionDoesNotExistError,
    SessionNotInitializedError,
)

__all__ = ["MiniSandboxDeployment", "MiniSandboxRuntime"]

logger = init_logger(__name__)
_RECURSIVE_BIND_SOURCES = {"/dev", "/proc", "/sys"}


@dataclass
class _SessionState:
    env: dict[str, str] = field(default_factory=dict)
    process: asyncio.subprocess.Process | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class MiniSandboxRuntime(AbstractSandbox):
    """Runtime implementation for MiniSandbox.

    This class provides the actual execution environment using
    Linux namespaces and chroot for isolation.
    """

    def __init__(
        self,
        root_dir: str,
        config: MiniSandboxDeploymentConfig,
        logger: Any = None,
    ):
        self._root_dir = root_dir
        self._config = config
        self._logger = logger or init_logger(__name__)
        self._bootstrap_process: asyncio.subprocess.Process | None = None
        self._sessions: dict[str, _SessionState] = {}
        self._gem_envs: dict[str, Any] = {}

    def _resolve_path(self, path: str) -> Path:
        sandbox_path = Path(path)
        if sandbox_path.is_absolute():
            return Path(self._root_dir) / sandbox_path.relative_to("/")
        return Path(self._root_dir) / sandbox_path

    def _build_bind_mount_commands(self, src: str, target_path: str, *, read_only: bool) -> list[str]:
        bind_flag = "--rbind" if src in _RECURSIVE_BIND_SOURCES else "--bind"
        quoted_src = shlex.quote(src)
        quoted_target = shlex.quote(target_path)
        commands = [f"mount {bind_flag} {quoted_src} {quoted_target}"]
        if read_only:
            commands.append(f"mount -o remount,ro,bind {quoted_target}")
        return commands

    def _build_mount_commands(self) -> list[str]:
        """Build mount commands for namespace isolation."""
        mount_cmds = []

        # Default system mounts
        default_mounts = [
            ("/bin", "ro", "/bin"),
            ("/sbin", "ro", "/sbin"),
            ("/lib", "ro", "/lib"),
            ("/lib64", "ro", "/lib64"),
            ("/usr", "ro", "/usr"),
            ("/etc", "ro", "/etc"),
            ("/dev", "rw", "/dev"),
            ("/proc", "rw", "/proc"),
            ("/sys", "rw", "/sys"),
            ("/tmp", "rw", "/tmp"),
        ]

        # Add conda mount if exists
        if os.path.exists(self._config.conda_env):
            default_mounts.append(
                (self._config.conda_env, "ro", self._config.conda_env)
            )

        # Use custom mounts if provided, else use defaults
        mounts = self._config.mount_points if self._config.mount_points else default_mounts

        for src, perm, tgt in mounts:
            if not os.path.exists(src):
                logger.warning(f"Mount source does not exist: {src}")
                continue

            # Create target directory
            target_path = os.path.join(self._root_dir, tgt.lstrip('/'))
            os.makedirs(target_path, exist_ok=True)
            mount_cmds.extend(self._build_bind_mount_commands(src, target_path, read_only=(perm == "ro")))

        # Add write permit mounts
        for src, tgt in self._config.write_permit_paths:
            if not os.path.exists(src):
                continue
            target_path = os.path.join(self._root_dir, tgt.lstrip('/'))
            os.makedirs(target_path, exist_ok=True)
            mount_cmds.extend(self._build_bind_mount_commands(src, target_path, read_only=False))

        return mount_cmds

    def _write_init_script(self) -> None:
        init_script_path = os.path.join(self._root_dir, "init_ps1.sh")
        with open(init_script_path, "w", encoding="utf-8") as f:
            f.write("export USER=${USER:-$(whoami)}\n")
            f.write("export PS1='SHELLPS1PREFIX'\n")

    def _build_namespaced_command(self, final_command: str) -> str:
        """Build a fully isolated command with mounts applied inside a fresh namespace."""
        mount_cmds = self._build_mount_commands()
        full_cmd = " && ".join([*mount_cmds, final_command])
        return f"unshare --user --map-root-user --mount sh -c {shlex.quote(full_cmd)}"

    def _build_startup_command(self) -> str:
        """Build the background keepalive command for the minisandbox runtime."""
        keepalive = "trap 'exit 0' TERM INT; while true; do sleep 3600; done"
        return self._build_namespaced_command(keepalive)

    def _build_session_command(self) -> str:
        chroot_cmd = f"exec chroot {shlex.quote(self._root_dir)} /bin/bash --noprofile --norc"
        return self._build_namespaced_command(chroot_cmd)

    def _build_exec_command(
        self,
        command: str,
        *,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
    ) -> str:
        commands: list[str] = ["export USER=${USER:-$(whoami)}", "export PS1='SHELLPS1PREFIX'"]
        if env:
            commands.extend(f"export {key}={shlex.quote(value)}" for key, value in env.items())
        if cwd:
            commands.append(f"cd {shlex.quote(cwd)}")
        commands.append(command)
        script = "\n".join(commands)
        chroot_cmd = (
            f"exec chroot {shlex.quote(self._root_dir)} /bin/bash --noprofile --norc "
            f"-lc {shlex.quote(script)}"
        )
        return self._build_namespaced_command(chroot_cmd)

    async def _terminate_process(self, process: asyncio.subprocess.Process | None, *, timeout: float = 5.0) -> None:
        if process is None:
            return
        if process.stdin is not None and not process.stdin.is_closing():
            process.stdin.close()
        if process.returncode is not None:
            if process.stdout is not None:
                await process.stdout.read()
            await process.wait()
            return

        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
        # Skip stdout.read() after kill — child processes in the namespace may still
        # hold the pipe's write-end fd, causing read() to hang indefinitely.

    async def _drain_process_output(self, process: asyncio.subprocess.Process | None) -> str:
        if process is None or process.stdout is None:
            return ""
        remaining = await process.stdout.read()
        return remaining.decode("utf-8", errors="replace")

    async def _run_transient_command(
        self,
        command: str,
        *,
        timeout: float | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
    ) -> tuple[str, int | None]:
        process = await asyncio.create_subprocess_shell(
            self._build_exec_command(command, env=env, cwd=cwd),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            if timeout is None:
                stdout, _ = await process.communicate()
            else:
                stdout, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            await self._terminate_process(process)
            raise
        return stdout.decode("utf-8", errors="replace"), process.returncode

    async def _ensure_runtime_started(self) -> None:
        if self._bootstrap_process is None:
            raise DeploymentNotStartedError("Runtime not started")

    async def _start_session_process(self, session: str) -> _SessionState:
        await self._ensure_runtime_started()
        session_state = self._sessions.get(session, _SessionState())
        if session_state.process is None or session_state.process.returncode is not None:
            session_state.process = await asyncio.create_subprocess_shell(
                self._build_session_command(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
        self._sessions[session] = session_state
        return session_state

    async def _close_session_process(self, session: str) -> None:
        session_state = self._sessions.get(session)
        if session_state is None:
            return
        async with session_state.lock:
            await self._terminate_process(session_state.process)
            session_state.process = None

    async def start(self):
        """Start the MiniSandbox runtime."""
        if self._bootstrap_process is not None:
            logger.warning("MiniSandbox runtime already started")
            return

        self._write_init_script()
        startup_cmd = self._build_startup_command()
        logger.info(f"Starting MiniSandbox runtime in {self._root_dir}")

        self._bootstrap_process = await asyncio.create_subprocess_shell(
            startup_cmd,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        try:
            startup_timeout = getattr(self._config, "startup_timeout", 10)
            output, exit_code = await self._run_transient_command("true", timeout=min(startup_timeout, 10))
        except Exception:
            await self.stop()
            raise

        if exit_code not in (None, 0):
            await self.stop()
            raise DeploymentStartupError(f"MiniSandbox startup probe failed with exit code {exit_code}: {output}")

        logger.info(f"MiniSandbox runtime started with PID {self._bootstrap_process.pid}")

    async def stop(self):
        """Stop the MiniSandbox runtime."""
        if self._bootstrap_process is None and not self._sessions:
            return

        logger.info("Stopping MiniSandbox runtime")

        try:
            for session in list(self._sessions):
                await self._close_session_process(session)
                self._sessions.pop(session, None)
            await self._terminate_process(self._bootstrap_process)
            logger.info("MiniSandbox runtime stopped")
        except Exception as e:
            logger.error(f"Error stopping MiniSandbox runtime: {e}")
            raise
        finally:
            self._bootstrap_process = None

    async def is_alive(self, *, timeout: float | None = None) -> IsAliveResponse:
        """Check if the MiniSandbox runtime is alive."""
        if self._bootstrap_process is None:
            return IsAliveResponse(
                is_alive=False,
                message="Runtime not started"
            )

        if self._bootstrap_process.returncode is not None:
            output = await self._drain_process_output(self._bootstrap_process)
            return IsAliveResponse(
                is_alive=False,
                message=f"Process exited with code {self._bootstrap_process.returncode}: {output.strip()}"
            )

        return IsAliveResponse(
            is_alive=True,
            message="MiniSandbox runtime is running"
        )

    async def create_session(self, request: CreateSessionRequest) -> CreateBashSessionResponse:
        """Create a new shell session.

        Each minisandbox session owns a dedicated shell process so that
        cwd, env and background jobs behave like Docker-backed sessions.
        """
        session_state = await self._start_session_process(request.session)
        if request.env is not None:
            session_state.env = dict(request.env)

        init_commands = ["export USER=${USER:-$(whoami)}", "export PS1='SHELLPS1PREFIX'"]
        if session_state.env:
            init_commands.extend(f"export {key}={shlex.quote(value)}" for key, value in session_state.env.items())
        if request.startup_source:
            init_commands.extend(f". {shlex.quote(path)}" for path in request.startup_source)

        output = ""
        if init_commands:
            output, exit_code = await self._run_shell_command(
                request.session,
                "\n".join(init_commands),
                timeout=getattr(request, "startup_timeout", None),
            )
            if exit_code not in (None, 0):
                raise SessionNotInitializedError(
                    f"Failed to initialize session {request.session!r} with exit code {exit_code}. Output:\n{output!r}"
                )

        return CreateBashSessionResponse(output=output)

    async def _run_shell_command(
        self,
        session: str,
        command: str,
        *,
        timeout: float | None = None,
    ) -> tuple[str, int | None]:
        """Run a command inside a dedicated minisandbox session shell."""
        session_state = self._sessions.get(session)
        if session_state is None or session_state.process is None:
            raise SessionDoesNotExistError(f"Session {session!r} not started")

        process = session_state.process
        async with session_state.lock:
            if process.returncode is not None:
                output = await self._drain_process_output(process)
                raise SessionDoesNotExistError(
                    f"Session {session!r} exited with code {process.returncode}. Output:\n{output!r}"
                )

            if process.stdin is None or process.stdout is None:
                raise RuntimeError("Shell stdio is not available")

            marker = f"__ROCK_EXIT_CODE_{uuid.uuid4().hex}__"
            payload = "\n".join([command, f"printf '{marker}=%s\\n' $?"]) + "\n"

            process.stdin.write(payload.encode())
            await process.stdin.drain()

            output_lines: list[str] = []
            exit_code: int | None = None
            deadline = None if timeout is None else asyncio.get_running_loop().time() + timeout

            while True:
                if deadline is None:
                    line = await process.stdout.readline()
                else:
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        await self._terminate_process(process)
                        session_state.process = None
                        raise asyncio.TimeoutError
                    line = await asyncio.wait_for(process.stdout.readline(), timeout=remaining)

                if not line:
                    if process.returncode is not None:
                        exit_code = process.returncode
                    break

                decoded = line.decode("utf-8", errors="replace")
                if decoded.startswith(f"{marker}="):
                    exit_code = int(decoded.split("=", 1)[1].strip())
                    break
                output_lines.append(decoded)

            return ("".join(output_lines), exit_code)

    async def run_in_session(self, action: Action) -> BashObservation:
        """Run a command in the minisandbox shell session."""
        session_state = self._sessions.get(action.session)
        if session_state is None or session_state.process is None or session_state.process.returncode is not None:
            env = session_state.env if session_state is not None else None
            await self.create_session(CreateBashSessionRequest(session=action.session, env=env))

        output, exit_code = await self._run_shell_command(
            action.session,
            action.command,
            timeout=action.timeout,
        )
        failure_reason = "" if exit_code in (None, 0) else f"command exited with code {exit_code}"
        observation = BashObservation(output=output, exit_code=exit_code, failure_reason=failure_reason)
        if action.check == "raise" and exit_code not in (None, 0):
            raise NonZeroExitCodeError(
                f"Command {action.command!r} failed with exit code {exit_code}. Here is the output:\n{output!r}"
            )
        return observation

    async def close_session(self, request: CloseSessionRequest) -> CloseBashSessionResponse:
        """Close the dedicated minisandbox shell session."""
        await self._close_session_process(request.session)
        self._sessions.pop(request.session, None)
        return CloseBashSessionResponse()

    async def execute(self, command: Command) -> CommandResponse:
        """Execute a command in a fresh isolated minisandbox shell."""
        shell_command = command.command if isinstance(command.command, str) else shlex.join(command.command)
        output, exit_code = await self._run_transient_command(
            shell_command,
            timeout=command.timeout,
            env=command.env,
            cwd=command.cwd,
        )
        return CommandResponse(stdout=output, stderr="", exit_code=exit_code)

    async def read_file(self, request: ReadFileRequest) -> ReadFileResponse:
        """Read a file from the sandbox filesystem."""
        content = self._resolve_path(request.path).read_text(encoding=request.encoding, errors=request.errors)
        return ReadFileResponse(content=content)

    async def write_file(self, request: WriteFileRequest) -> WriteFileResponse:
        """Write a file inside the sandbox filesystem."""
        file_path = self._resolve_path(request.path)
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(request.content)
        return WriteFileResponse(success=True)

    async def upload(self, request: UploadRequest) -> UploadResponse:
        """Upload a file or directory into the sandbox filesystem."""
        source = Path(request.source_path)
        target = self._resolve_path(request.target_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, dirs_exist_ok=True)
        else:
            shutil.copy(source, target)
        return UploadResponse(success=True, file_name=source.name)

    async def close(self) -> CloseResponse:
        """Close the runtime and clean up the shell process."""
        await self.stop()
        return CloseResponse()

    async def env_make(self, request: EnvMakeRequest) -> EnvMakeResponse:
        """Create a new gem environment instance."""
        import gem

        env = gem.make(request.env_id)
        self._gem_envs[request.sandbox_id] = env
        return EnvMakeResponse(sandbox_id=request.sandbox_id)

    async def env_step(self, request: EnvStepRequest) -> EnvStepResponse:
        """Take a step in the gem environment."""
        env = self._gem_envs[request.sandbox_id]
        observation, reward, terminated, truncated, info = env.step(request.action)
        return EnvStepResponse(
            observation=observation, reward=reward, terminated=terminated, truncated=truncated, info=info
        )

    async def env_reset(self, request: EnvResetRequest) -> EnvResetResponse:
        """Reset the gem environment."""
        env = self._gem_envs[request.sandbox_id]
        observation, info = env.reset(seed=request.seed)
        return EnvResetResponse(observation=observation, info=info)

    async def env_close(self, request: EnvCloseRequest) -> EnvCloseResponse:
        """Close the gem environment."""
        del self._gem_envs[request.sandbox_id]
        return EnvCloseResponse(sandbox_id=request.sandbox_id)

    async def env_list(self) -> EnvListResponse:
        """List available gem environments."""
        from gem.envs.registration import ENV_REGISTRY

        return EnvListResponse(env_id=list(ENV_REGISTRY))


class MiniSandboxDeployment(AbstractDeployment):
    """ROCK Deployment adapter for MiniSandbox.

    This class wraps MiniSandbox's namespace-based isolation (without containers)
    into ROCK's AbstractDeployment interface.

    Usage:
        config = MiniSandboxDeploymentConfig(
            root_base="/sandbox",
            data_type="swebench",
            ds={"repo": "django/django", "version": "4.0"},
        )
        deployment = MiniSandboxDeployment.from_config(config)
        await deployment.start()

        # Use the runtime
        runtime = deployment.runtime
        output = await runtime.run_in_session("echo 'Hello World'")

        await deployment.stop()
    """

    def __init__(
        self,
        **kwargs: Any,
    ):
        """Initialize MiniSandbox deployment.

        Args:
            **kwargs: Configuration parameters (see MiniSandboxDeploymentConfig)
        """
        self._config = MiniSandboxDeploymentConfig(**kwargs)
        self._runtime: MiniSandboxRuntime | None = None
        self._hooks = CombinedDeploymentHook()
        self._sandbox_id: str | None = None

        # Create unique sandbox directory
        self._ensure_directories()

    def _ensure_directories(self):
        """Ensure required directories exist and create unique sandbox."""
        # Create base directories
        for d in [self._config.root_base, self._config.git_base_path, self._config.shared_venv]:
            os.makedirs(d, exist_ok=True)

        # Create unique sandbox directory
        if self._config.root_dir is None:
            self._sandbox_id = self._config.container_name or f"minisandbox-{uuid.uuid4().hex[:8]}"
            self._config.root_dir = os.path.join(self._config.root_base, self._sandbox_id)
        else:
            self._sandbox_id = os.path.basename(self._config.root_dir)

        os.makedirs(self._config.root_dir, exist_ok=True)
        logger.info(f"Created MiniSandbox directory: {self._config.root_dir}")

    @classmethod
    def from_config(cls, config: MiniSandboxDeploymentConfig) -> Self:
        """Create deployment from configuration."""
        return cls(**config.model_dump())

    def add_hook(self, hook: DeploymentHook):
        """Add a deployment hook."""
        self._hooks.add_hook(hook)

    async def start(self, *args, **kwargs):
        """Start the MiniSandbox deployment.

        Creates the namespace-isolated environment and starts the runtime.
        """
        self._hooks.on_start()

        try:
            # Create runtime instance
            self._runtime = MiniSandboxRuntime(
                root_dir=self._config.root_dir,
                config=self._config,
                logger=logger,
            )

            # Start runtime
            await self._runtime.start()

            # Execute setup commands if any
            if self._config.cmd_list:
                for cmd in self._config.cmd_list:
                    await self._runtime.execute(Command(command=cmd))

            self._hooks.on_ready()
            logger.info(f"MiniSandbox {self._sandbox_id} started successfully")

        except Exception as e:
            logger.error(f"Failed to start MiniSandbox: {e}")
            await self.stop()
            raise

    async def stop(self, *args, **kwargs):
        """Stop the MiniSandbox deployment.

        Terminates the runtime and cleans up resources.
        """
        self._hooks.on_stop()

        try:
            if self._runtime:
                await self._runtime.stop()
                self._runtime = None

            # Clean up sandbox directory if configured
            if self._config.delete_after_create and self._config.root_dir:
                if os.path.exists(self._config.root_dir):
                    shutil.rmtree(self._config.root_dir)
                    logger.info(f"Cleaned up sandbox directory: {self._config.root_dir}")

            self._hooks.on_complete()
            logger.info(f"MiniSandbox {self._sandbox_id} stopped successfully")

        except Exception as e:
            logger.error(f"Error during MiniSandbox cleanup: {e}")
            raise

    async def is_alive(self, *, timeout: float | None = None) -> IsAliveResponse:
        """Check if the MiniSandbox runtime is alive."""
        if self._runtime is None:
            return IsAliveResponse(is_alive=False, message="Runtime not initialized")
        return await self._runtime.is_alive(timeout=timeout)

    @property
    def runtime(self) -> AbstractSandbox:
        """Get the runtime instance.

        Returns:
            AbstractSandbox: The MiniSandbox runtime.

        Raises:
            DeploymentNotStartedError: If the runtime is not started.
        """
        if self._runtime is None:
            raise DeploymentNotStartedError("MiniSandbox runtime not started. Call start() first.")
        return self._runtime

    def creator_actor(self, actor_name: str):
        """Get the creator actor for this deployment.

        MiniSandbox does not use actors, so this returns None.
        """
        return None
