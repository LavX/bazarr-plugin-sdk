"""Tests for manifest_schema, draft 2020-12 JSON Schema, CLI, and UI bridge."""

from __future__ import annotations

import ast
import base64
import hashlib
import http.server
import importlib.resources
import importlib.util
import io
import json
import os
import re
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.response
import zipfile
from email.message import Message
from email.parser import BytesParser
from email.policy import default as email_default_policy
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, quote_plus, urljoin, urlsplit

import pytest

from bazarr_plugin_sdk import cli, manifest_schema
from bazarr_plugin_sdk.manifest_schema import (
    ARCHIVE_FORMATS,
    JSON_SCHEMA_DRAFT,
    KNOWN_KINDS,
    KNOWN_KIND_APIS,
    LEGACY_PROVIDER_HUB_API,
    LOCAL_COMMIT_PLACEHOLDER,
    LOGIN_FLOWS,
    LOGIN_KEYS,
    PERMISSIONS,
    PLATFORMS,
    RUNTIME_COMBINATIONS,
    RESERVED_OPTION_SLOTS,
    SETTING_TYPES,
    UI_ICON_ALLOWLIST,
    UI_KEYS,
    UI_MAX_PAGES,
    UI_MAX_WIDGETS,
    UI_MEDIA_PANEL_KEYS,
    UI_MEDIA_TYPES,
    UI_PAGE_KEYS,
    UI_SETTINGS_PANEL_KEYS,
    UI_SLOT_ID_RE,
    UI_SLOT_LABEL_MAX,
    UI_WIDGET_HEIGHT_DEFAULT,
    UI_WIDGET_HEIGHT_MAX,
    UI_WIDGET_HEIGHT_MIN,
    UI_WIDGET_KEYS,
    UI_WIDGET_SIZES,
    ManifestValidationError,
    bundle_sha256,
    bundle_sha256_bytes,
    file_sha256,
    generate_plugin_json_schema,
    load_plugin_json_schema,
    parse_wheel_filename,
    read_manifest,
    refresh_manifest_hashes,
    validate_manifest,
    validate_manifest_dir,
    validate_plugin_manifest,
    validate_provider_manifest,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_PLUGIN_DIR = Path(
    os.environ.get(
        "BAZARR_PLUGIN_CATALOG_WORKFLOW",
        str(
            Path.home()
            / "Documents"
            / "bazarr_plugin_catalog"
            / ".worktrees"
            / "ai-repair-and-workflow"
            / "plugins"
            / "workflow"
        ),
    )
)
PLUGIN_CATALOG_DIR = WORKFLOW_PLUGIN_DIR.parent
WORKFLOW_PROVIDER_DIR = Path(
    os.environ.get(
        "BAZARR_PROVIDER_CATALOG_WORKFLOW",
        str(
            Path.home()
            / "Documents"
            / "bazarr_catalog"
            / ".worktrees"
            / "workflow-provider"
            / "providers"
            / "workflow_provider"
        ),
    )
)
HOST_PLUGIN_MANIFEST_PY = Path(
    os.environ.get(
        "BAZARR_HOST_PLUGIN_MANIFEST",
        str(
            Path.home() / "bazarr" / ".worktrees" / "workflow-hooks" / "bazarr" / "provider_hub" / "plugin_manifest.py"
        ),
    )
)
NODE_BIN = shutil.which("node") or (
    str(Path.home() / ".nvm" / "versions" / "node" / "v24.20.0" / "bin" / "node")
    if (Path.home() / ".nvm" / "versions" / "node" / "v24.20.0" / "bin" / "node").is_file()
    else None
)


def _ui_bridge_path() -> Path:
    src_path = REPO_ROOT / "src" / "bazarr_plugin_sdk" / "ui" / "bazarr-ui-bridge.v1.js"
    if src_path.is_file():
        return src_path
    ref = importlib.resources.files("bazarr_plugin_sdk").joinpath("ui").joinpath("bazarr-ui-bridge.v1.js")
    return Path(str(ref))


def _minimal_plugin(kind: str = "extension", **overrides: Any) -> dict[str, Any]:
    digest = "a" * 64
    manifest: dict[str, Any] = {
        "$schema": "https://raw.githubusercontent.com/LavX/bazarr-plugin-sdk/main/schemas/plugin.schema.json",
        "schema_version": 2,
        "id": f"sample_{kind}"[:64],
        "kind": kind,
        "kind_api": KNOWN_KIND_APIS[kind],
        "name": f"Sample {kind}",
        "version": "0.1.0",
        "min_host_version": "2.8.3",
        "min_sdk_version": "0.3.0",
        "files": {f"sample_{kind}.py": digest},
        "bundle_sha256": digest,
        "entry_module": f"sample_{kind}",
        "entry_class": "SamplePlugin",
        "dependencies": {"requirements": []},
    }
    if kind == "service":
        manifest.pop("entry_module")
        manifest.pop("entry_class")
        manifest["permissions"] = ["docker", "network"]
        manifest["platforms"] = ["linux-x86_64"]
        manifest["runtime"] = {
            "artifact": "oci",
            "process": "daemon",
            "image": "ghcr.io/example/svc",
            "index_digest": f"sha256:{'b' * 64}",
        }
        manifest["files"] = {"README.md": digest}
        manifest["service_spec"] = {
            "port": 8080,
            "health_path": "/health",
            "gpu_profile": "none",
            "route_profile": "ai_harness",
        }
    elif kind == "subtitle_provider":
        manifest["config_schema"] = {"type": "object", "properties": {}, "required": []}
        manifest["secret_fields"] = []
        manifest["supported_media"] = ["movie", "episode"]
        manifest["languages"] = ["eng"]
    manifest.update(overrides)
    return manifest


def _minimal_provider(tmp_path: Path | None = None, **overrides: Any) -> dict[str, Any]:
    content = b"class DemoProvider:\n    pass\n"
    fhash = hashlib.sha256(content).hexdigest()
    bhash = bundle_sha256_bytes({"demo.py": content})
    if tmp_path is not None:
        (tmp_path / "demo.py").write_bytes(content)
    manifest: dict[str, Any] = {
        "schema_version": 1,
        "provider_id": "demo_provider",
        "name": "Demo Provider",
        "version": "1.0.0",
        "api_version": LEGACY_PROVIDER_HUB_API,
        "entry_module": "demo",
        "entry_class": "DemoProvider",
        "config_schema": {"type": "object", "properties": {"token": {"type": "string"}}, "required": []},
        "secret_fields": ["token"],
        "supported_media": ["movie", "episode"],
        "languages": ["eng"],
        "files": {"demo.py": fhash},
        "bundle_sha256": bhash,
        "dependencies": {"requirements": []},
    }
    manifest.update(overrides)
    return manifest


def _parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, tuple[str, bytes]]]:
    header = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
    msg = BytesParser(policy=email_default_policy).parsebytes(header + body)
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, bytes]] = {}
    assert msg.is_multipart()
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        assert isinstance(name, str)
        if filename is not None:
            files[name] = (filename, payload)
        else:
            fields[name] = payload.decode("utf-8")
    return fields, files


class _MockBazarrState:
    def __init__(self, api_key: str, *, fail_job: bool = False, fail_consent_status: int | None = None) -> None:
        self.api_key = api_key
        self.fail_job = fail_job
        self.fail_consent_status = fail_consent_status
        self.fail_consent_body: dict[str, Any] | None = None
        self.fail_install_status: int | None = None
        self.fail_install_body: dict[str, Any] | None = None
        self.redirect_status: int | None = None
        self.redirect_location: str | None = None
        self.redirect_path: str | None = None
        self.on_install_post: Any = None
        self.consent_calls: list[dict[str, Any]] = []
        self.install_calls: list[dict[str, Any]] = []
        self.job_polls: list[dict[str, Any]] = []
        self.next_job_id = 100
        self.job_poll_counts: dict[int, int] = {}
        self.last_digest = f"sha256:{'c' * 64}"
        self.permissions = [{"name": "data_dir", "mark": "enforced"}]
        self.external_requirements = ["host.media.v1", "host.events.v1"]


def _start_mock_bazarr(state: _MockBazarrState) -> tuple[socketserver.TCPServer, threading.Thread, str]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, status: int, payload: Any) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _check_auth(self) -> bool:
            if self.headers.get("X-API-KEY") != state.api_key:
                # Echo the key back in an error body to verify the CLI redacts it.
                self._send_json(401, {"error": f"bad key {self.headers.get('X-API-KEY')}"})
                return False
            return True

        def _maybe_redirect(self, path: str) -> bool:
            if state.redirect_status is None or state.redirect_location is None:
                return False
            if state.redirect_path is not None and state.redirect_path != path:
                return False
            self.send_response(state.redirect_status)
            self.send_header("Location", state.redirect_location)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return True

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            if self._maybe_redirect(path):
                return
            if not self._check_auth():
                return
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length)
            ctype = self.headers.get("Content-Type") or ""
            fields, files = _parse_multipart(ctype, body)

            if path == "/api/plugins/installations/local/consent":
                if state.fail_consent_status is not None:
                    payload = state.fail_consent_body or {"error": f"failed {state.api_key}"}
                    self._send_json(state.fail_consent_status, payload)
                    return
                state.consent_calls.append({"fields": fields, "files": files, "api_key": self.headers.get("X-API-KEY")})
                pkg_bytes = files["package"][1]
                digest = "sha256:" + hashlib.sha256(pkg_bytes).hexdigest()
                state.last_digest = digest
                self._send_json(
                    200,
                    {
                        "plugin": {"id": "demo_ext", "name": "Demo Ext", "version": "0.1.0", "kind": "extension"},
                        "permissions": state.permissions,
                        "external_requirements": state.external_requirements,
                        "destinations": [],
                        "digest": digest,
                    },
                )
                return

            if path == "/api/plugins/installations/local":
                state.install_calls.append({"fields": fields, "files": files})
                if callable(state.on_install_post):
                    state.on_install_post()
                if state.fail_install_status is not None:
                    payload = state.fail_install_body or {"error": f"install failed {state.api_key}"}
                    self._send_json(state.fail_install_status, payload)
                    return
                if fields.get("consent") != state.last_digest:
                    self._send_json(409, {"error": "consent changed"})
                    return
                state.next_job_id += 1
                jid = state.next_job_id
                state.job_poll_counts[jid] = 0
                self._send_json(202, {"job_id": jid})
                return

            self._send_json(404, {"error": "not found"})

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            if self._maybe_redirect(parsed.path):
                return
            if not self._check_auth():
                return
            if parsed.path == "/api/system/jobs":
                qs = parse_qs(parsed.query)
                jid = int(qs["id"][0])
                count = state.job_poll_counts.get(jid, 0) + 1
                state.job_poll_counts[jid] = count
                if count == 1:
                    status = "pending"
                elif count == 2:
                    status = "running"
                else:
                    status = "failed" if state.fail_job else "completed"
                job = {
                    "job_id": jid,
                    "status": status,
                    "error": {"message": f"boom {state.api_key}"} if status == "failed" else None,
                }
                state.job_polls.append(job)
                self._send_json(200, {"data": [job]})
                return
            self._send_json(404, {"error": "not found"})

    class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = ThreadingServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{port}"


# --------------------------------------------------------------------------- hashing and schema tests


def test_bundle_sha256_formula_matches_spec(tmp_path: Path) -> None:
    (tmp_path / "b.py").write_bytes(b"beta\n")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.txt").write_bytes(b"alpha")
    manifest = {
        "files": {
            "b.py": file_sha256(tmp_path / "b.py"),
            "sub/a.txt": file_sha256(tmp_path / "sub" / "a.txt"),
        }
    }
    expected = hashlib.sha256(b"\x00".join([b"b.py", b"5", b"beta\n", b"sub/a.txt", b"5", b"alpha", b""])).hexdigest()
    assert bundle_sha256(manifest, tmp_path) == expected
    assert bundle_sha256_bytes({"sub/a.txt": b"alpha", "b.py": b"beta\n"}) == expected


@pytest.mark.skipif(not WORKFLOW_PLUGIN_DIR.is_dir(), reason="plugin catalog checkout not present")
def test_bundle_sha256_matches_workflow_plugin_and_all_catalog_plugins() -> None:
    wf_manifest = read_manifest(WORKFLOW_PLUGIN_DIR / "plugin.json")
    assert bundle_sha256(wf_manifest, WORKFLOW_PLUGIN_DIR) == wf_manifest["bundle_sha256"]

    for plugin_dir in sorted(PLUGIN_CATALOG_DIR.iterdir()):
        if not plugin_dir.is_dir():
            continue
        validated = validate_manifest_dir(plugin_dir, allow_local_source=False)
        raw = read_manifest(plugin_dir / "plugin.json")
        assert bundle_sha256(raw, plugin_dir) == raw["bundle_sha256"]
        assert validated.bundle_sha256 == raw["bundle_sha256"]


@pytest.mark.skipif(not WORKFLOW_PROVIDER_DIR.is_dir(), reason="provider catalog checkout not present")
def test_bundle_sha256_matches_workflow_provider() -> None:
    raw = read_manifest(WORKFLOW_PROVIDER_DIR / "provider.json")
    assert bundle_sha256(raw, WORKFLOW_PROVIDER_DIR) == raw["bundle_sha256"]
    validated = validate_manifest_dir(WORKFLOW_PROVIDER_DIR, allow_local_source=False)
    assert validated.schema_version == 1
    assert validated.plugin_id == "workflow_provider"


@pytest.mark.parametrize("kind", KNOWN_KINDS)
def test_validate_all_seven_kinds(kind: str) -> None:
    manifest = _minimal_plugin(kind)
    validated = validate_plugin_manifest(manifest)
    assert validated.kind == kind
    assert validated.kind_api == KNOWN_KIND_APIS[kind]
    assert validated.min_sdk_version == "0.3.0"
    assert validated.min_host_version == "2.8.3"


def test_validate_plugin_manifest_optional_fields_and_errors() -> None:
    with pytest.raises(ManifestValidationError, match=r"\$schema"):
        validate_plugin_manifest(_minimal_plugin(**{"$schema": ""}))
    with pytest.raises(ManifestValidationError, match=r"\$schema"):
        validate_plugin_manifest(_minimal_plugin(**{"$schema": "https://example.com/" + "a" * 2040}))
    with pytest.raises(ManifestValidationError, match=r"\$schema"):
        validate_plugin_manifest(_minimal_plugin(**{"$schema": "https://example.com/a\nb"}))
    with pytest.raises(ManifestValidationError, match="min_sdk_version"):
        validate_plugin_manifest(_minimal_plugin(min_sdk_version="not-a-semver"))
    with pytest.raises(ManifestValidationError, match="min_host_version"):
        validate_plugin_manifest(_minimal_plugin(min_host_version="2.8"))
    with pytest.raises(ManifestValidationError, match="does not belong"):
        validate_plugin_manifest(_minimal_plugin(kind="extension", kind_api="bazarr.workflow.v1"))
    with pytest.raises(ManifestValidationError, match="cannot provide a host capability"):
        validate_plugin_manifest(_minimal_plugin(provides=["host.fake.v1"]))
    with pytest.raises(ManifestValidationError, match="cannot extend itself"):
        validate_plugin_manifest(
            _minimal_plugin(
                id="self_ext",
                entry_module="self_ext",
                files={"self_ext.py": "a" * 64},
                extends={"id": "self_ext", "capability": "foo.v1"},
            )
        )
    with pytest.raises(ManifestValidationError, match="interactive_login"):
        validate_plugin_manifest(
            _minimal_plugin(login={"argv": ["login"], "flow": "device_code", "paths": ["token.json"]})
        )
    with pytest.raises(ManifestValidationError, match="docker"):
        validate_plugin_manifest(_minimal_plugin("service", permissions=["network"]))
    with pytest.raises(ManifestValidationError, match="binaries"):
        validate_plugin_manifest(
            _minimal_plugin(
                platforms=["linux-x86_64"],
                permissions=[],
                runtime={
                    "artifact": "archive",
                    "process": "daemon",
                    "archives": {
                        "linux-x86_64": {
                            "url": "https://example.com/bin.tar.gz",
                            "sha256": "a" * 64,
                            "size": 100,
                            "format": "tar.gz",
                            "entrypoint": "bin/run",
                        }
                    },
                },
            )
        )
    with pytest.raises(ManifestValidationError, match="config_schema, not settings"):
        validate_plugin_manifest(_minimal_plugin("subtitle_provider", settings_version=1, settings={"fields": []}))


def test_subtitle_provider_secret_fields_requires_config_schema() -> None:
    missing = _minimal_plugin("subtitle_provider", secret_fields=["api_key"])
    missing.pop("config_schema", None)
    with pytest.raises(ManifestValidationError, match="config_schema"):
        validate_plugin_manifest(missing)

    null_schema = _minimal_plugin("subtitle_provider", config_schema=None, secret_fields=["api_key"])
    with pytest.raises(ManifestValidationError, match="config_schema"):
        validate_plugin_manifest(null_schema)

    empty_secrets = _minimal_plugin("subtitle_provider", secret_fields=[])
    empty_secrets.pop("config_schema", None)
    assert validate_plugin_manifest(empty_secrets).kind == "subtitle_provider"


def test_requires_option_slot_and_requires_provides(tmp_path: Path) -> None:
    plugin = validate_plugin_manifest(
        _minimal_plugin(requires_option_slot="fallback_workflow", requires_provides=["workflow.v1"])
    )
    assert plugin.requires_option_slot == "fallback_workflow"
    assert plugin.requires_provides == ("workflow.v1",)

    prov = validate_provider_manifest(
        _minimal_provider(tmp_path, requires_option_slot="fallback_workflow", requires_provides=["workflow.v1"])
    )
    assert prov.requires_option_slot == "fallback_workflow"
    assert prov.requires_provides == ("workflow.v1",)

    for bad_slot in ("constructor", "__proto__", "prototype", "", "BadSlot", "has space", "a.b", "fallback_workflow "):
        with pytest.raises(ManifestValidationError, match="requires_option_slot"):
            validate_plugin_manifest(_minimal_plugin(requires_option_slot=bad_slot))
        with pytest.raises(ManifestValidationError, match="requires_option_slot"):
            validate_provider_manifest(_minimal_provider(tmp_path, requires_option_slot=bad_slot))

    for bad_reqs in ([""], ["not_versioned"], ["workflow.v1", "workflow.v1"], ["host.plugins.v1"]):
        with pytest.raises(ManifestValidationError, match="requires_provides"):
            validate_plugin_manifest(_minimal_plugin(requires_provides=bad_reqs))
        with pytest.raises(ManifestValidationError, match="requires_provides"):
            validate_provider_manifest(_minimal_provider(tmp_path, requires_provides=bad_reqs))


