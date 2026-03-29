"""
Deployment configuration classes for different runtime environments.

This module defines configuration classes for various deployment types including
local, Docker, Ray, remote, and dummy deployments. Each configuration class
provides settings specific to its deployment environment.
"""

from abc import abstractmethod
from typing import Literal, Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from rock.config import RuntimeConfig
from rock.deployments.abstract import AbstractDeployment
from rock.utils import REQUEST_TIMEOUT_SECONDS


class DeploymentConfig(BaseModel):
    """Base configuration class for all deployment types."""

    model_config = ConfigDict(extra="forbid")

    role: str = Field(default="test", description="Role identifier for the deployment.")
    """TODO: Remove this field in future versions."""

    env: str = Field(default="dev", description="Environment identifier for the deployment.")
    """TODO: Remove this field in future versions."""

    @abstractmethod
    def get_deployment(self) -> AbstractDeployment:
        """Create and return the deployment instance.

        Returns:
            AbstractDeployment: The configured deployment instance.
        """


class LocalDeploymentConfig(DeploymentConfig):
    """Configuration for local deployment without containerization."""

    type: Literal["local"] = "local"
    """Deployment type discriminator for serialization/deserialization and CLI parsing. Should not be modified."""

    def get_deployment(self) -> AbstractDeployment:
        from rock.deployments.local import LocalDeployment

        return LocalDeployment.from_config(self)


class DockerDeploymentConfig(DeploymentConfig):
    """Configuration for Docker-based deployment with containerization."""

    image: str = "python:3.11"
    """Docker image name to use for the container."""

    image_os: str = "linux"

    port: int | None = None
    """Port number for container communication. If None, an available port will be automatically assigned."""

    docker_args: list[str] = []
    """Additional arguments to pass to the docker run command. Platform arguments will be moved to the platform field."""

    startup_timeout: float = REQUEST_TIMEOUT_SECONDS
    """Maximum time in seconds to wait for the runtime to start up."""

    pull: Literal["never", "always", "missing"] = "missing"
    """Docker image pull policy: 'never', 'always', or 'missing'."""

    remove_images: bool = False
    """Whether to remove the Docker image after the container stops."""

    python_standalone_dir: str | None = None
    """Directory path for Python standalone installation within the container."""

    platform: str | None = None
    """Target platform for the Docker image (e.g., 'linux/amd64', 'linux/arm64')."""

    remove_container: bool = True
    """Whether to remove the container after it stops running."""

    auto_clear_time_minutes: int = 30
    """Automatic container cleanup time in minutes."""

    memory: str = "8g"
    """Memory allocation for the container (e.g., '8g', '4096m')."""

    cpus: float = 2
    """Number of CPU cores to allocate for the container. Used as --cpu-shares (cpus * 1024)."""

    limit_cpus: float | None = None
    """Hard limit on the number of CPU cores the container can use. Used as --cpus when CPU preemption is enabled via nacos switch."""

    container_name: str | None = None
    """Custom name for the container. If None, a random name will be generated."""

    type: Literal["docker"] = "docker"
    """Deployment type discriminator for serialization/deserialization and CLI parsing. Should not be modified."""

    enable_auto_clear: bool = False
    """Enable automatic container cleanup based on auto_clear_time."""

    use_kata_runtime: bool = False
    """Whether to use kata container runtime (io.containerd.kata.v2) instead of --privileged mode."""

    # TODO: Refine these fields in future versions
    actor_resource: str | None = None
    """Resource type for actor allocation (to be refined)."""

    actor_resource_num: float = 1
    """Number of actor resources to allocate (to be refined)."""

    registry_username: str | None = None
    """Username for Docker registry authentication. When both username and password are provided, docker login will be performed before pulling the image."""

    registry_password: str | None = Field(default=None, repr=False, exclude=True)
    """Password for Docker registry authentication. When both username and password are provided, docker login will be performed before pulling the image."""

    runtime_config: RuntimeConfig = Field(default_factory=RuntimeConfig)
    """Runtime configuration settings."""

    extended_params: dict[str, str] = Field(default_factory=dict)
    """Generic extension field for storing custom string key-value pairs."""

    @model_validator(mode="before")
    def validate_platform_args(cls, data: dict) -> dict:
        """Validate and extract platform arguments from docker_args.

        This validator ensures that platform specification is consistent between
        the platform field and --platform arguments in docker_args.
        """
        if not isinstance(data, dict):
            return data

        docker_args = data.get("docker_args", [])
        platform = data.get("platform")

        platform_arg_idx = next((i for i, arg in enumerate(docker_args) if arg.startswith("--platform")), -1)

        if platform_arg_idx != -1:
            if platform is not None:
                msg = "Cannot specify platform both via 'platform' field and '--platform' in docker_args"
                raise ValueError(msg)
            # Extract platform value from --platform argument
            if "=" in docker_args[platform_arg_idx]:
                # Handle case where platform is specified as --platform=value
                data["platform"] = docker_args[platform_arg_idx].split("=", 1)[1]
                data["docker_args"] = docker_args[:platform_arg_idx] + docker_args[platform_arg_idx + 1 :]
            elif platform_arg_idx + 1 < len(docker_args):
                data["platform"] = docker_args[platform_arg_idx + 1]
                # Remove the --platform and its value from docker_args
                data["docker_args"] = docker_args[:platform_arg_idx] + docker_args[platform_arg_idx + 2 :]
            else:
                msg = "--platform argument must be followed by a value"
                raise ValueError(msg)

        return data

    def get_deployment(self) -> AbstractDeployment:
        from rock.deployments.docker import DockerDeployment

        return DockerDeployment.from_config(self)

    @property
    def auto_clear_time(self) -> int:
        return self.auto_clear_time_minutes

    @classmethod
    def from_request(cls, request: "SandboxStartRequest") -> DeploymentConfig:
        """Create DockerDeploymentConfig from SandboxStartRequest"""
        return cls(**request.model_dump(exclude={"sandbox_id", "type", "deployment_config"}), container_name=request.sandbox_id)


