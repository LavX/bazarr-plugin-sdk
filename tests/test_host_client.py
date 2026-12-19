import asyncio
import threading

import bazarr_plugin_sdk
from bazarr_plugin_sdk import HostClient, PluginContext, host as host_mod


class RecordingOp:
    op = "run"

    def __init__(self):
        self.cancelled = threading.Event()
        self.calls = []
        self.reply = {"ok": True}

    def call(self, name, params=None, timeout=60.0, cancellable=True):
        self.calls.append((name, params, timeout, cancellable))
        return self.reply


def test_host_client_exports_all_typed_dicts():
    assert "HostClient" in bazarr_plugin_sdk.__all__
    expected = (
        "MediaTarget",
        "SubtitleRef",
        "SubtitleDescriptor",
        "MediaItem",
        "SearchContext",
        "PluginAction",
        "PluginTaskSchedule",
        "PluginTask",
        "PluginEventSubscription",
        "PluginWebhook",
        "SelectableOption",
        "Contributions",
        "ValidateResult",
        "ProgressData",
        "WriteSubtitleResult",
        "TranscribeResult",
        "TranslateResult",
        "SearchSubtitleResult",
        "AiTransformResult",
        "PluginCatalog",
        "QueuedJobResult",
        "JobStatusResult",
        "WebhookRequest",
        "WebhookResponse",
    )
    for name in expected:
        assert hasattr(host_mod, name), name
        assert name in host_mod.__all__, name


def test_host_client_async_and_sync_calls():
    op = RecordingOp()
    ctx = PluginContext(op, kind_api="bazarr.workflow.v1", heartbeat_interval=15)
    client = HostClient(ctx)
    target = {"media_type": "movie", "id": 42}

    async def exercise():
        await client.media.resolve_instance("movie", arr_instance_key="main", timeout=10.0)
        await client.media.get_item(target)
        await client.media.list_items(media_types=["movie"], limit=10, offset=5, missing_only=True)
        await client.subtitles.read(target, {"language": "en"})
        await client.subtitles.write(target, content="hi", language="en", format="srt", create_backup=False)
        await client.subtitles.transcribe(target, target_language="en", params={"task": "transcribe"}, timeout=120.0)
        await client.subtitles.translate(target, "fr", content="hi", source_language="en", connection_id=2)
        await client.subtitles.run_tool(target, "mods", content="hi", params={"mods": ["remove_HI"]})
        await client.subtitles.search(target, target_language="en", providers=["opensubtitles"], min_score=80)
        await client.ai_transform.list_connections()
        await client.ai_transform.list_models(3)
        await client.ai_transform.transform_lines(["hi"], "fix", language="en", chunk_size=50, timeout=300.0)
        await client.plugins.catalog()
        await client.plugins.list(kind="post_processor")
        await client.plugins.call("ai_repair", "process", {"content": "hi"}, timeout=90.0)
        await client.jobs.enqueue("run", {"workflow_id": "wf-1"}, job_name="Run WF")
        await client.jobs.status(7)

    asyncio.run(exercise())
    assert [c[0] for c in op.calls] == [
        "host.media.v1",
        "host.media.v1",
        "host.media.v1",
        "host.subtitles.v1",
        "host.subtitles.v1",
        "host.subtitles.v1",
        "host.subtitles.v1",
        "host.subtitles.v1",
        "host.subtitles.v1",
        "host.ai_transform.v1",
        "host.ai_transform.v1",
        "host.ai_transform.v1",
        "host.plugins.v1",
        "host.plugins.v1",
        "host.plugins.v1",
        "host.jobs.v1",
        "host.jobs.v1",
    ]
    assert op.calls[0][1] == {"op": "resolve_instance", "media_type": "movie", "arr_instance_key": "main"}
    assert op.calls[0][2] == 10.0
    assert op.calls[2][1] == {"op": "list_items", "media_types": ["movie"], "limit": 10, "offset": 5, "missing_only": True}
    assert op.calls[11][1] == {
        "op": "transform_lines",
        "lines": ["hi"],
        "system_prompt": "fix",
        "language": "en",
        "chunk_size": 50,
    }
    assert op.calls[11][2] == 300.0
    assert op.calls[14][1] == {
        "op": "call",
        "plugin_id": "ai_repair",
        "target_op": "process",
        "request": {"content": "hi"},
        "timeout": 90.0,
    }
    assert op.calls[14][2] == 90.0
    assert op.calls[15][1] == {"op": "enqueue", "target_op": "run", "request": {"workflow_id": "wf-1"}, "job_name": "Run WF"}

    # Verify _sync twins.
    op.calls.clear()
    client.media.get_item_sync(target, timeout=5.0)
    client.subtitles.read_sync(target, {"language": "en"})
    client.subtitles.write_sync(target, content="hi")
    client.subtitles.transcribe_sync(target)
    client.subtitles.translate_sync(target, "de", content="hi")
    client.subtitles.run_tool_sync(target, "extract", language="en")
    client.subtitles.search_sync(target)
    client.ai_transform.list_connections_sync()
    client.ai_transform.list_models_sync(1)
    client.ai_transform.transform_lines_sync(["a"], "p")
    client.plugins.catalog_sync()
    client.plugins.list_sync(provides="post_processor.v1")
    client.plugins.call_sync("ai_repair", "describe")
    client.jobs.enqueue_sync()
    client.jobs.status_sync(9)
    client.media.resolve_instance_sync("source")
    client.media.list_items_sync()
    assert len(op.calls) == 17
    assert op.calls[0][2] == 5.0
    assert op.calls[12][1] == {"op": "call", "plugin_id": "ai_repair", "target_op": "describe"}
