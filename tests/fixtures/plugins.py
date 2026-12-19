"""Plugins the tests serve. Importable by entry (``tests.fixtures.plugins:Name``)."""

import asyncio
import logging
import os
import sys
import threading
import time

from bazarr_plugin_sdk import PluginContext, PluginError
from bazarr_plugin_sdk.extension.v1 import ExtensionPlugin
from bazarr_plugin_sdk.post_processor.v1 import PostProcessorPlugin
from bazarr_plugin_sdk.subtitle_provider.v1 import SubtitleProviderPlugin
from bazarr_plugin_sdk.transcriber.v1 import TranscriberPlugin
from bazarr_plugin_sdk.translator.v1 import TranslatorPlugin
from bazarr_plugin_sdk.workflow.v1 import WorkflowPlugin


if os.environ.get("BAZARR_TEST_IMPORT_NOISE"):
    print("noise while importing")


class Echo(TranslatorPlugin):
    max_in_flight = 4

    def describe(self):
        return {"backend_types": ["echo"], "pid": os.getpid()}

    def validate(self, config):
        if "bad" in config:
            raise PluginError("invalid_config", "bad setting", field_errors={"bad": "no"})
        return {"normalized": True, **config}

    def migrate(self, from_version, settings, connections):
        return {"settings": {**settings, "v": from_version + 1}, "connections": connections}

    async def options(self, field, config, secrets, ctx=None):
        return [{"value": field, "secret_seen": secrets.get("key")}]

    async def test(self, config, secrets, ctx=None):
        return {"ok": True, "key": secrets.get("key")}

    async def translate(self, request, ctx):
        return {"lines": request.get("lines", []), "secret_seen": request.get("secrets", {}).get("key")}


class Spender(Echo):
    async def translate(self, request, ctx):
        ctx.progress(0, 2, "start")
        hold = await ctx.reserve(0.5, "m1")
        ctx.progress(1, 2, "sent")
        await ctx.usage(10, 0.4, "m1", [hold])
        await ctx.checkpoint({"batch": 1})
        ctx.progress(2, 2, "done")
        return {"hold": hold}


class Hanging(Echo):
    async def translate(self, request, ctx):
        try:
            await ctx.reserve(0.1, "m1")
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            # A forced cancel must not keep spending.
            try:
                await ctx.reserve(0.1, "m1")
            except PluginError:
                pass
            raise


class Interruptible(Echo):
    """Takes a second and a half, and stops at once when cancelled."""

    async def translate(self, request, ctx):
        for step in range(30):
            await asyncio.sleep(0.05)
            ctx.progress(step, 30)
        return {"done": True}


class WatchesEvent(Echo):
    async def translate(self, request, ctx):
        ctx.heartbeat()  # tells the test the request is running
        await ctx.cancelled.wait()
        await asyncio.sleep(0)
        return {"unreachable": False}


class Blocking(Echo):
    """A synchronous implementation: runs in a thread and polls the cancel flag."""

    def translate(self, request, ctx):
        for _ in range(int(request.get("steps", 500))):
            if ctx.is_cancelled:
                ctx.raise_if_cancelled()
            ctx.progress(0, 1)
            time.sleep(0.01)
        return {"done": True}


class ThreadHolds(Echo):
    def translate(self, request, ctx):
        hold = ctx.reserve_sync(1.0, "m")
        ctx.usage_sync(1, 1.0, "m", [hold])
        return {"hold": hold, "thread": threading.current_thread().name}


class Failing(Echo):
    async def translate(self, request, ctx):
        kind = request.get("kind")
        if kind == "rate":
            raise PluginError("rate_limited", "slow down", retry_after=12)
        if kind == "declined":
            raise PluginError("declined", "no", reason="language_unsupported")
        raise RuntimeError("boom with a secret value")


class BigResult(Echo):
    async def translate(self, request, ctx):
        return {"lines": ["x" * 1000] * int(request["count"])}


