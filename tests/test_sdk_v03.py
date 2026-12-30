import asyncio
import base64
import json
import os
import sys
import threading

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib
from importlib import metadata
from pathlib import Path

import pytest

import bazarr_plugin_sdk
from bazarr_plugin_sdk import HostClient, PluginContext, PluginError, subtitle_provider
from bazarr_plugin_sdk import host as host_mod
from bazarr_plugin_sdk._protocol.worker_channel import HostCallFailed
from bazarr_plugin_sdk.context import ENV_HOST_CALLS, parse_host_calls_env
from bazarr_plugin_sdk.contributions import is_valid_event_name, validate_contributions
from bazarr_plugin_sdk.errors import (
    DENIED,
    DEPENDENCY_UNAVAILABLE,
    INTERNAL,
    INVALID_CONFIG,
    NOT_CONFIGURED,
)
from bazarr_plugin_sdk.extension import v1 as extension_v1
from bazarr_plugin_sdk.host import (
    HOST_AI_TRANSFORM,
    HOST_EVENTS,
    HOST_JOBS,
    HOST_MEDIA,
    HOST_PLUGINS,
    HOST_SUBTITLES,
)
from bazarr_plugin_sdk.kinds import LIFECYCLE_METHOD_NAMES, get_kind
from bazarr_plugin_sdk.post_processor import v1 as post_processor_v1
from bazarr_plugin_sdk.subtitle_provider import v1 as subtitle_provider_v1
from bazarr_plugin_sdk.subtitle_provider.v1 import SubtitleProviderPlugin
from bazarr_plugin_sdk.testing import (
    ConformanceError,
    FakeHostState,
    LoopbackHost,
    ProcessHost,
    default_host_calls,
    run_conformance,
    run_extension_conformance,
    run_post_processor_conformance,
    run_subtitle_provider_conformance,
    run_workflow_conformance,
)
from bazarr_plugin_sdk.workflow import v1 as workflow_v1
from tests.fixtures import plugins

ROOT = Path(__file__).resolve().parent.parent


class _FakeOp:
    op = "run"

    def __init__(self, handler=None):
        self.cancelled = threading.Event()
        self.calls = []
        self.handler = handler or (lambda name, params: {"event": "plugin.test.ok", "queued": 0})

    def call(self, name, params=None, timeout=60.0, cancellable=True):
        self.calls.append((name, params, timeout, cancellable))
        result = self.handler(name, params)
        if isinstance(result, Exception):
            raise result
        return result


def test_package_metadata_and_changelog():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == bazarr_plugin_sdk.__version__ == "0.4.0"
    assert pyproject["project"]["dependencies"] == []
    assert pyproject["project"]["scripts"]["bazarr-plugin"] == "bazarr_plugin_sdk.cli:main"
    pkg_data = pyproject["tool"]["setuptools"]["package-data"]["bazarr_plugin_sdk"]
    assert {"py.typed", "schemas/*.json", "ui/*"} <= set(pkg_data)

    dist = metadata.distribution("bazarr-plugin-sdk")
    assert dist.version == bazarr_plugin_sdk.__version__
    assert any(ep.name == "bazarr-plugin" and ep.value == "bazarr_plugin_sdk.cli:main" for ep in dist.entry_points)
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "## 0.4.0" in changelog
    assert "## 0.3.0" in changelog


def test_context_granted_capabilities_and_sdk_version(monkeypatch):
    monkeypatch.setenv(ENV_HOST_CALLS, json.dumps(["host.media.v1"]))
    ctx = PluginContext(_FakeOp(), kind_api="bazarr.extension.v1", heartbeat_interval=15)
    assert ctx.granted_capabilities == frozenset()
    assert ctx.sdk_version == bazarr_plugin_sdk.__version__ == "0.4.0"
    assert ctx.has_capability("host.media.v1") is False

    ctx2 = PluginContext(
        _FakeOp(),
        kind_api="bazarr.extension.v1",
        heartbeat_interval=15,
        granted_capabilities=["host.media.v1", "", "host.events.v1"],
    )
    assert ctx2.granted_capabilities == frozenset({"host.media.v1", "host.events.v1"})
    assert ctx2.has_capability("host.media.v1") is True
    assert ctx2.has_capability("host.jobs.v1") is False

    assert parse_host_calls_env() == frozenset({"host.media.v1"})
    assert parse_host_calls_env("") == frozenset()
    assert parse_host_calls_env("{bad") == frozenset()
    assert parse_host_calls_env('{"host.media.v1": true}') == frozenset()
    assert parse_host_calls_env('["a", 123, "", null, "b"]') == frozenset({"a", "b"})
    monkeypatch.delenv(ENV_HOST_CALLS, raising=False)
    assert parse_host_calls_env() == frozenset()


@pytest.mark.parametrize(
    ("wire_code", "expected_code", "expected_reason"),
    [
        ("not_configured", NOT_CONFIGURED, None),
        ("dependency_unavailable", DEPENDENCY_UNAVAILABLE, None),
        ("unavailable", DEPENDENCY_UNAVAILABLE, "unavailable"),
        ("invalid", INVALID_CONFIG, "invalid"),
        ("invalid_request", INVALID_CONFIG, "invalid_request"),
        ("unauthorized", DENIED, "unauthorized"),
        ("forbidden", DENIED, "forbidden"),
        ("some_unknown_code", INTERNAL, "some_unknown_code"),
    ],
)
def test_context_maps_host_call_error_codes(wire_code, expected_code, expected_reason):
    ctx = PluginContext(
        _FakeOp(lambda _n, _p: HostCallFailed(wire_code, "boom")),
        kind_api="bazarr.extension.v1",
        heartbeat_interval=15,
    )
    with pytest.raises(PluginError) as caught:
        ctx.host_call_sync(HOST_AI_TRANSFORM, {"op": "transform_lines"})
    assert (caught.value.code, caught.value.reason) == (expected_code, expected_reason)


