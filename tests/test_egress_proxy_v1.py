"""Tests for bazarr.egress_proxy.v1, host.egress.v1, host.managed_service.v1, and VPN service_spec schema."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from bazarr_plugin_sdk import HostClient, PluginContext, egress_proxy
from bazarr_plugin_sdk.egress_proxy import (
    EGRESS_MODES,
    EGRESS_STATES,
    KIND_API,
    SPEC,
    EgressProxyPlugin,
)
from bazarr_plugin_sdk.egress_proxy import v1 as egress_proxy_v1
from bazarr_plugin_sdk.host import HOST_EGRESS, HOST_MANAGED_SERVICE
from bazarr_plugin_sdk.kinds import LIFECYCLE_METHOD_NAMES, get_kind
from bazarr_plugin_sdk.manifest_schema import (
    EGRESS_PROXY,
    KNOWN_KIND_APIS,
    KNOWN_KINDS,
    PERMISSIONS,
    SERVICE_EGRESS_ROUTING,
    SERVICE_HEALTH_MODES,
    SERVICE_LIFECYCLES,
    SERVICE_NETWORK_PROFILES,
    SERVICE_ROUTE_PROFILES,
    SERVICE_STATE_VOLUMES,
    ManifestValidationError,
    generate_plugin_json_schema,
    load_plugin_json_schema,
    validate_plugin_manifest,
)
from bazarr_plugin_sdk.testing import (
    ConformanceError,
    FakeHostState,
    LoopbackHost,
    run_conformance,
    run_egress_proxy_conformance,
)

ROOT = str(Path(__file__).resolve().parent.parent)


class SampleEgressProxyPlugin(EgressProxyPlugin):
    """Minimal generic egress proxy plugin for SDK conformance and RPC tests."""

    def describe(self) -> dict[str, Any]:
        return {"name": "Sample Egress Proxy", "modes": sorted(EGRESS_MODES)}

    def validate(self, config: dict[str, Any], ctx: PluginContext | None = None) -> dict[str, Any]:
        mode = config.get("mode", "disabled")
        if mode not in EGRESS_MODES:
            return {"valid": False, "errors": [f"unsupported mode: {mode}"]}
        return {"valid": True, "errors": []}

    async def resolve_route(
        self,
        config: dict[str, Any],
        secrets: dict[str, Any],
        ctx: PluginContext | None = None,
    ) -> dict[str, Any]:
        mode = config.get("mode", "external_proxy")
        if mode == "managed_service":
            return {
                "mode": "managed_service",
                "kill_switch": bool(config.get("kill_switch", True)),
                "bypass_rules": list(config.get("bypass_rules") or ["192.168.0.0/16"]),
                "service_plugin_id": config.get("service_plugin_id", "sample_daemon"),
                "runtime_env": {"VPN_TYPE": "wireguard"},
                "secret_files": {"/data/secrets/private_key": str(secrets.get("private_key", ""))},
            }
        return {
            "mode": mode,
            "kill_switch": bool(config.get("kill_switch", True)),
            "bypass_rules": list(config.get("bypass_rules") or []),
            "proxy_url": config.get("proxy_url", "http://127.0.0.1:8888"),
            "proxy_username": secrets.get("proxy_username"),
            "proxy_password": secrets.get("proxy_password"),
        }

    async def get_status(
        self,
        config: dict[str, Any],
        secrets: dict[str, Any],
        ctx: PluginContext | None = None,
    ) -> dict[str, Any]:
        assert ctx is not None
        client = HostClient(ctx)
        state = await client.egress.get_state()
        return {
            "state": state["state"],
            "mode": state.get("mode", "disabled"),
            "connected": state["state"] == "active",
            "kill_switch": bool(state.get("kill_switch", True)),
            "public_ip": "198.51.100.42" if state["state"] == "active" else None,
        }

    async def test(
        self,
        config: dict[str, Any],
        secrets: dict[str, Any],
        ctx: PluginContext | None = None,
    ) -> dict[str, Any]:
        assert ctx is not None
        client = HostClient(ctx)
        probe = await client.egress.probe_through_proxy("https://example.invalid/ip")
        return {
            "ok": bool(probe["ok"]),
            "message": "Proxy reachable" if probe["ok"] else "Proxy unreachable",
            "public_ip": (probe.get("json") or {}).get("ip"),
            "latency_ms": probe.get("latency_ms"),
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
        assert ctx is not None
        client = HostClient(ctx)
        if action == "apply":
            route = await self.resolve_route(config, secrets, ctx)
            return dict(await client.egress.apply_route(route))
        if action == "targets":
            return dict(await client.egress.list_local_targets())
        if action == "caps":
            return dict(await client.managed_service.host_capabilities())
        if action == "reconcile":
            sid = str((params or {}).get("service_plugin_id") or "sample_daemon")
            return dict(
                await client.managed_service.reconcile(
                    sid,
                    env={"STORAGE_FILEPATH": "/data/servers.json"},
                    secret_files={"/data/secrets/auth.toml": "token = 'abc'"},
                )
            )
        if action == "service_status":
            sid = str((params or {}).get("service_plugin_id") or "sample_daemon")
            return dict(await client.managed_service.status(sid))
        if action == "restart":
            sid = str((params or {}).get("service_plugin_id") or "sample_daemon")
            return dict(await client.managed_service.restart(sid))
        if action == "stop":
            sid = str((params or {}).get("service_plugin_id") or "sample_daemon")
            return dict(await client.managed_service.stop(sid, wipe_secrets=True))
        if action == "logs":
            sid = str((params or {}).get("service_plugin_id") or "sample_daemon")
            return dict(await client.managed_service.logs(sid, tail=int((params or {}).get("tail", 50))))
        if action == "sync_probe":
            # Exercise synchronous HostClient wrappers inside a sync helper
            def _sync_roundtrip() -> dict[str, Any]:
                st = client.egress.get_state_sync()
                tg = client.egress.list_local_targets_sync()
                pr = client.egress.probe_through_proxy_sync("https://example.invalid/sync")
                ap = client.egress.apply_route_sync({"mode": "external_proxy", "kill_switch": True})
                caps = client.managed_service.host_capabilities_sync()
                rec = client.managed_service.reconcile_sync("sync_daemon", env={"A": "1"})
                svc_st = client.managed_service.status_sync("sync_daemon")
                rst = client.managed_service.restart_sync("sync_daemon")
                logs = client.managed_service.logs_sync("sync_daemon", tail=10)
                stp = client.managed_service.stop_sync("sync_daemon", wipe_secrets=True)
                return {
                    "state": st["state"],
                    "targets": tg["targets"],
                    "probe_ok": pr["ok"],
                    "applied": ap["applied"],
                    "docker": caps["docker_available"],
                    "reconciled": rec["ok"],
                    "svc_running": svc_st["running"],
                    "restarted": rst["ok"],
                    "logs": logs["lines"],
                    "stopped": stp["state"],
                }

            return await asyncio.to_thread(_sync_roundtrip)
        return {"ok": True, "action": action, "params": params, "target": target}


def _service_manifest(**spec_overrides: Any) -> dict[str, Any]:
    digest = "a" * 64
    spec: dict[str, Any] = {
        "port": 8888,
        "control_port": 8000,
        "health_mode": "image_default",
        "gpu_profile": "none",
        "network_profile": "vpn_tunnel",
        "lifecycle": "persistent",
        "route_profile": "egress_proxy",
        "egress_routing": "bypass",
        "state_volume": "/data",
        "read_only_rootfs": True,
        "tmpfs": {"/tmp": "64m"},
        "env": {"STORAGE_FILEPATH": "/data/servers.json"},
        "runtime_env_allowlist": ["VPN_TYPE", "SERVER_COUNTRIES", "STORAGE_FILEPATH"],
        "secret_file_allowlist": ["/data/secrets/auth.toml", "/data/secrets/wg_private_key"],
    }
    spec.update(spec_overrides)
    return {
        "schema_version": 2,
        "id": "sample_vpn_daemon",
        "kind": "service",
        "kind_api": "bazarr.service.v1",
        "name": "Sample VPN Daemon",
        "version": "1.0.0",
        "min_host_version": "2.9.0",
        "min_sdk_version": "0.4.0",
        "platforms": ["linux-x86_64", "linux-aarch64"],
        "permissions": ["docker", "network", "vpn_tunnel"],
        "provides": ["egress_daemon.sample.v1"],
        "runtime": {
            "artifact": "oci",
            "process": "daemon",
            "image": "ghcr.io/example/vpn-daemon",
            "index_digest": f"sha256:{'b' * 64}",
        },
        "service_spec": spec,
        "files": {"README.md": digest},
        "bundle_sha256": digest,
        "dependencies": {"requirements": []},
    }


def _egress_plugin_manifest(**overrides: Any) -> dict[str, Any]:
    digest = "c" * 64
    manifest: dict[str, Any] = {
        "schema_version": 2,
        "id": "sample_egress",
        "kind": "egress_proxy",
        "kind_api": "bazarr.egress_proxy.v1",
        "name": "Sample Egress Proxy",
        "version": "1.0.0",
        "min_host_version": "2.9.0",
        "min_sdk_version": "0.4.0",
        "platforms": ["any"],
        "runtime": {"artifact": "python", "process": "worker"},
        "entry_module": "sample_egress",
        "entry_class": "SampleEgressProxyPlugin",
        "permissions": ["network"],
        "requires": ["host.egress.v1", "host.managed_service.v1"],
        "ui": {
            "entry": "ui/settings.html",
            "settings_panel": {"entry": "ui/settings.html", "label": "Setup"},
            "pages": [{"id": "status", "label": "VPN Status", "entry": "ui/status.html", "icon": "globe"}],
            "widgets": [{"id": "card", "label": "VPN", "entry": "ui/widget.html", "size": "half", "height": 220}],
        },
        "files": {
            "sample_egress.py": digest,
            "ui/settings.html": digest,
            "ui/status.html": digest,
            "ui/widget.html": digest,
        },
        "bundle_sha256": digest,
        "dependencies": {"requirements": []},
    }
    manifest.update(overrides)
    return manifest


def test_egress_proxy_kind_spec_and_exports() -> None:
    assert EGRESS_PROXY in KNOWN_KINDS
    assert KNOWN_KIND_APIS[EGRESS_PROXY] == "bazarr.egress_proxy.v1"
    assert "vpn_tunnel" in PERMISSIONS
    assert get_kind(KIND_API) is SPEC
    assert egress_proxy.SPEC is egress_proxy_v1.SPEC
    assert (SPEC.kind_api, SPEC.wire_kind, SPEC.major, SPEC.minor) == ("bazarr.egress_proxy.v1", "egress_proxy", 1, 0)
    assert SPEC.base_class is EgressProxyPlugin
    assert EgressProxyPlugin.kind_apis == (KIND_API,)
    assert EGRESS_MODES == frozenset({"managed_service", "external_proxy", "monitor_only", "disabled"})
    assert "active" in EGRESS_STATES and "fail_closed" in EGRESS_STATES

    assert set(SPEC.methods) == {
        "describe",
        "validate",
        "migrate",
        "resolve_route",
        "get_status",
        "test",
        "run_action",
        *LIFECYCLE_METHOD_NAMES,
    }
    for secret_free in ("describe", "validate", "migrate", *LIFECYCLE_METHOD_NAMES):
        assert SPEC.methods[secret_free].secrets is False
        assert SPEC.methods[secret_free].embed_secrets_in is None
    for secret_taking in ("resolve_route", "get_status", "test", "run_action"):
        assert SPEC.methods[secret_taking].secrets is True
    assert SPEC.methods["run_action"].optional_params == ("target", "params")


def test_egress_proxy_conformance_loopback_and_process() -> None:
    passed = run_egress_proxy_conformance(
        SampleEgressProxyPlugin,
        samples={
            "validate": {"args": {"config": {"mode": "external_proxy"}}},
            "resolve_route": {
                "args": {"config": {"mode": "managed_service", "kill_switch": True}},
                "secrets": {"private_key": "k-secret"},
            },
            "get_status": {"args": {"config": {}}, "secrets": {}},
            "test": {"args": {"config": {}}, "secrets": {}},
            "run_action": {"args": {"action": "caps", "config": {}}, "secrets": {}},
        },
        entry=f"{__name__}:SampleEgressProxyPlugin",
        paths=(ROOT,),
    )
    assert "handshake" in passed
    assert "no_secrets" in passed
    assert "lifecycle_hooks" in passed
    assert "migrate" in passed
    assert "process" in passed


def test_egress_proxy_conformance_rejects_bad_plugins() -> None:
    class SecretDescribe(EgressProxyPlugin):
        def describe(self, secrets):  # type: ignore[override]
            return {}

    with pytest.raises(ConformanceError) as caught:
        run_egress_proxy_conformance(SecretDescribe)
    assert any(f.startswith("no_secrets:") for f in caught.value.failures)

    class BadRouteMode(EgressProxyPlugin):
        def describe(self) -> dict[str, Any]:
            return {}

        async def resolve_route(self, config, secrets, ctx=None):
            return {"mode": "bogus_mode"}

    with pytest.raises(ConformanceError) as caught2:
        run_conformance(
            BadRouteMode,
            kind_api=KIND_API,
            samples={"resolve_route": {"args": {"config": {}}, "secrets": {}}},
        )
    assert any("resolve_route mode" in f for f in caught2.value.failures)


def test_host_client_egress_and_managed_service_async_and_sync() -> None:
    state = FakeHostState(
        egress_local_targets=[
            {"kind": "sonarr", "name": "Sonarr", "host": "192.168.1.20", "port": 8989, "bypassed": True}
        ],
        managed_service_logs={"sample_daemon": ["line1", "line2", "line3"], "sync_daemon": ["s1", "s2"]},
    )
    with LoopbackHost(
        SampleEgressProxyPlugin,
        kind="egress_proxy",
        state=state,
        granted_capabilities=[HOST_EGRESS, HOST_MANAGED_SERVICE],
    ) as host:
        applied = host.request(
            "run_action",
            {"action": "apply", "config": {"mode": "external_proxy", "kill_switch": True}},
            {"proxy_username": "u", "proxy_password": "p"},
        )
        assert applied.ok and applied.value["applied"] is True and applied.value["state"] == "active"
        assert len(state.egress_applied_routes) == 1

        status = host.request("get_status", {"config": {}}, {})
        assert status.ok and status.value["connected"] is True and status.value["public_ip"] == "198.51.100.42"

        targets = host.request("run_action", {"action": "targets", "config": {}}, {})
        assert targets.ok and targets.value["targets"][0]["host"] == "192.168.1.20"

        caps = host.request("run_action", {"action": "caps", "config": {}}, {})
        assert caps.ok and caps.value["tun_device_available"] is True

        rec = host.request(
            "run_action",
            {"action": "reconcile", "config": {}, "params": {"service_plugin_id": "sample_daemon"}},
            {},
        )
        assert rec.ok and rec.value["state"] == "running"

        svc_st = host.request(
            "run_action",
            {"action": "service_status", "config": {}, "params": {"service_plugin_id": "sample_daemon"}},
            {},
        )
        assert svc_st.ok and svc_st.value["running"] is True and svc_st.value["healthy"] is True

        rst = host.request(
            "run_action",
            {"action": "restart", "config": {}, "params": {"service_plugin_id": "sample_daemon"}},
            {},
        )
        assert rst.ok and rst.value["state"] == "running"

        logs = host.request(
            "run_action",
            {"action": "logs", "config": {}, "params": {"service_plugin_id": "sample_daemon", "tail": 2}},
            {},
        )
        assert logs.ok and logs.value["lines"] == ["line2", "line3"] and logs.value["truncated"] is True

        stp = host.request(
            "run_action",
            {"action": "stop", "config": {}, "params": {"service_plugin_id": "sample_daemon"}},
            {},
        )
        assert stp.ok and stp.value["state"] == "stopped"
        assert state.managed_services["sample_daemon"]["secret_files"] == {}

        sync_res = host.request("run_action", {"action": "sync_probe", "config": {}}, {})
        assert sync_res.ok
        assert sync_res.value["probe_ok"] is True
        assert sync_res.value["applied"] is True
        assert sync_res.value["docker"] is True
        assert sync_res.value["reconciled"] is True
        assert sync_res.value["svc_running"] is True
        assert sync_res.value["restarted"] is True
        assert sync_res.value["logs"] == ["s1", "s2"]
        assert sync_res.value["stopped"] == "stopped"


def test_manifest_valid_egress_proxy_and_vpn_service() -> None:
    validated_egress = validate_plugin_manifest(_egress_plugin_manifest(), allow_local_source=True)
    assert validated_egress.kind == "egress_proxy"
    assert validated_egress.kind_api == "bazarr.egress_proxy.v1"

    validated_svc = validate_plugin_manifest(_service_manifest(), allow_local_source=True)
    assert validated_svc.kind == "service"
    assert "vpn_tunnel" in validated_svc.permissions

    # Explicit health_path with image_default is also allowed
    validate_plugin_manifest(_service_manifest(health_path="/"), allow_local_source=True)

    # Verify JSON schema matches generator and includes all closed enums
    schema = load_plugin_json_schema()
    assert schema == generate_plugin_json_schema()
    spec_props = schema["$defs"]["serviceSpec"]["properties"]
    assert set(spec_props["network_profile"]["enum"]) == set(SERVICE_NETWORK_PROFILES)
    assert set(spec_props["lifecycle"]["enum"]) == set(SERVICE_LIFECYCLES)
    assert set(spec_props["health_mode"]["enum"]) == set(SERVICE_HEALTH_MODES)
    assert set(spec_props["state_volume"]["enum"]) == set(SERVICE_STATE_VOLUMES)
    assert set(spec_props["route_profile"]["enum"]) == set(SERVICE_ROUTE_PROFILES)
    assert set(spec_props["egress_routing"]["enum"]) == set(SERVICE_EGRESS_ROUTING)
    assert "vpn_tunnel" in schema["properties"]["permissions"]["items"]["enum"]


@pytest.mark.parametrize(
    ("bad_key", "bad_val"),
    [
        ("cap_add", ["SYS_ADMIN"]),
        ("capabilities", ["NET_RAW"]),
        ("devices", ["/dev/sda"]),
        ("privileged", True),
        ("binds", ["/etc:/host_etc"]),
        ("volumes", ["/var/run/docker.sock:/var/run/docker.sock"]),
        ("network_mode", "host"),
    ],
)
def test_service_spec_rejects_arbitrary_docker_keys(bad_key: str, bad_val: Any) -> None:
    manifest = _service_manifest(**{bad_key: bad_val})
    with pytest.raises(ManifestValidationError, match="unknown key"):
        validate_plugin_manifest(manifest, allow_local_source=True)


def test_service_spec_negative_security_validations() -> None:
    # vpn_tunnel network_profile requires vpn_tunnel permission
    m_no_perm = _service_manifest()
    m_no_perm["permissions"] = ["docker", "network"]
    with pytest.raises(ManifestValidationError, match="vpn_tunnel permission"):
        validate_plugin_manifest(m_no_perm, allow_local_source=True)

    # Disallowed network_profile / lifecycle / health_mode / egress_routing / state_volume
    with pytest.raises(ManifestValidationError, match="network_profile"):
        validate_plugin_manifest(_service_manifest(network_profile="host"), allow_local_source=True)
    with pytest.raises(ManifestValidationError, match="lifecycle"):
        validate_plugin_manifest(_service_manifest(lifecycle="always"), allow_local_source=True)
    with pytest.raises(ManifestValidationError, match="health_mode"):
        validate_plugin_manifest(_service_manifest(health_mode="shell"), allow_local_source=True)
    with pytest.raises(ManifestValidationError, match="egress_routing"):
        validate_plugin_manifest(_service_manifest(egress_routing="direct"), allow_local_source=True)
    with pytest.raises(ManifestValidationError, match="egress_routing cannot be inherit"):
        validate_plugin_manifest(_service_manifest(egress_routing="inherit"), allow_local_source=True)
    with pytest.raises(ManifestValidationError, match="state_volume"):
        validate_plugin_manifest(_service_manifest(state_volume="/etc"), allow_local_source=True)
    with pytest.raises(ManifestValidationError, match="state_volume"):
        validate_plugin_manifest(_service_manifest(state_volume="/var/state"), allow_local_source=True)

    # health_mode http_python still requires health_path
    with pytest.raises(ManifestValidationError, match="health_path"):
        validate_plugin_manifest(_service_manifest(health_mode="http_python"), allow_local_source=True)

    # control_port validation
    with pytest.raises(ManifestValidationError, match="control_port must differ"):
        validate_plugin_manifest(_service_manifest(control_port=8888), allow_local_source=True)
    with pytest.raises(ManifestValidationError, match="control_port"):
        validate_plugin_manifest(_service_manifest(control_port=80), allow_local_source=True)
    with pytest.raises(ManifestValidationError, match="control_port"):
        validate_plugin_manifest(_service_manifest(control_port=True), allow_local_source=True)

    # runtime_env_allowlist rejects denied keys and prefixes
    for denied in ("LD_PRELOAD", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "DOCKER_HOST", "CUDA_VISIBLE_DEVICES"):
        with pytest.raises(ManifestValidationError, match="must not allow"):
            validate_plugin_manifest(_service_manifest(runtime_env_allowlist=[denied]), allow_local_source=True)
    for denied_prefix in ("NVIDIA_VISIBLE_DEVICES", "DOCKER_TLS_VERIFY", "BAZARR_API_KEY", "LD_AUDIT"):
        with pytest.raises(ManifestValidationError, match="must not allow"):
            validate_plugin_manifest(_service_manifest(runtime_env_allowlist=[denied_prefix]), allow_local_source=True)
    with pytest.raises(ManifestValidationError, match="upper-case"):
        validate_plugin_manifest(_service_manifest(runtime_env_allowlist=["lowercase_key"]), allow_local_source=True)
    with pytest.raises(ManifestValidationError, match="1 to 64"):
        validate_plugin_manifest(_service_manifest(runtime_env_allowlist=[]), allow_local_source=True)

    # secret_file_allowlist requires state_volume == /data and strict /data/secrets/<name> paths
    m_no_state = _service_manifest()
    del m_no_state["service_spec"]["state_volume"]
    with pytest.raises(ManifestValidationError, match="requires service_spec.state_volume"):
        validate_plugin_manifest(m_no_state, allow_local_source=True)

    for bad_secret in (
        "/etc/passwd",
        "/data/servers.json",
        "/data/secrets/../escape",
        "/data/secrets/sub/key",
        "/data/secrets/.",
        "/data/secrets/..",
        "relative.key",
    ):
        with pytest.raises(ManifestValidationError, match="secret_file_allowlist"):
            validate_plugin_manifest(_service_manifest(secret_file_allowlist=[bad_secret]), allow_local_source=True)

    # state_volume cannot collide with cache_volume
    with pytest.raises(ManifestValidationError, match="overlap"):
        validate_plugin_manifest(_service_manifest(cache_volume="/data"), allow_local_source=True)

    # egress_proxy plugin cannot declare service_spec
    m_egress_with_spec = _egress_plugin_manifest(service_spec={"port": 8888, "gpu_profile": "none", "route_profile": "egress_proxy"})
    with pytest.raises(ManifestValidationError, match="service_spec is only allowed on a service plugin"):
        validate_plugin_manifest(m_egress_with_spec, allow_local_source=True)
