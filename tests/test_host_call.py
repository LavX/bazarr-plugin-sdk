import asyncio
import threading
import time
from types import MappingProxyType

import pytest

from bazarr_plugin_sdk import PluginContext, PluginError, runner
from bazarr_plugin_sdk import context as context_module
from bazarr_plugin_sdk._grace import Grace
from bazarr_plugin_sdk._protocol.worker_channel import HostCallFailed, OperationCancelled
from bazarr_plugin_sdk.context import HOST_CALL_TIMEOUT
from bazarr_plugin_sdk.testing import HostFailure, LoopbackHost
from tests.fixtures import plugins


class RecordingOperation:
    op = "process"

    def __init__(self, *, deadline_ms=None, answer=None):
        self.deadline_ms = deadline_ms
        self.cancelled = threading.Event()
        self.answer = {"ok": True} if answer is None else answer
        self.recorded = []

    def call(self, name, params=None, timeout=60.0, cancellable=True):
        self.recorded.append((name, params, timeout, cancellable))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def wait_until(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "the condition never held"
        time.sleep(0.01)


def test_host_call_timeout_defaults_and_lifts_60s_cap_without_deadline():
    op = RecordingOperation()
    ctx = PluginContext(op, kind_api="bazarr.post_processor.v1", heartbeat_interval=15)
    assert ctx.host_call_sync("cap.a", {"x": 1}) == {"ok": True}
    ctx.host_call_sync("cap.b", MappingProxyType({"y": 2}), timeout=300.0)
    ctx.host_call_sync("cap.c", {}, timeout=1e30)
    assert op.recorded[0] == ("cap.a", {"x": 1}, HOST_CALL_TIMEOUT, True)
    assert op.recorded[1] == ("cap.b", {"y": 2}, 300.0, True)
    assert op.recorded[2][2] <= threading.TIMEOUT_MAX and op.recorded[2][2] > 86400.0


def test_host_call_defaults_to_and_clamps_by_remaining_deadline(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(context_module.time, "monotonic", lambda: now[0])
    op = RecordingOperation(deadline_ms=300_000)
    ctx = PluginContext(op, kind_api="bazarr.post_processor.v1", heartbeat_interval=15)

    # Without an explicit timeout, uses the full 300s deadline (above the old 60s cap).
    assert ctx.remaining_deadline == 300.0
    ctx.host_call_sync("cap.long", {})
    now[0] = 250.0  # 150s left
    assert ctx.remaining_deadline == 150.0
    ctx.host_call_sync("cap.remaining", {})
    ctx.host_call_sync("cap.clamped", {}, timeout=600.0)
    ctx.host_call_sync("cap.tighter", {}, timeout=25.0)
    assert [entry[2] for entry in op.recorded] == [300.0, 150.0, 150.0, 25.0]

    # Once the deadline expires, fail closed without sending a new CALL frame.
    now[0] = 400.0
    assert ctx.remaining_deadline == 0.0
    with pytest.raises(PluginError) as caught:
        ctx.host_call_sync("cap.expired", {})
    assert (caught.value.code, caught.value.reason) == ("timeout", None)
    assert len(op.recorded) == 4


def test_host_call_async_forwards_arguments_and_errors():
    op = RecordingOperation(deadline_ms=120_000, answer={"lines": ["ok"]})
    ctx = PluginContext(op, kind_api="bazarr.post_processor.v1", heartbeat_interval=15)
    result = asyncio.run(ctx.host_call("host.ai_transform.v1", {"k": "v"}, timeout=90, cancellable=False))
    assert result == {"lines": ["ok"]}
    name, params, timeout, cancellable = op.recorded[0]
    assert (name, params, cancellable) == ("host.ai_transform.v1", {"k": "v"}, False)
    assert 85.0 <= timeout <= 90.0

    op.answer = HostCallFailed("quota_exhausted", "cap reached")
    with pytest.raises(PluginError) as caught:
        asyncio.run(ctx.host_call("host.ai_transform.v1", {}))
    assert (caught.value.code, caught.value.message) == ("quota_exhausted", "cap reached")

    for code in ("timeout", "not_found", "conflict", "budget_exceeded", "denied"):
        op.answer = HostCallFailed(code, f"err-{code}")
        with pytest.raises(PluginError) as caught:
            ctx.host_call_sync("host.subtitles.v1", {})
        assert (caught.value.code, caught.value.reason, caught.value.retryable) == (code, None, False)

    op.answer = OperationCancelled("cancelled")
    with pytest.raises(PluginError) as caught:
        asyncio.run(ctx.host_call("host.ai_transform.v1", {}))
    assert caught.value.code == "cancelled"


def test_remaining_deadline_is_none_when_unbounded():
    ctx = PluginContext(RecordingOperation(), kind_api="bazarr.post_processor.v1", heartbeat_interval=15)
    assert ctx.remaining_deadline is None


def test_host_call_validates_arguments():
    ctx = PluginContext(RecordingOperation(), kind_api="bazarr.post_processor.v1", heartbeat_interval=15)
    for bad_name in ("", None, 123):
        with pytest.raises(ValueError):
            ctx.host_call_sync(bad_name, {})  # type: ignore[arg-type]
    for bad_params in (None, [1, 2], "nope"):
        with pytest.raises(TypeError):
            ctx.host_call_sync("cap", bad_params)  # type: ignore[arg-type]
    for bad_timeout in (0, -1, float("nan"), float("inf"), True, False):
        with pytest.raises(ValueError):
            ctx.host_call_sync("cap", {}, timeout=bad_timeout)


def test_host_call_respects_cancellation_and_post_cancel_grace(monkeypatch):
    now = [10.0]
    monkeypatch.setattr(context_module.time, "monotonic", lambda: now[0])
    monkeypatch.setattr("bazarr_plugin_sdk._grace.time.monotonic", lambda: now[0])
    op = RecordingOperation(deadline_ms=1000)
    grace = Grace(3.5)
    ctx = PluginContext(op, kind_api="bazarr.post_processor.v1", heartbeat_interval=15, grace=grace)

    # Deadline expires and the host cancels the request.
    now[0] = 15.0
    op.cancelled.set()
    with pytest.raises(PluginError) as caught:
        ctx.host_call_sync("cap.work", {}, cancellable=True)
    assert caught.value.code == "cancelled"
    assert op.recorded == []

    # A non-cancellable settle call still goes out after cancel, bounded by the grace budget.
    ctx.host_call_sync("cap.settle", {}, timeout=120.0, cancellable=False)
    assert op.recorded[-1] == ("cap.settle", {}, 3.5, False)
    now[0] = 18.0  # 0.5s left in grace
    ctx.host_call_sync("cap.settle2", {}, timeout=0.2, cancellable=False)
    assert op.recorded[-1] == ("cap.settle2", {}, 0.2, False)
    ctx.host_call_sync("cap.settle3", {}, cancellable=False)
    assert op.recorded[-1] == ("cap.settle3", {}, pytest.approx(0.5), False)


def test_existing_private_call_and_accounting_helpers_keep_default_timeout():
    op = RecordingOperation(deadline_ms=600_000, answer={"hold": "h1"})
    ctx = PluginContext(op, kind_api="bazarr.translator.v1", heartbeat_interval=15)
    ctx.reserve_sync(1.0, "m")
    ctx.usage_sync(10, 0.5, "m", ["h1"])
    ctx.checkpoint_sync({"step": 1})
    ctx._call("custom", {"a": 1}, cancellable=True)
    assert [entry[2] for entry in op.recorded] == [HOST_CALL_TIMEOUT] * 4


@pytest.mark.parametrize("plugin_cls", [plugins.SamplePostProcessor, plugins.SyncPostProcessor])
def test_heartbeats_continue_while_awaiting_long_host_call_ack(plugin_cls):
    call_started = threading.Event()
    release_ack = threading.Event()

    def slow_capability(params):
        call_started.set()
        assert release_ack.wait(10.0)
        return {"transformed": params["text"].upper()}

    with LoopbackHost(
        plugin_cls,
        heartbeat_interval=0.05,
        host_calls={"host.ai_transform.v1": slow_capability},
    ) as host:
        response = host.submit(
            "process",
            {
                "request": {
                    "content": "hello",
                    "host_call": {"name": "host.ai_transform.v1", "params": {"text": "hello"}, "timeout": 120.0},
                }
            },
            timeout=120.0,
        )
        assert call_started.wait(10.0)
        before = len(host.heartbeats)
        wait_until(lambda: len(host.heartbeats) >= before + 3)
        assert not response.done.is_set()
        release_ack.set()
        result = response.wait(10.0)
        assert result.ok, result.error
        assert result.value == {"content": "hello", "reply": {"transformed": "HELLO"}}


@pytest.mark.parametrize("plugin_cls", [plugins.SamplePostProcessor, plugins.SyncPostProcessor])
def test_cancel_aborts_cancellable_host_call_promptly_without_retiring_worker(plugin_cls):
    call_started = threading.Event()
    release_ack = threading.Event()

    def stalled_capability(params):
        call_started.set()
        release_ack.wait(10.0)
        return {"ok": True}

    try:
        with LoopbackHost(
            plugin_cls,
            heartbeat_interval=0.05,
            host_calls={"host.ai_transform.v1": stalled_capability},
        ) as host:
            response = host.submit(
                "process",
                {
                    "request": {
                        "host_call": {
                            "name": "host.ai_transform.v1",
                            "params": {},
                            "timeout": 300.0,
                            "cancellable": True,
                        }
                    }
                },
                timeout=300.0,
            )
            assert call_started.wait(10.0)
            started_cancel = time.monotonic()
            host.cancel(response)
            assert response.wait(10.0).code == "cancelled"
            assert time.monotonic() - started_cancel < runner.SHUTDOWN_TIMEOUT
            # The worker stays healthy and accepts subsequent requests.
            assert host.request("describe").ok
            assert host.exit_code is None
    finally:
        release_ack.set()


def test_non_cancellable_host_call_waits_for_ack_within_grace():
    call_started = threading.Event()
    release_ack = threading.Event()
    plugins.SyncPostProcessor.observed_ack = None

    def flush_capability(params):
        call_started.set()
        release_ack.wait(10.0)
        return {"flushed": True}

    try:
        with LoopbackHost(
            plugins.SyncPostProcessor,
            host_calls={"host.flush": flush_capability},
        ) as host:
            response = host.submit(
                "process",
                {
                    "request": {
                        "host_call": {
                            "name": "host.flush",
                            "params": {},
                            "timeout": 30.0,
                            "cancellable": False,
                        }
                    }
                },
                timeout=30.0,
            )
            assert call_started.wait(10.0)
            host.cancel(response)
            time.sleep(0.15)
            assert not response.done.is_set()
            release_ack.set()
            assert response.wait(10.0).code == "cancelled"
            assert plugins.SyncPostProcessor.observed_ack == {"flushed": True}
            assert host.request("describe").ok
    finally:
        release_ack.set()


def test_host_call_times_out_at_clamped_deadline_or_explicit_timeout():
    release_ack = threading.Event()

    def slow(params):
        release_ack.wait(10.0)
        return {}

    try:
        with LoopbackHost(
            plugins.SamplePostProcessor,
            host_calls={"host.slow": slow, "host.err": lambda p: (_ for _ in ()).throw(HostFailure("denied", "declined"))},
        ) as host:
            # Explicit short timeout
            short = host.request(
                "process",
                {"request": {"host_call": {"name": "host.slow", "params": {}, "timeout": 0.1}}},
                timeout=30.0,
            )
            assert short.code == "timeout" and short.error.get("reason") is None
            # Operation deadline tighter than explicit timeout
            clamped = host.request(
                "process",
                {"request": {"host_call": {"name": "host.slow", "params": {}, "timeout": 30.0}}},
                timeout=0.12,
            )
            assert clamped.code == "timeout" and clamped.error.get("reason") is None
            # Host error propagation
            err = host.request(
                "process",
                {"request": {"host_call": {"name": "host.err", "params": {}}}},
            )
            assert err.code == "declined" and err.error["message"] == "denied"
    finally:
        release_ack.set()
