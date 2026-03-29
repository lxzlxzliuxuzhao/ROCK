"""
Tests for MiniSandbox Deployment in ROCK.

This module contains unit tests for the MiniSandbox deployment integration,
verifying correct functionality of the namespace-based isolation backend.
"""

import asyncio
import os
import pytest
from unittest.mock import AsyncMock, Mock, patch, MagicMock

# Skip if MiniSandbox dependencies not available
try:
    from rock.deployments import MiniSandboxDeployment, MiniSandboxDeploymentConfig
    from rock.deployments.minisandbox_deployment import MiniSandboxRuntime, _SessionState
    from rock.admin.proto.request import SandboxBashAction as BashAction
    from rock.admin.proto.request import SandboxCommand as Command
    from rock.admin.proto.request import SandboxCreateBashSessionRequest as CreateBashSessionRequest
    from rock.rocklet.exceptions import (
        DeploymentNotStartedError,
        NonZeroExitCodeError,
    )
    MINISANDBOX_AVAILABLE = True
except ImportError:
    MINISANDBOX_AVAILABLE = False


pytestmark = [
    pytest.mark.skipif(
        not MINISANDBOX_AVAILABLE,
        reason="MiniSandbox deployment not available"
    ),
]


class TestMiniSandboxDeploymentConfig:
    """Tests for MiniSandboxDeploymentConfig."""

    def test_default_config(self):
        """Test default configuration values."""
        config = MiniSandboxDeploymentConfig()

        assert config.root_base == "/sandbox"
        assert config.conda_env == "/miniconda3"
        assert config.data_type == "swebench"
        assert config.type == "minisandbox"
        assert config.force_rebuild is False
        assert config.eval_timeout == 300

    def test_custom_config(self):
        """Test custom configuration."""
        config = MiniSandboxDeploymentConfig(
            root_base="/tmp/test_sandbox",
            data_type="swesmith",
            python_version="3.9",
            force_rebuild=True,
            eval_timeout=600,
        )

        assert config.root_base == "/tmp/test_sandbox"
        assert config.data_type == "swesmith"
        assert config.python_version == "3.9"
        assert config.force_rebuild is True
        assert config.eval_timeout == 600

    def test_extra_fields_allowed(self):
        """Test that extra fields are allowed via ConfigDict."""
        config = MiniSandboxDeploymentConfig(
            root_base="/tmp/test",
            data_type="custom",
            custom_field="custom_value",
        )
        assert config.custom_field == "custom_value"

    def test_root_base_normalizes_paths(self):
        """Test that git_base_path and shared_venv are normalized under root_base."""
        config = MiniSandboxDeploymentConfig(root_base="/opt/sandbox")
        assert config.git_base_path == "/opt/sandbox/git"
        assert config.shared_venv == "/opt/sandbox/shared_venv"


class TestMiniSandboxDeployment:
    """Tests for MiniSandboxDeployment."""

    @pytest.fixture
    def mock_config(self, tmp_path):
        """Create a mock configuration."""
        return MiniSandboxDeploymentConfig(
            root_base=str(tmp_path),
            data_type="custom",
            cmd_list=["echo 'test'"],
        )

    @pytest.fixture
    def deployment(self, mock_config):
        """Create a deployment instance."""
        return MiniSandboxDeployment.from_config(mock_config)

    def test_deployment_creation(self, deployment):
        """Test deployment instance creation."""
        assert deployment is not None
        assert deployment._config is not None
        assert deployment._config.data_type == "custom"

    def test_deployment_from_config(self, mock_config):
        """Test factory method creation."""
        deployment = MiniSandboxDeployment.from_config(mock_config)
        assert deployment._config.root_base == mock_config.root_base
        assert deployment._config.data_type == mock_config.data_type
        assert deployment._config.cmd_list == mock_config.cmd_list

    def test_startup_command_uses_unprivileged_mount_namespace(self, deployment):
        runtime = MiniSandboxRuntime(root_dir=deployment._config.root_dir, config=deployment._config)
        startup_cmd = runtime._build_startup_command()
        session_cmd = runtime._build_session_command()

        assert "unshare --user --map-root-user --mount" in startup_cmd
        assert "mount --rbind /dev" in startup_cmd
        assert "while true; do sleep 3600; done" in startup_cmd
        assert "exec chroot" in session_cmd
        assert "/bin/bash --noprofile --norc" in session_cmd

    def test_runtime_not_started_raises_deployment_not_started(self, deployment):
        """Test accessing runtime before start raises DeploymentNotStartedError."""
        with pytest.raises(DeploymentNotStartedError):
            _ = deployment.runtime

    def test_add_hook(self, deployment):
        """Test adding hooks."""
        mock_hook = Mock()
        deployment.add_hook(mock_hook)
        assert mock_hook in deployment._hooks._hooks

    def test_creator_actor_returns_none(self, deployment):
        """Test that creator_actor returns None for non-Ray deployment."""
        assert deployment.creator_actor("test") is None

    @pytest.mark.asyncio
    async def test_is_alive_not_started(self, deployment):
        """Test is_alive when not started."""
        response = await deployment.is_alive()
        assert not response.is_alive
        assert "not initialized" in response.message.lower()

    @pytest.mark.asyncio
    async def test_start_stop_lifecycle_mocked(self, deployment, tmp_path):
        """Test full start/stop lifecycle with mocked subprocess."""
        deployment._config.root_base = str(tmp_path)
        deployment._config.root_dir = None
        deployment._ensure_directories()

        mock_process = AsyncMock()
        mock_process.returncode = None
        mock_process.pid = 12345
        mock_process.stdin = AsyncMock()
        mock_process.stdout = AsyncMock()

        with patch.object(asyncio, "create_subprocess_shell", return_value=mock_process):
            with patch.object(MiniSandboxRuntime, "_run_transient_command", return_value=("", 0)):
                await deployment.start()
                assert deployment._runtime is not None

                alive_response = await deployment.is_alive()
                assert alive_response.is_alive

                await deployment.stop()
                assert deployment._runtime is None

    @pytest.mark.asyncio
    async def test_run_in_session_raises_nonzero_exit_code(self, deployment):
        """Test that non-zero exit code with check='raise' raises NonZeroExitCodeError."""
        runtime = MiniSandboxRuntime(root_dir=deployment._config.root_dir, config=deployment._config)
        runtime._bootstrap_process = Mock(returncode=None)

        mock_process = Mock()
        mock_process.returncode = None
        mock_process.stdin = Mock()
        mock_process.stdout = Mock()
        runtime._sessions["default"] = _SessionState(env={}, process=mock_process)

        runtime._run_shell_command = AsyncMock(return_value=("boom", 1))

        with pytest.raises(NonZeroExitCodeError, match="failed with exit code 1"):
            await runtime.run_in_session(
                BashAction(session="default", command="false", check="raise")
            )