def test_validate_ui_block_rules() -> None:
    d = "a" * 64
    valid = _minimal_plugin(
        files={"sample_extension.py": d, "ui/index.html": d, "ui/settings.html": d},
        ui={
            "entry": "ui/index.html",
            "settings_panel": {"entry": "ui/settings.html", "label": "Settings", "full_bleed": True},
            "media_panel": {"label": "Media", "icon": "puzzle", "media_types": ["movie", "series"]},
        },
    )
    parsed = validate_plugin_manifest(valid)
    assert parsed.ui is not None
    assert parsed.ui["settings_panel"]["full_bleed"] is True
    assert parsed.ui["media_panel"]["media_types"] == ["movie", "series"]

    with pytest.raises(ManifestValidationError, match="ui/"):
        validate_plugin_manifest(_minimal_plugin(ui={"entry": "index.html"}))
    with pytest.raises(ManifestValidationError, match=r"\.html"):
        validate_plugin_manifest(
            _minimal_plugin(files={"sample_extension.py": d, "ui/app.js": d}, ui={"entry": "ui/app.js"})
        )
    with pytest.raises(ManifestValidationError, match="declared in files"):
        validate_plugin_manifest(_minimal_plugin(ui={"entry": "ui/missing.html"}))
    all_supported = _minimal_plugin(
        files={"sample_extension.py": d, "ui/index.html": d},
        ui={
            "entry": "ui/index.html",
            "media_panel": {
                "label": "All",
                "icon": "custom-legacy_icon",
                "media_types": ["movie", "series", "episode", "source", "sports", "sports_event"],
            },
        },
    )
    assert validate_plugin_manifest(all_supported).ui is not None
    for unsupported in ("podcast", "source_group"):
        with pytest.raises(ManifestValidationError, match="unsupported types"):
            validate_plugin_manifest(
                _minimal_plugin(
                    files={"sample_extension.py": d, "ui/index.html": d},
                    ui={"entry": "ui/index.html", "media_panel": {"label": "Bad", "media_types": [unsupported]}},
                )
            )


def test_validate_ui_pages_widgets_and_optional_entry() -> None:
    d = "a" * 64
    files = {
        "sample_extension.py": d,
        "ui/index.html": d,
        "ui/settings.html": d,
        "ui/page.html": d,
        "ui/widget.html": d,
    }

    # Valid pages + widgets with defaults, explicit options, shared entry, and same id across pages/widgets.
    full = _minimal_plugin(
        files=files,
        ui={
            "entry": "ui/index.html",
            "pages": [
                {"id": "overview", "label": "  Overview  "},
                {
                    "id": "logs",
                    "label": "L" * UI_SLOT_LABEL_MAX,
                    "entry": "ui/page.html",
                    "icon": "activity",
                    "full_bleed": True,
                },
            ],
            "widgets": [
                {"id": "overview", "label": "Summary"},
                {
                    "id": "metrics",
                    "label": "Metrics",
                    "entry": "ui/index.html",
                    "size": "full",
                    "height": UI_WIDGET_HEIGHT_MAX,
                },
            ],
        },
    )
    parsed = validate_plugin_manifest(full)
    assert parsed.ui is not None
    assert parsed.ui["pages"][0] == {
        "id": "overview",
        "label": "Overview",
        "entry": "ui/index.html",
        "icon": "puzzle",
        "full_bleed": False,
    }
    assert parsed.ui["pages"][1]["icon"] == "activity"
    assert parsed.ui["pages"][1]["full_bleed"] is True
    assert parsed.ui["widgets"][0] == {
        "id": "overview",
        "label": "Summary",
        "entry": "ui/index.html",
        "size": "half",
        "height": UI_WIDGET_HEIGHT_DEFAULT,
    }
    assert parsed.ui["widgets"][1]["size"] == "full"
    assert parsed.ui["widgets"][1]["height"] == UI_WIDGET_HEIGHT_MAX

    # Optional top-level ui.entry when every declared slot provides its own entry.
    for ui_block in (
        {"settings_panel": {"entry": "ui/settings.html", "label": "Settings"}},
        {"pages": [{"id": "p1", "label": "Page 1", "entry": "ui/page.html"}]},
        {"widgets": [{"id": "w1", "label": "Widget 1", "entry": "ui/widget.html", "height": UI_WIDGET_HEIGHT_MIN}]},
        {
            "settings_panel": {"entry": "ui/settings.html"},
            "pages": [{"id": "p1", "label": "Page 1", "entry": "ui/page.html"}],
            "widgets": [{"id": "w1", "label": "Widget 1", "entry": "ui/widget.html"}],
        },
    ):
        assert validate_plugin_manifest(_minimal_plugin(files=files, ui=ui_block)).ui is not None

    invalid_ui_cases: list[tuple[dict[str, Any], str]] = [
        ({}, "ui.entry is required"),
        ({"media_panel": {"label": "M", "media_types": ["movie"]}}, "ui.entry is required"),
        ({"settings_panel": {"label": "S"}}, "ui.entry is omitted"),
        ({"pages": [{"id": "p1", "label": "P"}]}, "ui.entry is omitted"),
        (
            {"pages": [{"id": "p1", "label": "P1", "entry": "ui/page.html"}, {"id": "p2", "label": "P2"}]},
            "ui.entry is omitted",
        ),
        ({"widgets": [{"id": "w1", "label": "W"}]}, "ui.entry is omitted"),
        ({"pages": []}, "1 to 2"),
        ({"widgets": []}, "1 to 2"),
        (
            {
                "entry": "ui/index.html",
                "pages": [{"id": f"p{i}", "label": f"P{i}"} for i in range(UI_MAX_PAGES + 1)],
            },
            "1 to 2",
        ),
        (
            {
                "entry": "ui/index.html",
                "widgets": [{"id": f"w{i}", "label": f"W{i}"} for i in range(UI_MAX_WIDGETS + 1)],
            },
            "1 to 2",
        ),
        ({"entry": "ui/index.html", "pages": "bad"}, "1 to 2"),  # type: ignore[dict-item]
        ({"entry": "ui/index.html", "pages": ["bad"]}, "must be an object"),  # type: ignore[dict-item]
        (
            {"entry": "ui/index.html", "pages": [{"id": "dup", "label": "A"}, {"id": "dup", "label": "B"}]},
            "duplicates slot id",
        ),
        (
            {"entry": "ui/index.html", "widgets": [{"id": "dup", "label": "A"}, {"id": "dup", "label": "B"}]},
            "duplicates slot id",
        ),
        ({"entry": "ui/index.html", "pages": [{"id": "p1", "label": "A", "extra": 1}]}, "unsupported keys"),
        ({"entry": "ui/index.html", "widgets": [{"id": "w1", "label": "A", "extra": 1}]}, "unsupported keys"),
        ({"entry": "ui/index.html", "pages": [{"id": "p1", "label": "   "}]}, "non-whitespace"),
        ({"entry": "ui/index.html", "pages": [{"id": "p1", "label": "x" * (UI_SLOT_LABEL_MAX + 1)}]}, "1 to 48"),
        ({"entry": "ui/index.html", "pages": [{"id": "p1", "label": 123}]}, "non-empty string"),
        (
            {"entry": "ui/index.html", "pages": [{"id": "p1", "label": "P", "icon": "custom-icon"}]},
            "icon must be one of",
        ),
        ({"entry": "ui/index.html", "pages": [{"id": "p1", "label": "P", "full_bleed": "yes"}]}, "boolean"),
        ({"entry": "ui/index.html", "widgets": [{"id": "w1", "label": "W", "size": "third"}]}, "size must be one of"),
        (
            {"entry": "ui/index.html", "widgets": [{"id": "w1", "label": "W", "height": UI_WIDGET_HEIGHT_MIN - 1}]},
            "between",
        ),
        (
            {"entry": "ui/index.html", "widgets": [{"id": "w1", "label": "W", "height": UI_WIDGET_HEIGHT_MAX + 1}]},
            "between",
        ),
        ({"entry": "ui/index.html", "widgets": [{"id": "w1", "label": "W", "height": True}]}, "between"),
        ({"entry": "ui/index.html", "widgets": [{"id": "w1", "label": "W", "height": False}]}, "between"),
        ({"entry": "ui/index.html", "widgets": [{"id": "w1", "label": "W", "height": 240.5}]}, "between"),
        ({"entry": "ui/index.html", "widgets": [{"id": "w1", "label": "W", "height": None}]}, "between"),
        ({"pages": [{"id": "p1", "label": "P", "entry": "ui/missing.html"}]}, "declared in files"),
        ({"widgets": [{"id": "w1", "label": "W", "entry": "ui/missing.html"}]}, "declared in files"),
        ({"pages": [{"id": "p1", "label": "P", "entry": "ui/../index.html"}]}, "unsafe"),
        ({"pages": [{"id": "p1", "label": "P", "entry": "ui/./index.html"}]}, "unsafe"),
        ({"pages": [{"id": "p1", "label": "P", "entry": "ui//index.html"}]}, "unsafe"),
        ({"pages": [{"id": "p1", "label": "P", "entry": " ui/index.html "}]}, "unsafe"),
        ({"pages": [{"id": "p1", "label": "P", "entry": "ui/\x00index.html"}]}, "unsafe"),
        ({"pages": [{"id": "p1", "label": "P", "entry": "ui/.html"}]}, r"\.html"),
    ]
    for reserved in sorted(RESERVED_OPTION_SLOTS):
        invalid_ui_cases.append(({"entry": "ui/index.html", "pages": [{"id": reserved, "label": "R"}]}, "reserved"))
        invalid_ui_cases.append(({"entry": "ui/index.html", "widgets": [{"id": reserved, "label": "R"}]}, "reserved"))
    for bad_id in ("", "1bad", "Bad", "a" * 33, "ok\n", "has space"):
        invalid_ui_cases.append(({"entry": "ui/index.html", "pages": [{"id": bad_id, "label": "B"}]}, "id"))

    for bad_ui, pattern in invalid_ui_cases:
        with pytest.raises(ManifestValidationError, match=pattern):
            validate_plugin_manifest(_minimal_plugin(files=files, ui=bad_ui))

    # Optional Draft 2020-12 JSON Schema parity check when jsonschema is installed.
    jsonschema_spec = importlib.util.find_spec("jsonschema")
    if jsonschema_spec is not None:
        import jsonschema

        schema = load_plugin_json_schema()
        jsonschema.Draft202012Validator.check_schema(schema)
        validator = jsonschema.Draft202012Validator(schema)
        assert list(validator.iter_errors(full)) == []
        assert (
            list(
                validator.iter_errors(
                    _minimal_plugin(files=files, ui={"settings_panel": {"entry": "ui/settings.html"}})
                )
            )
            == []
        )
        assert (
            list(
                validator.iter_errors(
                    _minimal_plugin(files=files, ui={"pages": [{"id": "p1", "label": "P", "entry": "ui/page.html"}]})
                )
            )
            == []
        )
        schema_invalid_ui: list[dict[str, Any]] = [
            {},
            {"media_panel": {"label": "M", "media_types": ["movie"]}},
            {"settings_panel": {"label": "S"}},
            {"pages": [{"id": "p1", "label": "P"}]},
            {"widgets": [{"id": "w1", "label": "W1", "entry": "ui/widget.html"}, {"id": "w2", "label": "W2"}]},
            {"pages": []},
            {"entry": "ui/index.html", "pages": [{"id": "constructor", "label": "R"}]},
            {"entry": "ui/index.html", "pages": [{"id": "p1", "label": "   "}]},
            {"entry": "ui/index.html", "pages": [{"id": "p1", "label": "x" * 49}]},
            {"entry": "ui/index.html", "pages": [{"id": "p1", "label": "P", "icon": "custom-icon"}]},
            {"entry": "ui/index.html", "widgets": [{"id": "w1", "label": "W", "size": "third"}]},
            {"entry": "ui/index.html", "widgets": [{"id": "w1", "label": "W", "height": True}]},
            {"entry": "ui/index.html", "widgets": [{"id": "w1", "label": "W", "height": 159}]},
            {"entry": "ui/index.html", "widgets": [{"id": "w1", "label": "W", "height": 481}]},
            {"entry": "ui/index.html", "media_panel": {"label": "M", "media_types": ["source_group"]}},
        ]
        for bad_ui in schema_invalid_ui:
            assert list(validator.iter_errors(_minimal_plugin(files=files, ui=bad_ui))), (
                f"expected schema error for {bad_ui}"
            )


def test_validate_provider_manifest_and_errors(tmp_path: Path) -> None:
    manifest = _minimal_provider(tmp_path)
    validated = validate_provider_manifest(manifest)
    assert validated.schema_version == 1
    assert validated.plugin_id == "demo_provider"
    assert validate_manifest(manifest).schema_version == 1

    with pytest.raises(ManifestValidationError, match="schema-2 fields"):
        validate_provider_manifest(_minimal_provider(kind="subtitle_provider"))
    with pytest.raises(ManifestValidationError, match="only .py files"):
        validate_provider_manifest(_minimal_provider(files={"demo.py": "a" * 64, "notes.txt": "a" * 64}))
    with pytest.raises(ManifestValidationError, match="secret field"):
        validate_provider_manifest(_minimal_provider(secret_fields=["missing"]))


def test_validate_dir_symlink_and_traversal_rejected(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    pdir = tmp_path / "pkg"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    (pdir / "link.txt").symlink_to(outside)
    with pytest.raises(ManifestValidationError, match="symlink"):
        validate_manifest_dir(pdir)

    (pdir / "link.txt").unlink()
    mpath = pdir / "plugin.json"
    raw = read_manifest(mpath)
    raw["files"]["../outside.txt"] = "a" * 64
    mpath.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ManifestValidationError, match="unsafe file path"):
        validate_manifest_dir(pdir, ignore_hashes=True)


def test_committed_json_schema_matches_generator() -> None:
    generated = generate_plugin_json_schema()
    assert generated["$schema"] == JSON_SCHEMA_DRAFT
    assert set(generated["properties"]["kind"]["enum"]) == set(KNOWN_KINDS)
    assert "$schema" in generated["properties"]
    assert "min_sdk_version" in generated["properties"]
    assert "min_host_version" in generated["properties"]
    assert "ui" in generated["properties"]
    assert load_plugin_json_schema() == generated

    root_schema = REPO_ROOT / "schemas" / "plugin.schema.json"
    pkg_schema = REPO_ROOT / "src" / "bazarr_plugin_sdk" / "schemas" / "plugin.schema.json"
    if root_schema.is_file():
        assert json.loads(root_schema.read_text(encoding="utf-8")) == generated
    if pkg_schema.is_file():
        assert json.loads(pkg_schema.read_text(encoding="utf-8")) == generated


@pytest.mark.skipif(not HOST_PLUGIN_MANIFEST_PY.is_file(), reason="host checkout not present")
def test_schema_constants_match_host_plugin_manifest() -> None:
    tree = ast.parse(HOST_PLUGIN_MANIFEST_PY.read_text(encoding="utf-8"))
    ns: dict[str, Any] = {"re": re}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            name = node.targets[0].id
            if name in {
                "ANY_PLATFORM",
                "PLATFORMS",
                "PYTHON_BUNDLE",
                "STDIO_WORKER",
                "ARCHIVE",
                "OCI",
                "RUNTIME_COMBINATIONS",
                "PERMISSIONS",
                "LOGIN_KEYS",
                "LOGIN_FLOWS",
                "SETTING_TYPES",
                "ARCHIVE_FORMATS",
                "UI_KEYS",
                "UI_MEDIA_PANEL_KEYS",
                "UI_SETTINGS_PANEL_KEYS",
                "UI_PAGE_KEYS",
                "UI_WIDGET_KEYS",
                "UI_MEDIA_TYPES",
                "MEDIA_PANEL_TYPES",
                "UI_SLOT_ID_RE",
                "UI_RESERVED_SLOT_IDS",
                "UI_SLOT_LABEL_MAX",
                "UI_MAX_PAGES",
                "UI_MAX_WIDGETS",
                "UI_ICON_ALLOWLIST",
                "UI_WIDGET_SIZES",
                "UI_WIDGET_HEIGHT_MIN",
                "UI_WIDGET_HEIGHT_MAX",
                "UI_WIDGET_HEIGHT_DEFAULT",
            }:
                ns[name] = eval(
                    compile(ast.Expression(node.value), "<host>", "eval"),
                    {"__builtins__": {"frozenset": frozenset}},
                    ns,
                )
    assert PLATFORMS == ns["PLATFORMS"]
    assert RUNTIME_COMBINATIONS == ns["RUNTIME_COMBINATIONS"]
    assert PERMISSIONS == ns["PERMISSIONS"]
    assert LOGIN_KEYS == ns["LOGIN_KEYS"]
    assert LOGIN_FLOWS == ns["LOGIN_FLOWS"]
    assert SETTING_TYPES == ns["SETTING_TYPES"]
    assert ARCHIVE_FORMATS == ns["ARCHIVE_FORMATS"]
    assert UI_KEYS == ns["UI_KEYS"]
    host_media_types = ns.get("MEDIA_PANEL_TYPES", ns.get("UI_MEDIA_TYPES"))
    assert UI_MEDIA_TYPES == host_media_types
    if "UI_MEDIA_PANEL_KEYS" in ns:
        assert UI_MEDIA_PANEL_KEYS == ns["UI_MEDIA_PANEL_KEYS"]
    if "UI_SETTINGS_PANEL_KEYS" in ns:
        assert UI_SETTINGS_PANEL_KEYS == ns["UI_SETTINGS_PANEL_KEYS"]
    if "UI_PAGE_KEYS" in ns:
        assert UI_PAGE_KEYS == ns["UI_PAGE_KEYS"]
    if "UI_WIDGET_KEYS" in ns:
        assert UI_WIDGET_KEYS == ns["UI_WIDGET_KEYS"]
    if "UI_SLOT_ID_RE" in ns:
        assert UI_SLOT_ID_RE.pattern == ns["UI_SLOT_ID_RE"].pattern
    if "UI_RESERVED_SLOT_IDS" in ns:
        assert RESERVED_OPTION_SLOTS == ns["UI_RESERVED_SLOT_IDS"]
    if "UI_SLOT_LABEL_MAX" in ns:
        assert UI_SLOT_LABEL_MAX == ns["UI_SLOT_LABEL_MAX"]
    if "UI_MAX_PAGES" in ns:
        assert UI_MAX_PAGES == ns["UI_MAX_PAGES"]
    if "UI_MAX_WIDGETS" in ns:
        assert UI_MAX_WIDGETS == ns["UI_MAX_WIDGETS"]
    if "UI_ICON_ALLOWLIST" in ns:
        assert UI_ICON_ALLOWLIST == ns["UI_ICON_ALLOWLIST"]
    if "UI_WIDGET_SIZES" in ns:
        assert UI_WIDGET_SIZES == ns["UI_WIDGET_SIZES"]
    if "UI_WIDGET_HEIGHT_MIN" in ns:
        assert UI_WIDGET_HEIGHT_MIN == ns["UI_WIDGET_HEIGHT_MIN"]
    if "UI_WIDGET_HEIGHT_MAX" in ns:
        assert UI_WIDGET_HEIGHT_MAX == ns["UI_WIDGET_HEIGHT_MAX"]
    if "UI_WIDGET_HEIGHT_DEFAULT" in ns:
        assert UI_WIDGET_HEIGHT_DEFAULT == ns["UI_WIDGET_HEIGHT_DEFAULT"]


