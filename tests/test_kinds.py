import asyncio
from importlib import metadata
from pathlib import Path

import pytest

import bazarr_plugin_sdk
from bazarr_plugin_sdk import PluginContext, extension, post_processor, workflow
from bazarr_plugin_sdk.extension import v1 as extension_v1
from bazarr_plugin_sdk.extension.v1 import ExtensionPlugin
from bazarr_plugin_sdk.kinds import LIFECYCLE_METHOD_NAMES, get_kind, known_kind_apis
from bazarr_plugin_sdk.post_processor import v1 as post_processor_v1
from bazarr_plugin_sdk.post_processor.v1 import PostProcessorPlugin
from bazarr_plugin_sdk.subtitle_provider import v1 as subtitle_provider_v1
from bazarr_plugin_sdk.testing import (
    ConformanceError,
    LoopbackHost,
    run_conformance,
    run_extension_conformance,
    run_post_processor_conformance,
    run_workflow_conformance,
)
from bazarr_plugin_sdk.workflow import v1 as workflow_v1
from bazarr_plugin_sdk.workflow.v1 import WorkflowPlugin
from tests.fixtures import plugins

ROOT = str(Path(__file__).resolve().parent.parent)


def test_version_is_bumped_to_0_4_0():
    assert bazarr_plugin_sdk.__version__ == "0.4.0"
    assert metadata.version("bazarr-plugin-sdk") == "0.4.0"


def test_all_expected_kinds_are_registered():
    assert known_kind_apis() == (
        "bazarr.egress_proxy.v1",
        "bazarr.extension.v1",
        "bazarr.media_source.v1",
        "bazarr.notifier.v1",
        "bazarr.ocr_engine.v1",
        "bazarr.post_processor.v1",
        "bazarr.subtitle_provider.v1",
        "bazarr.sync_engine.v1",
        "bazarr.transcriber.v1",
        "bazarr.translator.v1",
        "bazarr.workflow.v1",
    )
    assert get_kind("bazarr.extension.v1") is extension_v1.SPEC
    assert get_kind("bazarr.post_processor.v1") is post_processor_v1.SPEC
    assert get_kind("bazarr.subtitle_provider.v1") is subtitle_provider_v1.SPEC
    assert get_kind("bazarr.workflow.v1") is workflow_v1.SPEC
    assert get_kind("bazarr.transcriber.v1") is not None


def test_post_processor_spec_and_defaults():
    spec = post_processor_v1.SPEC
    assert post_processor_v1.KIND_API == "bazarr.post_processor.v1"
    assert post_processor_v1.__all__ == ["KIND_API", "PostProcessorPlugin", "SPEC"]
    assert post_processor.__doc__
    assert (spec.kind_api, spec.wire_kind, spec.major, spec.minor) == (
        "bazarr.post_processor.v1",
        "post_processor",
        1,
        0,
    )
    assert spec.base_class is PostProcessorPlugin
    assert PostProcessorPlugin.max_in_flight == 2
    assert PostProcessorPlugin.kind_apis == ("bazarr.post_processor.v1",)
    assert set(spec.methods) == {
        "describe",
        "validate",
        "migrate",
        "contributions",
        "options",
        "test",
        "process",
        "on_task",
        "on_event",
        "on_webhook",
        "run_action",
        *LIFECYCLE_METHOD_NAMES,
    }
    assert spec.methods["describe"].params == () and not spec.methods["describe"].secrets
    assert spec.methods["validate"].params == ("config",) and not spec.methods["validate"].secrets
    assert spec.methods["migrate"].params == ("from_version", "settings") and not spec.methods["migrate"].secrets
    assert spec.methods["contributions"].params == ("config",) and not spec.methods["contributions"].secrets
    assert spec.methods["options"].params == ("field", "config") and spec.methods["options"].secrets
    assert spec.methods["test"].params == ("config",) and spec.methods["test"].secrets
    assert spec.methods["process"].params == ("request",)
    assert not spec.methods["process"].secrets and spec.methods["process"].embed_secrets_in == "request"
    assert spec.methods["on_task"].params == ("task_id", "config") and spec.methods["on_task"].secrets
    assert spec.methods["on_event"].params == ("event", "config") and spec.methods["on_event"].secrets
    assert spec.methods["on_webhook"].params == ("request", "config")
    assert spec.methods["on_webhook"].secrets is False and spec.methods["on_webhook"].embed_secrets_in is None
    assert spec.methods["run_action"].params == ("action", "config") and spec.methods["run_action"].secrets

    base = PostProcessorPlugin()
    assert base.validate({"a": 1}) == {"valid": True, "errors": [], "contributions": {}}
    assert base.validate({"a": 1}, None) == {"valid": True, "errors": [], "contributions": {}}
    assert base.migrate(1, {"k": "v"}) == {"k": "v"}
    assert base.contributions({"a": 1}) == {}
    assert asyncio.run(base.options("f", {}, {})) == []
    assert asyncio.run(base.on_task("t", {}, {})) == {"ok": True}
    assert asyncio.run(base.on_event({"type": "subtitle_downloaded"}, {}, {})) == {"handled": False}
    assert asyncio.run(base.on_webhook({}, {})) == {"status": 404, "body": {"error": "not_found"}}
    with pytest.raises(NotImplementedError):
        base.describe()
    with pytest.raises(NotImplementedError):
        asyncio.run(base.test({}, {}))
    with pytest.raises(NotImplementedError):
        asyncio.run(base.process({}, None))  # type: ignore[arg-type]
    with pytest.raises(NotImplementedError):
        asyncio.run(base.run_action("preset", {}, {}))