def test_loopback_and_process_host_propagate_granted_capabilities():
    with LoopbackHost(plugins.CapabilityProbeExtension) as host:
        res = host.request("run", {"request": {}}).value
        assert res["sdk_version"] == bazarr_plugin_sdk.__version__
        assert res["has_media"] is True
        assert res["has_events"] is True
        assert res["has_custom"] is False
        assert "reserve" not in res["granted"]

    with LoopbackHost(
        plugins.CapabilityProbeExtension,
        host_calls={"host.custom.v1": lambda _p: {"ok": True}, HOST_EVENTS: None},
    ) as host:
        res = host.request("run", {"request": {}}).value
        assert res["has_custom"] is True
        assert res["has_events"] is False
        assert host.granted_capabilities == frozenset(res["granted"])

    with LoopbackHost(
        plugins.CapabilityProbeExtension,
        granted_capabilities=[HOST_MEDIA],
    ) as host:
        res = host.request("run", {"request": {}}).value
        assert res["granted"] == [HOST_MEDIA]

    with LoopbackHost(
        plugins.CapabilityProbeExtension,
        granted_capabilities=frozenset(),
    ) as host:
        res = host.request("run", {"request": {}}).value
        assert res["granted"] == []

    entry = "tests.fixtures.plugins:CapabilityProbeExtension"
    with ProcessHost(
        entry,
        paths=[ROOT],
        kind="extension",
        host_calls={"host.custom.v1": lambda _p: {"ok": True}},
    ) as host:
        res = host.request("run", {"request": {}}).value
        assert res["has_custom"] is True
        assert res["has_media"] is True
        assert res["sdk_version"] == bazarr_plugin_sdk.__version__

    with ProcessHost(
        entry,
        paths=[ROOT],
        kind="extension",
        granted_capabilities=[HOST_EVENTS],
    ) as host:
        res = host.request("run", {"request": {}}).value
        assert res["granted"] == [HOST_EVENTS]
        assert host.granted_capabilities == frozenset({HOST_EVENTS})

    with ProcessHost(
        entry,
        paths=[ROOT],
        kind="extension",
        env={"PATH": os.environ.get("PATH", ""), ENV_HOST_CALLS: json.dumps([HOST_MEDIA])},
    ) as host:
        res = host.request("run", {"request": {}}).value
        assert res["granted"] == [HOST_MEDIA]
        assert host.granted_capabilities == frozenset({HOST_MEDIA})

    with ProcessHost(
        entry,
        paths=[ROOT],
        kind="extension",
        env={"PATH": os.environ.get("PATH", ""), ENV_HOST_CALLS: "not-json"},
    ) as host:
        res = host.request("run", {"request": {}}).value
        assert res["granted"] == []
        assert host.granted_capabilities == frozenset()


def test_lifecycle_hooks_specs_defaults_and_helpers():
    for module in (extension_v1, post_processor_v1, workflow_v1, subtitle_provider_v1):
        spec = module.SPEC
        for hook_name in LIFECYCLE_METHOD_NAMES:
            method = spec.methods[hook_name]
            assert method.secrets is False
            assert method.embed_secrets_in is None
            assert method.optional is True
            assert method.params == (("from_version",) if hook_name == "on_upgrade" else ())

        instance = spec.base_class()
        assert asyncio.run(instance.on_install()) is None
        assert asyncio.run(instance.on_upgrade("0.1.0")) is None
        assert asyncio.run(instance.on_uninstall()) is None
        assert asyncio.run(instance.on_enable()) is None
        assert asyncio.run(instance.on_disable()) is None

    with LoopbackHost(plugins.CapabilityProbeExtension) as host:
        assert host.install().value == {"hook": "install", "has_ctx": True, "secret_seen": False}
        assert host.upgrade("0.2.0").value == {
            "hook": "upgrade",
            "from_version": "0.2.0",
            "has_ctx": True,
            "secret_seen": False,
        }
        assert host.enable().value == {"hook": "enable", "secret_seen": False}
        assert host.disable().value == {"hook": "disable", "secret_seen": False}
        assert host.uninstall().value == {"hook": "uninstall"}
        # Even when secrets are supplied over the wire, lifecycle hooks never receive them.
        assert host.request("on_install", {}, {"api_key": "secret"}).value["secret_seen"] is False
        assert (
            host.request("on_upgrade", {"from_version": "0.1.0"}, {"api_key": "secret"}).value["secret_seen"] is False
        )
        assert host.request("on_upgrade", {}).code == "invalid_request"

    class MissingHook(extension_v1.ExtensionPlugin):
        on_install = None  # type: ignore[assignment]

        def describe(self):
            return {}

    with LoopbackHost(MissingHook) as host:
        assert host.install().code == "unknown_op"