class BigShapes(Echo):
    """Results that are not objects and are too large to travel inline."""

    async def translate(self, request, ctx):
        if request["shape"] == "list":
            return ["line %d" % number * 5 for number in range(60000)]
        if request["shape"] == "text":
            return "x" * 700_000
        return {"value": "y" * 700_000, "other": 1}


class Shapes(Echo):
    """Result objects that look like the SDK's own wrappers, or really use its keys."""

    async def translate(self, request, ctx):
        shape = request["shape"]
        if shape == "value":
            return {"value": 1}
        if shape == "marker":
            return {"json_in_data": True, "x": 1}
        if shape == "both":
            return {"value": 1, "json_in_data": True}
        if shape == "empty":
            return {}
        if shape == "large_value":
            return {"value": "y" * 700_000}
        return {request["key"]: 1}


class LeaksOnCancel(Echo):
    """Leaves a task behind that raises the request's secret when it is cancelled, and logs it too."""

    async def translate(self, request, ctx):
        key = request["secrets"]["key"]
        if request.get("log"):
            logging.getLogger("tests.plugin").warning("using %s", key)

        async def background():
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                raise RuntimeError(f"bad key {key}") from None

        asyncio.get_running_loop().create_task(background())
        await asyncio.sleep(0.05)
        return {"ok": True}


class Surrogate(Echo):
    async def translate(self, request, ctx):
        ctx.progress(1, 2, "half \ud800 way")
        return {"ok": True}


class NotJson(Echo):
    async def translate(self, request, ctx):
        return {"bad": object()}


class Noisy(Echo):
    """Writes to stdout and fd 1 and reads stdin; none of it may touch the frames."""

    async def translate(self, request, ctx):
        print("hello from print")
        sys.stdout.write("raw write\n")
        os.write(1, b"native write to fd 1\n")
        sys.stderr.write("to stderr\n")
        try:
            got = sys.stdin.read()
        except Exception:  # pragma: no cover
            got = "error"
        return {"stdin": got, "ok": True}


class Slow(Echo):
    max_in_flight = 2

    async def translate(self, request, ctx):
        await asyncio.sleep(float(request.get("seconds", 0.3)))
        return {"slept": True}


class Leaky(Echo):
    async def translate(self, request, ctx):
        key = request["secrets"]["key"]
        if request["kind"] == "plugin":
            raise PluginError("auth_required", f"the key {key} was refused")
        raise RuntimeError(f"bad key {key}")


class Stubborn(Echo):
    """Sleeps in a thread and never looks at the cancel flag."""

    def translate(self, request, ctx):
        ctx.heartbeat()  # tells the test the request is running
        time.sleep(120)
        return {}


class Budgeted(Echo):
    async def test(self, config, secrets, ctx=None):
        return {"budget": ctx.budget}


class Broken:
    """Not a TranslatorPlugin."""


class Exploding(Echo):
    def __init__(self):
        raise RuntimeError("constructor failed")


# Whatever the stalling plugins below wait on; a test sets it when it is done.
RELEASE = threading.Event()
_KEPT = []