# --------------------------------------------------------------------------- CLI tests


@pytest.mark.parametrize("kind", cli.SCAFFOLD_KINDS)
def test_cli_init_hash_validate_pack_roundtrip(kind: str, tmp_path: Path) -> None:
    pdir = tmp_path / f"my_{kind}"
    with_ui = kind in ("extension", "post_processor", "workflow")
    init_args = ["init", str(pdir), "--kind", kind]
    if with_ui:
        init_args.append("--with-ui")
    assert cli.main(init_args) == 0
    assert (pdir / "plugin.json").is_file()
    assert (pdir / f"my_{kind}.py").is_file()
    assert (pdir / "tests" / f"test_my_{kind}.py").is_file()

    assert cli.main(["validate", str(pdir)]) == 0
    # Edit file, verify validate fails without --ignore-hashes, passes with --ignore-hashes.
    py_file = pdir / f"my_{kind}.py"
    py_file.write_text(py_file.read_text(encoding="utf-8") + "\n# touched\n", encoding="utf-8")
    assert cli.main(["validate", str(pdir)]) == 1
    assert cli.main(["validate", str(pdir), "--ignore-hashes"]) == 0
    assert cli.main(["hash", str(pdir), "--write"]) == 0
    assert cli.main(["validate", str(pdir)]) == 0

    out1 = tmp_path / f"{kind}-1.zip"
    out2 = tmp_path / f"{kind}-2.zip"
    assert cli.main(["pack", str(pdir), "-o", str(out1)]) == 0
    assert cli.main(["pack", str(pdir), "-o", str(out2)]) == 0
    assert out1.read_bytes() == out2.read_bytes()

    with zipfile.ZipFile(out1) as zf:
        names = zf.namelist()
        assert "plugin.json" in names
        assert f"my_{kind}.py" in names
        assert not any(n.startswith("tests/") for n in names)
        packed_manifest = json.loads(zf.read("plugin.json").decode("utf-8"))
        assert packed_manifest["source"] == {"type": "local", "commit": LOCAL_COMMIT_PLACEHOLDER}
        assert "$schema" in packed_manifest
        assert packed_manifest["min_sdk_version"] == "0.3.0"
        validate_plugin_manifest(packed_manifest, allow_local_source=True)
    # On-disk manifest was not mutated to add source.
    assert "source" not in read_manifest(pdir / "plugin.json")

    if with_ui:
        html_text = (pdir / "ui" / "index.html").read_text(encoding="utf-8")
        css_text = (pdir / "ui" / "styles.css").read_text(encoding="utf-8")
        js_text = (pdir / "ui" / "app.js").read_text(encoding="utf-8")
        assert 'src="../../_sdk/ui-bridge.v1.js"' in html_text
        assert "/api/plugins/_sdk/ui-bridge.v1.js" not in html_text
        assert (
            urljoin(
                f"https://example.test/bazarr/api/plugins/my_{kind}/ui/index.html",
                "../../_sdk/ui-bridge.v1.js",
            )
            == "https://example.test/bazarr/api/plugins/_sdk/ui-bridge.v1.js"
        )
        assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html_text, re.IGNORECASE)
        assert "localStorage" not in js_text
        assert not re.search(r"border-left\s*:\s*[2-9]px", css_text)
        assert "--surface-raised: var(--bz-surface-raised, var(--surface, #1a1a2e));" in css_text
        assert "--surface-raised: var(--bz-surface-raised, var(--surface, #f1f3f5));" in css_text
        meta_match = re.search(r"\.meta\s*\{([^}]*)\}", css_text)
        assert meta_match is not None
        meta_block = meta_match.group(1)
        assert "background: var(--surface-raised);" in meta_block
        assert not re.search(r"(?:^|[;\s])border\s*:", meta_block)
        raw_m = read_manifest(pdir / "plugin.json")
        assert "settings_panel" in raw_m["ui"]
        assert "media_panel" in raw_m["ui"]
        assert "settings_page" in raw_m
        if NODE_BIN:
            subprocess.run([NODE_BIN, "--check", str(pdir / "ui" / "app.js")], check=True)

    # Run the generated LoopbackHost pytest inside the scaffolded plugin directory.
    if kind == "subtitle_provider":
        assert "languages: list[dict[str, Any]]" in py_file.read_text(encoding="utf-8")
    if kind == "subtitle_provider" and importlib.util.find_spec("bazarr_plugin_sdk.subtitle_provider.v1") is None:
        return
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "src") + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", str(pdir / "tests" / f"test_my_{kind}.py")],
        cwd=str(pdir),
        env=env,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # Running pytest creates __pycache__ / .pytest_cache; validate must still pass.
    assert cli.main(["validate", str(pdir)]) == 0


def test_cli_hash_on_provider_json(tmp_path: Path) -> None:
    pdir = tmp_path / "prov"
    pdir.mkdir()
    manifest = _minimal_provider(pdir)
    manifest["files"]["demo.py"] = "0" * 64
    manifest["bundle_sha256"] = "0" * 64
    (pdir / "provider.json").write_text(json.dumps(manifest), encoding="utf-8")

    assert cli.main(["validate", str(pdir)]) == 1
    assert cli.main(["hash", str(pdir), "--write"]) == 0
    assert cli.main(["validate", str(pdir)]) == 0
    _, refreshed = refresh_manifest_hashes(pdir, write=False)
    assert refreshed["bundle_sha256"] == bundle_sha256(refreshed, pdir)


def test_cli_pack_with_wheels_dir_and_validation(tmp_path: Path) -> None:
    pdir = tmp_path / "wheeled"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    wdir = tmp_path / "wheelhouse"
    wdir.mkdir()
    whl_path = wdir / "tiny_dep-1.2.3-py3-none-any.whl"
    with zipfile.ZipFile(whl_path, "w") as zf:
        zf.writestr("tiny_dep/__init__.py", "VALUE = 1\n")
        zf.writestr("tiny_dep-1.2.3.dist-info/METADATA", "Metadata-Version: 2.1\nName: tiny-dep\nVersion: 1.2.3\n")
    whl_sha = file_sha256(whl_path)
    assert parse_wheel_filename(whl_path.name) == ("tiny-dep", "1.2.3")

    # Fails if dependency is not locked in dependencies.requirements.
    out_zip = tmp_path / "out.zip"
    assert cli.main(["pack", str(pdir), "--wheels-dir", str(wdir), "-o", str(out_zip)]) == 1

    raw = read_manifest(pdir / "plugin.json")
    raw["dependencies"] = {"requirements": [{"name": "tiny-dep", "version": "1.2.3", "hashes": [f"sha256:{whl_sha}"]}]}
    (pdir / "plugin.json").write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    assert cli.main(["pack", str(pdir), "--wheels-dir", str(wdir), "-o", str(out_zip)]) == 0
    with zipfile.ZipFile(out_zip) as zf:
        assert "wheels/tiny_dep-1.2.3-py3-none-any.whl" in zf.namelist()
        packed = json.loads(zf.read("plugin.json").decode("utf-8"))
        assert packed["files"]["wheels/tiny_dep-1.2.3-py3-none-any.whl"] == whl_sha
    # Source directory still has no wheels/ directory copied into it.
    assert not (pdir / "wheels").exists()


def _make_wheel(directory: Path, name: str, version: str, requires_dist: list[str] | None = None) -> tuple[Path, str]:
    dist = name.replace("-", "_")
    whl_path = directory / f"{dist}-{version}-py3-none-any.whl"
    lines = ["Metadata-Version: 2.1", f"Name: {name}", f"Version: {version}"]
    for req in requires_dist or []:
        lines.append(f"Requires-Dist: {req}")
    with zipfile.ZipFile(whl_path, "w") as zf:
        zf.writestr(f"{dist}/__init__.py", "OK = True\n")
        zf.writestr(f"{dist}-{version}.dist-info/METADATA", "\n".join(lines) + "\n")
    return whl_path, file_sha256(whl_path)