def test_post_processor_operations_and_secrets_over_loopback():
    with LoopbackHost(
        plugins.SamplePostProcessor,
        host_calls={"host.ai_transform.v1": lambda params: {"items": [{"value": "m1"}]}},
    ) as host:
        assert host.hello["max_in_flight"] == 2
        assert host.welcome["kind"] == {"kind": "post_processor", "major": 1, "minor": 0}
        assert host.request("describe").value["dry_run"] is True
        assert host.request("validate", {"config": {"x": 1}}, {"token": "ignored"}).value == {
            "normalized": True,
            "x": 1,
        }
        assert host.request("validate", {"config": {"envelope": True}}).value["valid"] is True
        assert host.request("validate", {"config": {"bad": True}}).code == "invalid_config"
        assert "subtitle_actions" in host.request("contributions", {"config": {}}, {"token": "ignored"}).value
        assert host.request("options", {"field": "profile", "config": {}}, {"token": "s1"}).value == [
            {"value": "profile", "secret_seen": "s1"}
        ]
        assert host.request("options", {"field": "remote", "config": {}}).value == [{"value": "m1"}]
        assert host.request("test", {"config": {}}, {"token": "s2"}).value == {"ok": True, "secret_seen": "s2"}
        processed = host.request(
            "process",
            {"request": {"content": "hello", "format": "srt", "dry_run": False}},
            {"token": "s3"},
        ).value
        assert processed["content"] == "HELLO"
        assert processed["secret_seen"] == "s3"
        assert host.request(
            "migrate", {"from_version": 1, "settings": {"a": 1}}, {"token": "ignored"}
        ).value == {"a": 1, "migrated_from": 1}
        assert host.request(
            "on_task", {"task_id": "nightly", "config": {}}, {"token": "s6"}
        ).value == {"ok": True, "task_id": "nightly", "secret_seen": "s6"}
        assert host.request(
            "on_event", {"event": {"type": "subtitle_downloaded"}, "config": {}}, {"token": "s4"}
        ).value == {"handled": True, "event": "subtitle_downloaded", "secret_seen": "s4"}
        assert host.request(
            "on_webhook", {"request": {"hook_id": "default", "body": {}, "body_sha256": "00"}, "config": {}}, {"token": "s7"}
        ).value == {
            "status": 202,
            "body": {"hook_id": "default"},
            "secret_in_kwargs": False,
            "secret_in_request": False,
        }
        assert host.request(
            "run_action", {"action": "load_preset", "config": {}}, {"token": "s5"}
        ).value == {"ok": True, "action": "load_preset", "secret_seen": "s5"}