def test_run_action_optional_target_and_params():
    for spec in (extension_v1.SPEC, post_processor_v1.SPEC, workflow_v1.SPEC):
        assert spec.methods["run_action"].params == ("action", "config")
        assert spec.methods["run_action"].optional_params == ("target", "params")

    # Legacy override without target/params still succeeds when media-panel-action sends them.
    with LoopbackHost(plugins.SampleExtension) as host:
        res = host.request(
            "run_action",
            {"action": "refresh", "config": {"a": 1}, "target": {"media_type": "movie", "id": 7}, "params": {"x": 2}},
            {"api_key": "k"},
        )
        assert res.ok and res.value == {"ok": True, "action": "refresh", "secret_seen": "k"}
        assert host.request("run_action", {"action": "refresh"}).code == "invalid_request"
        assert (
            host.request("run_action", {"action": "refresh", "config": {}, "unexpected": 1}).code == "invalid_request"
        )

    # Override declaring target/params receives them alongside secrets.
    with LoopbackHost(plugins.CapabilityProbeExtension) as host:
        res = host.request(
            "run_action",
            {
                "action": "inspect",
                "config": {"mode": "fast"},
                "target": {"media_type": "movie", "id": 9},
                "params": {"depth": 2},
            },
            {"token": "tok"},
        )
        assert res.ok
        assert res.value == {
            "action": "inspect",
            "config": {"mode": "fast"},
            "target": {"media_type": "movie", "id": 9},
            "params": {"depth": 2},
            "secret_seen": "tok",
        }


def test_events_client_and_namespaced_event_subscriptions():
    assert HOST_EVENTS == "host.events.v1"
    op = _FakeOp()
    ctx = PluginContext(op, kind_api="bazarr.extension.v1", heartbeat_interval=15)
    client = HostClient(ctx)

    asyncio.run(client.events.emit("repair.done", {"id": 5}, timeout=12.0))
    client.events.emit_sync("ping")
    assert op.calls == [
        (HOST_EVENTS, {"op": "emit", "event": "repair.done", "payload": {"id": 5}}, 12.0, True),
        (HOST_EVENTS, {"op": "emit", "event": "ping", "payload": {}}, 60.0, True),
    ]
    with pytest.raises(ValueError):
        client.events.emit_sync("")
    with pytest.raises(TypeError):
        client.events.emit_sync("ping", ["not", "a", "dict"])  # type: ignore[arg-type]

    max_id = "a" + "b" * 63
    max_ev = "c" + "d.e_-" * 12 + "f" * 3
    assert len(max_id) == 64 and len(max_ev) == 64
    valid_events = [
        "subtitle_downloaded",
        "subtitle_upgraded",
        "media_imported",
        "subtitle_missing",
        "plugin.ai_repair.done",
        "plugin.my-ext.batch.finished_v2",
        f"plugin.{max_id}.{max_ev}",
    ]
    for ev in valid_events:
        assert is_valid_event_name(ev), ev

    out = validate_contributions(
        "sub",
        {"events": ["plugin.ai_repair.done", {"event": "plugin.other.sub.ok", "priority": 10}]},
    )
    assert out["events"] == [
        {"event": "plugin.ai_repair.done", "priority": 100},
        {"event": "plugin.other.sub.ok", "priority": 10},
    ]

    invalid_events = [
        "plugin.",
        "plugin.only_two",
        "plugin.foo.",
        "plugin..bar",
        "plugin.1bad.ok",
        "plugin.foo.1bad",
        "plugin.Foo.bar",
        "plugin.foo.Bar",
        "plugin.foo.bar\n",
        "plugin.foo.bar baz",
        f"plugin.{max_id}x.ok",
        f"plugin.ok.{max_ev}x",
        "other.foo.bar",
    ]
    for ev in invalid_events:
        assert not is_valid_event_name(ev), ev
        with pytest.raises(ValueError):
            validate_contributions("sub", {"events": [ev]})

    warnings: list[str] = []
    cleaned = validate_contributions(
        "sub",
        {"events": ["plugin.good.ok", "plugin.BAD.nope"]},
        skip_invalid=True,
        on_warning=warnings.append,
    )
    assert cleaned["events"] == [{"event": "plugin.good.ok", "priority": 100}]
    assert len(warnings) == 1


