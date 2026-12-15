"""Every factory-built Lambda ships with X-Ray response and error capture off.

A handler's return value can carry presigned URLs (bearer credentials until they
expire) and exception text can echo them, so Powertools must not copy either into
X-Ray segments. The default lives in ``BaseLambdaConstruct``; a function that
sets the variable itself still wins (``environment_variables`` is merged last).
"""

from tests.constructs.test_async_job_infra import _create_template


def _function_envs(template) -> list[dict]:
    return [
        res["Properties"]["Environment"]["Variables"]
        for res in template.find_resources("AWS::Lambda::Function").values()
        if "POWERTOOLS_SERVICE_NAME"
        in res["Properties"].get("Environment", {}).get("Variables", {})
    ]


def test_factory_lambdas_default_tracer_capture_off():
    envs = _function_envs(_create_template())
    assert envs, "no factory-built Lambda found"
    for env in envs:
        assert env["POWERTOOLS_TRACER_CAPTURE_RESPONSE"] == "false", env["POWERTOOLS_SERVICE_NAME"]
        assert env["POWERTOOLS_TRACER_CAPTURE_ERROR"] == "false", env["POWERTOOLS_SERVICE_NAME"]
