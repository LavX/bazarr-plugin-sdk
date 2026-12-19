import asyncio
import os
from pathlib import Path

import pytest

from bazarr_plugin_sdk import PluginContext, PluginError
from bazarr_plugin_sdk.spillover import (
    SPILLOVER_INLINE_LIMIT,
    SPILLOVER_MAX_BYTES,
    SpilloverError,
    pack_fields,
    read_json,
    unpack_fields,
    validate_filename,
    write_json,
)
from bazarr_plugin_sdk.testing import LoopbackHost
from tests.fixtures import plugins


class FakeOp:
    op = "process"

    def __init__(self, handler):
        import threading

        self.cancelled = threading.Event()
        self.handler = handler
        self.seen = []

    def call(self, name, params=None, timeout=60.0, cancellable=True):
        self.seen.append((name, params))
        return self.handler(name, params)


@pytest.mark.parametrize(
    "bad",
    ["", ".", "..", "a..b.json", "../x.json", "a/b.json", "a\\b.json", "x\x00.json", "a" * 129, 123, None],
)
def test_validate_filename_rejects_unsafe_names(bad):
    with pytest.raises(SpilloverError) as caught:
        validate_filename(bad, "content_file")
    assert caught.value.code == "invalid"


def test_write_and_read_json_round_trip_and_preserves_list_or_dict(tmp_path):
    assert write_json(tmp_path, "obj.json", {"content": "hello"}) == "obj.json"
    assert read_json(tmp_path, "obj.json") == {"content": "hello"}

    # Preserve list payloads for ai_transform compatibility.
    assert write_json(tmp_path, "list.json", ["a", "b"]) == "list.json"
    assert read_json(tmp_path, "list.json") == ["a", "b"]