def test_subtitle_provider_kind_and_conformance():
    spec = subtitle_provider_v1.SPEC
    assert subtitle_provider_v1.KIND_API == "bazarr.subtitle_provider.v1"
    assert get_kind("bazarr.subtitle_provider.v1") is spec
    assert subtitle_provider.__doc__
    assert (spec.kind_api, spec.wire_kind, spec.major, spec.minor) == (
        "bazarr.subtitle_provider.v1",
        "subtitle_provider",
        1,
        0,
    )
    assert spec.base_class is SubtitleProviderPlugin
    assert SubtitleProviderPlugin.max_in_flight == 4
    assert set(spec.methods) == {"describe", "validate", "test", "search", "download", *LIFECYCLE_METHOD_NAMES}
    assert spec.methods["search"].params == ("video", "languages", "config")
    assert spec.methods["download"].params == ("subtitle", "config")
    assert spec.methods["search"].secrets is True and spec.methods["download"].secrets is True
    assert spec.methods["describe"].secrets is False and spec.methods["validate"].secrets is False

    assert "SubtitleLanguage" in subtitle_provider_v1.__all__
    assert subtitle_provider_v1.SubtitleLanguage.__optional_keys__ == frozenset(
        {"alpha3", "alpha2", "country_alpha2", "script", "basename", "ietf", "hi", "forced"}
    )
    assert subtitle_provider_v1.SubtitleLanguage.__required_keys__ == frozenset()
    assert SubtitleProviderPlugin.search.__annotations__["languages"] == "list[dict[str, Any]]"

    lang_en = {
        "alpha3": "eng",
        "alpha2": "en",
        "country_alpha2": None,
        "script": None,
        "basename": "en",
        "ietf": "en",
        "hi": False,
        "forced": False,
    }
    lang_fr_hi = {
        "alpha3": "fra",
        "alpha2": "fr",
        "country_alpha2": "FR",
        "script": None,
        "basename": "fr-FR",
        "ietf": "fr-FR",
        "hi": True,
        "forced": False,
    }

    base = SubtitleProviderPlugin()
    assert base.describe() == {}
    assert base.validate({}) == {"valid": True, "errors": []}
    assert asyncio.run(base.test({})) == {"ok": True, "message": "Ready"}
    with pytest.raises(NotImplementedError):
        asyncio.run(base.search({}, [lang_en], {}))
    with pytest.raises(NotImplementedError):
        asyncio.run(base.download({}, {}))

    passed = run_subtitle_provider_conformance(
        plugins.SampleSubtitleProvider,
        samples={
            "validate": {"args": {"config": {}}},
            "test": {"args": {"config": {}}},
            "search": {
                "args": {"video": {"title": "Matrix"}, "languages": [lang_en, lang_fr_hi], "config": {"slow": True}},
                "secrets": {"api_key": "ignored-safely"},
            },
            "download": {"args": {"subtitle": {"id": "sub-en", "language": lang_en}, "config": {}}},
        },
        granted_capabilities=[HOST_MEDIA],
        entry="tests.fixtures.plugins:SampleSubtitleProvider",
        paths=(str(ROOT),),
    )
    for expected in (
        "no_secrets",
        "granted_capabilities",
        "lifecycle_hooks",
        "request search",
        "request download",
        "cancel",
        "process",
    ):
        assert expected in passed

    with LoopbackHost(plugins.SampleSubtitleProvider) as host:
        listed = host.request(
            "search",
            {"video": {"title": "Matrix"}, "languages": [lang_en, lang_fr_hi], "config": {}},
        )
        assert listed.ok
        assert [(c["id"], c["language"], c["hearing_impaired"]) for c in listed.value] == [
            ("sub-en", "en", False),
            ("sub-fr-FR", "fr-FR", True),
        ]

    with LoopbackHost(plugins.SecretSubtitleProvider, granted_capabilities=[HOST_MEDIA]) as host:
        found = host.request(
            "search",
            {"video": {"title": "Dune"}, "languages": [lang_en], "config": {}},
            {"api_key": "s3cr3t"},
        )
        assert found.ok
        assert found.value == {
            "candidates": [
                {
                    "id": "s1",
                    "language": lang_en,
                    "has_key": True,
                    "has_media_cap": True,
                    "sdk_version": bazarr_plugin_sdk.__version__,
                }
            ]
        }
        dl = host.request(
            "download", {"subtitle": {"id": "s1", "language": lang_en}, "config": {}}, {"api_key": "s3cr3t"}
        )
        assert dl.ok and dl.value == {"content_b64": "aGk=", "key_seen": "s3cr3t"}

    class BadProvider(SubtitleProviderPlugin):
        def describe(self, secrets):
            return {}

    with pytest.raises(ConformanceError) as caught:
        run_subtitle_provider_conformance(BadProvider)
    assert any(f.startswith("no_secrets:") for f in caught.value.failures)

    class BadLifecycle(SubtitleProviderPlugin):
        async def on_install(self, ctx=None):
            return "not-a-dict"  # type: ignore[return-value]

        async def search(self, video, languages, config, ctx=None):
            return "bad"  # type: ignore[return-value]

        async def download(self, subtitle, config, ctx=None):
            return {"content_b64": 123}  # type: ignore[dict-item]

    with pytest.raises(ConformanceError) as caught2:
        run_conformance(
            BadLifecycle,
            kind_api="bazarr.subtitle_provider.v1",
            samples={
                "search": {"args": {"video": {}, "languages": [], "config": {}}},
                "download": {"args": {"subtitle": {}, "config": {}}},
            },
        )
    assert any(f.startswith("lifecycle_hooks:") for f in caught2.value.failures)
    assert any(f.startswith("request search:") for f in caught2.value.failures)
    assert any(f.startswith("request download:") for f in caught2.value.failures)