class Stalls(Echo):
    """A request that stalls in one step of ending or being cancelled, named by ``request["step"]``."""

    async def translate(self, request, ctx):
        step = request["step"]
        ctx.heartbeat()  # tells the test the request is running
        if step == "swallows_cancel":
            while True:
                try:
                    await asyncio.sleep(0.01)
                except asyncio.CancelledError:
                    pass
        if step == "blocks_the_loop":
            RELEASE.wait(120)
            return {}
        if step == "settle_after_cancel":
            try:
                await asyncio.sleep(120)
            finally:
                await ctx.usage(1, 0.1, "m", [])
        if step == "leftover_task":
            asyncio.get_running_loop().create_task(self._swallow())
        elif step == "open_generator":
            generator = self._generator(blocking=False)
            _KEPT.append(generator)
            await generator.__anext__()
        elif step == "blocking_generator":
            generator = self._generator(blocking=True)
            _KEPT.append(generator)
            await generator.__anext__()
        elif step == "stuck_executor":
            asyncio.get_running_loop().run_in_executor(None, RELEASE.wait, 120)
        elif step == "large_with_thread":
            asyncio.get_running_loop().run_in_executor(None, RELEASE.wait, 120)
            await asyncio.sleep(0.05)
            return {"lines": ["x" * 1000] * 1500}
        elif step == "to_thread":
            asyncio.get_running_loop().create_task(asyncio.to_thread(RELEASE.wait, 120))
        elif step == "all_three":
            asyncio.get_running_loop().create_task(self._swallow())
            generator = self._generator(blocking=False)
            _KEPT.append(generator)
            await generator.__anext__()
            asyncio.get_running_loop().run_in_executor(None, RELEASE.wait, 120)
        await asyncio.sleep(0.05)
        return {"ended": step}

    @staticmethod
    async def _swallow():
        while True:
            try:
                await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                pass

    @staticmethod
    async def _generator(blocking):
        try:
            yield 1
        finally:
            if blocking:
                RELEASE.wait(120)
            else:
                await asyncio.sleep(120)


class StallsSync(Echo):
    """A plain method that ignores its cancel."""

    started = []

    def translate(self, request, ctx):
        type(self).started.append(1)
        ctx.heartbeat()
        RELEASE.wait(120)
        return {}


class StepRaises(Echo):
    """A plugin whose worker has a first cleanup step that raises.

    Nothing a plugin can do makes a step raise on its own, so the step is replaced in the
    worker process that builds this class. Use it only in a process of its own.
    """

    def __init__(self):
        from bazarr_plugin_sdk import runner

        def _cancel_remaining_tasks(loop, grace):
            raise RuntimeError("the step broke")

        runner._cancel_remaining_tasks = _cancel_remaining_tasks


class SamplePostProcessor(PostProcessorPlugin):
    """Post-processor fixture supporting host calls, contributions, events, actions, and cancel."""

    def describe(self):
        return {"formats": ["srt", "ass", "ssa", "vtt"], "dry_run": True}

    def validate(self, config, ctx=None):
        if config.get("bad"):
            raise PluginError("invalid_config", "bad setting", field_errors={"bad": "invalid"})
        if config.get("envelope"):
            return {"valid": True, "errors": [], "contributions": self.contributions(config)}
        return {"normalized": True, **config}

    def migrate(self, from_version, settings, ctx=None):
        return {**settings, "migrated_from": from_version}

    def contributions(self, config, ctx=None):
        return {
            "subtitle_actions": [{"id": "upper", "label": "Uppercase"}],
            "events": [{"event": "subtitle_downloaded", "priority": 100}],
        }

    async def options(self, field, config, secrets, ctx=None):
        if field == "remote" and ctx is not None:
            return (await ctx.host_call("host.ai_transform.v1", {"op": "list_models"})).get("items", [])
        return [{"value": field, "secret_seen": secrets.get("token")}]

    async def test(self, config, secrets, ctx=None):
        return {"ok": True, "secret_seen": secrets.get("token")}

    async def process(self, request, ctx):
        if request.get("slow"):
            for step in range(40):
                await asyncio.sleep(0.05)
                ctx.progress(step, 40)
        if "host_call" in request:
            spec = request["host_call"]
            reply = await ctx.host_call(
                spec["name"],
                spec.get("params", {}),
                timeout=spec.get("timeout"),
                cancellable=spec.get("cancellable", True),
            )
            return {"content": request.get("content", ""), "reply": reply}
        text = str(request.get("content", ""))
        return {
            "content": text.upper(),
            "format": request.get("format", "srt"),
            "stats": {"chars": len(text)},
            "warnings": [],
            "secret_seen": request.get("secrets", {}).get("token"),
        }

    async def on_task(self, task_id, config, secrets, ctx=None):
        return {"ok": True, "task_id": task_id, "secret_seen": secrets.get("token")}

    async def on_event(self, event, config, secrets, ctx=None):
        return {"handled": True, "event": event.get("type"), "secret_seen": secrets.get("token")}

    async def on_webhook(self, request, config, ctx=None, **kwargs):
        return {
            "status": 202,
            "body": {"hook_id": request.get("hook_id")},
            "secret_in_kwargs": "secrets" in kwargs,
            "secret_in_request": isinstance(request, dict) and "secrets" in request,
        }

    async def run_action(self, action, config, secrets, ctx=None):
        return {"ok": True, "action": action, "secret_seen": secrets.get("token")}