class TestMiniSandboxEnvProtocol:
    """Tests for MiniSandboxRuntime env protocol methods."""

    @pytest.fixture
    def runtime(self, tmp_path):
        """Create a MiniSandboxRuntime instance for testing."""
        from rock.deployments.minisandbox_deployment import MiniSandboxRuntime
        config = MiniSandboxDeploymentConfig(root_base=str(tmp_path), data_type="custom")
        return MiniSandboxRuntime(root_dir=config.root_dir, config=config)

    @pytest.mark.asyncio
    async def test_env_make_and_step(self, runtime):
        """Test env_make creates env and env_step returns correct response."""
        from rock.actions import EnvMakeRequest, EnvStepRequest
        mock_env = Mock()
        mock_env.step.return_value = ("obs_step", 1.0, False, False, {"key": "val"})

        with patch.dict("sys.modules", {"gem": Mock(make=Mock(return_value=mock_env))}):
            import gem

            make_response = await runtime.env_make(
                EnvMakeRequest(env_id="test_env", sandbox_id="sb-1")
            )
            assert make_response.sandbox_id == "sb-1"
            assert "sb-1" in runtime._gem_envs

        step_response = await runtime.env_step(
            EnvStepRequest(sandbox_id="sb-1", action="move_left")
        )
        assert step_response.observation == "obs_step"
        assert step_response.reward == 1.0
        assert step_response.terminated is False
        assert step_response.truncated is False
        assert step_response.info == {"key": "val"}

    @pytest.mark.asyncio
    async def test_env_reset(self, runtime):
        """Test env_reset passes seed and returns observation + info."""
        from rock.actions import EnvMakeRequest, EnvResetRequest
        mock_env = Mock()
        mock_env.reset.return_value = ("obs_reset", {"reset": True})

        with patch.dict("sys.modules", {"gem": Mock(make=Mock(return_value=mock_env))}):
            await runtime.env_make(EnvMakeRequest(env_id="test_env", sandbox_id="sb-2"))

        reset_response = await runtime.env_reset(
            EnvResetRequest(sandbox_id="sb-2", seed=42)
        )
        assert reset_response.observation == "obs_reset"
        assert reset_response.info == {"reset": True}
        mock_env.reset.assert_called_once_with(seed=42)

    @pytest.mark.asyncio
    async def test_env_close(self, runtime):
        """Test env_close removes env from registry."""
        from rock.actions import EnvMakeRequest, EnvCloseRequest
        mock_env = Mock()

        with patch.dict("sys.modules", {"gem": Mock(make=Mock(return_value=mock_env))}):
            await runtime.env_make(EnvMakeRequest(env_id="test_env", sandbox_id="sb-3"))

        assert "sb-3" in runtime._gem_envs
        close_response = await runtime.env_close(EnvCloseRequest(sandbox_id="sb-3"))
        assert close_response.sandbox_id == "sb-3"
        assert "sb-3" not in runtime._gem_envs

    @pytest.mark.asyncio
    async def test_env_list(self, runtime):
        """Test env_list returns available environments from registry."""
        mock_registry = {"env_a": Mock(), "env_b": Mock()}
        mock_gem_module = Mock()
        mock_gem_module.envs.registration.ENV_REGISTRY = mock_registry

        with patch.dict("sys.modules", {
            "gem": mock_gem_module,
            "gem.envs": mock_gem_module.envs,
            "gem.envs.registration": mock_gem_module.envs.registration,
        }):
            response = await runtime.env_list()
            assert sorted(response.env_id) == ["env_a", "env_b"]


class TestMiniSandboxMountConfiguration:
    """Tests for mount point configuration."""

    @pytest.mark.asyncio
    async def test_custom_mount_points(self, tmp_path):
        """Test custom mount point configuration."""
        config = MiniSandboxDeploymentConfig(
            root_base=str(tmp_path),
            mount_points=[
                ("/bin", "ro", "/bin"),
                ("/usr", "ro", "/usr"),
            ],
            write_permit_paths=[
                (str(tmp_path / "writable"), "/tmp/writable"),
            ],
        )

        deployment = MiniSandboxDeployment.from_config(config)

        assert len(deployment._config.mount_points) == 2
        assert deployment._config.mount_points[0] == ("/bin", "ro", "/bin")


# Run tests if executed directly
if __name__ == "__main__":
    pytest.main([__file__, "-v"])