def test_typed_dicts_split_required_and_optional_keys():
    assert host_mod.MediaTarget.__required_keys__ == frozenset({"media_type", "id"})
    assert host_mod.MediaTarget.__optional_keys__ == frozenset({"arr_instance_id", "arr_instance_key"})
    assert host_mod.SubtitleRef.__required_keys__ == frozenset({"language"})
    assert host_mod.SubtitleDescriptor.__required_keys__ == frozenset({"language", "hi", "forced", "format"})
    assert host_mod.MediaItem.__required_keys__ == frozenset({"target", "title"})
    assert host_mod.PluginAction.__required_keys__ == frozenset({"id", "label"})
    assert host_mod.PluginTaskSchedule.__required_keys__ == frozenset({"type"})
    assert host_mod.PluginTask.__required_keys__ == frozenset({"id", "name", "schedule"})
    assert host_mod.PluginEventSubscription.__required_keys__ == frozenset({"event"})
    assert host_mod.PluginWebhook.__required_keys__ == frozenset({"id"})
    assert host_mod.SelectableOption.__required_keys__ == frozenset({"id"})
    assert host_mod.ValidateResult.__required_keys__ == frozenset({"valid"})
    assert host_mod.ProgressData.__required_keys__ == frozenset({"done", "total"})
    assert host_mod.ReadSubtitleResult.__required_keys__ == frozenset({"format", "language", "hi", "forced"})
    assert host_mod.WriteSubtitleResult.__required_keys__ == frozenset({"language", "hi", "forced", "format"})
    assert host_mod.TranscribeResult.__required_keys__ == frozenset({"format", "language"})
    assert host_mod.TranslateResult.__required_keys__ == frozenset({"format", "language"})
    assert host_mod.SearchContext.__optional_keys__ == frozenset({"is_upgrade", "profile_id", "profile_options"})
    assert "pinned_workflow_id" not in host_mod.SearchContext.__annotations__
    assert host_mod.OptionSlotMetadata.__optional_keys__ == frozenset({"label", "description"})
    assert "option_slots" in host_mod.Contributions.__optional_keys__
    assert host_mod.SearchSubtitleResult.__required_keys__ == frozenset({"found"})
    assert host_mod.AiTransformResult.__required_keys__ == frozenset({"model"})
    assert host_mod.PluginCatalog.__required_keys__ == frozenset({"plugins", "builtin_tools", "regular_providers"})
    assert host_mod.PluginListResult.__required_keys__ == frozenset({"plugins"})
    assert host_mod.QueuedJobResult.__required_keys__ == frozenset({"job_id"})
    assert host_mod.JobStatusResult.__required_keys__ == frozenset({"job_id", "status"})
    assert host_mod.EmitEventResult.__required_keys__ == frozenset({"event", "queued"})
    assert host_mod.WebhookRequest.__required_keys__ == frozenset({"hook_id", "body"})
    assert host_mod.WebhookResponse.__required_keys__ == frozenset({"status"})
    for name in (
        "HOST_EVENTS",
        "EventsClient",
        "EmitEventResult",
        "ResolveInstanceResult",
        "MediaItemResult",
        "MediaListResult",
        "ReadSubtitleResult",
        "PluginListResult",
    ):
        assert name in host_mod.__all__


def test_stateful_default_host_calls_and_recorded_host_calls():
    state = FakeHostState(
        instances={("movie", "radarr-4k"): 2},
        ai_connections=[{"id": "1", "label": "Local", "backend_type": "openai", "model": "m1", "enabled": True}],
        ai_models={"1": [{"id": "m1", "label": "Model 1"}]},
        ai_transform_fn=lambda lines, _params: [line.upper() for line in lines],
        plugins=[{"id": "ai_repair", "name": "AI Repair", "kind": "post_processor", "provides": ["repair"]}],
        plugin_call_handlers={("ai_repair", "process"): lambda p: {"repaired": p["request"]["text"].strip()}},
        event_subscribers={"plugin.demo.done": ["demo", "listener_a", "listener_b"]},
    )
    movie_target = {"media_type": "movie", "id": 10, "arr_instance_id": 2}
    state.add_media({"target": movie_target, "title": "Arrival", "profile_id": 1, "missing_subtitles": ["fr"]})
    state.add_media({"target": {"media_type": "episode", "id": 20}, "title": "Pilot", "profile_id": 2})

    defaults = default_host_calls(state, plugin_id="demo")
    assert {HOST_MEDIA, HOST_SUBTITLES, HOST_AI_TRANSFORM, HOST_PLUGINS, HOST_JOBS, HOST_EVENTS} <= set(defaults)

    class ExerciseWorkflow(workflow_v1.WorkflowPlugin):
        def describe(self):
            return {}

        def contributions(self, config, ctx=None):
            return {}

        async def run(self, request, ctx):
            client = HostClient(ctx)
            inst = await client.media.resolve_instance("movie", arr_instance_key="radarr-4k")
            item = await client.media.get_item({"media_type": "movie", "id": 10})
            missing = await client.media.list_items(media_types=["movie"], missing_only=True, limit=5, offset=0)

            written = await client.subtitles.write(movie_target, content="hello", language="en", format="srt")
            read_back = await client.subtitles.read(
                movie_target, {"language": "en", "file_version": written["file_version"]}
            )
            written2 = await client.subtitles.write(
                movie_target,
                content="hello v2",
                language="en",
                expected_file_version=written["file_version"],
            )
            with pytest.raises(PluginError) as conflict_err:
                await client.subtitles.write(
                    movie_target, content="stale", language="en", expected_file_version=written["file_version"]
                )
            assert conflict_err.value.code == "conflict"

            transcribed = await client.subtitles.transcribe(movie_target, target_language="en")
            translated = await client.subtitles.translate(movie_target, "fr", content="bonjour")
            tool_out = await client.subtitles.run_tool(movie_target, "mods", content="raw")
            not_found_search = await client.subtitles.search(movie_target, target_language="en")

            conns = await client.ai_transform.list_connections()
            models = await client.ai_transform.list_models("1")
            transformed = await client.ai_transform.transform_lines(["hi", "there"], "shout")

            catalog = await client.plugins.catalog()
            listed = await client.plugins.list(kind="post_processor", provides="repair")
            called = await client.plugins.call("ai_repair", "process", {"text": "  ok  "})

            queued = await client.jobs.enqueue("run", {"step": 1}, job_name="Demo")
            assert queued["job_id"] is not None
            job_status = await client.jobs.status(queued["job_id"])

            emitted = await client.events.emit("done", {"count": 1})
            with pytest.raises(PluginError) as bad_ev:
                await client.events.emit("BAD", {})
            assert bad_ev.value.code == INVALID_CONFIG

            return {
                "inst": inst,
                "title": item["item"]["title"],
                "missing_count": len(missing["items"]),
                "read_text": base64.b64decode(read_back["content_b64"]).decode("utf-8"),
                "versions": [written["file_version"], written2["file_version"]],
                "transcribed_lang": transcribed["language"],
                "translated_text": base64.b64decode(translated["content_b64"]).decode("utf-8"),
                "tool_format": tool_out["format"],
                "search_found": not_found_search["found"],
                "conns": len(conns["connections"]),
                "models": len(models["models"]),
                "transformed": transformed["lines"],
                "catalog_tools": catalog["builtin_tools"],
                "listed_count": len(listed["plugins"]),
                "called": called,
                "job_status": job_status,
                "emitted": emitted,
            }

    with LoopbackHost(ExerciseWorkflow, state=state, plugin_id="demo") as host:
        res = host.request("run", {"request": {}})
        assert res.ok, res.error
        val = res.value
        assert val["inst"] == {"arr_instance_id": 2}
        assert val["title"] == "Arrival"
        assert val["missing_count"] == 1
        assert val["read_text"] == "hello"
        assert val["versions"][0] != val["versions"][1]
        assert val["transcribed_lang"] == "en"
        assert val["translated_text"] == "bonjour"
        assert val["tool_format"] == "srt"
        assert val["search_found"] is False
        assert val["conns"] == 1 and val["models"] == 1
        assert val["transformed"] == ["HI", "THERE"]
        assert "mods" in val["catalog_tools"]
        assert val["listed_count"] == 1
        assert val["called"] == {"repaired": "ok"}
        assert val["job_status"] == {"job_id": 1, "status": "queued"}
        assert val["emitted"] == {"event": "plugin.demo.done", "queued": 2}

        assert len(host.recorded_host_calls) == len(host.calls)
        assert all(isinstance(cap, str) and isinstance(payload, dict) for cap, payload in host.recorded_host_calls)
        assert host.recorded_host_calls[-2] == (HOST_EVENTS, {"op": "emit", "event": "done", "payload": {"count": 1}})
        assert state.emitted_events == [
            {"event": "plugin.demo.done", "short_name": "done", "source_plugin": "demo", "payload": {"count": 1}}
        ]
        # Subtitle write synced onto the stored media item.
        updated_movie = state.media[("movie", 10, 2)]
        assert updated_movie["subtitles"][0]["file_version"] == val["versions"][1]

    # Verify default conformance helpers report lifecycle_hooks and granted_capabilities.
    for fn, cls in (
        (run_extension_conformance, plugins.SampleExtension),
        (run_post_processor_conformance, plugins.SamplePostProcessor),
        (run_workflow_conformance, plugins.SampleWorkflow),
    ):
        passed = fn(cls, granted_capabilities=[HOST_MEDIA])
        assert "lifecycle_hooks" in passed and "granted_capabilities" in passed