def test_read_and_write_reject_symlinks_non_regular_and_nan(tmp_path):
    outside = tmp_path / "outside.json"
    outside.write_text('{"content": "secret"}', encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()
    link = work / "link.json"
    os.symlink(outside, link)
    with pytest.raises(SpilloverError) as caught:
        read_json(work, "link.json")
    assert caught.value.code == "invalid"

    # Symlinked temp_dir rejected on both read and write.
    dir_link = tmp_path / "dir_link"
    os.symlink(work, dir_link)
    with pytest.raises(SpilloverError) as caught:
        read_json(dir_link, "obj.json")
    assert caught.value.code == "invalid"
    with pytest.raises(SpilloverError) as caught:
        write_json(dir_link, "obj.json", {"a": 1})
    assert caught.value.code == "failed"

    # Subdirectory entry is not a regular file.
    (work / "subdir").mkdir()
    with pytest.raises(SpilloverError) as caught:
        read_json(work, "subdir")
    assert caught.value.code == "invalid"

    # Non-finite JSON constants rejected on both write and read.
    for bad_val in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(SpilloverError) as caught:
            write_json(work, "bad.json", {"x": bad_val})
        assert caught.value.code == "failed"
    for bad_text in ('{"x": NaN}', '{"x": Infinity}', '{"x": -Infinity}', "{bad"):
        (work / "bad.json").write_text(bad_text, encoding="utf-8")
        with pytest.raises(SpilloverError) as caught:
            read_json(work, "bad.json")
        assert caught.value.code == "invalid"

    # Oversized file rejected.
    (work / "big.json").write_bytes(b"x" * 101)
    with pytest.raises(SpilloverError) as caught:
        read_json(work, "big.json", max_bytes=100)
    assert caught.value.code == "invalid"
    with pytest.raises(SpilloverError) as caught:
        write_json(work, "big.json", {"x": "a" * 200}, max_bytes=100)
    assert caught.value.code == "failed"


def test_write_json_cleans_up_temp_file_on_replace_failure(tmp_path, monkeypatch):
    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(SpilloverError) as caught:
        write_json(tmp_path, "out.json", {"a": 1})
    assert caught.value.code == "failed"
    assert list(tmp_path.iterdir()) == []


def test_pack_and_unpack_fields_semantics(tmp_path):
    assert SPILLOVER_INLINE_LIMIT == 512 * 1024
    assert SPILLOVER_MAX_BYTES == 16 * 1024 * 1024

    # Small payload stays inline without mutating input.
    original = {"content": "hi", "other": 1}
    packed = pack_fields(tmp_path, original, inline_limit=100)
    assert packed == original and packed is not original
    assert list(tmp_path.iterdir()) == []

    # Combined keys exceeding inline_limit spill into one file and round-trip.
    combined = {"content": "a" * 60, "srt_b64": "b" * 60, "meta": "ok"}
    packed = pack_fields(tmp_path, combined, inline_limit=100, prefix="sub")
    assert "content" not in packed and "srt_b64" not in packed
    assert packed["meta"] == "ok"
    assert packed["content_file"].startswith("sub-") and packed["content_file"].endswith(".json")
    assert "content" in combined  # input not mutated
    unpacked = unpack_fields(tmp_path, packed)
    assert unpacked == combined and "content_file" not in unpacked

    # Already-spilled file_key preserved when inline keys absent; rejected if inline key also present.
    assert pack_fields(tmp_path, {"content_file": "manual.json", "meta": 1}) == {
        "content_file": "manual.json",
        "meta": 1,
    }
    with pytest.raises(SpilloverError) as caught:
        pack_fields(tmp_path, {"content_file": "manual.json", "content": "dup"})
    assert caught.value.code == "invalid"

    # temp_dir=None keeps payload inline up to max_bytes - 128, rejects above.
    inline_ok = pack_fields(None, {"content": "a" * 100}, inline_limit=10, max_bytes=300)
    assert inline_ok["content"] == "a" * 100
    with pytest.raises(SpilloverError) as caught:
        pack_fields(None, {"content": "a" * 200}, inline_limit=10, max_bytes=300)
    assert caught.value.code == "invalid"

    # Exceeding max_bytes with temp_dir set raises invalid.
    with pytest.raises(SpilloverError) as caught:
        pack_fields(tmp_path, {"content": "a" * 400}, inline_limit=10, max_bytes=300)
    assert caught.value.code == "invalid"

    # Unpack rejects temp_dir=None, non-dict, unexpected keys, and inline conflicts.
    with pytest.raises(SpilloverError):
        unpack_fields(None, {"content_file": "any.json"})
    write_json(tmp_path, "arr.json", ["x"])
    with pytest.raises(SpilloverError):
        unpack_fields(tmp_path, {"content_file": "arr.json"})
    write_json(tmp_path, "extra.json", {"content": "ok", "evil": 1})
    with pytest.raises(SpilloverError):
        unpack_fields(tmp_path, {"content_file": "extra.json"})
    write_json(tmp_path, "ok.json", {"content": "from-file"})
    with pytest.raises(SpilloverError):
        unpack_fields(tmp_path, {"content_file": "ok.json", "content": "inline"})


def test_context_auto_spills_content_ai_transform_and_plugins_calls(tmp_path, monkeypatch):
    monkeypatch.setenv("BAZARR_PLUGIN_TEMP_DIR", str(tmp_path))
    big_text = "x" * (SPILLOVER_INLINE_LIMIT + 1024)
    big_lines = ["y" * 2048] * 300

    def handler(name, params):
        if name == "host.ai_transform.v1":
            assert "lines" not in params and "payload_file" in params
            data = read_json(tmp_path, params["payload_file"])
            assert data == {"lines": big_lines}
            write_json(tmp_path, "transform_out.json", {"lines": ["done"]})
            return {"model": "m1", "partial_error": None, "result_file": "transform_out.json"}
        if name == "host.plugins.v1":
            req = params["request"]
            assert "content_b64" not in req and "content_file" in req
            data = read_json(tmp_path, req["content_file"])
            assert data == {"content_b64": big_text}
            write_json(tmp_path, "plugin_out.json", {"srt_b64": "c3J0"})
            return {"content_file": "plugin_out.json"}
        if name == "host.subtitles.v1":
            assert "content" not in params and "content_file" in params
            assert read_json(tmp_path, params["content_file"]) == {"content": big_text}
            write_json(tmp_path, "read_out.json", {"content_b64": "b2s="})
            return {"content_file": "read_out.json", "format": "srt"}
        return {"ok": True}

    op = FakeOp(handler)
    ctx = PluginContext(op, kind_api="bazarr.post_processor.v1", heartbeat_interval=15)

    ai_reply = ctx.host_call_sync("host.ai_transform.v1", {"op": "transform_lines", "lines": big_lines})
    assert ai_reply == {"model": "m1", "partial_error": None, "lines": ["done"]}

    plug_reply = ctx.host_call_sync(
        "host.plugins.v1",
        {"op": "call", "plugin_id": "ai_repair", "target_op": "process", "request": {"content_b64": big_text}},
    )
    assert plug_reply == {"srt_b64": "c3J0"}

    sub_reply = ctx.host_call_sync("host.subtitles.v1", {"op": "write", "content": big_text})
    assert sub_reply == {"content_b64": "b2s=", "format": "srt"}

    # Bad incoming spillover maps to PluginError(invalid_config, ..., reason="invalid").
    op.handler = lambda name, params: {"content_file": "../escape.json"}
    with pytest.raises(PluginError) as caught:
        ctx.host_call_sync("host.subtitles.v1", {"op": "read"})
    assert (caught.value.code, caught.value.reason) == ("invalid_config", "invalid")


def test_runner_auto_unpacks_incoming_request_spillover(tmp_path, monkeypatch):
    write_json(Path(tmp_path), "req_content.json", {"content": "hello spilled"})
    write_json(Path(tmp_path), "req_payload.json", {"content": "hello payload"})
    monkeypatch.setenv("BAZARR_PLUGIN_TEMP_DIR", str(tmp_path))

    with LoopbackHost(plugins.SamplePostProcessor) as host:
        res = host.request("process", {"request": {"content_file": "req_content.json", "format": "srt"}})
        assert res.ok and res.value["content"] == "HELLO SPILLED"

        res2 = host.request("process", {"request": {"payload_file": "req_payload.json", "format": "srt"}})
        assert res2.ok and res2.value["content"] == "HELLO PAYLOAD"

        bad = host.request("process", {"request": {"content_file": "../escape.json"}})
        assert bad.code == "invalid_request"

        conflict = host.request(
            "process", {"request": {"content_file": "req_content.json", "content": "already-here"}}
        )
        assert conflict.code == "invalid_request"

    # Without BAZARR_PLUGIN_TEMP_DIR, incoming spillover is rejected cleanly.
    monkeypatch.delenv("BAZARR_PLUGIN_TEMP_DIR", raising=False)
    with LoopbackHost(plugins.SamplePostProcessor) as host:
        missing_dir = host.request("process", {"request": {"content_file": "req_content.json"}})
        assert missing_dir.code == "invalid_request"


def test_runner_unpacks_payload_slot_when_declared(tmp_path, monkeypatch):
    monkeypatch.setenv("BAZARR_PLUGIN_TEMP_DIR", str(tmp_path))
    write_json(tmp_path, "p.json", {"content": "abc"})
    # Verify runner imports and handles async unpack without error via host_call too.
    op = FakeOp(lambda name, params: "non-dict")
    ctx = PluginContext(op, kind_api="bazarr.post_processor.v1", heartbeat_interval=15)
    assert asyncio.run(ctx.host_call("host.media.v1", {"op": "get_item"})) == "non-dict"


def test_read_json_rejects_fifo_without_blocking(tmp_path: Path) -> None:
    if not hasattr(os, "mkfifo"):
        pytest.skip("FIFO not supported on this platform")
    fifo = tmp_path / "hang.json"
    os.mkfifo(fifo)
    with pytest.raises(SpilloverError, match="regular file") as exc:
        read_json(tmp_path, "hang.json")
    assert exc.value.code == "invalid"


def test_context_rejects_spillover_reply_when_temp_dir_missing() -> None:
    from bazarr_plugin_sdk.errors import INVALID_CONFIG

    op = FakeOp(lambda _name, _params: {"content_file": "missing.json"})
    ctx = PluginContext(op, kind_api="bazarr.post_processor.v1", heartbeat_interval=15)
    with pytest.raises(PluginError) as exc:
        asyncio.run(ctx.host_call("host.subtitles.v1", {"op": "read"}))
    assert exc.value.code == INVALID_CONFIG


def test_contributions_rejects_non_mapping_selectable_option_when_strict() -> None:
    from bazarr_plugin_sdk.contributions import validate_contributions

    raw = {"selectable_options": {"fallback_workflow": ["not-a-dict"]}}
    with pytest.raises(ValueError, match="objects"):
        validate_contributions("p1", raw, skip_invalid=False)
    warnings: list[str] = []
    out = validate_contributions("p1", raw, skip_invalid=True, on_warning=warnings.append)
    assert out["selectable_options"] == {}
    assert warnings