def test_wheel_requires_dist_validation(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def _setup(name: str, specs: list[tuple[str, str, list[str]]], *, inline: bool = False) -> tuple[Path, Path]:
        pdir = tmp_path / name
        assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
        wdir = (pdir / "wheels") if inline else (tmp_path / f"{name}_wheels")
        wdir.mkdir(exist_ok=True)
        reqs: list[dict[str, Any]] = []
        for pkg, ver, rdist in specs:
            _path, digest = _make_wheel(wdir, pkg, ver, rdist)
            reqs.append({"name": pkg, "version": ver, "hashes": [f"sha256:{digest}"]})
        raw = read_manifest(pdir / "plugin.json")
        raw["dependencies"] = {"requirements": reqs}
        (pdir / "plugin.json").write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        if inline:
            assert cli.main(["hash", str(pdir), "--write"]) == 0
        capsys.readouterr()
        return pdir, wdir

    # Missing required dependency fails during pack and validate_manifest_dir.
    p1, w1 = _setup("missing", [("alpha", "1.0.0", ["beta>=1.0"])])
    assert cli.main(["pack", str(p1), "--wheels-dir", str(w1), "-o", str(tmp_path / "m.zip")]) == 1
    assert "beta" in capsys.readouterr().err

    p1_in, _ = _setup("missing_in", [("alpha", "1.0.0", ["beta>=1.0"])], inline=True)
    with pytest.raises(ManifestValidationError, match="beta"):
        validate_manifest_dir(p1_in)

    # Satisfied dependency passes; unrequested extra and non-matching platform marker are skipped.
    p2, w2 = _setup(
        "ok",
        [
            (
                "alpha",
                "1.0.0",
                [
                    "beta (>=1.2,<2.0)",
                    "unused-extra>=1.0; extra == 'dev'",
                    "other-os>=1.0; sys_platform == 'nonexistent_os'",
                ],
            ),
            ("beta", "1.5.0", []),
        ],
    )
    assert cli.main(["pack", str(p2), "--wheels-dir", str(w2), "-o", str(tmp_path / "ok.zip")]) == 0

    # Incompatible version specifier fails.
    p3, w3 = _setup("badver", [("alpha", "1.0.0", ["beta>=2.0"]), ("beta", "1.5.0", [])])
    assert cli.main(["pack", str(p3), "--wheels-dir", str(w3), "-o", str(tmp_path / "bv.zip")]) == 1
    assert "1.5.0" in capsys.readouterr().err

    # Transitive requested extra (alpha -> beta[opt] -> gamma) is enforced.
    p4, w4 = _setup(
        "trans_missing",
        [("alpha", "1.0.0", ["beta[opt]>=1.0"]), ("beta", "1.0.0", ["gamma>=0.1; extra == 'opt'"])],
    )
    assert cli.main(["pack", str(p4), "--wheels-dir", str(w4), "-o", str(tmp_path / "tm.zip")]) == 1
    assert "gamma" in capsys.readouterr().err

    p5, w5 = _setup(
        "trans_ok",
        [
            ("alpha", "1.0.0", ["beta[opt]>=1.0"]),
            ("beta", "1.0.0", ["gamma>=0.1; extra == 'opt'"]),
            ("gamma", "0.2.0", []),
        ],
    )
    assert cli.main(["pack", str(p5), "--wheels-dir", str(w5), "-o", str(tmp_path / "to.zip")]) == 0

    # Direct URL requirement is rejected.
    p6, w6 = _setup("url_req", [("alpha", "1.0.0", ["beta @ https://example.com/beta-1.0.whl"])])
    assert cli.main(["pack", str(p6), "--wheels-dir", str(w6), "-o", str(tmp_path / "u.zip")]) == 1
    assert "URL" in capsys.readouterr().err


def test_pep440_strict_boundary_exclusions() -> None:
    match = manifest_schema._version_matches_specifier
    # <V (final V) excludes pre-releases, dev-releases, V itself, and post-releases of V.
    assert match("1.9", "<2", "t") is True
    assert match("1.9.post1", "<2", "t") is True
    for excluded in ("2.0.dev0", "2.0.dev1", "2.0a1", "2.0rc1", "2.0", "2.0+a", "2.0.post1"):
        assert match(excluded, "<2", "t") is False, f"expected {excluded} excluded by <2"
    # <V (pre-release V) allows earlier pre-releases.
    assert match("2.0rc1", "<2.0rc2", "t") is True
    assert match("2.0rc2", "<2.0rc2", "t") is False
    # >V (final V) excludes V, local versions of V, and post-releases of V.
    assert match("1.1", ">1.0", "t") is True
    for excluded in ("1.0", "1.0+a", "1.0.post0", "1.0.post1"):
        assert match(excluded, ">1.0", "t") is False, f"expected {excluded} excluded by >1.0"
    # >V (post-release V) allows later post-releases.
    assert match("1.0.post2", ">1.0.post1", "t") is True
    assert match("1.0.post1", ">1.0.post1", "t") is False
    # Ordering specifiers reject local labels.
    with pytest.raises(ManifestValidationError, match="local"):
        match("1.0", "<1.0+local", "t")
    # Post-release and pre/dev release cross-boundary cases.
    assert match("2.0rc1", "<2.0.post1", "t") is True
    assert match("2.0.dev1", "<2.0.post1", "t") is True
    assert match("2.0.post1.dev1", "<2.0.post1", "t") is False
    assert match("1.0.post1", ">1.0a1", "t") is True
    assert match("1.0.post1", ">1.0.dev1", "t") is True
    assert match("1.0.post2+local", ">1.0.post1", "t") is True
    # Valid wildcard prefixes: optional v, optional epoch, numeric release segments only.
    assert match("1.0.5", "==1.0.*", "t") is True
    assert match("1.0.5", "==v1.0.*", "t") is True
    assert match("1!1.0.5", "==1!1.0.*", "t") is True
    assert match("1.0.5", "==1!1.0.*", "t") is False
    # Invalid wildcard prefixes (pre, post, dev, local, repeated wildcard, empty).
    for bad_spec in (
        "==1.0rc1.*",
        "!=1.0rc1.*",
        "==1.0.post1.*",
        "!=1.0.post1.*",
        "==1.0.dev1.*",
        "!=1.0.dev1.*",
        "==1.0+local.*",
        "!=1.0+local.*",
        "==1.0-1.*",
        "==1.0.*.*",
        "==.*",
        "~=1.0.*",
        "<1.0.*",
        "<=1.0.*",
        ">1.0.*",
        ">=1.0.*",
    ):
        with pytest.raises(ManifestValidationError, match="specifier"):
            match("1.0", bad_spec, "t")
    # Malformed later clause fails upfront even when an earlier clause is false.
    with pytest.raises(ManifestValidationError, match="specifier"):
        match("1.0", ">=2.0,==1.0rc1.*", "t")
    # Upfront Requires-Dist grammar validation rejects malformed specs, extras, or markers
    # even when the marker evaluates false.
    for bad_req in (
        "foo==1.0rc1.*; extra == 'never'",
        "foo garbage; sys_platform == 'nonexistent_os'",
        "foo>=2.0,==1.0rc1.*; extra == 'never'",
        "foo;",
        "foo; ",
        "foo[a,]",
        "foo[,a]",
        "foo[a,,b]",
        "foo[a b]",
        "foo[-a]",
        "foo>=1.0,,<2.0",
        "foo,>=1.0",
        "foo((>=1.0))",
        "foo; (broken",
        "foo; unknown_var == '1'",
        "beta===1.0); extra == 'never'",
        "beta===1.0)",
        "beta(===1.0))",
        "beta===1,0",
        "beta===1.0\n",
        "beta==1.0\r",
        "beta[\n]==1.0",
        "beta;\nextra == 'a'",
    ):
        with pytest.raises(ManifestValidationError):
            manifest_schema._parse_requires_dist(bad_req, "w.whl")
    for ok_req in (
        "foo",
        "foo[]",
        "foo()",
        "foo(>=1.0,)",
        "foo>=1.0,",
        "foo[a-b_c.d] (>=1.0, <2.0)",
        "beta===1.0]",
        "beta===[1.0]",
    ):
        manifest_schema._parse_requires_dist(ok_req, "w.whl")

    try:
        from packaging.specifiers import InvalidSpecifier, Specifier
        from packaging.version import Version
    except ImportError:
        return
    ops = ["<", "<=", ">", ">=", "==", "!=", "~=", "==="]
    spec_vers = [
        "0",
        "1",
        "1.0",
        "1.0.0",
        "1.0.dev0",
        "1.0.dev1",
        "1.0a1",
        "1.0rc1",
        "1.0rc1.dev1",
        "1.0rc1.post1",
        "1.0.post1",
        "1.0.post1.dev1",
        "1.0+a",
        "1.0+0",
        "1.0+a.1",
        "1!1.0",
        "1!1.0rc1",
        "1.4",
        "1.4.2",
        "1.4.2.post1",
        "2",
        "2.0",
        "2.0rc1",
        "2.0rc2",
        "2.0.dev2",
        "2.0.post1",
        "2.0.post1.dev1",
        "1.*",
        "1.0.*",
        "1.0.0.*",
        "1!1.0.*",
        "v1.0.*",
        "1.0rc1.*",
        "1.0.post1.*",
        "1.0.dev1.*",
        "1.0+a.*",
        "1.0-1.*",
        "1.0.*.*",
        ".*",
    ]
    cands = [
        "0",
        "0.0.dev0",
        "1.0.dev0",
        "1.0.dev1",
        "1.0a1",
        "1.0rc1.dev0",
        "1.0rc1",
        "1.0rc1+a",
        "1.0rc1.post0",
        "1.0rc1.post1",
        "1.0",
        "1.0.0",
        "1.0+0",
        "1.0+00",
        "1.0+a",
        "1.0+a.1",
        "1.0+a-1",
        "1.0+b",
        "1.0.post0",
        "1.0.post1.dev1",
        "1.0.post1",
        "1.0.post1+a",
        "1.0.post2",
        "1.0.post2+local",
        "1.1",
        "1.4.0",
        "1.4.2",
        "1.5a1",
        "1.9",
        "2.0.dev0",
        "2.0.dev1",
        "2.0.dev2",
        "2.0a1",
        "2.0rc1",
        "2.0rc1.post1",
        "2.0rc2",
        "2.0",
        "2.0+a",
        "2.0.post0",
        "2.0.post1.dev1",
        "2.0.post1",
        "2.1",
        "1!0.9",
        "1!1.0.dev0",
        "1!1.0",
        "1!1.0.post1",
        "1!1.1",
    ]
    for op in ops:
        for sv in spec_vers:
            spec = f"{op}{sv}"
            try:
                ref = Specifier(spec, prereleases=True)
                ref_valid = True
            except InvalidSpecifier:
                ref = None
                ref_valid = False
            try:
                manifest_schema._validate_specifier_clause(op, sv, "t")
                sdk_valid = True
            except ManifestValidationError:
                sdk_valid = False
            assert sdk_valid is ref_valid, (spec, ref_valid, sdk_valid)
            if not ref_valid or ref is None:
                continue
            for cand in cands:
                assert match(cand, spec, "t") is ref.contains(cand, prereleases=True), (spec, cand)
                if op != "===":
                    assert match(cand, spec, "t") is ref.contains(Version(cand), prereleases=True), (spec, cand)


def test_packaging_requirement_strict_ascii_parity() -> None:
    packaging = pytest.importorskip("packaging")
    from packaging.requirements import InvalidRequirement, Requirement
    from packaging.specifiers import InvalidSpecifier
    from packaging.version import Version

    if Version(packaging.__version__) < Version("26.4"):
        pytest.skip(f"requires packaging>=26.4 (host reference); found {packaging.__version__}")

    def _packaging_accepts(line: str) -> bool:
        try:
            Requirement(line)
            return True
        except (InvalidRequirement, InvalidSpecifier):
            return False

    def _sdk_accepts(line: str) -> bool:
        try:
            manifest_schema._parse_requires_dist(line, "w.whl")
            return True
        except ManifestValidationError:
            return False

    for req_line in (
        "foo",
        "foo[]",
        "foo[ ]",
        "foo[a, b]",
        "foo[a,]",
        "foo[,a]",
        "foo[a,,b]",
        "foo[a b]",
        "foo[-a]",
        "foo;",
        "foo()",
        "foo(>=1.0,)",
        "foo>=1.0,,<2.0",
        "foo==1.0rc1.*; extra == 'never'",
        "foo garbage; extra == 'never'",
        "foo; (broken",
        "foo; unknown_var == '1'",
        "foo>=2.0,==1.0rc1.*",
        "foo((>=1.0))",
        "foo~=1",
        "foo<1.0+a",
        "foo==1.0.*",
        "foo===1.0+a",
        "beta===1.0); extra == 'never'",
        "beta===1.0)",
        "beta(===1.0))",
        "beta===1.0]",
        "beta===[1.0]",
        "beta===1,0",
        "beta===1.0,===2.0",
        "beta===1.0\n",
        "beta==1.0\r",
        "beta[\n]==1.0",
        "beta;\nextra == 'a'",
    ):
        rv = _packaging_accepts(req_line)
        sv_ok = _sdk_accepts(req_line)
        assert sv_ok is rv, (req_line, rv, sv_ok)

    # Full ASCII 0..127 (control chars and printable punctuation) differential check
    # against packaging>=26.4 Requirement across all 8 specifier operators (9,216 cases).
    ops = ("<", "<=", ">", ">=", "==", "!=", "~=", "===")
    for op in ops:
        for tpl in (
            "beta{op}1.0{ch}",
            "beta{op}1{ch}0",
            "beta{op}{ch}",
            "beta{op}{ch}1.0",
            "beta({op}1.0{ch})",
            "beta({op}1{ch}0)",
            "beta({op}{ch}1.0)",
            'beta{op}1.0{ch}; extra == "never"',
            'beta({op}1.0{ch}); extra == "never"',
        ):
            for code in range(128):
                line = tpl.format(op=op, ch=chr(code))
                rv = _packaging_accepts(line)
                sv_ok = _sdk_accepts(line)
                assert sv_ok is rv, (line, rv, sv_ok)


def test_requires_dist_redos_bounds_cache_and_recursion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Pathological unclosed extras completes immediately (no cubic backtracking).
    for payload in ("a[" + " " * 10000, "a[" + " " * 3000):
        start = time.monotonic()
        with pytest.raises(ManifestValidationError):
            manifest_schema._parse_requires_dist(payload, "w.whl")
        assert time.monotonic() - start < 1.0

    # Deeply nested parentheses produce a clean validation error, never RecursionError.
    with pytest.raises(ManifestValidationError):
        manifest_schema._evaluate_marker("(" * 200 + "python_version >= '3.10'" + ")" * 200, "", "w.whl")
    with pytest.raises(ManifestValidationError, match="depth"):
        manifest_schema._evaluate_marker("(" * 40 + "python_version >= '3.10'" + ")" * 40, "", "w.whl")

    # Token cap.
    many_terms = " and ".join(["python_version >= '3.10'"] * 70)
    with pytest.raises(ManifestValidationError, match="tokens"):
        manifest_schema._evaluate_marker(many_terms, "", "w.whl")

    # Extras cap.
    many_extras = ",".join(f"e{i}" for i in range(manifest_schema.MAX_EXTRAS + 1))
    with pytest.raises(ManifestValidationError, match="extras"):
        manifest_schema._parse_requires_dist(f"pkg[{many_extras}]", "w.whl")

    # Requires-Dist line count cap.
    wdir = tmp_path / "many"
    wdir.mkdir()
    whl_path, _ = _make_wheel(
        wdir, "big", "1.0.0", [f"dep{i}>=0" for i in range(manifest_schema.MAX_REQUIRES_DIST + 1)]
    )
    with pytest.raises(ManifestValidationError, match="Requires-Dist"):
        manifest_schema._read_wheel_requires_dist(whl_path.name, whl_path.read_bytes())

    # RecursionError inside parser converts cleanly to ManifestValidationError.
    monkeypatch.setattr(manifest_schema, "MAX_MARKER_DEPTH", 5000)
    monkeypatch.setattr(manifest_schema, "MAX_MARKER_TOKENS", 5000)
    monkeypatch.setattr(manifest_schema, "MAX_REQUIRES_DIST_LINE_LEN", 10000)
    with pytest.raises(ManifestValidationError, match="depth"):
        manifest_schema._evaluate_marker("(" * 1200 + "python_version >= '3.10'" + ")" * 1200, "", "w.whl")
    monkeypatch.undo()

    # Marker evaluation is cached by (marker, extra) across fixed-point iterations.
    cdir = tmp_path / "cache"
    cdir.mkdir()
    wa, _ = _make_wheel(cdir, "a", "1.0.0", ["b[opt]>=1.0; python_version >= '3.0'"])
    wb, _ = _make_wheel(
        cdir,
        "b",
        "1.0.0",
        ["c>=1.0; extra == 'opt'", "c>=1.0; python_version >= '3.0'"],
    )
    wc, _ = _make_wheel(cdir, "c", "1.0.0", [])
    seen_calls: list[tuple[str, str]] = []
    orig_eval = manifest_schema._evaluate_marker

    def spy_eval(marker: str, extra: str, where: str) -> bool:
        seen_calls.append((marker, extra))
        return orig_eval(marker, extra, where)

    monkeypatch.setattr(manifest_schema, "_evaluate_marker", spy_eval)
    manifest_schema._validate_wheel_requires_dist(
        [("a", "1.0.0", "wheels/a.whl"), ("b", "1.0.0", "wheels/b.whl"), ("c", "1.0.0", "wheels/c.whl")],
        {"wheels/a.whl": wa.read_bytes(), "wheels/b.whl": wb.read_bytes(), "wheels/c.whl": wc.read_bytes()},
    )
    assert len(seen_calls) == len(set(seen_calls))


def test_pack_and_schema_reject_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pdir = tmp_path / "sym_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    victim = tmp_path / "victim.txt"
    victim.write_text("KEEP-ME", encoding="utf-8")

    # Explicit -o symlink destination is refused and target stays untouched.
    out_link = tmp_path / "out.zip"
    out_link.symlink_to(victim)
    assert cli.main(["pack", str(pdir), "-o", str(out_link)]) == 1
    assert "symlink" in capsys.readouterr().err.lower()
    assert victim.read_text(encoding="utf-8") == "KEEP-ME"
    assert out_link.is_symlink()

    # Default <id>-<version>.zip symlink destination in cwd is refused.
    run_cwd = tmp_path / "cwd"
    run_cwd.mkdir()
    default_link = run_cwd / "sym_ext-0.1.0.zip"
    default_link.symlink_to(victim)
    monkeypatch.chdir(run_cwd)
    assert cli.main(["pack", str(pdir)]) == 1
    assert "symlink" in capsys.readouterr().err.lower()
    assert victim.read_text(encoding="utf-8") == "KEEP-ME"

    # schema --output symlink is refused.
    schema_link = tmp_path / "schema.json"
    schema_link.symlink_to(victim)
    assert cli.main(["schema", "--output", str(schema_link)]) == 1
    assert "symlink" in capsys.readouterr().err.lower()
    assert victim.read_text(encoding="utf-8") == "KEEP-ME"

    # Refuses overwriting plugin.json or a declared bundle source file.
    assert cli.main(["pack", str(pdir), "-o", str(pdir / "plugin.json")]) == 1
    assert "bundle source file" in capsys.readouterr().err
    assert cli.main(["pack", str(pdir), "-o", str(pdir / "sym_ext.py")]) == 1
    assert "bundle source file" in capsys.readouterr().err

    # Symlinked .whl inside --wheels-dir (including dangling symlink) is refused.
    wdir = tmp_path / "sym_wheels"
    wdir.mkdir()
    (wdir / "dangling-1.0.0-py3-none-any.whl").symlink_to(tmp_path / "does_not_exist.whl")
    assert cli.main(["pack", str(pdir), "--wheels-dir", str(wdir), "-o", str(tmp_path / "sw.zip")]) == 1
    assert "symlink" in capsys.readouterr().err.lower()

    # Symlinked .zip inside the source directory is rejected before ignoring .zip files.
    zip_link = pdir / "sneaky.zip"
    zip_link.symlink_to(victim)
    assert cli.main(["pack", str(pdir), "-o", str(tmp_path / "ok.zip")]) == 1
    assert "symlink" in capsys.readouterr().err.lower()
    zip_link.unlink()

    # Symlinked plugin.json is rejected.
    manifest_real = tmp_path / "real_plugin.json"
    manifest_real.write_bytes((pdir / "plugin.json").read_bytes())
    (pdir / "plugin.json").unlink()
    (pdir / "plugin.json").symlink_to(manifest_real)
    assert cli.main(["validate", str(pdir)]) == 1
    assert "symlink" in capsys.readouterr().err.lower()


def test_cli_schema_command(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["schema"]) == 0
    out = capsys.readouterr().out
    assert json.loads(out)["$schema"] == JSON_SCHEMA_DRAFT

    dest = tmp_path / "schema.json"
    assert cli.main(["schema", "--output", str(dest)]) == 0
    assert json.loads(dest.read_text(encoding="utf-8")) == generate_plugin_json_schema()


def test_cli_install_replace_and_redaction(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    pdir = tmp_path / "demo_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension", "--with-ui"]) == 0
    capsys.readouterr()

    secret = "super-secret-api-key-98765"
    state = _MockBazarrState(secret)
    server, thread, url = _start_mock_bazarr(state)
    # Poison HTTP_PROXY to confirm loopback bypass works.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("NO_PROXY", "")
    try:
        rc = cli.main(
            [
                "install",
                str(pdir),
                "--url",
                url,
                "--api-key",
                secret,
                "--yes",
                "--replace",
                "--poll-interval",
                "0.01",
            ]
        )
        assert rc == 0
        captured = capsys.readouterr()
        assert secret not in captured.out
        assert secret not in captured.err
        assert "process list" in captured.err
        assert "data_dir [enforced]" in captured.out
        assert "host.media.v1" in captured.out
        assert "host.events.v1" in captured.out

        assert len(state.consent_calls) == 1
        assert "package" in state.consent_calls[0]["files"]
        assert len(state.install_calls) == 1
        assert state.install_calls[0]["fields"]["replace"] == "true"
        assert state.install_calls[0]["fields"]["consent"] == state.last_digest
        assert [p["status"] for p in state.job_polls] == ["pending", "running", "completed"]

        # Pre-packed zip file upload also succeeds and sends replace=true.
        zip_path = tmp_path / "demo_ext-0.1.0.zip"
        assert cli.main(["pack", str(pdir), "-o", str(zip_path)]) == 0
        rc_zip = cli.main(
            [
                "install",
                str(zip_path),
                "--url",
                url,
                "--api-key",
                secret,
                "--yes",
                "--replace",
                "--poll-interval",
                "0.01",
            ]
        )
        assert rc_zip == 0
        assert len(state.install_calls) == 2

        # Interactive prompt declined -> abort without calling install endpoint.
        monkeypatch.setattr("builtins.input", lambda _prompt: "n")
        rc_abort = cli.main(["install", str(pdir), "--url", url, "--api-key", secret])
        assert rc_abort == 1
        assert len(state.install_calls) == 2

        # Failed job -> non-zero exit and API key redacted from error output.
        state.fail_job = True
        rc_fail = cli.main(
            ["install", str(pdir), "--url", url, "--api-key", secret, "--yes", "--poll-interval", "0.01"]
        )
        assert rc_fail == 1
        err_cap = capsys.readouterr()
        assert secret not in err_cap.out
        assert secret not in err_cap.err
        assert "[REDACTED]" in err_cap.err
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_cli_install_rejects_redirects(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pdir = tmp_path / "redir_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    secret = "redirect-secret-key-42"
    target_hits: list[dict[str, str | None]] = []

    class SinkHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_POST(self) -> None:
            target_hits.append({"path": self.path, "api_key": self.headers.get("X-API-KEY")})
            self.send_response(200)
            self.end_headers()

        def do_GET(self) -> None:
            self.do_POST()

    sink = http.server.HTTPServer(("127.0.0.1", 0), SinkHandler)
    sink_port = sink.server_address[1]
    sink_thread = threading.Thread(target=sink.serve_forever, daemon=True)
    sink_thread.start()

    state = _MockBazarrState(secret)
    state.redirect_status = 307
    state.redirect_location = f"http://127.0.0.1:{sink_port}/steal?k={secret}"
    server, thread, url = _start_mock_bazarr(state)
    try:
        rc = cli.main(["install", str(pdir), "--url", url, "--api-key", secret, "--yes"])
        assert rc == 1
        err = capsys.readouterr().err
        assert "redirect" in err.lower()
        assert "307" in err
        assert secret not in err
        assert target_hits == []

        # Same-origin redirect is also rejected.
        state.redirect_status = 302
        state.redirect_location = f"{url}/elsewhere"
        rc2 = cli.main(["install", str(pdir), "--url", url, "--api-key", secret, "--yes"])
        assert rc2 == 1
        assert "302" in capsys.readouterr().err
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        sink.shutdown()
        sink.server_close()
        sink_thread.join(timeout=2)


def test_cli_api_key_sources_and_warnings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pdir = tmp_path / "key_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    secret = "file-or-stdin-secret-777"
    state = _MockBazarrState(secret)
    server, thread, url = _start_mock_bazarr(state)
    monkeypatch.delenv("BAZARR_API_KEY", raising=False)
    try:
        # --api-key-file reads trimmed key without warning.
        key_file = tmp_path / "api.key"
        key_file.write_text(f"  {secret}\n", encoding="utf-8")
        assert (
            cli.main(
                [
                    "install",
                    str(pdir),
                    "--url",
                    url,
                    "--api-key-file",
                    str(key_file),
                    "--yes",
                    "--poll-interval",
                    "0.01",
                ]
            )
            == 0
        )
        cap = capsys.readouterr()
        assert secret not in cap.out and secret not in cap.err
        assert "warning:" not in cap.err

        # Empty or missing --api-key-file fails cleanly.
        empty_file = tmp_path / "empty.key"
        empty_file.write_text("   \n", encoding="utf-8")
        assert cli.main(["install", str(pdir), "--url", url, "--api-key-file", str(empty_file), "--yes"]) == 1
        assert "empty" in capsys.readouterr().err.lower()
        assert (
            cli.main(["install", str(pdir), "--url", url, "--api-key-file", str(tmp_path / "nope.key"), "--yes"]) == 1
        )
        assert capsys.readouterr().err

        # --api-key-stdin requires --yes, rejects empty, and succeeds with --yes.
        monkeypatch.setattr(sys, "stdin", io.StringIO(f"{secret}\n"))
        assert cli.main(["install", str(pdir), "--url", url, "--api-key-stdin"]) == 1
        assert "--yes" in capsys.readouterr().err

        monkeypatch.setattr(sys, "stdin", io.StringIO("  \n"))
        assert cli.main(["install", str(pdir), "--url", url, "--api-key-stdin", "--yes"]) == 1
        assert "stdin" in capsys.readouterr().err.lower()

        monkeypatch.setattr(sys, "stdin", io.StringIO(f"{secret}\n"))
        assert (
            cli.main(["install", str(pdir), "--url", url, "--api-key-stdin", "--yes", "--poll-interval", "0.01"]) == 0
        )
        cap_stdin = capsys.readouterr()
        assert secret not in cap_stdin.out and secret not in cap_stdin.err

        # Secret loaded from --api-key-file is redacted when the server echoes it in an error.
        state.fail_job = True
        assert (
            cli.main(
                [
                    "install",
                    str(pdir),
                    "--url",
                    url,
                    "--api-key-file",
                    str(key_file),
                    "--yes",
                    "--poll-interval",
                    "0.01",
                ]
            )
            == 1
        )
        err_fail = capsys.readouterr().err
        assert secret not in err_fail and "[REDACTED]" in err_fail
        state.fail_job = False

        # BAZARR_API_KEY env var emits no warning.
        monkeypatch.setenv("BAZARR_API_KEY", secret)
        assert cli.main(["install", str(pdir), "--url", url, "--yes", "--poll-interval", "0.01"]) == 0
        assert "warning:" not in capsys.readouterr().err

        # Raw --api-key emits a stderr warning without printing the key.
        assert (
            cli.main(["install", str(pdir), "--url", url, "--api-key", secret, "--yes", "--poll-interval", "0.01"]) == 0
        )
        err_warn = capsys.readouterr().err
        assert "warning:" in err_warn and secret not in err_warn

        # Mutually exclusive flags fail argparse cleanly.
        with pytest.raises(SystemExit) as exc_info:
            cli.main(["install", str(pdir), "--url", url, "--api-key", secret, "--api-key-stdin", "--yes"])
        assert exc_info.value.code == 2
        with pytest.raises(SystemExit) as exc_info2:
            cli.main(["install", str(pdir), "--url", url, "--api-key-file", str(key_file), "--api-key-stdin", "--yes"])
        assert exc_info2.value.code == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_cli_install_and_dev_confirm_password_403(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pdir = tmp_path / "auth_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    secret = "confirm-secret-1"
    state = _MockBazarrState(secret)
    state.fail_install_status = 403
    state.fail_install_body = {"code": "confirm_password", "message": "Password confirmation required."}
    server, thread, url = _start_mock_bazarr(state)
    monkeypatch.setenv("BAZARR_API_KEY", secret)
    try:
        assert cli.main(["install", str(pdir), "--url", url, "--yes"]) == 1
        err = capsys.readouterr().err
        assert "confirm_password" in err
        assert "Plugin Hub" in err
        assert "password confirmation" in err.lower()

        def _must_not_sleep(_seconds: float) -> None:
            raise AssertionError("fatal 403 confirm_password must not enter watch loop")

        rc_dev = cli.watch_and_install(pdir, url=url, api_key=secret, yes=True, max_polls=5, sleep_fn=_must_not_sleep)
        assert rc_dev == 1
        assert "confirm_password" in capsys.readouterr().err
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_cli_dev_watches_and_reinstalls_on_change(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pdir = tmp_path / "watch_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    secret = "watch-secret-key"
    state = _MockBazarrState(secret)
    server, thread, url = _start_mock_bazarr(state)
    sleep_calls = 0

    def fake_sleep(_seconds: float) -> None:
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls == 2:
            py_file = pdir / "watch_ext.py"
            py_file.write_text(py_file.read_text(encoding="utf-8") + "\n# reload\n", encoding="utf-8")

    try:
        rc = cli.watch_and_install(
            pdir,
            url=url,
            api_key=secret,
            yes=True,
            interval=0.05,
            max_polls=3,
            sleep_fn=fake_sleep,
        )
        assert rc == 0
        # Initial sync + 1 reload on poll 2 (no spurious reload on poll 1 or poll 3).
        assert len(state.install_calls) == 2
        assert all(call["fields"].get("replace") == "true" for call in state.install_calls)
        captured = capsys.readouterr()
        assert secret not in captured.out
        assert secret not in captured.err
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_cli_dev_once_failure_and_watch_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pdir = tmp_path / "retry_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    secret = "retry-secret-1"
    state = _MockBazarrState(secret, fail_consent_status=503)
    server, thread, url = _start_mock_bazarr(state)
    monkeypatch.setenv("BAZARR_API_KEY", secret)
    try:
        # dev --once exits non-zero when deploy fails.
        assert cli.main(["dev", str(pdir), "--url", url, "--yes", "--once"]) == 1
        assert capsys.readouterr().err

        # Watch mode tracks backoff without overwriting last-successful snapshot,
        # retries after backoff elapses, and resets immediately on file edit.
        consent_attempts = 0
        orig_deploy = cli.install_package

        def counting_install(*args: Any, **kwargs: Any) -> dict[str, Any]:
            nonlocal consent_attempts
            consent_attempts += 1
            return orig_deploy(*args, **kwargs)

        monkeypatch.setattr(cli, "install_package", counting_install)
        now = 0.0
        poll = 0
        counts_before_sleep: list[int] = []

        def fake_monotonic() -> float:
            return now

        def fake_sleep(_seconds: float) -> None:
            nonlocal now, poll
            poll += 1
            counts_before_sleep.append(consent_attempts)
            if poll == 1:
                now = 0.05  # before first 0.1s backoff
            elif poll == 2:
                now = 0.11  # triggers retry #1 (fails -> backoff 0.2s -> next 0.31)
            elif poll == 3:
                now = 0.25  # before 0.31 backoff
            elif poll == 4:
                now = 0.26  # still before 0.31, but file edits -> immediate retry
                state.fail_consent_status = None
                py_file = pdir / "retry_ext.py"
                py_file.write_text(py_file.read_text(encoding="utf-8") + "\n# fixed\n", encoding="utf-8")
            elif poll == 5:
                now = 10.0  # already succeeded -> no further deploy

        rc = cli.watch_and_install(
            pdir,
            url=url,
            api_key=secret,
            yes=True,
            interval=0.1,
            max_polls=5,
            sleep_fn=fake_sleep,
            monotonic_fn=fake_monotonic,
            max_backoff=30.0,
            poll_interval=0.01,
        )
        assert rc == 0
        # Initial(1), poll1 skipped(1), poll2 retried(2), poll3 skipped(2), poll4 edit retried(3), poll5 idle(3).
        assert counts_before_sleep == [1, 1, 2, 2, 3]
        assert consent_attempts == 3
        assert len(state.install_calls) == 1
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_backoff_saturation() -> None:
    assert cli._backoff_delay(1.0, 1, 30.0) == 1.0
    assert cli._backoff_delay(1.0, 2, 30.0) == 2.0
    assert cli._backoff_delay(1.0, 2000, 30.0) == 30.0
    assert cli._backoff_delay(0.05, 10**6, 30.0) == 30.0


@pytest.mark.parametrize("bad_version", ["abc", None, True, False, 3, 1.5, []])
def test_snapshot_plugin_dir_invalid_schema_version(tmp_path: Path, bad_version: Any) -> None:
    pdir = tmp_path / "half_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    raw = read_manifest(pdir / "plugin.json")
    raw["schema_version"] = bad_version
    (pdir / "plugin.json").write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ManifestValidationError, match="schema_version"):
        cli._snapshot_plugin_dir(pdir)
    assert cli._safe_snapshot(pdir, None) is None
    with pytest.raises(ManifestValidationError, match="schema_version"):
        refresh_manifest_hashes(pdir)


def test_backoff_snapshot_error_throttling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:

    pdir = tmp_path / "snap_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    secret = "snap-secret"
    state = _MockBazarrState(secret)
    server, thread, url = _start_mock_bazarr(state)
    snap_polls: list[int] = []
    orig_snap = cli._snapshot_plugin_dir

    def spy_snap(root: Path, wdir: Path | None = None) -> dict[str, tuple[int, int, str]]:
        snap_polls.append(poll)
        return orig_snap(root, wdir)

    monkeypatch.setattr(cli, "_snapshot_plugin_dir", spy_snap)
    now = 0.0
    poll = 0
    saved_manifest = (pdir / "plugin.json").read_bytes()

    def fake_sleep(_seconds: float) -> None:
        nonlocal now, poll
        poll += 1
        if poll == 1:
            snap_polls.clear()
            (pdir / "plugin.json").write_text("{broken json", encoding="utf-8")
            now = 1.0  # triggers snapshot failure #1 -> backoff 0.5s -> next_retry_at = 1.5
        elif poll == 2:
            now = 1.2  # throttled
        elif poll == 3:
            now = 1.4  # still throttled
        elif poll == 4:
            now = 1.6  # retries and fails #2 -> backoff 1.0s -> next_retry_at = 2.6
        elif poll == 5:
            now = 2.0  # throttled
        elif poll == 6:
            (pdir / "plugin.json").write_bytes(saved_manifest)
            now = 2.7  # retries and recovers

    try:
        rc = cli.watch_and_install(
            pdir,
            url=url,
            api_key=secret,
            yes=True,
            interval=0.5,
            max_polls=6,
            sleep_fn=fake_sleep,
            monotonic_fn=lambda: now,
            poll_interval=0.01,
        )
        assert rc == 0
        # Only polls 1, 4, and 6 called _snapshot_plugin_dir; polls 2, 3, and 5 were throttled.
        assert sorted(set(snap_polls)) == [1, 4, 6]
        err_lines = [line for line in capsys.readouterr().err.splitlines() if line.startswith("error:")]
        assert len(err_lines) == 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_cli_dev_detects_edit_during_install(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pdir = tmp_path / "mid_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    secret = "mid-secret"
    state = _MockBazarrState(secret)
    edited = False

    def edit_during_first_install() -> None:
        nonlocal edited
        if not edited:
            edited = True
            py_file = pdir / "mid_ext.py"
            py_file.write_text(py_file.read_text(encoding="utf-8") + "\n# edited during install\n", encoding="utf-8")

    state.on_install_post = edit_during_first_install
    server, thread, url = _start_mock_bazarr(state)
    try:
        rc = cli.watch_and_install(
            pdir,
            url=url,
            api_key=secret,
            yes=True,
            interval=0.05,
            max_polls=2,
            sleep_fn=lambda _s: None,
            poll_interval=0.01,
        )
        assert rc == 0
        assert len(state.install_calls) == 2
        with zipfile.ZipFile(io.BytesIO(state.install_calls[0]["files"]["package"][1])) as zf1:
            assert b"edited during install" not in zf1.read("mid_ext.py")
        with zipfile.ZipFile(io.BytesIO(state.install_calls[1]["files"]["package"][1])) as zf2:
            assert b"edited during install" in zf2.read("mid_ext.py")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


# --------------------------------------------------------------------------- UI bridge JS and hygiene tests


def test_ui_bridge_static_safety() -> None:
    bridge_path = _ui_bridge_path()
    text = bridge_path.read_text(encoding="utf-8")
    assert "localStorage" not in text
    assert "sessionStorage" not in text
    assert "document.cookie" not in text
    assert "eval(" not in text
    assert "new Function" not in text

    dts_path = bridge_path.with_suffix(".d.ts")
    if dts_path.is_file():
        dts = dts_path.read_text(encoding="utf-8")
        assert "interface PluginBridge" in dts
        assert "callPanelAction" in dts


@pytest.mark.skipif(NODE_BIN is None, reason="node binary not available")
def test_ui_bridge_node_check_and_behavior() -> None:
    assert NODE_BIN is not None
    bridge_path = _ui_bridge_path()
    subprocess.run([NODE_BIN, "--check", str(bridge_path)], check=True)

    harness = r"""
const assert = require("node:assert/strict");
const plain = (value) => JSON.parse(JSON.stringify(value));
const eq = (actual, expected) => assert.deepEqual(plain(actual), plain(expected));
const fs = require("node:fs");
const vm = require("node:vm");

const code = fs.readFileSync(process.argv[1], "utf8");

function makeEnv() {
  const attrs = {};
  const styleProps = {};
  const listeners = new Set();
  const activeTimers = new Set();
  const sent = [];
  const parent = { postMessage(msg, origin) { sent.push({ msg, origin }); } };
  const sandbox = {
    parent,
    document: {
      documentElement: {
        setAttribute(k, v) { attrs[k] = v; },
        style: { setProperty(k, v) { styleProps[k] = v; }, colorScheme: "" },
      },
    },
    addEventListener(type, fn) { if (type === "message") listeners.add(fn); },
    removeEventListener(type, fn) { if (type === "message") listeners.delete(fn); },
    setTimeout(fn, ms) {
      const handle = setTimeout(() => { activeTimers.delete(handle); fn(); }, ms);
      activeTimers.add(handle);
      return handle;
    },
    clearTimeout(handle) {
      activeTimers.delete(handle);
      clearTimeout(handle);
    },
    Map,
    Set,
    Promise,
    Error,
    Object,
    Array,
    String,
    Boolean,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(code, sandbox, { filename: "bazarr-ui-bridge.v1.js" });
  return {
    sandbox,
    attrs,
    styleProps,
    listeners,
    activeTimers,
    sent,
    parent,
    dispatch(data, source = parent, ports = []) {
      for (const fn of Array.from(listeners)) fn({ data, source, ports });
    },
  };
}

(async () => {
  // 1. Standard bazarr:plugin-init handshake with --bz-* and legacy vars + CSS injection rejection.
  const env = makeEnv();
  const p = env.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000, rpcTimeoutMs: 2000 });
  assert.equal(env.sent.length, 1);
  eq(env.sent[0].msg, { type: "bazarr:plugin-ui-ready", protocolVersion: 1 });

  // Messages from unrelated, null, or undefined sources are ignored.
  env.dispatch({ type: "bazarr:plugin-init", pluginId: "spoof" }, {});
  env.dispatch({ type: "bazarr:plugin-init", pluginId: "spoof-null" }, null);
  for (const fn of env.listeners) fn({ data: { type: "bazarr:plugin-init", pluginId: "spoof-undef" }, source: undefined });
  assert.equal(env.attrs["data-color-scheme"], undefined);

  env.dispatch({
    type: "bazarr:plugin-init",
    protocolVersion: 1,
    hostVersion: "2.8.3",
    sdkVersion: "0.3.0",
    pluginId: "demo",
    panelKind: "settings",
    target: null,
    theme: {
      colorScheme: "dark",
      tokens: { "--bz-surface-base": "#121125", "--bz-bad": "url(https://evil.example)" },
      vars: { "--accent": "#e68a00" },
    },
    config: { note: "hello" },
    secretsConfigured: { api_key: true },
    trusted: false,
    schema: { title: "Demo" },
  });

  const bridge = await p;
  assert.equal(bridge.pluginId, "demo");
  assert.equal(bridge.protocolVersion, 1);
  assert.equal(bridge.panelKind, "settings");
  assert.equal(bridge.trusted, false);
  assert.equal(env.attrs["data-color-scheme"], "dark");
  assert.equal(env.styleProps["--bz-surface-base"], "#121125");
  assert.equal(env.styleProps["--bg"], "#121125");
  assert.equal(env.styleProps["--bz-action-bg"], "#e68a00");
  assert.equal(env.styleProps["--bz-bad"], undefined);

  // save()
  const saveP = bridge.save({ note: "next" }, { secrets: { api_key: "x" }, clearSecrets: [] });
  const saveMsg = env.sent.at(-1).msg;
  assert.equal(saveMsg.type, "bazarr:plugin-settings-save");
  eq(saveMsg.config, { note: "next" });
  env.dispatch({ type: "bazarr:plugin-rpc-result", id: saveMsg.id, ok: true, data: { config: { note: "next" }, secretsConfigured: { api_key: true }, enabled: true, available: true, configured: true, reason: "", trusted: false }, error: null });
  await saveP;
  assert.equal(bridge.config.note, "next");

  // test(), callAction(), getOptions(), callPanelAction()
  const testP = bridge.test();
  const testMsg = env.sent.at(-1).msg;
  assert.equal(testMsg.type, "bazarr:plugin-settings-test");
  env.dispatch({ type: "bazarr:plugin-rpc-result", id: testMsg.id, ok: true, data: { ok: true }, error: null });
  eq(await testP, { ok: true });

  const actP = bridge.callAction("ping", { n: 1 });
  const actMsg = env.sent.at(-1).msg;
  assert.equal(actMsg.type, "bazarr:plugin-settings-action");
  assert.equal(actMsg.actionId, "ping");
  env.dispatch({ type: "bazarr:plugin-rpc-result", id: actMsg.id, ok: false, data: null, error: "denied", code: "rate_limited" });
  await assert.rejects(actP, (err) => {
    assert.equal(err.name, "BazarrPluginUIError");
    assert.equal(err.message, "denied");
    assert.equal(err.code, "rate_limited");
    return true;
  });

  const optP = bridge.getOptions("model", { provider: "openai" });
  const optMsg = env.sent.at(-1).msg;
  assert.equal(optMsg.type, "bazarr:plugin-settings-options");
  assert.equal(optMsg.field, "model");
  env.dispatch({ type: "bazarr:plugin-rpc-result", id: optMsg.id, ok: true, data: ["m1"], error: null });
  eq(await optP, ["m1"]);

  const panelP = bridge.callPanelAction("inspect", { verbose: true });
  const panelMsg = env.sent.at(-1).msg;
  assert.equal(panelMsg.type, "bazarr:plugin-panel-action");
  assert.equal(panelMsg.action, "inspect");
  assert.equal("target" in panelMsg, false);
  env.dispatch({ type: "bazarr:plugin-rpc-result", id: panelMsg.id, ok: true, data: { ok: true }, error: null });
  eq(await panelP, { ok: true });

  // toast, setDirty, download
  bridge.toast("Saved", "success", "Done");
  const toastMsg = env.sent.at(-1).msg;
  assert.equal(toastMsg.type, "bazarr:plugin-toast");
  assert.equal(toastMsg.level, "success");
  assert.equal(toastMsg.kind, "success");
  bridge.setDirty(true);
  eq(env.sent.at(-1).msg, { type: "bazarr:plugin-dirty", dirty: true });
  bridge.download("out.json", "{}", "application/json");
  assert.equal(env.sent.at(-1).msg.type, "bazarr:plugin-download");

  // onThemeChange and onUpdate
  let seenTheme = null;
  const offTheme = bridge.onThemeChange((t) => { seenTheme = t; });
  env.dispatch({ type: "bazarr:plugin-theme", theme: { colorScheme: "light", tokens: { "--bz-surface-base": "#ffffff" } } });
  assert.equal(seenTheme.colorScheme, "light");
  assert.equal(env.attrs["data-color-scheme"], "light");
  offTheme();

  let seenUpdate = null;
  bridge.onUpdate((u) => { seenUpdate = u; });
  env.dispatch({ type: "bazarr:plugin-update", config: { note: "pushed" } });
  assert.equal(seenUpdate.config.note, "pushed");

  // destroy rejects pending RPCs and removes listener.
  const inflight = bridge.test();
  bridge.destroy();
  await assert.rejects(inflight, /destroyed/i);
  assert.equal(env.listeners.size, 0);

  // 2. Also accepts bazarr:plugin-ui-init for media panels, falling back to pluginId when name is omitted.
  const env2 = makeEnv();
  const p2 = env2.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000 });
  env2.dispatch({ type: "bazarr:plugin-ui-init", protocolVersion: 1, pluginId: "m", panelKind: "media", target: { media_type: "movie", id: 7 } });
  const b2 = await p2;
  assert.equal(b2.panelKind, "media");
  assert.equal(b2.name, "m");
  eq(b2.target, { media_type: "movie", id: 7 });
  b2.destroy();

  // 3. Uses trimmed human name when initData spreads name into bazarr:plugin-init, and falls back on blank name.
  const env3 = makeEnv();
  const p3 = env3.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000 });
  env3.dispatch({ type: "bazarr:plugin-init", protocolVersion: 1, pluginId: "my_ext", name: "  My Media Label  ", panelKind: "media", target: { media_type: "movie", id: 9 } });
  const b3 = await p3;
  assert.equal(b3.name, "My Media Label");
  assert.equal(b3.init.name, "My Media Label");
  b3.destroy();

  const env4 = makeEnv();
  const p4 = env4.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000 });
  env4.dispatch({ type: "bazarr:plugin-init", protocolVersion: 1, pluginId: "my_ext", name: "   ", panelKind: "media", target: { media_type: "movie", id: 10 } });
  const b4 = await p4;
  assert.equal(b4.name, "my_ext");
  b4.destroy();

  // 5. Document-bound MessagePort transferred in bazarr:plugin-init isolates RPCs and ignores window messages.
  const env5 = makeEnv();
  const capturedListeners = [];
  const origAdd = env5.sandbox.addEventListener;
  env5.sandbox.addEventListener = (type, fn) => {
    if (type === "message") capturedListeners.push(fn);
    origAdd(type, fn);
  };
  const p5 = env5.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000, rpcTimeoutMs: 2000 });
  assert.equal(env5.sent.length, 1);
  eq(env5.sent[0].msg, { type: "bazarr:plugin-ui-ready", protocolVersion: 1 });
  const channel = new MessageChannel();
  const portReceived = [];
  channel.port1.onmessage = (ev) => {
    portReceived.push(ev.data);
    if (ev.data.type === "bazarr:plugin-settings-save") {
      channel.port1.postMessage({
        type: "bazarr:plugin-rpc-result",
        id: ev.data.id,
        ok: true,
        data: { config: ev.data.config },
        error: null,
      });
    }
  };
  channel.port1.start();
  env5.dispatch(
    { type: "bazarr:plugin-init", protocolVersion: 1, pluginId: "port_ext", panelKind: "settings", config: { note: "init" } },
    env5.parent,
    [channel.port2]
  );
  const b5 = await p5;
  assert.equal(env5.listeners.size, 0);
  // Even calling the detached window listener directly with parentWindow source must be ignored after port bind.
  assert.equal(capturedListeners.length, 1);
  let portTheme = null;
  b5.onThemeChange((t) => { portTheme = t; });
  for (const fn of capturedListeners) {
    fn({ data: { type: "bazarr:plugin-update", config: { note: "hijacked" } }, source: env5.parent });
    fn({ data: { type: "bazarr:plugin-theme", theme: { colorScheme: "light" } }, source: env5.parent });
  }
  assert.equal(b5.config.note, "init");
  assert.equal(portTheme, null);

  await b5.save({ note: "via-port" });
  b5.toast("Hi", "info");
  b5.setDirty(true);
  channel.port1.postMessage({ type: "bazarr:plugin-theme", theme: { colorScheme: "light", tokens: { "--bz-surface-base": "#fff" } } });
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(env5.sent.length, 1);
  assert.deepEqual(portReceived.map((m) => m.type), ["bazarr:plugin-settings-save", "bazarr:plugin-toast", "bazarr:plugin-dirty"]);
  assert.equal(b5.config.note, "via-port");
  assert.equal(portTheme.colorScheme, "light");
  b5.destroy();
  channel.port1.close();

  // 6. connect() is idempotent until destroy() is called (never sends duplicate bazarr:plugin-ui-ready).
  const env6 = makeEnv();
  const p6a = env6.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000, rpcTimeoutMs: 2000 });
  const p6b = env6.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000, rpcTimeoutMs: 2000 });
  assert.strictEqual(p6a, p6b);
  assert.equal(env6.sent.length, 1);
  env6.dispatch({ type: "bazarr:plugin-init", protocolVersion: 1, pluginId: "idem", panelKind: "settings" });
  const b6 = await p6a;
  const p6c = env6.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000, rpcTimeoutMs: 2000 });
  assert.strictEqual(p6c, p6a);
  assert.strictEqual(await p6b, b6);
  assert.strictEqual(await p6c, b6);
  assert.equal(env6.sent.length, 1);
  b6.destroy();
  const p6d = env6.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000, rpcTimeoutMs: 2000 });
  assert.notStrictEqual(p6d, p6a);
  assert.equal(env6.sent.length, 2);
  env6.dispatch({ type: "bazarr:plugin-init", protocolVersion: 1, pluginId: "idem", panelKind: "settings" });
  const b6d = await p6d;
  b6d.destroy();

  // 7. Synchronous postMessage throw cleans up timer, listener, and cached promise for immediate retry.
  const env7 = makeEnv();
  const origPost = env7.parent.postMessage;
  let shouldThrow = true;
  env7.parent.postMessage = (msg, origin) => {
    if (shouldThrow) {
      shouldThrow = false;
      throw new Error("SyntaxError: invalid targetOrigin");
    }
    origPost(msg, origin);
  };
  const p7fail = env7.sandbox.BazarrPluginUI.connect({ timeoutMs: 60000, targetOrigin: "not-an-origin" });
  await assert.rejects(p7fail, /invalid targetOrigin/);
  assert.equal(env7.listeners.size, 0);
  assert.equal(env7.activeTimers.size, 0);
  assert.equal(env7.sent.length, 0);

  const p7ok = env7.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000, targetOrigin: "*" });
  assert.notStrictEqual(p7ok, p7fail);
  assert.equal(env7.sent.length, 1);
  eq(env7.sent[0].msg, { type: "bazarr:plugin-ui-ready", protocolVersion: 1 });
  env7.dispatch({ type: "bazarr:plugin-init", protocolVersion: 1, pluginId: "retry_ok", panelKind: "settings" });
  const b7 = await p7ok;
  assert.equal(b7.pluginId, "retry_ok");
  b7.destroy();
  assert.equal(env7.listeners.size, 0);
  assert.equal(env7.activeTimers.size, 0);

  // Also verify timeout clears cached promise, timer, and listener cleanly.
  const p7to = env7.sandbox.BazarrPluginUI.connect({ timeoutMs: 15 });
  await assert.rejects(p7to, (err) => err.code === "timeout");
  assert.equal(env7.listeners.size, 0);
  assert.equal(env7.activeTimers.size, 0);
  const p7after = env7.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000 });
  assert.notStrictEqual(p7after, p7to);
  env7.dispatch({ type: "bazarr:plugin-init", protocolVersion: 1, pluginId: "after_to", panelKind: "settings" });
  (await p7after).destroy();

  // 8. normalizeInit preserves all 4 panelKind values (defaulting unknown to "settings") and normalizes panelId.
  const kindCases = [
    ["settings", "settings"],
    ["media", "media"],
    ["page", "page"],
    ["dashboard_widget", "dashboard_widget"],
    ["sidebar", "settings"],
    [undefined, "settings"],
  ];
  for (const [rawKind, expectedKind] of kindCases) {
    const env8 = makeEnv();
    const p8 = env8.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000 });
    env8.dispatch({ type: "bazarr:plugin-init", protocolVersion: 1, pluginId: "slots", panelKind: rawKind, panelId: "overview" });
    const b8 = await p8;
    assert.equal(b8.panelKind, expectedKind);
    assert.equal(b8.init.panelKind, expectedKind);
    assert.equal(b8.panelId, "overview");
    assert.equal(b8.init.panelId, "overview");
    b8.destroy();
  }
  for (const [rawId, expectedId] of [["summary", "summary"], ["", null], [null, null], [42, null], [undefined, null]]) {
    const env8id = makeEnv();
    const p8id = env8id.sandbox.BazarrPluginUI.connect({ timeoutMs: 2000 });
    env8id.dispatch({ type: "bazarr:plugin-init", protocolVersion: 1, pluginId: "slots", panelKind: "dashboard_widget", panelId: rawId });
    const b8id = await p8id;
    assert.equal(b8id.panelId, expectedId);
    assert.equal(b8id.init.panelId, expectedId);
    b8id.destroy();
  }
  console.log("bridge-ok");
})().catch((err) => { console.error(err); process.exit(1); });
"""
    proc = subprocess.run([NODE_BIN, "-e", harness, str(bridge_path)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "bridge-ok" in proc.stdout


@pytest.mark.skipif(NODE_BIN is None, reason="node binary not available")
def test_scaffolded_ui_title_uses_name_or_plugin_id(tmp_path: Path) -> None:
    assert NODE_BIN is not None
    pdir = tmp_path / "sample_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension", "--name", "Sample Extension", "--with-ui"]) == 0
    bridge_path = _ui_bridge_path()
    app_path = pdir / "ui" / "app.js"
    harness = r"""
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");

const bridgeCode = fs.readFileSync(process.argv[1], "utf8");
const appCode = fs.readFileSync(process.argv[2], "utf8");

function makeEl(initialText = "") {
  const classes = new Set();
  return {
    textContent: initialText,
    value: "",
    classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c), has: (c) => classes.has(c) },
    addEventListener() {},
  };
}

async function runCase(initMsg) {
  const els = {
    "panel-title": makeEl("Sample Extension"),
    "panel-subtitle": makeEl(""),
    "media-view": makeEl(),
    "settings-view": makeEl(),
    "target-type": makeEl(),
    "target-id": makeEl(),
    "btn-media-ping": makeEl(),
    "input-note": makeEl(),
    "btn-save": makeEl(),
    "btn-test": makeEl(),
    "btn-ping": makeEl(),
    "status-line": makeEl(),
  };
  const listeners = new Set();
  const parent = { postMessage() {} };
  const sandbox = {
    parent,
    document: {
      readyState: "complete",
      documentElement: { setAttribute() {}, style: { setProperty() {}, colorScheme: "" } },
      getElementById: (id) => els[id] || null,
      addEventListener() {},
    },
    addEventListener(type, fn) { if (type === "message") listeners.add(fn); },
    removeEventListener(type, fn) { if (type === "message") listeners.delete(fn); },
    setTimeout,
    clearTimeout,
    Map,
    Set,
    Promise,
    Error,
    Object,
    Array,
    String,
    Boolean,
  };
  sandbox.window = sandbox;
  sandbox.globalThis = sandbox;
  vm.runInNewContext(bridgeCode, sandbox, { filename: "bazarr-ui-bridge.v1.js" });
  vm.runInNewContext(appCode, sandbox, { filename: "app.js" });
  for (const fn of listeners) fn({ data: initMsg, source: parent });
  await new Promise((resolve) => setTimeout(resolve, 10));
  return els;
}

(async () => {
  const mediaNamed = await runCase({
    type: "bazarr:plugin-init",
    protocolVersion: 1,
    pluginId: "sample_ext",
    name: "Sample Media Panel",
    panelKind: "media",
    target: { media_type: "movie", id: 42 },
  });
  assert.equal(mediaNamed["panel-title"].textContent, "Sample Media Panel");

  const mediaFallback = await runCase({
    type: "bazarr:plugin-init",
    protocolVersion: 1,
    pluginId: "sample_ext",
    panelKind: "media",
    target: { media_type: "series", id: 7 },
  });
  assert.equal(mediaFallback["panel-title"].textContent, "sample_ext");

  const settingsNamed = await runCase({
    type: "bazarr:plugin-init",
    protocolVersion: 1,
    pluginId: "sample_ext",
    name: "Sample Extension",
    panelKind: "settings",
    config: { note: "hi" },
  });
  assert.equal(settingsNamed["panel-title"].textContent, "Sample Extension");
  console.log("scaffold-title-ok");
})().catch((err) => { console.error(err); process.exit(1); });
"""
    proc = subprocess.run([NODE_BIN, "-e", harness, str(bridge_path), str(app_path)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "scaffold-title-ok" in proc.stdout


def test_matches_no_proxy_ipv6_and_ports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "NO_PROXY",
        "2001:db8::1,[2001:db8::2]:6767,example.local:8080,web.local:80,tls.local:443,.internal.lan,10.0.0.1",
    )
    assert cli._matches_no_proxy("2001:db8::1") is True
    assert cli._matches_no_proxy("2001:db8::1", "http", 9999) is True
    assert cli._matches_no_proxy("2001:db8::") is False
    assert cli._matches_no_proxy("2001:db8::2", "http", 6767) is True
    assert cli._matches_no_proxy("2001:db8::2", "http", 6768) is False
    assert cli._matches_no_proxy("2001:db8::2") is False
    assert cli._matches_no_proxy("example.local", "http", 8080) is True
    assert cli._matches_no_proxy("example.local", "http", 9090) is False
    assert cli._matches_no_proxy("example.local", "http", None) is False
    assert cli._matches_no_proxy("web.local", "http", None) is True
    assert cli._matches_no_proxy("web.local", "https", None) is False
    assert cli._matches_no_proxy("tls.local", "https", None) is True
    assert cli._matches_no_proxy("tls.local", "http", None) is False
    assert cli._matches_no_proxy("api.internal.lan", "https", 8443) is True
    assert cli._matches_no_proxy("sub.10.0.0.1", "http", 80) is False
    assert cli._matches_no_proxy("other.example", "http", 80) is False


def test_build_opener_authoritative_proxy_routing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTP_PROXY", "http://alice:s%40cret@proxy.example:3128")
    monkeypatch.setenv("NO_PROXY", "10.0.0.1,example.local:8080")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("http_proxy", raising=False)
    # Poison stdlib proxy_bypass to prove _build_opener never defers to it.
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _host: True)

    def _route(url: str) -> tuple[str, str, str | None, int]:
        opener = cli._build_opener(url)
        proxy_handlers = [h for h in opener.handlers if isinstance(h, urllib.request.ProxyHandler)]
        seen: dict[str, Any] = {}

        class _RecordHTTP(urllib.request.HTTPHandler):
            handler_order = 400

            def http_open(self, req: urllib.request.Request) -> Any:
                seen["host"] = req.host
                seen["selector"] = req.selector
                seen["auth"] = req.get_header("Proxy-authorization")
                resp = urllib.response.addinfourl(io.BytesIO(b"{}"), Message(), url, code=200)
                resp.msg = "OK"
                return resp

        opener.add_handler(_RecordHTTP())
        opener.open(urllib.request.Request(url))
        return seen["host"], seen["selector"], seen["auth"], len(proxy_handlers)

    # IP-literal suffix must NOT match NO_PROXY=10.0.0.1; must use proxy.
    host, selector, auth, count = _route("http://sub.10.0.0.1:8080/api")
    assert (host, selector, count) == ("proxy.example:3128", "http://sub.10.0.0.1:8080/api", 1)
    assert auth is not None and auth.startswith("Basic ")

    # Port mismatch must use proxy.
    host, selector, _, count = _route("http://example.local:9090/api")
    assert (host, selector, count) == ("proxy.example:3128", "http://example.local:9090/api", 1)

    # Exact port match bypasses proxy (OpenerDirector omits empty ProxyHandler({}) from handlers).
    host, selector, auth, count = _route("http://example.local:8080/api")
    assert (host, selector, auth, count) == ("example.local:8080", "/api", None, 0)

    # Exact IP match and loopback bypass proxy.
    assert _route("http://10.0.0.1:8080/api")[:2] == ("10.0.0.1:8080", "/api")
    assert _route("http://127.0.0.1:6767/api")[:2] == ("127.0.0.1:6767", "/api")


def test_publish_workflow_and_docs_hygiene() -> None:
    publish_yml = REPO_ROOT / ".github" / "workflows" / "publish.yml"
    if publish_yml.is_file():
        yml = publish_yml.read_text(encoding="utf-8")
        assert '"v*"' in yml or "'v*'" in yml
        assert re.search(r"pypa/gh-action-pypi-publish@[0-9a-f]{40}\b", yml)
        assert "persist-credentials: false" in yml
        assert "id-token: write" in yml
        assert "python -m build" in yml
        assert "dist/*" in yml

    checked_paths = [
        REPO_ROOT / "README.md",
        REPO_ROOT / "CHANGELOG.md",
        REPO_ROOT / "docs" / "BUILDING_PLUGINS.md",
        REPO_ROOT / "docs" / "UI_BRIDGE.md",
        REPO_ROOT / "docs" / "PUBLISHING.md",
        REPO_ROOT / "docs" / "STABILITY.md",
        REPO_ROOT / "src" / "bazarr_plugin_sdk" / "manifest_schema.py",
        REPO_ROOT / "src" / "bazarr_plugin_sdk" / "cli.py",
        REPO_ROOT / "src" / "bazarr_plugin_sdk" / "ui" / "bazarr-ui-bridge.v1.js",
        REPO_ROOT / "src" / "bazarr_plugin_sdk" / "ui" / "bazarr-ui-bridge.v1.d.ts",
        REPO_ROOT / "tests" / "test_cli_and_schema.py",
    ]
    extra_forbidden = [
        term.strip().lower() for term in os.environ.get("BAZARR_SDK_FORBIDDEN_TERMS", "").split(",") if term.strip()
    ]
    coauthor_marker = "co-authored-" + "by:"
    internal_doc_re = re.compile(r"\b(?:PRD|ADR)-\d+\b")
    for path in checked_paths:
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        assert "\u2014" not in text, f"em dash found in {path}"
        assert "\u2013" not in text, f"en dash found in {path}"
        assert "\u00b7" not in text, f"middle dot found in {path}"
        lower = text.lower()
        assert coauthor_marker not in lower, f"co-author trailer found in {path}"
        assert internal_doc_re.search(text) is None, f"internal doc reference found in {path}"
        for term in extra_forbidden:
            assert term not in lower, f"forbidden term {term!r} found in {path}"


def test_docs_hygiene_honors_forbidden_terms_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BAZARR_SDK_FORBIDDEN_TERMS", "BazarrPluginUI")
    with pytest.raises(AssertionError, match="forbidden term"):
        test_publish_workflow_and_docs_hygiene()


# --------------------------------------------------------------------------- authenticated CLI dev loop tests


class _MockAuthBazarrState:
    def __init__(
        self,
        api_key: str,
        *,
        mode: str = "form",
        username: str = "admin",
        password: str = "s3cr3t-pass",
        include_auth_type_in_403: bool = True,
        settings_username: str | None = None,
        settings_status: int = 200,
    ) -> None:
        self.api_key = api_key
        self.mode = mode
        self.expected_username = username
        self.expected_password = password
        self.include_auth_type_in_403 = include_auth_type_in_403
        self.settings_username = settings_username
        self.settings_status = settings_status
        self.session_cookie_name = "session"
        self.session_cookie_value = "sess-cookie-token-xyz"
        self.confirmed_cookie_value = "sess-cookie-confirmed-xyz"
        self.cookie_secure = False
        self.omit_cookie = False
        self.login_fail_status: int | None = None
        self.confirm_fail_status: int | None = None
        self.retry_after: str | None = None
        self.echo_secrets_in_error = False
        self.always_403_confirm = False
        self.logged_in_tokens: set[str] = set()
        self.confirmed_tokens: set[str] = set()
        self.last_digest = ""
        self.next_job_id = 500
        self.requests: list[tuple[str, str, dict[str, str], bytes]] = []
        self.account_actions: list[str] = []
        self.login_calls = 0
        self.confirm_calls = 0
        self.settings_calls = 0
        self.consent_calls = 0
        self.install_calls = 0
        self.job_calls = 0
        self.received_passwords: list[str] = []


def _start_mock_auth_bazarr(state: _MockAuthBazarrState) -> tuple[socketserver.TCPServer, threading.Thread, str]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _headers_lower(self) -> dict[str, str]:
            return {k.lower(): v for k, v in self.headers.items()}

        def _cookie_token(self) -> str | None:
            raw = self.headers.get("Cookie") or ""
            for part in raw.split(";"):
                name, sep, val = part.strip().partition("=")
                if sep and name == state.session_cookie_name:
                    return val
            return None

        def _send(
            self,
            status: int,
            payload: Any = None,
            *,
            extra_headers: list[tuple[str, str]] | None = None,
        ) -> None:
            raw = b"" if payload is None else json.dumps(payload).encode("utf-8")
            self.send_response(status)
            if payload is not None:
                self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for k, v in extra_headers or ():
                self.send_header(k, v)
            self.end_headers()
            if raw:
                self.wfile.write(raw)

        def _cookie_header(self, value: str) -> list[tuple[str, str]]:
            if state.omit_cookie:
                return []
            cookie = f"{state.session_cookie_name}={value}; HttpOnly; Path=/; SameSite=Lax"
            if state.cookie_secure:
                cookie += "; Secure"
            return [("Set-Cookie", cookie)]

        def _error_payload(self, msg: str) -> dict[str, Any]:
            if state.echo_secrets_in_error:
                pw = state.expected_password
                msg = (
                    f"{msg} raw={pw} qp={quote_plus(pw)} q={quote(pw, safe='')} "
                    f"auth={self.headers.get('Authorization', '')} "
                    f"cookie={self.headers.get('Cookie', '')} "
                    f"key={self.headers.get('X-API-KEY', '')}"
                )
            return {"error": msg}

        def _check_basic(self) -> bool:
            hdr = self.headers.get("Authorization") or ""
            if not hdr.startswith("Basic "):
                return False
            try:
                decoded = base64.b64decode(hdr[6:].strip()).decode("utf-8")
            except Exception:
                return False
            return decoded == f"{state.expected_username}:{state.expected_password}"

        def _check_api_key(self) -> bool:
            if self.headers.get("X-API-KEY") != state.api_key:
                self._send(401, {"error": "bad api key"})
                return False
            return True

        def _record(self, method: str, path: str, body: bytes) -> None:
            state.requests.append((method, path, self._headers_lower(), body))

        def do_POST(self) -> None:
            path = urlsplit(self.path).path
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length)
            self._record("POST", path, body)

            if path == "/api/system/account":
                form = parse_qs(body.decode("utf-8"), keep_blank_values=True)
                action = (form.get("action") or [""])[0]
                state.account_actions.append(action)
                if action != "login":
                    self._send(400, {"error": f"unexpected action {action}"})
                    return
                state.login_calls += 1
                user = (form.get("username") or [""])[0]
                pw = (form.get("password") or [""])[0]
                state.received_passwords.append(pw)
                if state.login_fail_status is not None:
                    hdrs = [("Retry-After", state.retry_after)] if state.retry_after else []
                    self._send(state.login_fail_status, self._error_payload("login rejected"), extra_headers=hdrs)
                    return
                if user != state.expected_username or pw != state.expected_password:
                    self._send(401, self._error_payload("invalid credentials"))
                    return
                token = state.session_cookie_value
                state.logged_in_tokens.add(token)
                self._send(204, None, extra_headers=self._cookie_header(token))
                return

            if not self._check_api_key():
                return

            if path == "/api/system/account/confirm":
                state.confirm_calls += 1
                form = parse_qs(body.decode("utf-8"), keep_blank_values=True)
                user = (form.get("username") or [state.expected_username])[0]
                pw = (form.get("password") or [""])[0]
                state.received_passwords.append(pw)
                if state.confirm_fail_status is not None:
                    hdrs = [("Retry-After", state.retry_after)] if state.retry_after else []
                    self._send(state.confirm_fail_status, self._error_payload("confirm rejected"), extra_headers=hdrs)
                    return
                if state.mode == "form":
                    tok = self._cookie_token()
                    if tok not in state.logged_in_tokens:
                        self._send(401, self._error_payload("not signed in"))
                        return
                elif state.mode == "basic":
                    if not self._check_basic():
                        self._send(403, self._error_payload("basic auth required"))
                        return
                if user != state.expected_username or pw != state.expected_password:
                    self._send(403, self._error_payload("wrong password"))
                    return
                confirmed_tok = state.confirmed_cookie_value
                if state.mode == "form":
                    state.logged_in_tokens.add(confirmed_tok)
                state.confirmed_tokens.add(confirmed_tok)
                self._send(204, None, extra_headers=self._cookie_header(confirmed_tok))
                return

            ctype = self.headers.get("Content-Type") or ""
            fields, files = _parse_multipart(ctype, body)

            if path == "/api/plugins/installations/local/consent":
                state.consent_calls += 1
                digest = "sha256:" + hashlib.sha256(files["package"][1]).hexdigest()
                state.last_digest = digest
                self._send(
                    200,
                    {
                        "plugin": {"id": "demo_ext", "name": "Demo Ext", "version": "0.1.0", "kind": "extension"},
                        "permissions": [],
                        "external_requirements": [],
                        "destinations": [],
                        "digest": digest,
                    },
                )
                return

            if path == "/api/plugins/installations/local":
                state.install_calls += 1
                needs_confirm = False
                if state.mode == "form":
                    tok = self._cookie_token()
                    needs_confirm = state.always_403_confirm or tok not in state.confirmed_tokens
                elif state.mode == "basic":
                    tok = self._cookie_token()
                    needs_confirm = (
                        state.always_403_confirm or not self._check_basic() or tok not in state.confirmed_tokens
                    )
                if needs_confirm:
                    payload: dict[str, Any] = {"code": "confirm_password", "message": "Password confirmation required."}
                    if state.include_auth_type_in_403 and state.mode in ("form", "basic"):
                        payload["auth_type"] = state.mode
                    self._send(403, payload)
                    return
                if fields.get("consent") != state.last_digest:
                    self._send(409, {"error": "consent changed"})
                    return
                state.next_job_id += 1
                self._send(202, {"job_id": state.next_job_id})
                return

            self._send(404, {"error": "not found"})

        def do_GET(self) -> None:
            parsed = urlsplit(self.path)
            self._record("GET", parsed.path, b"")
            if not self._check_api_key():
                return
            if parsed.path == "/api/system/settings":
                state.settings_calls += 1
                if state.settings_status != 200:
                    self._send(state.settings_status, {"error": "settings unavailable"})
                    return
                auth_obj: dict[str, Any] = {"type": None if state.mode == "none" else state.mode}
                if state.settings_username is not None:
                    auth_obj["username"] = state.settings_username
                self._send(200, {"auth": auth_obj})
                return
            if parsed.path == "/api/system/jobs":
                state.job_calls += 1
                jid = int(parse_qs(parsed.query)["id"][0])
                self._send(200, {"data": [{"job_id": jid, "status": "completed", "error": None}]})
                return
            self._send(404, {"error": "not found"})

    class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = ThreadingServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{port}"


def _stop_server(server: socketserver.TCPServer, thread: threading.Thread) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def _clear_auth_env(monkeypatch: pytest.MonkeyPatch, api_key: str) -> None:
    monkeypatch.setenv("BAZARR_API_KEY", api_key)
    monkeypatch.delenv("BAZARR_USERNAME", raising=False)
    monkeypatch.delenv("BAZARR_PASSWORD", raising=False)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)


def test_cli_auth_form_login_confirm_retry_and_settings_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pdir = tmp_path / "form_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    api_key = "api-form-1"
    _clear_auth_env(monkeypatch, api_key)

    # Login disabled: zero extra auth or settings requests.
    none_state = _MockAuthBazarrState(api_key, mode="none")
    srv0, th0, url0 = _start_mock_auth_bazarr(none_state)
    try:
        assert cli.main(["install", str(pdir), "--url", url0, "--yes", "--replace"]) == 0
        assert none_state.settings_calls == 0
        assert none_state.login_calls == 0
        assert none_state.confirm_calls == 0
        assert none_state.install_calls == 1
        assert "logout" not in none_state.account_actions
    finally:
        _stop_server(srv0, th0)

    # Form mode with 403 omitting auth_type and username coming from GET /api/system/settings.
    pw = "  p@ss word  "
    pw_file = tmp_path / "pw.txt"
    pw_file.write_text(f"{pw}\r\n", encoding="utf-8")
    state = _MockAuthBazarrState(
        api_key,
        mode="form",
        username="admin_cfg",
        password=pw,
        include_auth_type_in_403=False,
        settings_username="admin_cfg",
    )
    srv, th, url = _start_mock_auth_bazarr(state)
    try:
        rc = cli.main(["install", str(pdir), "--url", url, "--yes", "--replace", "--password-file", str(pw_file)])
        assert rc == 0, capsys.readouterr().err
        assert state.settings_calls == 1
        assert state.login_calls == 1
        assert state.confirm_calls == 1
        assert state.install_calls == 2
        assert state.received_passwords == [pw, pw]
        assert "logout" not in state.account_actions
        assert not any("authorization" in hdrs for _, _, hdrs, _ in state.requests)
        out = capsys.readouterr()
        assert pw not in out.out and pw not in out.err
    finally:
        _stop_server(srv, th)


def test_cli_auth_form_dev_reconfirm_and_401_relogin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pdir = tmp_path / "dev_form"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    api_key = "api-dev-form"
    _clear_auth_env(monkeypatch, api_key)
    state = _MockAuthBazarrState(api_key, mode="form", username="alice", password="pw-dev-1")
    srv, th, url = _start_mock_auth_bazarr(state)
    poll_idx = 0

    def fake_sleep(_seconds: float) -> None:
        nonlocal poll_idx
        poll_idx += 1
        py_file = pdir / "dev_form.py"
        if poll_idx == 1:
            # Simulate 600s password-confirmation expiry while session stays logged in.
            state.confirmed_tokens.clear()
            py_file.write_text(py_file.read_text(encoding="utf-8") + "\n# edit 1\n", encoding="utf-8")
        elif poll_idx == 2:
            # Simulate full session expiry forcing 401 -> action=login -> /confirm.
            state.logged_in_tokens.clear()
            state.confirmed_tokens.clear()
            py_file.write_text(py_file.read_text(encoding="utf-8") + "\n# edit 2\n", encoding="utf-8")

    try:
        rc = cli.watch_and_install(
            pdir,
            url=url,
            api_key=api_key,
            yes=True,
            interval=0.05,
            max_polls=2,
            sleep_fn=fake_sleep,
            poll_interval=0.01,
            username="alice",
            password="pw-dev-1",
        )
        assert rc == 0, capsys.readouterr().err
        # Deploy 1: login+confirm; Deploy 2: confirm only; Deploy 3: confirm(401)+login+confirm.
        assert state.login_calls == 2
        assert state.confirm_calls == 4
        assert state.install_calls == 6
        assert state.settings_calls == 0
        assert "logout" not in state.account_actions
    finally:
        _stop_server(srv, th)


def test_cli_auth_basic_confirm_retry_and_header_scoping(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pdir = tmp_path / "dev_basic"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    api_key = "api-basic-1"
    _clear_auth_env(monkeypatch, api_key)
    state = _MockAuthBazarrState(
        api_key,
        mode="basic",
        username="bob",
        password="basic-pw-1",
        include_auth_type_in_403=True,
        settings_username="bob",
    )
    srv, th, url = _start_mock_auth_bazarr(state)
    expected_basic = "Basic " + base64.b64encode(b"bob:basic-pw-1").decode("ascii")
    poll_idx = 0

    def fake_sleep(_seconds: float) -> None:
        nonlocal poll_idx
        poll_idx += 1
        if poll_idx == 1:
            state.confirmed_tokens.clear()
            py_file = pdir / "dev_basic.py"
            py_file.write_text(py_file.read_text(encoding="utf-8") + "\n# edit\n", encoding="utf-8")

    try:
        rc = cli.watch_and_install(
            pdir,
            url=url,
            api_key=api_key,
            yes=True,
            interval=0.05,
            max_polls=1,
            sleep_fn=fake_sleep,
            poll_interval=0.01,
            password="basic-pw-1",
        )
        assert rc == 0, capsys.readouterr().err
        assert state.login_calls == 0
        assert state.confirm_calls == 2
        assert state.settings_calls == 1
        assert "logout" not in state.account_actions

        allowed_paths = {"/api/system/account/confirm", "/api/plugins/installations/local"}
        for method, path, hdrs, _ in state.requests:
            if "authorization" in hdrs:
                assert path in allowed_paths, f"Authorization leaked to {method} {path}"
                assert hdrs["authorization"] == expected_basic
        # First consent, settings, and jobs must never carry Authorization.
        assert all(
            "authorization" not in hdrs
            for _, p, hdrs, _ in state.requests
            if p == "/api/plugins/installations/local/consent"
        )
        assert all("authorization" not in hdrs for _, p, hdrs, _ in state.requests if p == "/api/system/settings")
        assert all("authorization" not in hdrs for _, p, hdrs, _ in state.requests if p == "/api/system/jobs")
        # Every /confirm call must carry Authorization: Basic.
        assert all(
            hdrs.get("authorization") == expected_basic
            for _, p, hdrs, _ in state.requests
            if p == "/api/system/account/confirm"
        )
    finally:
        _stop_server(srv, th)


@pytest.mark.parametrize(
    ("case", "login_status", "confirm_status", "retry_after", "always_403"),
    [
        ("login_403", 403, None, None, False),
        ("confirm_429", None, 429, "300", False),
        ("second_confirm_403", None, None, None, True),
    ],
)
def test_cli_auth_fatal_errors_clear_password_and_do_not_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    case: str,
    login_status: int | None,
    confirm_status: int | None,
    retry_after: str | None,
    always_403: bool,
) -> None:
    pdir = tmp_path / f"fatal_{case}"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    api_key = "api-fatal-1"
    _clear_auth_env(monkeypatch, api_key)
    state = _MockAuthBazarrState(api_key, mode="form", username="alice", password="pw-fatal")
    state.login_fail_status = login_status
    state.confirm_fail_status = confirm_status
    state.retry_after = retry_after
    state.always_403_confirm = always_403
    srv, th, url = _start_mock_auth_bazarr(state)
    session = cli._AuthSession(url, api_key=api_key, username="alice", password="pw-fatal")

    def _must_not_sleep(_seconds: float) -> None:
        raise AssertionError(f"fatal auth failure {case} must not sleep/retry")

    try:
        rc = cli.watch_and_install(
            pdir,
            url=url,
            api_key=api_key,
            yes=True,
            max_polls=5,
            sleep_fn=_must_not_sleep,
            auth_session=session,
        )
        assert rc == 1
        err = capsys.readouterr().err
        assert session.password is None
        assert session.basic_header is None
        assert "pw-fatal" not in err
        assert "logout" not in state.account_actions
        if confirm_status == 429:
            assert "429" in err and "300" in err
        if always_403:
            assert state.install_calls == 2
            assert state.login_calls == 1
            assert state.confirm_calls == 1
    finally:
        session.clear()
        _stop_server(srv, th)


@pytest.mark.parametrize(
    ("mode", "cookie_secure", "omit_cookie"),
    [
        ("form", True, False),
        ("basic", True, False),
        ("form", False, True),
    ],
)
def test_cli_auth_secure_cookie_over_http_rejected(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
    cookie_secure: bool,
    omit_cookie: bool,
) -> None:
    pdir = tmp_path / f"sec_{mode}_{cookie_secure}_{omit_cookie}"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    api_key = "api-sec-cookie"
    _clear_auth_env(monkeypatch, api_key)
    state = _MockAuthBazarrState(api_key, mode=mode, username="alice", password="pw-sec")
    state.cookie_secure = cookie_secure
    state.omit_cookie = omit_cookie
    srv, th, url = _start_mock_auth_bazarr(state)
    session = cli._AuthSession(url, api_key=api_key, username="alice", password="pw-sec")
    try:
        rc = cli.watch_and_install(
            pdir,
            url=url,
            api_key=api_key,
            yes=True,
            max_polls=2,
            sleep_fn=lambda _s: (_ for _ in ()).throw(AssertionError("must not retry")),
            auth_session=session,
        )
        assert rc == 1
        err = capsys.readouterr().err
        assert "https://" in err
        assert "auth.cookie_secure" in err
        assert "auto" in err
        assert session.password is None
        assert "logout" not in state.account_actions
    finally:
        session.clear()
        _stop_server(srv, th)


def test_cli_auth_non_loopback_http_refusal_and_allow_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pdir = tmp_path / "remote_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    api_key = "api-remote-1"
    _clear_auth_env(monkeypatch, api_key)
    state = _MockAuthBazarrState(api_key, mode="form", username="alice", password="pw-remote")
    srv, th, local_url = _start_mock_auth_bazarr(state)
    remote_url = "http://192.0.2.10:6767"
    real_build_opener = cli._build_opener

    class _RewriteOpener:
        def __init__(self, inner: urllib.request.OpenerDirector) -> None:
            self._inner = inner

        def open(self, req: urllib.request.Request, timeout: float = 30.0) -> Any:
            rewritten = req.full_url.replace(remote_url, local_url, 1)
            new_req = urllib.request.Request(
                rewritten, data=req.data, headers=dict(req.header_items()), method=req.get_method()
            )
            for k, v in req.unredirected_hdrs.items():
                new_req.add_unredirected_header(k, v)
            return self._inner.open(new_req, timeout=timeout)

    monkeypatch.setattr(
        cli,
        "_build_opener",
        lambda url, *, cookie_jar=None: _RewriteOpener(real_build_opener(local_url, cookie_jar=cookie_jar)),
    )
    try:
        # Refused without --allow-insecure-password.
        rc_refuse = cli.watch_and_install(
            pdir,
            url=remote_url,
            api_key=api_key,
            yes=True,
            max_polls=2,
            sleep_fn=lambda _s: (_ for _ in ()).throw(AssertionError("must not retry")),
            username="alice",
            password="pw-remote",
        )
        assert rc_refuse == 1
        err = capsys.readouterr().err
        assert "--allow-insecure-password" in err
        assert state.login_calls == 0
        assert state.confirm_calls == 0

        # Allowed with --allow-insecure-password.
        rc_ok = cli.watch_and_install(
            pdir,
            url=remote_url,
            api_key=api_key,
            yes=True,
            max_polls=0,
            poll_interval=0.01,
            username="alice",
            password="pw-remote",
            allow_insecure_password=True,
        )
        assert rc_ok == 0, capsys.readouterr().err
        assert state.login_calls == 1
        assert state.confirm_calls == 1
        assert "logout" not in state.account_actions
    finally:
        _stop_server(srv, th)


def test_cli_auth_flags_validation_stdin_and_password_file_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pdir = tmp_path / "flags_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    api_key = "api-flags-1"
    _clear_auth_env(monkeypatch, api_key)

    # No raw --password CLI flag; --password-file and --password-stdin mutually exclusive.
    for sub in ("install", "dev"):
        with pytest.raises(SystemExit) as exc_raw:
            cli.main([sub, str(pdir), "--url", "http://127.0.0.1:6767", "--password", "nope"])
        assert exc_raw.value.code == 2
        with pytest.raises(SystemExit) as exc_mux:
            cli.main([sub, str(pdir), "--url", "http://127.0.0.1:6767", "--password-file", "a", "--password-stdin"])
        assert exc_mux.value.code == 2
    capsys.readouterr()

    # --password-stdin cannot be combined with --api-key-stdin and requires --yes.
    assert (
        cli.main(
            ["install", str(pdir), "--url", "http://127.0.0.1:6767", "--yes", "--api-key-stdin", "--password-stdin"]
        )
        == 1
    )
    assert "--api-key-stdin" in capsys.readouterr().err
    assert cli.main(["install", str(pdir), "--url", "http://127.0.0.1:6767", "--password-stdin"]) == 1
    assert "--yes" in capsys.readouterr().err

    # Empty stdin password, empty --username, empty --password-file.
    monkeypatch.setattr(sys, "stdin", io.StringIO("\r\n"))
    assert cli.main(["install", str(pdir), "--url", "http://127.0.0.1:6767", "--yes", "--password-stdin"]) == 1
    empty_pw_err = capsys.readouterr().err.lower()
    assert "empty" in empty_pw_err or "no password" in empty_pw_err
    assert cli.main(["install", str(pdir), "--url", "http://127.0.0.1:6767", "--yes", "--username", "   "]) == 1
    assert "--username" in capsys.readouterr().err
    assert cli.main(["install", str(pdir), "--url", "http://127.0.0.1:6767", "--yes", "--password-file", "  "]) == 1
    assert "--password-file" in capsys.readouterr().err

    # ':' in Basic username rejected fatally with no /confirm request.
    basic_state = _MockAuthBazarrState(api_key, mode="basic", username="bad:user", password="pw")
    bsrv, bth, burl = _start_mock_auth_bazarr(basic_state)
    try:
        assert cli.main(["install", str(pdir), "--url", burl, "--yes", "--username", "bad:user"]) == 1
        assert "':'" in capsys.readouterr().err
        assert basic_state.confirm_calls == 0
    finally:
        _stop_server(bsrv, bth)

    # --password-stdin strips ONLY trailing CR/LF (preserves surrounding spaces).
    spaced_pw = "  keep spaces  "
    form_state = _MockAuthBazarrState(api_key, mode="form", username="alice", password=spaced_pw)
    fsrv, fth, furl = _start_mock_auth_bazarr(form_state)
    try:
        monkeypatch.setenv("BAZARR_USERNAME", "alice")
        monkeypatch.setattr(sys, "stdin", io.StringIO(f"{spaced_pw}\r\n"))
        assert cli.main(["install", str(pdir), "--url", furl, "--yes", "--password-stdin"]) == 0
        assert form_state.received_passwords == [spaced_pw, spaced_pw]

        # Non-TTY with no password source lists all password mechanisms.
        form_state.confirmed_tokens.clear()
        form_state.logged_in_tokens.clear()
        monkeypatch.setattr(sys, "stdin", io.StringIO(""))
        assert cli.main(["install", str(pdir), "--url", furl, "--yes"]) == 1
        guidance = capsys.readouterr().err
        assert "--password-file" in guidance
        assert "--password-stdin" in guidance
        assert "BAZARR_PASSWORD" in guidance

        # --password-file is re-read on refresh when confirmation expires.
        pw_file = tmp_path / "rotating.pw"
        pw_file.write_text("  pw-one \n", encoding="utf-8")
        form_state.expected_password = "  pw-one "
        form_state.received_passwords.clear()
        form_state.logged_in_tokens.clear()
        form_state.confirmed_tokens.clear()

        def rotate_sleep(_seconds: float) -> None:
            pw_file.write_text(" pw-two  \r\n", encoding="utf-8")
            form_state.expected_password = " pw-two  "
            form_state.confirmed_tokens.clear()
            py_file = pdir / "flags_ext.py"
            py_file.write_text(py_file.read_text(encoding="utf-8") + "\n# rot\n", encoding="utf-8")

        rc_rot = cli.watch_and_install(
            pdir,
            url=furl,
            api_key=api_key,
            yes=True,
            max_polls=1,
            sleep_fn=rotate_sleep,
            poll_interval=0.01,
            username="alice",
            password_file=str(pw_file),
        )
        assert rc_rot == 0, capsys.readouterr().err
        assert "  pw-one " in form_state.received_passwords
        assert " pw-two  " in form_state.received_passwords
        assert "logout" not in form_state.account_actions
    finally:
        _stop_server(fsrv, fth)


@pytest.mark.parametrize("mode", ["form", "basic"])
def test_cli_auth_secret_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mode: str
) -> None:
    pdir = tmp_path / f"redact_{mode}"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    api_key = "api-redact-secret-77"
    password = "  p@ss&word +1/2  "
    basic_b64 = base64.b64encode(f"alice:{password}".encode("utf-8")).decode("ascii")
    _clear_auth_env(monkeypatch, api_key)
    monkeypatch.setenv("BAZARR_USERNAME", "alice")
    monkeypatch.setenv("BAZARR_PASSWORD", password)
    state = _MockAuthBazarrState(api_key, mode=mode, username="alice", password=password)
    state.confirm_fail_status = 403
    state.echo_secrets_in_error = True
    srv, th, url = _start_mock_auth_bazarr(state)
    try:
        rc = cli.main(["install", str(pdir), "--url", url, "--yes"])
        assert rc == 1
        captured = capsys.readouterr()
        combined = captured.out + captured.err
        assert "[REDACTED]" in captured.err
        for secret_token in (
            api_key,
            password,
            quote_plus(password),
            quote(password, safe=""),
            basic_b64,
            state.session_cookie_value,
        ):
            assert secret_token not in combined, f"secret leaked in {mode} mode: {secret_token!r}"
        assert "logout" not in state.account_actions
    finally:
        _stop_server(srv, th)