class SyncPostProcessor(SamplePostProcessor):
    """Synchronous post-processor fixture exercising ``host_call_sync``."""

    observed_ack = None

    def process(self, request, ctx):
        if "host_call" in request:
            spec = request["host_call"]
            reply = ctx.host_call_sync(
                spec["name"],
                spec.get("params", {}),
                timeout=spec.get("timeout"),
                cancellable=spec.get("cancellable", True),
            )
            type(self).observed_ack = reply
            return {"content": request.get("content", ""), "reply": reply}
        return {"content": str(request.get("content", "")).lower(), "warnings": []}


class SampleWorkflow(WorkflowPlugin):
    """Workflow plugin fixture recording whether any call ever received secrets."""

    received_secrets: list[str] = []

    def _record(self, method, kwargs):
        if "secrets" in kwargs:
            type(self).received_secrets.append(method)

    def describe(self, **kwargs):
        self._record("describe", kwargs)
        return {"version": 1}

    def validate(self, config, ctx=None, **kwargs):
        self._record("validate", kwargs)
        if config.get("invalid"):
            return {"valid": False, "errors": ["invalid config"], "contributions": {}}
        return {"valid": True, "errors": [], "contributions": self.contributions(config)}

    def migrate(self, from_version, settings, ctx=None, **kwargs):
        self._record("migrate", kwargs)
        return {**settings, "migrated_from": from_version}

    def contributions(self, config, ctx=None, **kwargs):
        self._record("contributions", kwargs)
        return {
            "media_actions": [{"id": "wf-1", "label": "Repair"}],
            "tasks": [{"id": "sweep", "name": "Sweep", "schedule": {"type": "manual"}}],
            "events": [{"event": "subtitle_downloaded", "priority": 100}],
            "webhooks": [{"id": "hook", "enabled": True}],
            "selectable_options": {"fallback_workflow": [{"id": "wf-1", "label": "Repair"}]},
        }

    async def options(self, field, config, ctx=None, **kwargs):
        self._record("options", kwargs)
        return [{"value": field}]

    async def test(self, config, ctx=None, **kwargs):
        self._record("test", kwargs)
        return {"ok": True}

    async def match(self, request, ctx, **kwargs):
        self._record("match", kwargs)
        if isinstance(request, dict) and "secrets" in request:
            type(self).received_secrets.append("match.request")
        return {"candidates": [{"id": "wf-1", "name": "Repair"}]}

    async def run(self, request, ctx, **kwargs):
        self._record("run", kwargs)
        if isinstance(request, dict) and "secrets" in request:
            type(self).received_secrets.append("run.request")
        if request.get("slow"):
            for step in range(40):
                await asyncio.sleep(0.05)
                ctx.progress(step, 40)
        return {"ok": True, "workflow_id": request.get("workflow_id", "wf-1")}

    async def on_task(self, task_id, config, ctx, **kwargs):
        self._record("on_task", kwargs)
        return {"processed": 2, "task_id": task_id}

    async def on_event(self, event, config, ctx, **kwargs):
        self._record("on_event", kwargs)
        return {"handled": True, "event": event.get("type")}

    async def on_webhook(self, request, config, ctx, **kwargs):
        self._record("on_webhook", kwargs)
        if isinstance(request, dict) and "secrets" in request:
            type(self).received_secrets.append("on_webhook.request")
        return {"status": 202, "body": {"accepted": True}}

    async def run_action(self, action, config, ctx=None, **kwargs):
        self._record("run_action", kwargs)
        return {"ok": True, "action": action}


