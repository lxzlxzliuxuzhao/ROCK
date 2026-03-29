from unittest.mock import AsyncMock, Mock

import pytest

from rock.actions import IsAliveResponse
from rock.deployments.constants import Status
from rock.sandbox.sandbox_actor import SandboxActor
from rock.sandbox.sandbox_actor import _service_status_from_runtime_health


def test_non_docker_status_waits_while_runtime_is_starting():
    status = _service_status_from_runtime_health(IsAliveResponse(is_alive=False, message="Runtime not started"))

    assert list(status.phases) == ["runtime"]
    assert status.get_phase("runtime").status == Status.WAITING


def test_non_docker_status_reports_runtime_failures():
    status = _service_status_from_runtime_health(IsAliveResponse(is_alive=False, message="Process exited with code 1"))

    assert list(status.phases) == ["runtime"]
    assert status.get_phase("runtime").status == Status.FAILED


def test_non_docker_status_reports_running_runtime():
    status = _service_status_from_runtime_health(IsAliveResponse(is_alive=True, message="MiniSandbox runtime is running"))

    assert list(status.phases) == ["runtime"]
    assert status.get_phase("runtime").status == Status.RUNNING


@pytest.mark.asyncio
async def test_stop_skips_background_kill_for_non_docker_deployments():
    actor = object.__new__(SandboxActor.__ray_actor_class__)
    actor._deployment = Mock()
    actor._deployment.stop = AsyncMock()
    actor._clean_container_background_process = None

    await actor.stop()

    actor._deployment.stop.assert_awaited_once()