class RayDeploymentConfig(DockerDeploymentConfig):
    """Configuration for Ray-based distributed deployment."""

    # TODO: Refine these fields in future versions
    actor_resource: str | None = None
    """Resource type for Ray actor allocation (to be refined)."""

    actor_resource_num: int = 1
    """Number of Ray actor resources to allocate (to be refined)."""

    def get_deployment(self) -> AbstractDeployment:
        from rock.deployments.ray import RayDeployment

        return RayDeployment.from_config(self)


class RemoteDeploymentConfig(DeploymentConfig):
    """Configuration for remote deployment connecting to an existing rocklet server.

    This deployment type acts as a wrapper around RemoteRuntime and can be used
    to connect to any running rocklet server instance.
    """

    image: str = ""
    """Logical image name retained for metadata/reporting."""

    image_os: str = "linux"
    """Logical operating system retained for metadata/reporting."""

    memory: str = "8g"
    """Requested memory used for actor resource reservation and validation."""

    cpus: float = 2
    """Requested CPUs used for actor resource reservation and validation."""

    limit_cpus: float | None = None
    """Optional hard CPU limit retained for API compatibility."""

    container_name: str | None = None
    """Logical sandbox identifier used by the async sandbox lifecycle."""

    auto_clear_time_minutes: int = 30
    """Automatic cleanup time in minutes used by sandbox metadata/TTL logic."""

    host: str = "http://127.0.0.1"
    """Remote server host URL or IP address."""

    port: int | None = None
    """Remote server port number. If None, uses default port."""

    timeout: float = 0.15
    """Connection timeout in seconds for remote server communication."""

    type: Literal["remote"] = "remote"
    """Deployment type discriminator for serialization/deserialization and CLI parsing. Should not be modified."""

    @property
    def auto_clear_time(self) -> int:
        return self.auto_clear_time_minutes

    def get_deployment(self) -> AbstractDeployment:
        from rock.deployments.remote import RemoteDeployment

        return RemoteDeployment.from_config(self)