def test_workflow_spec_forbids_secrets_on_every_method_and_has_no_legacy_ops():
    spec = workflow_v1.SPEC
    assert workflow_v1.KIND_API == "bazarr.workflow.v1"
    assert workflow_v1.__all__ == ["KIND_API", "SPEC", "WorkflowPlugin"]
    assert workflow.__doc__
    assert (spec.kind_api, spec.wire_kind, spec.major, spec.minor) == (
        "bazarr.workflow.v1",
        "workflow",
        1,
        0,
    )
    assert spec.base_class is WorkflowPlugin
    assert WorkflowPlugin.max_in_flight == 4
    assert WorkflowPlugin.kind_apis == ("bazarr.workflow.v1",)
    assert set(spec.methods) == {
        "describe",
        "validate",
        "migrate",
        "contributions",
        "options",
        "test",
        "match",
        "run",
        "on_task",
        "on_event",
        "on_webhook",
        "run_action",
        *LIFECYCLE_METHOD_NAMES,
    }
    assert "list_workflows" not in spec.methods and not hasattr(WorkflowPlugin, "list_workflows")
    assert "resolve_plan" not in spec.methods and not hasattr(WorkflowPlugin, "resolve_plan")
    assert spec.methods["on_task"].params == ("task_id", "config")
    assert spec.methods["on_event"].params == ("event", "config")
    assert spec.methods["on_webhook"].params == ("request", "config")
    assert spec.methods["run_action"].params == ("action", "config")
    assert spec.methods["match"].params == ("request",)
    assert spec.methods["run"].params == ("request",)
    for name, method in spec.methods.items():
        assert method.secrets is False, f"{name} must set secrets=False"
        assert method.embed_secrets_in is None, f"{name} must leave embed_secrets_in=None"

    base = WorkflowPlugin()
    assert base.validate({"anything": True}) == {"valid": True, "errors": [], "contributions": {}}
    assert base.migrate(1, {"k": 2}) == {"k": 2}
    assert asyncio.run(base.options("f", {})) == []
    assert asyncio.run(base.match({}, None)) == {"candidates": []}  # type: ignore[arg-type]
    assert asyncio.run(base.on_task("sweep", {}, None)) == {"processed": 0}  # type: ignore[arg-type]
    assert asyncio.run(base.on_event({"type": "media_imported"}, {}, None)) == {"handled": False}  # type: ignore[arg-type]
    assert asyncio.run(base.on_webhook({}, {}, None)) == {"status": 404, "body": {"error": "not_found"}}  # type: ignore[arg-type]
    for call in (
        lambda: base.describe(),
        lambda: base.contributions({}),
        lambda: asyncio.run(base.test({})),
        lambda: asyncio.run(base.run({}, None)),  # type: ignore[arg-type]
        lambda: asyncio.run(base.run_action("reset", {})),
    ):
        with pytest.raises(NotImplementedError):
            call()


def test_workflow_operations_never_receive_secrets():
    plugins.SampleWorkflow.received_secrets.clear()
    secret_payload = {"webhook_secret": "top-secret"}
    config = {"workflows": [{"id": "wf-1"}]}
    with LoopbackHost(plugins.SampleWorkflow) as host:
        assert host.hello["max_in_flight"] == 4
        assert host.welcome["kind"] == {"kind": "workflow", "major": 1, "minor": 0}
        assert host.request("describe", secrets=secret_payload).value == {"version": 1}
        assert host.request("validate", {"config": config}, secrets=secret_payload).value["valid"] is True
        assert host.request("validate", {"config": {"invalid": True}}, secrets=secret_payload).value == {
            "valid": False,
            "errors": ["invalid config"],
            "contributions": {},
        }
        assert "tasks" in host.request("contributions", {"config": config}, secrets=secret_payload).value
        assert host.request("options", {"field": "preset", "config": config}, secrets=secret_payload).value == [
            {"value": "preset"}
        ]
        assert host.request("test", {"config": config}, secrets=secret_payload).value == {"ok": True}
        assert host.request("match", {"request": {"mode": "provider"}}, secrets=secret_payload).value == {
            "candidates": [{"id": "wf-1", "name": "Repair"}]
        }
        assert host.request("run", {"request": {"workflow_id": "wf-1"}}, secrets=secret_payload).value == {
            "ok": True,
            "workflow_id": "wf-1",
        }
        assert host.request(
            "on_task", {"task_id": "sweep", "config": config}, secrets=secret_payload
        ).value == {"processed": 2, "task_id": "sweep"}
        assert host.request(
            "on_event", {"event": {"type": "subtitle_downloaded"}, "config": config}, secrets=secret_payload
        ).value == {"handled": True, "event": "subtitle_downloaded"}
        assert host.request(
            "on_webhook", {"request": {"body": {}}, "config": config}, secrets=secret_payload
        ).value == {"status": 202, "body": {"accepted": True}}
        assert host.request(
            "migrate", {"from_version": 2, "settings": {"x": 1}}, secrets=secret_payload
        ).value == {"x": 1, "migrated_from": 2}
        assert host.request(
            "run_action", {"action": "seed", "config": config}, secrets=secret_payload
        ).value == {"ok": True, "action": "seed"}
    assert plugins.SampleWorkflow.received_secrets == []


