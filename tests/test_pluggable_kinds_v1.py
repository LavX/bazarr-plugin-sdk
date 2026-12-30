"""Contract, conformance, and manifest tests for sync_engine, ocr_engine, notifier, and media_source v1."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from bazarr_plugin_sdk import PluginContext
from bazarr_plugin_sdk.kinds import get_kind
from bazarr_plugin_sdk.manifest_schema import (
    MEDIA_SOURCE,
    NOTIFIER,
    OCR_ENGINE,
    SYNC_ENGINE,
    validate_manifest,
)
from bazarr_plugin_sdk.media_source import v1 as media_source_v1
from bazarr_plugin_sdk.media_source.v1 import MediaSourcePlugin
from bazarr_plugin_sdk.notifier import v1 as notifier_v1
from bazarr_plugin_sdk.notifier.v1 import NotifierPlugin
from bazarr_plugin_sdk.ocr_engine import v1 as ocr_engine_v1
from bazarr_plugin_sdk.ocr_engine.v1 import OcrEnginePlugin
from bazarr_plugin_sdk.sync_engine import v1 as sync_engine_v1
from bazarr_plugin_sdk.sync_engine.v1 import SyncEnginePlugin
from bazarr_plugin_sdk.testing import (
    ConformanceError,
    LoopbackHost,
    run_media_source_conformance,
    run_notifier_conformance,
    run_ocr_engine_conformance,
    run_sync_engine_conformance,
)


class SampleSyncEngine(SyncEnginePlugin):
    def describe(self) -> dict[str, Any]:
        return {"formats": ["srt", "ass"], "modes": ["offset", "audio"]}

    async def test(self, config: dict[str, Any], secrets: dict[str, Any], ctx: PluginContext | None = None) -> dict[str, Any]:
        return {"ok": True, "has_secret": bool(secrets.get("token"))}

    async def sync(self, request: dict[str, Any], ctx: PluginContext) -> dict[str, Any]:
        if request.get("slow"):
            ctx.progress(1, 10, "aligning")
            await asyncio.sleep(0.25)
        return {
            "content": str(request.get("content", "")),
            "format": request.get("format", "srt"),
            "offset_ms": int(request.get("offset_ms", 250)),
            "warnings": [],
            "secret_seen": bool((request.get("secrets") or {}).get("token")),
        }

    async def run_action(
        self,
        action: str,
        config: dict[str, Any],
        secrets: dict[str, Any],
        ctx: PluginContext | None = None,
        *,
        target: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {"ok": True, "action": action, "target": target, "params": params or {}}


class SampleOcrEngine(OcrEnginePlugin):
    def describe(self) -> dict[str, Any]:
        return {"formats": ["pgs", "vobsub"], "languages": ["en", "hu"]}

    async def test(self, config: dict[str, Any], secrets: dict[str, Any], ctx: PluginContext | None = None) -> dict[str, Any]:
        return {"ok": True}

    async def recognize(self, request: dict[str, Any], ctx: PluginContext) -> dict[str, Any]:
        if request.get("slow"):
            ctx.progress(1, 10, "ocr")
            await asyncio.sleep(0.25)
        return {
            "content": "1\n00:00:01,000 --> 00:00:02,000\nHello\n",
            "format": "srt",
            "language": request.get("language", "en"),
            "warnings": [],
        }

    async def run_action(
        self,
        action: str,
        config: dict[str, Any],
        secrets: dict[str, Any],
        ctx: PluginContext | None = None,
        *,
        target: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {"ok": True, "action": action}


class SampleNotifier(NotifierPlugin):
    def describe(self) -> dict[str, Any]:
        return {"events": ["subtitle.downloaded", "subtitle.translated"], "supports_rich": True}

    async def test(self, config: dict[str, Any], secrets: dict[str, Any], ctx: PluginContext | None = None) -> dict[str, Any]:
        return {"ok": True}

    async def send(self, request: dict[str, Any], ctx: PluginContext) -> dict[str, Any]:
        if request.get("slow"):
            ctx.progress(1, 10, "sending")
            await asyncio.sleep(0.25)
        return {
            "ok": True,
            "delivered_to": request.get("config", {}).get("endpoint", "webhook"),
            "secret_seen": bool((request.get("secrets") or {}).get("webhook_secret")),
        }

    async def run_action(
        self,
        action: str,
        config: dict[str, Any],
        secrets: dict[str, Any],
        ctx: PluginContext | None = None,
        *,
        target: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {"ok": True, "action": action}


class SampleMediaSource(MediaSourcePlugin):
    def describe(self) -> dict[str, Any]:
        return {"media_types": ["movie", "episode"], "supports_cursor": True}

    async def test(self, config: dict[str, Any], secrets: dict[str, Any], ctx: PluginContext | None = None) -> dict[str, Any]:
        return {"ok": True}

    async def list_items(self, request: dict[str, Any], ctx: PluginContext) -> dict[str, Any]:
        if request.get("slow"):
            ctx.progress(1, 10, "scanning")
            await asyncio.sleep(0.25)
        return {
            "items": [
                {
                    "external_id": "item-1",
                    "media_type": "movie",
                    "title": "Sample Film",
                    "path": "/media/Sample.mkv",
                }
            ],
            "cursor": None,
        }

    async def run_action(
        self,
        action: str,
        config: dict[str, Any],
        secrets: dict[str, Any],
        ctx: PluginContext | None = None,
        *,
        target: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {"ok": True, "action": action}


def _manifest_for(kind: str, kind_api: str, plugin_id: str, entry_class: str) -> dict[str, Any]:
    return {
        "schema_version": 2,
        "id": plugin_id,
        "kind": kind,
        "kind_api": kind_api,
        "name": f"Sample {kind}",
        "version": "1.0.0",
        "min_host_version": "2.9.0",
        "min_sdk_version": "0.4.0",
        "entry_module": plugin_id,
        "entry_class": entry_class,
        "files": {f"{plugin_id}.py": "0" * 64},
        "bundle_sha256": "0" * 64,
        "permissions": ["network"],
    }


def test_new_kind_specs_and_manifests() -> None:
    cases = [
        (SYNC_ENGINE, "bazarr.sync_engine.v1", sync_engine_v1, "sample_sync", "SampleSyncEngine"),
        (OCR_ENGINE, "bazarr.ocr_engine.v1", ocr_engine_v1, "sample_ocr", "SampleOcrEngine"),
        (NOTIFIER, "bazarr.notifier.v1", notifier_v1, "sample_notifier", "SampleNotifier"),
        (MEDIA_SOURCE, "bazarr.media_source.v1", media_source_v1, "sample_source", "SampleMediaSource"),
    ]
    for kind, kind_api, module, plugin_id, entry_class in cases:
        assert get_kind(kind_api) is module.SPEC
        assert module.SPEC.wire_kind == kind
        validated = validate_manifest(_manifest_for(kind, kind_api, plugin_id, entry_class))
        assert validated.kind == kind
        assert validated.kind_api == kind_api


def test_sync_engine_conformance_and_secrets() -> None:
    passed = run_sync_engine_conformance(
        SampleSyncEngine,
        samples={
            "sync": {
                "args": {"request": {"content": "hello", "format": "srt", "slow": True}},
                "secrets": {"token": "sync-secret-token"},
            },
            "test": {"args": {"config": {}}, "secrets": {"token": "sync-secret-token"}},
        },
    )
    assert "cancel" in passed

    with LoopbackHost(SampleSyncEngine, kind="sync_engine") as host:
        host.wait_ready(5.0)
        resp = host.request(
            "sync",
            {"request": {"content": "hi", "offset_ms": 120}},
            secrets={"token": "top-secret"},
            wait=5.0,
        )
        assert resp.ok
        assert resp.value["offset_ms"] == 120
        assert resp.value["secret_seen"] is True


def test_ocr_engine_conformance() -> None:
    passed = run_ocr_engine_conformance(
        SampleOcrEngine,
        samples={
            "recognize": {"args": {"request": {"language": "en", "slow": True}}},
            "test": {"args": {"config": {}}},
        },
    )
    assert "cancel" in passed


def test_notifier_conformance_and_bad_result_rejection() -> None:
    passed = run_notifier_conformance(
        SampleNotifier,
        samples={
            "send": {
                "args": {"request": {"config": {"endpoint": "https://example.invalid"}, "slow": True}},
                "secrets": {"webhook_secret": "webhook-secret-token"},
            },
            "test": {"args": {"config": {}}},
        },
    )
    assert "cancel" in passed

    class BadNotifier(SampleNotifier):
        async def send(self, request: dict[str, Any], ctx: PluginContext) -> dict[str, Any]:
            return {"ok": "yes"}

    with pytest.raises(ConformanceError, match="ok flag"):
        run_notifier_conformance(BadNotifier, samples={"send": {"args": {"request": {}}}})


def test_media_source_conformance_and_bad_result_rejection() -> None:
    passed = run_media_source_conformance(
        SampleMediaSource,
        samples={
            "list_items": {"args": {"request": {"slow": True}}},
            "test": {"args": {"config": {}}},
        },
    )
    assert "cancel" in passed

    class BadMediaSource(SampleMediaSource):
        async def list_items(self, request: dict[str, Any], ctx: PluginContext) -> dict[str, Any]:
            return {"items": "not-a-list"}

    with pytest.raises(ConformanceError, match="items list"):
        run_media_source_conformance(BadMediaSource, samples={"list_items": {"args": {"request": {}}}})