def test_stateful_default_host_calls_edge_cases():
    from bazarr_plugin_sdk.testing import HostFailure

    state = FakeHostState(
        search_results=[
            {
                "language": "en",
                "provider": "mocksub",
                "content_b64": base64.b64encode(b"hi").decode("ascii"),
                "format": "srt",
                "score": 95.0,
            }
        ]
    )
    target = {"media_type": "movie", "id": 99}
    state.add_media({"target": target, "title": "Seeded"})
    state.add_subtitle(target, "en", "initial", file_version="v1")
    handlers = default_host_calls(state, plugin_id="demo")

    # Writing over a seeded v1 advances to a distinct version.
    written = handlers[HOST_SUBTITLES]({"op": "write", "target": target, "language": "en", "content": "updated"})
    assert written is not None and written["file_version"] != "v1"

    # Seeded search candidate matches when provider and language align.
    found = handlers[HOST_SUBTITLES](
        {"op": "search", "target": target, "target_language": "en", "providers": ["mocksub"]}
    )
    assert found is not None and found["found"] is True and found["provider"] == "mocksub"
    missed = handlers[HOST_SUBTITLES]({"op": "search", "target": target, "target_language": "de"})
    assert missed == {"found": False}

    # Missing lookups report not_found.
    for cap, payload in (
        (HOST_MEDIA, {"op": "get_item", "target": {"media_type": "movie", "id": 404}}),
        (HOST_SUBTITLES, {"op": "read", "target": target, "subtitle_ref": {"language": "es"}}),
        (HOST_PLUGINS, {"op": "call", "plugin_id": "missing", "target_op": "run"}),
        (HOST_JOBS, {"op": "status", "job_id": 999}),
    ):
        with pytest.raises(HostFailure) as exc:
            handlers[cap](payload)
        assert exc.value.code == "not_found"

    # Event handler enforces non-finite JSON, explicit null rejection, and 32 KiB UTF-8 byte ceiling.
    with pytest.raises(HostFailure) as nan_exc:
        handlers[HOST_EVENTS]({"op": "emit", "event": "ok", "payload": {"x": float("nan")}})
    assert nan_exc.value.code == "invalid"
    with pytest.raises(HostFailure) as big_exc:
        handlers[HOST_EVENTS]({"op": "emit", "event": "ok", "payload": {"blob": "a" * 33000}})
    assert big_exc.value.code == "invalid"

    # Explicit null payload is rejected; omitted payload defaults to {}.
    with pytest.raises(HostFailure) as null_exc:
        handlers[HOST_EVENTS]({"op": "emit", "event": "ok", "payload": None})
    assert null_exc.value.code == "invalid"
    omitted = handlers[HOST_EVENTS]({"op": "emit", "event": "ok"})
    assert omitted == {"event": "plugin.demo.ok", "queued": 0}
    assert state.emitted_events[-1]["payload"] == {}

    # 6,000 accented characters are 12,000 UTF-8 bytes (<= 32,768) despite > 32,768 ASCII-escaped bytes.
    accented = "\u00e9" * 6000
    assert len(json.dumps({"text": accented}).encode("ascii")) > 32768
    assert len(json.dumps({"text": accented}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= 32768
    utf8_ok = handlers[HOST_EVENTS]({"op": "emit", "event": "utf8", "payload": {"text": accented}})
    assert utf8_ok == {"event": "plugin.demo.utf8", "queued": 0}
    assert state.emitted_events[-1]["payload"] == {"text": accented}

    # Exceeding 32,768 UTF-8 bytes with multibyte characters is still rejected, as are cyclic dicts and surrogates.
    with pytest.raises(HostFailure) as utf8_big:
        handlers[HOST_EVENTS]({"op": "emit", "event": "utf8", "payload": {"text": "\u00e9" * 17000}})
    assert utf8_big.value.code == "invalid"
    cyclic: dict[str, object] = {}
    cyclic["self"] = cyclic
    with pytest.raises(HostFailure) as cyc_exc:
        handlers[HOST_EVENTS]({"op": "emit", "event": "cyc", "payload": cyclic})
    assert cyc_exc.value.code == "invalid"
    with pytest.raises(HostFailure) as sur_exc:
        handlers[HOST_EVENTS]({"op": "emit", "event": "sur", "payload": {"bad": "\ud800"}})
    assert sur_exc.value.code == "invalid"


def test_translator_resolve_model_pricing_loopback_and_process():
    from bazarr_plugin_sdk.translator import v1 as translator_v1

    method = translator_v1.SPEC.methods["resolve_model_pricing"]
    assert method.params == ("backend_type", "model", "settings")
    assert method.optional_params == ("default_price_input_per_million", "default_price_output_per_million")
    assert method.secrets is False
    assert method.optional is True
    assert asyncio.run(translator_v1.TranslatorPlugin().resolve_model_pricing("openai", "gpt", {})) is None

    # Implementing plugin (full 5-key and omitted optional 3-key) and omitting plugin (Echo) on both hosts.
    for make_host in (
        lambda name: LoopbackHost(getattr(plugins, name)),
        lambda name: ProcessHost(f"tests.fixtures.plugins:{name}", paths=[ROOT], kind="translator"),
    ):
        with make_host("PricingTranslator") as host:
            full = host.request(
                "resolve_model_pricing",
                {
                    "backend_type": "local",
                    "model": "llama3",
                    "settings": {"preset": "ollama"},
                    "default_price_input_per_million": 0.25,
                    "default_price_output_per_million": 0.75,
                },
                {"api_key": "must-not-reach"},
            )
            assert full.ok and full.value == {
                "price_input_per_million": 0.25,
                "price_output_per_million": 0.75,
                "has_ctx": True,
                "secret_seen": False,
            }
            omitted = host.request(
                "resolve_model_pricing",
                {"backend_type": "local", "model": "llama3", "settings": {"preset": "ollama"}},
            )
            assert omitted.ok and omitted.value["price_input_per_million"] == 0.0
            assert omitted.value["price_output_per_million"] == 0.0
            unknown = host.request(
                "resolve_model_pricing",
                {"backend_type": "openai", "model": "unknown", "settings": {}},
            )
            assert unknown.ok and unknown.value is None
            assert (
                host.request("resolve_model_pricing", {"backend_type": "openai", "model": "m"}).code
                == "invalid_request"
            )
            assert (
                host.request(
                    "resolve_model_pricing",
                    {"backend_type": "openai", "model": "m", "settings": {}, "extra": 1},
                ).code
                == "invalid_request"
            )

        with make_host("Echo") as host:
            default_res = host.request(
                "resolve_model_pricing",
                {"backend_type": "openai", "model": "gpt", "settings": {}},
            )
            assert default_res.ok and default_res.value is None

        with make_host("MinimalPricingTranslator") as host:
            minimal = host.request(
                "resolve_model_pricing",
                {
                    "backend_type": "anthropic",
                    "model": "claude",
                    "settings": {},
                    "default_price_input_per_million": 9.0,
                },
            )
            assert minimal.ok and minimal.value == {
                "price_input_per_million": 0.5,
                "price_output_per_million": 1.5,
                "model": "anthropic:claude",
            }

    class MissingPricing(translator_v1.TranslatorPlugin):
        resolve_model_pricing = None  # type: ignore[assignment]

        def describe(self):
            return {}

    with LoopbackHost(MissingPricing) as host:
        assert (
            host.request("resolve_model_pricing", {"backend_type": "x", "model": "y", "settings": {}}).code
            == "unknown_op"
        )


@pytest.mark.parametrize(
    "bad_candidate",
    [
        {},
        {"id": ""},
        {"id": "   ", "language": "en"},
        {"id": 123, "language": "en"},
        {"id": "s1"},
        {"id": "s1", "language": ""},
        {"id": "s1", "language": {}},
        {"id": "s1", "language": {"alpha3": ""}},
        {"id": "s1", "language": {"alpha3": "eng", "forced": "yes"}},
        {"id": "s1", "language": "en", "forced": "yes"},
        {"id": "s1", "language": "en", "hi": 1},
        {"id": "s1", "language": "en", "hearing_impaired": None},
        {"id": "s1", "language": "en", "provider_payload": "nope"},
    ],
)
def test_subtitle_provider_conformance_rejects_invalid_candidates(bad_candidate):
    class Provider(SubtitleProviderPlugin):
        async def search(self, video, languages, config, ctx=None):
            return [bad_candidate]

    with pytest.raises(ConformanceError) as caught:
        run_subtitle_provider_conformance(
            Provider,
            samples={"search": {"args": {"video": {}, "languages": [], "config": {}}}},
        )
    assert any(f.startswith("request search:") for f in caught.value.failures)


@pytest.mark.parametrize(
    "bad_download",
    [
        {},
        {"empty": False},
        {"format": "srt"},
        {"content": None},
        {"content_b64": "aGk"},
        {"content_b64": "aG k="},
        {"content_b64": "not!base64!!"},
        {"content_b64": "aGk=\u00e9"},
        {"archive_b64": ""},
        {"archive_b64": "aGk"},
        {"archive_b64": "bad\nbase64=="},
        {"archive_b64": "aGk\u00e9"},
        {"empty": True, "content_b64": "not!valid"},
    ],
)
def test_subtitle_provider_conformance_rejects_empty_downloads(bad_download):
    class Provider(SubtitleProviderPlugin):
        async def download(self, subtitle, config, ctx=None):
            return bad_download

    with pytest.raises(ConformanceError) as caught:
        run_subtitle_provider_conformance(
            Provider,
            samples={"download": {"args": {"subtitle": {}, "config": {}}}},
        )
    assert any(f.startswith("request download:") for f in caught.value.failures)


@pytest.mark.parametrize(
    "good_download",
    [
        {"empty": True},
        {"content": "1\n00:00:00,000 --> 00:00:01,000\nHi\n"},
        {"content_b64": "aGk="},
        {"content_b64": ""},
        {"archive_b64": "UEsFBgAAAAAAAAAAAAAAAAAAAAAAAA=="},
    ],
)
def test_subtitle_provider_conformance_accepts_valid_downloads(good_download):
    class Provider(SubtitleProviderPlugin):
        async def download(self, subtitle, config, ctx=None):
            return good_download

    passed = run_subtitle_provider_conformance(
        Provider,
        samples={"download": {"args": {"subtitle": {}, "config": {}}}},
    )
    assert "request download" in passed


def test_subtitle_provider_conformance_accepts_top_level_booleans_and_empty_true():
    class Provider(SubtitleProviderPlugin):
        async def search(self, video, languages, config, ctx=None):
            return {
                "candidates": [
                    {"id": "s1", "language": "en", "forced": True, "hi": False},
                    {"id": "s2", "language": {"alpha3": "eng", "hi": True}, "hearing_impaired": True, "forced": False},
                ]
            }

        async def download(self, subtitle, config, ctx=None):
            return {"empty": True}

    passed = run_subtitle_provider_conformance(
        Provider,
        samples={
            "search": {"args": {"video": {}, "languages": [], "config": {}}},
            "download": {"args": {"subtitle": {}, "config": {}}},
        },
    )
    assert "request search" in passed and "request download" in passed


def test_ui_bridge_dts_media_type_union_and_process_host_utf8_event():
    dts = (ROOT / "src" / "bazarr_plugin_sdk" / "ui" / "bazarr-ui-bridge.v1.d.ts").read_text(encoding="utf-8")
    assert 'media_type: "movie" | "series" | "episode" | "source" | "sports" | "sports_event";' in dts
    assert 'entity?: "league" | "event";' in dts
    assert 'export type PluginPanelKind = "settings" | "media" | "page" | "dashboard_widget";' in dts
    assert "panelId: string | null;" in dts
    assert "source_group" not in dts

    # Verify ProcessHost <-> LoopbackHost parity for UTF-8 and explicit-null event payloads.
    accented = "\u00e9" * 6000
    for make_host in (
        lambda state: LoopbackHost(plugins.SamplePostProcessor, state=state, plugin_id="demo"),
        lambda state: ProcessHost(
            "tests.fixtures.plugins:SamplePostProcessor",
            paths=[ROOT],
            kind="post_processor",
            state=state,
            plugin_id="demo",
        ),
    ):
        state = FakeHostState()
        with make_host(state) as host:
            ok_res = host.request(
                "process",
                {
                    "request": {
                        "host_call": {
                            "name": HOST_EVENTS,
                            "params": {"op": "emit", "event": "accent", "payload": {"text": accented}},
                        }
                    }
                },
            )
            assert ok_res.ok, ok_res.error
            assert ok_res.value["reply"] == {"event": "plugin.demo.accent", "queued": 0}
            assert state.emitted_events[-1]["payload"] == {"text": accented}

            null_res = host.request(
                "process",
                {
                    "request": {
                        "host_call": {
                            "name": HOST_EVENTS,
                            "params": {"op": "emit", "event": "accent", "payload": None},
                        }
                    }
                },
            )
            assert not null_res.ok and null_res.code == INVALID_CONFIG