def test_cli_auth_non_utf8_inputs_and_retry_after_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    pdir = tmp_path / "bin_ext"
    assert cli.main(["init", str(pdir), "--kind", "extension"]) == 0
    capsys.readouterr()

    api_key = "api-bin-secret-1"
    _clear_auth_env(monkeypatch, api_key)

    # Non-UTF-8 --password-stdin and --api-key-stdin exit fatally without traceback.
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"prefix\xff\xfe"), encoding="utf-8"))
    assert cli.main(["install", str(pdir), "--url", "http://127.0.0.1:6767", "--yes", "--password-stdin"]) == 1
    err_pw_stdin = capsys.readouterr().err
    assert "UTF-8" in err_pw_stdin
    assert "0xff" not in err_pw_stdin and "prefix" not in err_pw_stdin

    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(b"key\xff\xfe"), encoding="utf-8"))
    assert cli.main(["install", str(pdir), "--url", "http://127.0.0.1:6767", "--yes", "--api-key-stdin"]) == 1
    err_key_stdin = capsys.readouterr().err
    assert "UTF-8" in err_key_stdin
    assert "0xff" not in err_key_stdin

    # Non-UTF-8 --api-key-file exits fatally without traceback.
    bad_key_file = tmp_path / "bad_key.bin"
    bad_key_file.write_bytes(b"k\x80\xff")
    assert (
        cli.main(["install", str(pdir), "--url", "http://127.0.0.1:6767", "--yes", "--api-key-file", str(bad_key_file)])
        == 1
    )
    assert "UTF-8" in capsys.readouterr().err

    # Non-UTF-8 --password-file exits fatally without retry in dev loop.
    bad_pw_file = tmp_path / "bad_pw.bin"
    bad_pw_file.write_bytes(b"secret\xff\xfe")
    state = _MockAuthBazarrState(api_key, mode="form", username="alice", password="pw")
    srv, th, url = _start_mock_auth_bazarr(state)
    try:
        rc_bin = cli.watch_and_install(
            pdir,
            url=url,
            api_key=api_key,
            yes=True,
            max_polls=3,
            sleep_fn=lambda _s: (_ for _ in ()).throw(AssertionError("non-UTF-8 password file must be fatal")),
            username="alice",
            password_file=str(bad_pw_file),
        )
        assert rc_bin == 1
        err_pw_file = capsys.readouterr().err
        assert "UTF-8" in err_pw_file
        assert "0xff" not in err_pw_file and "secret" not in err_pw_file
        assert state.login_calls == 0

        # 429 Retry-After header containing the cleared --password-file password must be redacted.
        file_pw = "file-only-pw@429"
        good_pw_file = tmp_path / "good_pw.txt"
        good_pw_file.write_text(f"{file_pw}\n", encoding="utf-8")
        state.expected_password = file_pw
        state.login_fail_status = None
        state.confirm_fail_status = 429
        state.retry_after = f"120 {file_pw} {quote_plus(file_pw)}"
        session = cli._AuthSession(url, api_key=api_key, username="alice", password_file=str(good_pw_file))
        rc_429 = cli.watch_and_install(
            pdir,
            url=url,
            api_key=api_key,
            yes=True,
            max_polls=3,
            sleep_fn=lambda _s: (_ for _ in ()).throw(AssertionError("429 must be fatal")),
            auth_session=session,
        )
        assert rc_429 == 1
        assert session.password is None
        err_429 = capsys.readouterr().err
        assert "429" in err_429 and "120" in err_429
        assert "[REDACTED]" in err_429
        assert file_pw not in err_429
        assert quote_plus(file_pw) not in err_429
        session.clear()

        # main() fallback redaction covers BAZARR_PASSWORD and _http_json redacts url.
        env_pw = "env-pw-fallback@1"
        monkeypatch.setenv("BAZARR_PASSWORD", env_pw)
        opener = cli._build_opener(url)
        with pytest.raises(cli.CliError) as url_exc:
            cli._http_json(
                opener,
                "GET",
                f"{url}/missing?leak={quote_plus(env_pw)}&raw={env_pw}",
                api_key=api_key,
                secrets=(env_pw, quote_plus(env_pw)),
            )
        msg = str(url_exc.value)
        assert env_pw not in msg and quote_plus(env_pw) not in msg
        assert "[REDACTED]" in msg

        monkeypatch.setattr(cli, "cmd_schema", lambda _args: (_ for _ in ()).throw(cli.CliError(f"boom {env_pw}")))
        assert cli.main(["schema"]) == 1
        err_main = capsys.readouterr().err
        assert env_pw not in err_main and "[REDACTED]" in err_main
        assert "logout" not in state.account_actions
    finally:
        _stop_server(srv, th)