class SampleExtension(ExtensionPlugin):
    """Extension plugin fixture covering secrets boundaries and all lifecycle hooks."""

    def describe(self):
        return {"name": "sample-extension"}

    def validate(self, config, ctx=None, **kwargs):
        return {
            "valid": not config.get("invalid"),
            "errors": ["bad"] if config.get("invalid") else [],
            "contributions": self.contributions(config),
            "secret_in_kwargs": "secrets" in kwargs,
            "has_ctx": isinstance(ctx, PluginContext),
        }

    def migrate(self, from_version, settings, ctx=None, **kwargs):
        return {**settings, "migrated_from": from_version, "secret_in_kwargs": "secrets" in kwargs}

    def contributions(self, config, ctx=None, **kwargs):
        return {
            "subtitle_actions": [{"id": "ext-sub", "label": "Inspect"}],
            "media_actions": [{"id": "ext-media", "label": "Scan"}],
            "secret_in_kwargs": "secrets" in kwargs,
            "has_ctx": isinstance(ctx, PluginContext),
        }

    async def options(self, field, config, secrets, ctx=None):
        return [{"value": field, "secret_seen": secrets.get("api_key")}]

    async def test(self, config, secrets, ctx=None):
        return {"ok": True, "message": "Connected", "secret_seen": secrets.get("api_key")}

    async def run(self, request, ctx):
        if request.get("slow"):
            for step in range(40):
                await asyncio.sleep(0.05)
                ctx.progress(step, 40)
        return {
            "ok": True,
            "action_id": request.get("action_id"),
            "secret_seen": request.get("secrets", {}).get("api_key"),
        }

    async def on_task(self, task_id, config, secrets, ctx):
        return {"ok": True, "task_id": task_id, "secret_seen": secrets.get("api_key")}

    async def on_event(self, event, config, secrets, ctx):
        return {"handled": True, "event": event.get("type"), "secret_seen": secrets.get("api_key")}

    async def on_webhook(self, request, config, ctx, **kwargs):
        return {
            "status": 200,
            "body": {"received": request.get("path")},
            "secret_in_kwargs": "secrets" in kwargs,
            "secret_in_request": isinstance(request, dict) and "secrets" in request,
        }

    async def run_action(self, action, config, secrets, ctx=None):
        return {"ok": True, "action": action, "secret_seen": secrets.get("api_key")}


class SampleTranscriber(TranscriberPlugin):
    """Minimal transcriber fixture for verifying registration and handshake."""

    def describe(self):
        return {"languages": ["en"]}


class SampleSubtitleProvider(SubtitleProviderPlugin):
    """Schema-2 subtitle provider fixture implementing search and download without secrets."""

    def describe(self):
        return {"languages": ["en", "fr"], "video_types": ["episode", "movie"]}

    async def search(self, video, languages, config, ctx):
        if config.get("slow"):
            for step in range(40):
                await asyncio.sleep(0.05)
                ctx.progress(step, 40)
        results = []
        for lang in languages:
            code = lang.get("ietf") or lang.get("alpha2") or lang.get("alpha3") or "en"
            results.append(
                {
                    "id": f"sub-{code}",
                    "provider": "sample_provider",
                    "language": code,
                    "hearing_impaired": bool(lang.get("hi", False)),
                    "forced": bool(lang.get("forced", False)),
                    "release_info": str(video.get("title") or "unknown"),
                    "provider_payload": {"token": f"tok-{code}"},
                }
            )
        return results

    async def download(self, subtitle, config, ctx):
        return {"content": f"subtitle for {subtitle['id']}", "format": "srt"}


