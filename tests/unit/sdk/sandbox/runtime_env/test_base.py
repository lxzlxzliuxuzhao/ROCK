from unittest.mock import AsyncMock

import pytest

from rock.sdk.sandbox.runtime_env.base import RuntimeEnv
from rock.sdk.sandbox.runtime_env.config import RuntimeEnvConfig


class DummyRuntimeEnv(RuntimeEnv):
    runtime_env_type = "dummy"

    def _get_install_cmd(self) -> str:
        return "true"


@pytest.mark.asyncio
async def test_runtime_env_session_prepends_bin_dir_to_path():
    sandbox = AsyncMock()
    config = RuntimeEnvConfig(type="dummy", env={"FOO": "bar"})
    runtime_env = DummyRuntimeEnv(sandbox=sandbox, runtime_env_config=config)

    await runtime_env._ensure_session()

    sandbox.create_session.assert_awaited_once()
    request = sandbox.create_session.await_args.args[0]
    assert request.env["FOO"] == "bar"
    assert request.env["PATH"].startswith(f"{runtime_env.bin_dir}:")
    assert request.env_enable is True


@pytest.mark.asyncio
async def test_runtime_env_path_exists_treats_missing_directory_as_cache_miss():
    sandbox = AsyncMock()
    sandbox.run_in_session = AsyncMock(return_value=type("Result", (), {"exit_code": 1})())
    config = RuntimeEnvConfig(type="dummy", cache_enabled=True)
    runtime_env = DummyRuntimeEnv(sandbox=sandbox, runtime_env_config=config)

    exists = await runtime_env._path_exists("/tmp/does-not-exist")

    assert exists is False
    action = sandbox.run_in_session.await_args.args[0]
    assert action.check == "silent"


@pytest.mark.asyncio
async def test_runtime_env_uses_cache_when_available():
    sandbox = AsyncMock()
    sandbox.sandbox_id = "sandbox-cache"
    sandbox.arun = AsyncMock()
    config = RuntimeEnvConfig(type="dummy", cache_enabled=True)
    runtime_env = DummyRuntimeEnv(sandbox=sandbox, runtime_env_config=config)

    runtime_env._ensure_session = AsyncMock()
    runtime_env._ensure_workdir = AsyncMock()
    runtime_env._restore_from_cache = AsyncMock(return_value=True)
    runtime_env._install_runtime = AsyncMock()
    runtime_env._post_init = AsyncMock()
    runtime_env._do_custom_install = AsyncMock()
    runtime_env._save_to_cache = AsyncMock()
    runtime_env._post_restore = AsyncMock()
    runtime_env._create_sys_path_links = AsyncMock()

    await runtime_env.init()

    runtime_env._restore_from_cache.assert_awaited_once()
    runtime_env._install_runtime.assert_not_awaited()
    runtime_env._post_init.assert_not_awaited()
    runtime_env._do_custom_install.assert_not_awaited()
    runtime_env._save_to_cache.assert_not_awaited()
    runtime_env._post_restore.assert_awaited_once()
    runtime_env._create_sys_path_links.assert_awaited_once()


@pytest.mark.asyncio
async def test_runtime_env_builds_and_saves_cache_when_missing():
    sandbox = AsyncMock()
    sandbox.sandbox_id = "sandbox-build"
    sandbox.arun = AsyncMock()
    config = RuntimeEnvConfig(type="dummy", cache_enabled=True, custom_install_cmd="echo hi")
    runtime_env = DummyRuntimeEnv(sandbox=sandbox, runtime_env_config=config)

    runtime_env._ensure_session = AsyncMock()
    runtime_env._ensure_workdir = AsyncMock()
    runtime_env._restore_from_cache = AsyncMock(return_value=False)
    runtime_env._install_runtime = AsyncMock()
    runtime_env._post_init = AsyncMock()
    runtime_env._do_custom_install = AsyncMock()
    runtime_env._save_to_cache = AsyncMock()
    runtime_env._post_restore = AsyncMock()
    runtime_env._create_sys_path_links = AsyncMock()

    await runtime_env.init()

    runtime_env._restore_from_cache.assert_awaited_once()
    runtime_env._install_runtime.assert_awaited_once()
    runtime_env._post_init.assert_awaited_once()
    runtime_env._do_custom_install.assert_awaited_once()
    runtime_env._save_to_cache.assert_awaited_once()
    runtime_env._post_restore.assert_not_awaited()
    runtime_env._create_sys_path_links.assert_awaited_once()