def test_extension_spec_defaults_and_webhook_secret_isolation():
    spec = extension_v1.SPEC
    assert extension_v1.KIND_API == "bazarr.extension.v1"
    assert extension_v1.__all__ == ["ExtensionPlugin", "KIND_API", "SPEC"]
    assert extension.__doc__
    assert (spec.kind_api, spec.wire_kind, spec.major, spec.minor) == (
        "bazarr.extension.v1",
        "extension",
        1,
        0,
    )
    assert spec.base_class is ExtensionPlugin
    assert ExtensionPlugin.max_in_flight == 4
    assert ExtensionPlugin.kind_apis == ("bazarr.extension.v1",)
    assert set(spec.methods) == {
        "describe",
        "validate",
        "migrate",
        "contributions",
        "options",
        "test",
        "run",
        "on_task",
        "on_event",
        "on_webhook",
        "run_action",
        *LIFECYCLE_METHOD_NAMES,
    }
    assert spec.methods["on_webhook"].secrets is False
    assert spec.methods["on_webhook"].embed_secrets_in is None
    for name in ("describe", "validate", "migrate", "contributions", "on_webhook"):
        assert spec.methods[name].secrets is False
        assert spec.methods[name].embed_secrets_in is None
    for name in ("options", "test", "on_task", "on_event", "run_action"):
        assert spec.methods[name].secrets is True
    assert spec.methods["run"].params == ("request",)
    assert spec.methods["run"].secrets is False and spec.methods["run"].embed_secrets_in == "request"

    base = ExtensionPlugin()
    assert base.validate({}) == {"valid": True, "errors": [], "contributions": {}}
    assert base.migrate(1, {"k": 3}) == {"k": 3}
    assert base.contributions({}) == {}
    assert asyncio.run(base.options("f", {}, {})) == []
    assert asyncio.run(base.test({}, {})) == {"ok": True, "message": "Ready"}
    assert asyncio.run(base.on_task("t", {}, {}, None)) == {"ok": True}  # type: ignore[arg-type]
    assert asyncio.run(base.on_event({}, {}, {}, None)) == {"handled": False}  # type: ignore[arg-type]
    assert asyncio.run(base.on_webhook({}, {}, None)) == {"status": 404, "body": {"error": "not_found"}}  # type: ignore[arg-type]
    for call in (
        lambda: base.describe(),
        lambda: asyncio.run(base.run({}, None)),  # type: ignore[arg-type]
        lambda: asyncio.run(base.run_action("act", {}, {})),
    ):
        with pytest.raises(NotImplementedError):
            call()


def test_extension_operations_and_secrets_over_loopback():
    secrets = {"api_key": "ext-secret"}
    with LoopbackHost(plugins.SampleExtension) as host:
        assert host.hello["max_in_flight"] == 4
        assert host.welcome["kind"] == {"kind": "extension", "major": 1, "minor": 0}
        val = host.request("validate", {"config": {}}, secrets).value
        assert val["valid"] is True and val["secret_in_kwargs"] is False and val["has_ctx"] is True
        contrib = host.request("contributions", {"config": {}}, secrets).value
        assert contrib["secret_in_kwargs"] is False and contrib["has_ctx"] is True
        assert host.request("options", {"field": "mode", "config": {}}, secrets).value == [
            {"value": "mode", "secret_seen": "ext-secret"}
        ]
        assert host.request("test", {"config": {}}, secrets).value["secret_seen"] == "ext-secret"
        assert host.request("run", {"request": {"action_id": "ext-sub"}}, secrets).value == {
            "ok": True,
            "action_id": "ext-sub",
            "secret_seen": "ext-secret",
        }
        assert host.request("on_task", {"task_id": "scan", "config": {}}, secrets).value == {
            "ok": True,
            "task_id": "scan",
            "secret_seen": "ext-secret",
        }
        assert host.request(
            "on_event", {"event": {"type": "media_imported"}, "config": {}}, secrets
        ).value == {"handled": True, "event": "media_imported", "secret_seen": "ext-secret"}
        webhook = host.request("on_webhook", {"request": {"path": "/hook"}, "config": {}}, secrets).value
        assert webhook == {
            "status": 200,
            "body": {"received": "/hook"},
            "secret_in_kwargs": False,
            "secret_in_request": False,
        }
        assert host.request("migrate", {"from_version": 1, "settings": {"a": 1}}, secrets).value == {
            "a": 1,
            "migrated_from": 1,
            "secret_in_kwargs": False,
        }
        assert host.request("run_action", {"action": "refresh", "config": {}}, secrets).value == {
            "ok": True,
            "action": "refresh",
            "secret_seen": "ext-secret",
        }


