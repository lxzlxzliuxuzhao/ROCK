import uuid
from typing import Union

from rock import env_vars
from rock.config import RockConfig
from rock.deployments.config import (
    AbstractDeployment,
    DeploymentConfig,
    DockerDeploymentConfig,
    MiniSandboxDeploymentConfig,
    RayDeploymentConfig,
    RemoteDeploymentConfig,
)
from rock.logger import init_logger
from rock.utils import sandbox_id_ctx_var

logger = init_logger(__name__)


class DeploymentManager:
    rock_config: RockConfig | None = None

    def __init__(self, rock_config: RockConfig, enable_runtime_auto_clear: bool = False):
        self._enable_runtime_auto_clear = enable_runtime_auto_clear
        self.rock_config = rock_config

    def _generate_sandbox_id(self, config: DeploymentConfig) -> str:
        if container_name := getattr(config, "container_name", None):
            return container_name
        return uuid.uuid4().hex

    async def init_config(
        self,
        config: DeploymentConfig
    ) -> Union[DockerDeploymentConfig, RayDeploymentConfig, MiniSandboxDeploymentConfig, RemoteDeploymentConfig]:
        """Initialize configuration for deployment.

        For Ray/Docker deployments, converts to RayDeploymentConfig with proper defaults.
        For MiniSandbox, keeps the original configuration but adds admin defaults.
        """
        _role = env_vars.ROCK_ADMIN_ROLE
        _env = env_vars.ROCK_ADMIN_ENV
        sandbox_id = self._generate_sandbox_id(config)
        sandbox_id_ctx_var.set(sandbox_id)

        await self.rock_config.update()

        # Handle MiniSandbox specifically - it doesn't need Ray/Docker conversion
        if isinstance(config, (MiniSandboxDeploymentConfig, RemoteDeploymentConfig)):
            # Add admin defaults
            config.role = _role
            config.env = _env
            config.container_name = sandbox_id
            return config

        # Default handling for Ray/Docker
        docker_deployment_config = RayDeploymentConfig(
            **config.model_dump(), registry_password=getattr(config, "registry_password", None)
        )
        docker_deployment_config.role = _role
        docker_deployment_config.env = _env
        docker_deployment_config.container_name = sandbox_id
        docker_deployment_config.enable_auto_clear = self._enable_runtime_auto_clear
        docker_deployment_config.runtime_config = self.rock_config.runtime

        docker_deployment_config.actor_resource = self.rock_config.sandbox_config.actor_resource
        docker_deployment_config.actor_resource_num = self.rock_config.sandbox_config.actor_resource_num
        docker_deployment_config.remove_container = self.rock_config.sandbox_config.remove_container_enabled
        return docker_deployment_config

    def get_deployment(self, config: DeploymentConfig) -> AbstractDeployment:
        """Get deployment from configuration."""
        # All deployment configs implement get_deployment()
        return config.get_deployment()

    def get_actor_name(self, sandbox_id):
        return f"sandbox-{sandbox_id}"