def test_cli_auth_loopback_retry_destination_stdin_and_userinfo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import socket
    import subprocess
    import sys

    # localhost.localdomain is never trusted for HTTP password transmission; localhost must resolve to loopback.
    assert cli._is_verified_loopback_host("127.0.0.1") is True
    assert cli._is_verified_loopback_host("::1") is True
    assert cli._is_verified_loopback_host("localhost.localdomain") is False
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.10", 80))],
    )
    assert cli._is_verified_loopback_host("localhost", 80) is False
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))],
    )
    assert cli._is_verified_loopback_host("localhost", 80) is True
    sess_ld = cli._AuthSession("http://localhost.localdomain:6767", api_key="k", password="pw")
    with pytest.raises(cli.CliError) as ld_exc:
        cli._authenticate_and_confirm(sess_ld, "form")
    assert ld_exc.value.fatal is True
    assert "non-loopback" in str(ld_exc.value)
    assert sess_ld.password is None

    # _AuthSession bound to scheme, host, effective port, and base path.
    pkg = tmp_path / "pkg.zip"
    pkg.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    https_sess = cli._AuthSession("https://example.com/bazarr", api_key="k", password="pw")
    https_sess.auth_type = "basic"
    https_sess.basic_header = "Basic dXNlcjpwdw=="
    for other_url in (
        "http://example.com/bazarr",
        "https://evil.example/bazarr",
        "https://example.com:8443/bazarr",
        "https://example.com/other",
    ):
        with pytest.raises(cli.CliError) as mis_exc:
            cli.install_package(pkg, url=other_url, api_key="k", yes=True, auth_session=https_sess)
        assert mis_exc.value.fatal is True
        assert "does not match" in str(mis_exc.value)

    # Embedded URL credentials rejected and structurally redacted.
    with pytest.raises(cli.CliError) as ui_exc:
        cli._AuthSession("https://alice:topsecret@example.com", api_key="k")
    assert ui_exc.value.fatal is True
    assert "topsecret" not in str(ui_exc.value)
    sanitized = cli._sanitize_secrets("failed https://alice:s3cr3t@example.com/a?apikey=xyz&password=pqr", ())
    assert "s3cr3t" not in sanitized and "xyz" not in sanitized and "pqr" not in sanitized

    # Password file preserves embedded CR and strips only trailing CR/LF; real subprocess rejects invalid UTF-8 stdin.
    pw_file = tmp_path / "pw.bin"
    pw_file.write_bytes(b"keep\rmiddle \r\n\n")
    assert cli._read_password_file(str(pw_file)) == "keep\rmiddle "
    for flag in ("--password-stdin", "--api-key-stdin"):
        cmd = [
            sys.executable,
            "-B",
            "-m",
            "bazarr_plugin_sdk.cli",
            "install",
            "--url",
            "http://127.0.0.1:1",
            "--yes",
            flag,
            str(pkg),
        ]
        env = {k: v for k, v in os.environ.items() if k not in ("BAZARR_API_KEY", "BAZARR_PASSWORD")}
        env["PYTHONPATH"] = str(Path(cli.__file__).resolve().parents[1])
        env["BAZARR_API_KEY"] = "k"
        proc = subprocess.run(cmd, input=b"\xff\xfe\n", capture_output=True, env=env, timeout=30, check=False)
        assert proc.returncode == 1
        assert b"Traceback" not in proc.stderr
        assert b"not valid UTF-8" in proc.stderr

    # Retried install returning 429 is fatal and clears password, basic_header, and cookies.
    sess = cli._AuthSession("http://127.0.0.1:6767", api_key="k", username="u", password="pw")
    calls = []

    def fake_http_json(opener, method, url, **kwargs):
        calls.append((method, url))
        if url.endswith(cli.CONSENT_PATH):
            return 200, {"digest": "abc"}
        if url.endswith(cli.INSTALL_PATH) and len(calls) == 2:
            raise cli._ConfirmPasswordRequired("confirm", auth_type="basic")
        raise cli.CliError("HTTP 429 rate limited", status_code=429)

    def fake_auth(s, hint):
        s.auth_type = "basic"
        s.basic_header = "Basic dTpwdw=="

    monkeypatch.setattr(cli, "_http_json", fake_http_json)
    monkeypatch.setattr(cli, "_authenticate_and_confirm", fake_auth)
    with pytest.raises(cli.CliError) as r429:
        cli.install_package(pkg, url="http://127.0.0.1:6767", api_key="k", yes=True, auth_session=sess)
    assert r429.value.fatal is True
    assert sess.password is None and sess.basic_header is None and len(sess.cookie_jar) == 0