def test_runner_passes_ctx_only_when_override_declares_it():
    class NoCtxWorkflow(WorkflowPlugin):
        def describe(self):
            return {}

        def validate(self, config):
            return {"valid": True, "errors": [], "contributions": {}}

        def contributions(self, config):
            return {"media_actions": []}

    class WithCtxWorkflow(WorkflowPlugin):
        def describe(self):
            return {}

        def validate(self, config, ctx=None):
            assert isinstance(ctx, PluginContext)
            reply = ctx.host_call_sync("host.plugins.v1", {"op": "list"})
            return {"valid": True, "errors": [], "contributions": {"count": reply["count"]}}

        async def contributions(self, config, ctx=None):
            assert isinstance(ctx, PluginContext)
            reply = await ctx.host_call("host.plugins.v1", {"op": "list"})
            return {"count": reply["count"]}

    with LoopbackHost(NoCtxWorkflow) as host:
        assert host.request("validate", {"config": {}}).value["valid"] is True
        assert host.request("contributions", {"config": {}}).value == {"media_actions": []}

    with LoopbackHost(WithCtxWorkflow, host_calls={"host.plugins.v1": lambda p: {"count": 3}}) as host:
        assert host.request("validate", {"config": {}}).value["contributions"] == {"count": 3}
        assert host.request("contributions", {"config": {}}).value == {"count": 3}


def test_transcriber_handshake_uses_its_wire_kind():
    passed = run_conformance(plugins.SampleTranscriber, kind_api="bazarr.transcriber.v1")
    assert "handshake" in passed and "describe" in passed


def test_post_processor_conformance_helper_accepts_direct_config_and_cancels_process():
    passed = run_post_processor_conformance(
        plugins.SamplePostProcessor,
        samples={
            "validate": {"args": {"config": {"mode": "fast"}}},
            "contributions": {"args": {"config": {}}},
            "options": {"args": {"field": "remote", "config": {}}},
            "test": {"args": {"config": {}}},
            "on_event": {"args": {"event": {"type": "subtitle_downloaded"}, "config": {}}},
            "run_action": {"args": {"action": "preset", "config": {}}},
            "process": {"args": {"request": {"content": "hi", "slow": True}}},
        },
        host_calls={"host.ai_transform.v1": lambda params: {"items": [{"value": "m1"}]}},
        entry="tests.fixtures.plugins:SamplePostProcessor",
        paths=(ROOT,),
    )
    assert "request process" in passed
    assert "request validate" in passed
    assert "request contributions" in passed
    assert "cancel" in passed
    assert "process" in passed

    envelope_passed = run_post_processor_conformance(
        plugins.SamplePostProcessor,
        samples={"validate": {"args": {"config": {"envelope": True}}}},
    )
    assert "request validate" in envelope_passed


def test_workflow_conformance_helper_covers_operations_cancel_and_subprocess():
    config = {"workflows": [{"id": "wf-1"}]}
    passed = run_workflow_conformance(
        plugins.SampleWorkflow,
        samples={
            "validate": {"args": {"config": config}},
            "contributions": {"args": {"config": config}},
            "options": {"args": {"field": "preset", "config": config}},
            "test": {"args": {"config": config}},
            "match": {"args": {"request": {"mode": "provider"}}},
            "run": {"args": {"request": {"workflow_id": "wf-1", "slow": True}}},
            "on_task": {"args": {"task_id": "sweep", "config": config}},
            "on_event": {"args": {"event": {"type": "subtitle_downloaded"}, "config": config}},
            "on_webhook": {"args": {"request": {}, "config": config}},
            "run_action": {"args": {"action": "seed", "config": config}},
        },
        entry="tests.fixtures.plugins:SampleWorkflow",
        paths=(ROOT,),
    )
    assert "no_secrets" in passed
    assert "request validate" in passed
    assert "request contributions" in passed
    assert "request match" in passed
    assert "request run" in passed
    assert "request on_webhook" in passed
    assert "cancel" in passed
    assert "process" in passed


