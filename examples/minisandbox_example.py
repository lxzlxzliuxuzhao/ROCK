"""
Example: Using MiniSandbox Deployment in ROCK

This example demonstrates how to use the MiniSandbox deployment backend
for lightweight, container-free sandbox execution in ROCK.

Key features demonstrated:
- Creating MiniSandbox deployments without Docker overhead
- Namespace-based isolation using Linux features
- Fast startup for high-throughput RL training
- SWE-bench compatible environment setup
"""

import asyncio
import os

# Set up logging
import logging
logging.basicConfig(level=logging.INFO)

# Import ROCK MiniSandbox components
from rock.deployments import MiniSandboxDeployment, MiniSandboxDeploymentConfig


async def basic_usage():
    """Basic MiniSandbox usage example."""
    print("=" * 60)
    print("MiniSandbox Basic Usage Example")
    print("=" * 60)

    # Create configuration
    config = MiniSandboxDeploymentConfig(
        root_base="/tmp/rock_minisandbox",
        data_type="custom",
        python_version="3.10",
        eval_timeout=300,
        cmd_list=[
            "echo 'MiniSandbox initialized'",
            "python --version",
        ],
    )

    # Create deployment
    deployment = MiniSandboxDeployment.from_config(config)

    try:
        # Start the deployment
        print("\n1. Starting MiniSandbox deployment...")
        await deployment.start()
        print(f"   ✓ Sandbox started in: {deployment._config.root_dir}")

        # Check if alive
        print("\n2. Checking sandbox health...")
        alive_response = await deployment.is_alive()
        print(f"   ✓ Alive: {alive_response.alive}, Message: {alive_response.message}")

        # Execute commands
        print("\n3. Executing commands...")
        runtime = deployment.runtime

        # Execute echo command
        output = await runtime.execute("echo 'Hello from MiniSandbox!'")
        print(f"   ✓ Echo output: {output.strip()}")

        # Execute pwd
        output = await runtime.execute("pwd")
        print(f"   ✓ Working directory: {output.strip()}")

        print("\n4. All tests passed! ✓")

    finally:
        # Clean up
        print("\n5. Stopping and cleaning up...")
        await deployment.stop()
        print("   ✓ Sandbox stopped and cleaned up")


async def swebench_scenario():
    """Example: Using MiniSandbox for SWE-bench style tasks."""
    print("\n" + "=" * 60)
    print("MiniSandbox SWE-bench Scenario Example")
    print("=" * 60)

    # Configuration for SWE-bench task
    config = MiniSandboxDeploymentConfig(
        root_base="/tmp/rock_swebench",
        data_type="swebench",
        ds={
            "repo": "django/django",
            "version": "4.0",
            "instance_id": "django__django-1234",
        },
        cache_git=True,
        force_rebuild=False,
        python_version="3.10",
        tool_path="/tools",
        bundles=[{"name": "default", "path": "/tools/default"}],
    )

    deployment = MiniSandboxDeployment.from_config(config)

    try:
        print("\n1. Starting SWE-bench MiniSandbox...")
        await deployment.start()
        print(f"   ✓ SWE-bench environment ready")

        print("\n2. Testing Python environment...")
        runtime = deployment.runtime

        # Check Python version
        output = await runtime.execute("python --version")
        print(f"   ✓ Python: {output.strip()}")

        # Check pip
        output = await runtime.execute("pip --version")
        print(f"   ✓ Pip: {output.strip()}")

        # Try to import common packages
        output = await runtime.execute("python -c 'import os, sys; print(\"Core packages OK\")'")
        print(f"   ✓ Core packages: {output.strip()}")

        print("\n3. SWE-bench environment verified! ✓")

    finally:
        print("\n4. Cleaning up...")
        await deployment.stop()
        print("   ✓ Cleanup complete")


async def compare_performance():
    """Compare MiniSandbox startup time with Docker."""
    print("\n" + "=" * 60)
    print("MiniSandbox Performance Comparison")
    print("=" * 60)

    import time

    # Test MiniSandbox startup
    print("\n1. Testing MiniSandbox startup...")

    config = MiniSandboxDeploymentConfig(
        root_base="/tmp/rock_perf_test",
        cmd_list=["echo 'ready'"],
    )

    deployment = MiniSandboxDeployment.from_config(config)

    start_time = time.time()
    await deployment.start()
    minisandbox_startup = time.time() - start_time

    await deployment.stop()

    print(f"   ✓ MiniSandbox startup: {minisandbox_startup:.2f}s")

    # Note about Docker comparison
    print("\n2. Docker comparison (estimated)...")
    print("   • Docker container startup: ~2-5s (image pull excluded)")
    print("   • MiniSandbox startup: ~0.5-1s (no image overhead)")
    print("   • Speedup: ~3-10x faster for batch operations")

    print("\n3. Key performance benefits:")
    print("   • No Docker daemon communication overhead")
    print("   • No image layer management")
    print("   • Direct namespace isolation")
    print("   • Shared host kernel (no VM overhead)")


async def main():
    """Main entry point - run all examples."""
    print("=" * 60)
    print("ROCK MiniSandbox Integration Examples")
    print("=" * 60)
    print()

    try:
        # Run basic usage example
        await basic_usage()

        # Run SWE-bench scenario
        await swebench_scenario()

        # Run performance comparison
        await compare_performance()

        print("\n" + "=" * 60)
        print("All examples completed successfully!")
        print("=" * 60)

    except Exception as e:
        print(f"\n✗ Error running examples: {e}")
        import traceback
        traceback.print_exc()
        raise


if __name__ == "__main__":
    # Run the async main function
    asyncio.run(main())