def test_cli_auth_pinning_settings_errors_urls_and_redaction(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import socket
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    # Single DNS lookup pinned for http://localhost (no second getaddrinfo / DNS rebinding).
    class _OkHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, format: str, *args: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _OkHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        lookups = 0

        def one_shot_gai(host, p, *a, **kw):
            nonlocal lookups
            lookups += 1
            if lookups == 1:
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port))]
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.10", port))]

        monkeypatch.setattr(socket, "getaddrinfo", one_shot_gai)
        sess = cli._AuthSession(f"http://localhost:{port}", api_key="k", password="pw")
        cli._ensure_password_transport(sess, sess.base_url)
        cli._ensure_password_transport(sess, sess.base_url)
        st, body = cli._http_json(sess.opener, "GET", f"http://localhost:{port}/ping", api_key="k")
        assert st == 200 and body == {"ok": True}
        assert lookups == 1
    finally:
        server.shutdown()
        server.server_close()

    # Cached Basic reuse over non-loopback http:// is blocked before sending.
    pkg = tmp_path / "pkg.zip"
    pkg.write_bytes(b"PK\x05\x06" + b"\x00" * 18)
    sent: list[str] = []

    def spy_http(opener, method, url, **kw):
        sent.append(url)
        return 200, {"digest": "abc"}

    monkeypatch.setattr(cli, "_http_json", spy_http)
    bad_sess = cli._AuthSession("http://example.com:6767", api_key="secret-api-key", password="pw")
    bad_sess.auth_type = "basic"
    bad_sess.basic_header = "Basic dTpwdw=="
    with pytest.raises(cli.CliError) as b_exc:
        cli.install_package(
            pkg, url="http://example.com:6767", api_key="secret-api-key", yes=True, auth_session=bad_sess
        )
    assert b_exc.value.fatal is True
    assert "non-loopback" in str(b_exc.value)
    assert bad_sess.basic_header is None and bad_sess.password is None
    assert all(not u.endswith(cli.INSTALL_PATH) for u in sent)

    # Settings discovery 401/403/429 raises fatal CliError and clears session.
    for code in (401, 403, 429):

        def fail_settings(opener, method, url, **kw):
            raise cli.CliError(f"HTTP {code}", status_code=code)

        monkeypatch.setattr(cli, "_http_json", fail_settings)
        s = cli._AuthSession("http://127.0.0.1:6767", api_key="k", password="pw")
        with pytest.raises(cli.CliError) as s_exc:
            cli._authenticate_and_confirm(s, None)
        assert s_exc.value.fatal is True and s_exc.value.status_code == code
        assert s.password is None

    # Empty query/fragment delimiters and malformed ports/IPv6 raise fatal CliError.
    for bad_url in (
        "http://127.0.0.1:6767?",
        "http://127.0.0.1:6767#",
        "http://127.0.0.1:6767/?",
        "http://127.0.0.1:abc",
        "http://127.0.0.1:99999",
        "http://127.0.0.1:0",
        "http://[::1",
    ):
        with pytest.raises(cli.CliError) as u_exc:
            cli._validate_base_url(bad_url)
        assert u_exc.value.fatal is True

    # Apostrophe userinfo, scheme-relative URLs, and apostrophe query values redacted.
    msg = "failed https://alice:o'brien@example.com/a and //bob:s3cr'3t@example.com/b?apikey=a'b&password=c'd"
    redacted = cli._sanitize_secrets(msg, ())
    for secret in ("o'brien", "brien", "s3cr'3t", "a'b", "c'd"):
        assert secret not in redacted, redacted

    # Percent-encoded / ambiguous hosts, embedded control chars, and malformed bracketed IPv6 rejected; literal IPs pinned.
    assert cli._validate_base_url("https://[::ffff:192.0.2.1]:6767/") == "https://[::ffff:192.0.2.1]:6767"
    assert cli._resolve_verified_loopback("127.0.0.1%2e0.0.1", 6767) is None
    assert cli._resolve_verified_loopback("127.0.0.1%evil.example", 6767) is None
    assert cli._resolve_verified_loopback("::1%25lo", 6767) is None
    assert cli._is_loopback_host("127.0.0.1%evil") is False
    for bad_auth in (
        "http://127.0.0.1%2e0.0.1:6767",
        "http://127.0.0.1%evil.example:6767",
        "http://[::1%25lo]:6767",
        "http://[::1]foo:6767",
        "http://[::1]x",
        "http://127.0.0.1:",
        "http://..:6767",
        "http://127.0.0.1\t:6767",
        "http://127.0.0.1\r\n:6767",
        "http://127.0.0.1:6767/ba\nzarr",
    ):
        with pytest.raises(cli.CliError) as a_exc:
            cli._validate_base_url(bad_auth)
        assert a_exc.value.fatal is True
    for leaky_url in (
        "http://alice:pa\ns3cr3tval@127.0.0.1:6767",
        "http://alice:pa\ts3cr3tval@127.0.0.1:6767",
        "http://alice:pa\rs3cr3tval@127.0.0.1:6767",
        "http://alice:pa s3cr3tval@127.0.0.1:6767",
    ):
        with pytest.raises(cli.CliError) as l_exc:
            cli._validate_base_url(leaky_url)
        assert "s3cr3tval" not in str(l_exc.value)
        assert "alice" not in str(l_exc.value)
    lit_sess = cli._AuthSession("http://127.0.0.1:6767", api_key="secret-api-key", password="pw")
    cli._ensure_password_transport(lit_sess, lit_sess.base_url)
    assert any(isinstance(h, cli._LoopbackPinnedHTTPHandler) for h in lit_sess.opener.handlers)
    with pytest.raises(cli.CliError) as unp_exc:
        lit_sess.opener.open("http://203.0.113.10:6767/ping", timeout=1)
    assert unp_exc.value.fatal is True