def test_extension_conformance_helper_covers_operations_cancel_and_subprocess():
    passed = run_extension_conformance(
        plugins.SampleExtension,
        samples={
            "validate": {"args": {"config": {}}},
            "contributions": {"args": {"config": {}}},
            "options": {"args": {"field": "mode", "config": {}}},
            "test": {"args": {"config": {}}},
            "run": {"args": {"request": {"action_id": "ext-sub", "slow": True}}},
            "on_task": {"args": {"task_id": "scan", "config": {}}},
            "on_event": {"args": {"event": {"type": "media_imported"}, "config": {}}},
            "on_webhook": {"args": {"request": {"path": "/hook"}, "config": {}}},
            "run_action": {"args": {"action": "refresh", "config": {}}},
        },
        entry="tests.fixtures.plugins:SampleExtension",
        paths=(ROOT,),
    )
    assert "no_secrets" in passed
    assert "request run" in passed
    assert "request on_webhook" in passed
    assert "cancel" in passed
    assert "process" in passed


def test_conformance_rejects_required_secrets_on_secret_free_methods():
    class BadWorkflow(WorkflowPlugin):
        def describe(self):
            return {}

        async def options(self, field, config, secrets, ctx=None):
            return []

    class BadExtension(ExtensionPlugin):
        def describe(self):
            return {}

        async def on_webhook(self, request, config, secrets, ctx):
            return {"status": 200}

    with pytest.raises(ConformanceError) as wf_caught:
        run_workflow_conformance(BadWorkflow)
    assert any(failure.startswith("no_secrets:") for failure in wf_caught.value.failures)

    with pytest.raises(ConformanceError) as ext_caught:
        run_extension_conformance(BadExtension)
    assert any(failure.startswith("no_secrets:") for failure in ext_caught.value.failures)


def test_conformance_rejects_malformed_results():
    class BadWorkflowResults(WorkflowPlugin):
        def describe(self):
            return {}

        def validate(self, config, ctx=None):
            return {"valid": "yes", "errors": []}

        def contributions(self, config, ctx=None):
            return []

        async def match(self, request, ctx):
            return {"candidates": "nope"}

        async def on_webhook(self, request, ctx):
            return {"status": True}

    with pytest.raises(ConformanceError) as caught:
        run_workflow_conformance(
            BadWorkflowResults,
            samples={
                "validate": {"args": {"config": {}}},
                "contributions": {"args": {"config": {}}},
                "match": {"args": {"request": {}}},
                "on_webhook": {"args": {"request": {}, "config": {}}},
            },
        )
    for prefix in ("request validate:", "request contributions:", "request match:", "request on_webhook:"):
        assert any(failure.startswith(prefix) for failure in caught.value.failures)

    class BadProcessor(PostProcessorPlugin):
        def describe(self):
            return {}

        def validate(self, config):
            return {"valid": "not-a-bool"}

        async def process(self, request, ctx):
            return {"content": "ok", "warnings": "bad"}

    with pytest.raises(ConformanceError) as pp_caught:
        run_post_processor_conformance(
            BadProcessor,
            samples={
                "validate": {"args": {"config": {}}},
                "process": {"args": {"request": {}}},
            },
        )
    assert any(failure.startswith("request validate:") for failure in pp_caught.value.failures)
    assert any(failure.startswith("request process:") for failure in pp_caught.value.failures)


def test_conformance_validates_contributions_schema_and_post_processor_secrets():
    class InvalidContribs(PostProcessorPlugin):
        def describe(self):
            return {}

        def contributions(self, config, ctx=None):
            return {"tasks": [{"id": "fast", "name": "Too fast", "schedule": {"type": "interval", "minutes": 5}}]}

    with pytest.raises(ConformanceError) as caught:
        run_post_processor_conformance(InvalidContribs)
    assert any(failure.startswith("contributions:") for failure in caught.value.failures)

    class BadPostProcessorWebhook(PostProcessorPlugin):
        def describe(self):
            return {}

        async def on_webhook(self, request, config, secrets, ctx=None):
            return {"status": 200}

    with pytest.raises(ConformanceError) as sec_caught:
        run_post_processor_conformance(BadPostProcessorWebhook)
    assert any(failure.startswith("no_secrets:") for failure in sec_caught.value.failures)

    class BadMigrate(ExtensionPlugin):
        def describe(self):
            return {}

        def migrate(self, from_version, settings, ctx=None):
            return ["not-a-dict"]

    with pytest.raises(ConformanceError) as mig_caught:
        run_extension_conformance(BadMigrate)
    assert any(failure.startswith("migrate:") for failure in mig_caught.value.failures)
