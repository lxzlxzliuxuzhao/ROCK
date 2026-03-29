import asyncio
import os
from pathlib import Path

from rock.sdk.sandbox.client import Sandbox
from rock.sdk.sandbox.config import SandboxConfig


async def main() -> None:
    # Get current working directory (where this file is located)
    current_dir = str(Path(__file__).resolve().parent)

    # 使用 MiniSandbox 替代 Docker
    sandbox = Sandbox(
        SandboxConfig(
            type="minisandbox",  # ← 指定使用 MiniSandbox
            deployment_config={  # ← MiniSandbox 完整配置
                "root_base": "/tmp/rock_minisandbox",
                "data_type": "custom",
                "python_version": "3.10",
                # Mount the current directory (contains iflow_cli demo)
                "write_permit_paths": [
                    (current_dir, f"/workspace/{Path(current_dir).name}"),
                ],
            },
        )
    )

    await sandbox.start()

    await sandbox.agent.install()

    result = await sandbox.agent.run("Hello")

    print(f"[Agent] run finished, result={result}")

    await sandbox.stop()


if __name__ == "__main__":
    os.chdir(Path(__file__).resolve().parent)

    print("IMPORTANT: Make sure the admin server is running before executing this demo!")
    print("Start the admin server with: rock admin start")
    asyncio.run(main())