class MiniSandboxDeploymentConfig(DeploymentConfig):
    """Configuration for MiniSandbox-based deployment without containers.

    This deployment type uses Linux namespaces, chroot, and bind mounts
    to create isolated environments similar to SWE-MiniSandbox.

    This is ideal for high-throughput RL training where container overhead
    is unacceptable, especially for SWE-bench style tasks.
    """

    image: str = ""
    """Logical image name retained for metadata/reporting."""

    image_os: str = "linux"
    """Logical operating system retained for metadata/reporting."""

    memory: str = "8g"
    """Requested memory used for actor resource reservation and validation."""

    cpus: float = 2
    """Requested CPUs used for actor resource reservation and validation."""

    limit_cpus: float | None = None
    """Optional hard CPU limit retained for API compatibility."""

    container_name: str | None = None
    """Logical sandbox identifier used by the async sandbox lifecycle."""

    auto_clear_time_minutes: int = 30
    """Automatic cleanup time in minutes used by sandbox metadata/TTL logic."""

    # Base paths
    root_base: str = "/sandbox"
    """Base directory for all sandboxes."""

    root_dir: str | None = None
    """Specific directory for this sandbox instance (auto-generated if None)."""

    git_base_path: str = "/sandbox/git"
    """Path for caching git repositories."""

    conda_env: str = "/miniconda3"
    """Path to conda installation."""

    shared_venv: str = "/sandbox/shared_venv"
    """Path to shared virtual environments for caching."""

    # Data configuration
    data_type: Literal["swebench", "swesmith", "custom"] = "swebench"
    """Type of dataset being used."""

    ds: dict[str, Any] = Field(default_factory=dict)
    """Dataset item containing repo, commit, etc."""

    # Build configuration
    force_rebuild: bool = False
    """Whether to force rebuild the environment."""

    eval_timeout: int = 300
    """Timeout for evaluation in seconds."""

    cache_git: bool = True
    """Whether to cache git repositories."""

    delete_after_create: bool = False
    """Whether to delete sandbox after creation (for storage saving)."""

    # Tool configuration
    tool_path: str = "/tools"
    """Path to tools directory."""

    bundles: list[dict[str, Any]] = Field(default_factory=list)
    """List of tool bundles to include."""

    needed_packages: list[str] = Field(default_factory=list)
    """Additional packages to install."""

    python_version: str = "3.10"
    """Default Python version for venv."""

    cmd_list: list[str] = Field(default_factory=list)
    """List of setup commands to run after sandbox creation."""

    # Mount configuration
    mount_points: list[tuple[str, str, str]] = Field(default_factory=list)
    """Custom mount points: [(source, permission, target), ...]"""

    write_permit_paths: list[tuple[str, str]] = Field(default_factory=list)
    """Paths with write permission: [(source, target), ...]"""

    # Type discriminator
    type: Literal["minisandbox"] = "minisandbox"
    """Deployment type discriminator."""

    model_config = ConfigDict(extra="allow")

    @field_validator("python_version", mode="before")
    @classmethod
    def normalize_python_version(cls, value: Any) -> str:
        return str(value)

    @model_validator(mode="before")
    def normalize_root_relative_paths(cls, data: dict) -> dict:
        """Keep internal cache paths under the caller-selected root_base by default."""
        if not isinstance(data, dict):
            return data

        root_base = data.get("root_base")
        if not root_base:
            return data

        if data.get("git_base_path") in (None, "/sandbox/git"):
            data["git_base_path"] = f"{root_base.rstrip('/')}/git"
        if data.get("shared_venv") in (None, "/sandbox/shared_venv"):
            data["shared_venv"] = f"{root_base.rstrip('/')}/shared_venv"
        return data

    @property
    def auto_clear_time(self) -> int:
        return self.auto_clear_time_minutes

    def get_deployment(self) -> AbstractDeployment:
        """Create and return the MiniSandbox deployment instance."""
        from rock.deployments.minisandbox_deployment import MiniSandboxDeployment
        return MiniSandboxDeployment.from_config(self)


# Union type for all deployment configs
DeploymentConfigUnion = (
    LocalDeploymentConfig
    | DockerDeploymentConfig
    | RayDeploymentConfig
    | RemoteDeploymentConfig
    | MiniSandboxDeploymentConfig
)


def get_deployment(config: DeploymentConfig) -> AbstractDeployment:
    """Create a deployment instance from the given configuration.

    Args:
        config: Deployment configuration instance.

    Returns:
        AbstractDeployment: The configured deployment instance.
    """
    return config.get_deployment()
