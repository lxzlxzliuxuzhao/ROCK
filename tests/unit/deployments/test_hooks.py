from rock.deployments.hooks.abstract import CombinedDeploymentHook


def test_combined_deployment_hook_lifecycle_methods_are_noops_without_hooks():
    hook = CombinedDeploymentHook()

    hook.on_start()
    hook.on_ready()
    hook.on_stop()
    hook.on_complete()
    hook.on_custom_step("step")