class SecretSubtitleProvider(SubtitleProviderPlugin):
    """Schema-2 subtitle provider fixture opting into secrets and candidate envelope output."""

    async def search(self, video, languages, config, ctx, *, secrets=None):
        first_lang = (
            dict(languages[0])
            if languages
            else {
                "alpha3": "eng",
                "alpha2": "en",
                "country_alpha2": None,
                "script": None,
                "basename": "en",
                "ietf": "en",
                "hi": False,
                "forced": False,
            }
        )
        return {
            "candidates": [
                {
                    "id": "s1",
                    "language": first_lang,
                    "has_key": bool((secrets or {}).get("api_key")),
                    "has_media_cap": ctx.has_capability("host.media.v1"),
                    "sdk_version": ctx.sdk_version,
                }
            ]
        }

    async def download(self, subtitle, config, ctx, *, secrets=None):
        return {"content_b64": "aGk=", "key_seen": (secrets or {}).get("api_key")}


class CapabilityProbeExtension(ExtensionPlugin):
    """Extension fixture exposing granted capabilities, sdk_version, lifecycle hooks, and media panel actions."""

    def describe(self):
        return {"name": "capability-probe"}

    async def run(self, request, ctx):
        return {
            "granted": sorted(ctx.granted_capabilities),
            "sdk_version": ctx.sdk_version,
            "has_media": ctx.has_capability("host.media.v1"),
            "has_events": ctx.has_capability("host.events.v1"),
            "has_custom": ctx.has_capability("host.custom.v1"),
        }

    async def run_action(self, action, config, secrets, ctx=None, *, target=None, params=None):
        return {
            "action": action,
            "config": config,
            "target": target,
            "params": params,
            "secret_seen": secrets.get("token"),
        }

    def on_install(self, ctx=None, **kwargs):
        return {"hook": "install", "has_ctx": isinstance(ctx, PluginContext), "secret_seen": "secrets" in kwargs}

    async def on_upgrade(self, from_version, ctx=None, **kwargs):
        return {
            "hook": "upgrade",
            "from_version": from_version,
            "has_ctx": isinstance(ctx, PluginContext),
            "secret_seen": "secrets" in kwargs,
        }

    def on_enable(self, ctx=None, **kwargs):
        return {"hook": "enable", "secret_seen": "secrets" in kwargs}

    async def on_disable(self, ctx=None, **kwargs):
        return {"hook": "disable", "secret_seen": "secrets" in kwargs}

    def on_uninstall(self):
        return {"hook": "uninstall"}


class PricingTranslator(Echo):
    """Translator fixture implementing optional resolve_model_pricing without secrets."""

    async def resolve_model_pricing(
        self,
        backend_type,
        model,
        settings,
        default_price_input_per_million=0.0,
        default_price_output_per_million=0.0,
        ctx=None,
        **kwargs,
    ):
        if model == "unknown":
            return None
        if backend_type == "local" and settings.get("preset") == "ollama":
            return {
                "price_input_per_million": float(default_price_input_per_million),
                "price_output_per_million": float(default_price_output_per_million),
                "has_ctx": isinstance(ctx, PluginContext),
                "secret_seen": "secrets" in kwargs,
            }
        return {
            "price_input_per_million": 1.25,
            "price_output_per_million": 5.0,
            "has_ctx": isinstance(ctx, PluginContext),
            "secret_seen": "secrets" in kwargs,
        }


class MinimalPricingTranslator(Echo):
    """Translator fixture declaring only the three required resolve_model_pricing params."""

    def resolve_model_pricing(self, backend_type, model, settings):
        return {"price_input_per_million": 0.5, "price_output_per_million": 1.5, "model": f"{backend_type}:{model}"}
