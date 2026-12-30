# Changelog

All notable changes to `bazarr-plugin-sdk` are documented in this file.

## 0.4.0

### Added

- Generic `egress_proxy` plugin kind (`bazarr.egress_proxy.v1`): `EgressProxyPlugin`, `EgressRouteSpec`, `EgressStatus`, `TestResult`, `EGRESS_MODES`, `EGRESS_STATES`, `KIND_API`, and `SPEC`, plus `run_egress_proxy_conformance`.
- Pluggable pipeline and connector kinds: `sync_engine` (`bazarr.sync_engine.v1`, `SyncEnginePlugin`, `run_sync_engine_conformance`), `ocr_engine` (`bazarr.ocr_engine.v1`, `OcrEnginePlugin`, `run_ocr_engine_conformance`), `notifier` (`bazarr.notifier.v1`, `NotifierPlugin`, `run_notifier_conformance`), and `media_source` (`bazarr.media_source.v1`, `MediaSourcePlugin`, `run_media_source_conformance`).
- Typed host client sub-clients for `host.egress.v1` (`HostClient.egress`: `get_state`, `apply_route`, `list_local_targets`, `probe_through_proxy`) and `host.managed_service.v1` (`HostClient.managed_service`: `host_capabilities`, `reconcile`, `status`, `restart`, `stop`, `logs`), with matching stateful in-memory fake handlers in `testing/host.py`.
- `vpn_tunnel` sandbox permission token in `manifest_schema.PERMISSIONS` and JSON Schema.
- Closed-enum `service_spec` manifest extensions for OCI daemon services: `network_profile` (`none` | `vpn_tunnel`, requiring `vpn_tunnel` permission), `lifecycle` (`on_demand` | `persistent`), `health_mode` (`http_python` | `image_default`), `state_volume` (`/data`), `control_port` (`1024..65535`), `route_profile` `egress_proxy`, `egress_routing` (`inherit` | `bypass`), `runtime_env_allowlist`, and `secret_file_allowlist` (`/data/secrets/*`, requiring `state_volume: "/data"`).

## 0.3.0

### Added

- `PluginContext.granted_capabilities` (a `frozenset[str]` populated from the `BAZARR_HOST_CALLS` JSON array by the worker runner and from `host_calls` keys or explicit grants in the testing harness), `PluginContext.sdk_version`, `PluginContext.has_capability(name)`, `ENV_HOST_CALLS`, and `parse_host_calls_env`.
- Optional secret-free lifecycle hooks (`on_install`, `on_upgrade(from_version, ctx)`, `on_uninstall`, `on_enable`, `on_disable`) with default no-op implementations and optional `MethodSpec` entries on `ExtensionPlugin`, `PostProcessorPlugin`, `WorkflowPlugin`, and `SubtitleProviderPlugin`.
- `MethodSpec.optional_params` and `MethodSpec.optional`, with `target` and `params` accepted as optional wire parameters on `run_action` (forwarded only when declared by the plugin method or `**kwargs`).
- Custom plugin events support: `HOST_EVENTS = "host.events.v1"`, `EmitEventResult`, and `EventsClient` (`emit` and `emit_sync`) exposed as `HostClient.events`.
- Namespaced plugin event subscriptions (`plugin.<plugin_id>.<event_name>`) alongside the four canonical core events in `contributions.py`, plus `PLUGIN_EVENT_RE`, `PLUGIN_EVENT_SHORT_RE`, and `is_valid_event_name`.
- Optional schema-2 subtitle provider kind `bazarr.subtitle_provider.v1` (`SubtitleProviderPlugin`, `KIND_API`, `SPEC`, and `SubtitleLanguage` / `SubtitleCandidate` / `SubtitleDownloadResult` types) registered in `kinds.py`.
- `NOT_CONFIGURED` (`"not_configured"`) error code in `errors.py`, documented error code mapping, and top-level re-exports for `DEPENDENCY_UNAVAILABLE`, `INVALID_CONFIG`, `NOT_CONFIGURED`, and `RATE_LIMITED`.
- Additional result `TypedDict` definitions in `host.py` (`ResolveInstanceResult`, `MediaItemResult`, `MediaListResult`, `ReadSubtitleResult`, `PluginListResult`, `EmitEventResult`) and Python 3.10 compatible required/optional splits across existing `TypedDict` definitions.
- Testing harness upgrades: `Host.recorded_host_calls`, `Host.granted_capabilities`, `Host.state` (`FakeHostState`), lifecycle hook helpers (`install`, `upgrade`, `uninstall`, `enable`, `disable`), stateful in-memory fake handlers in `default_host_calls()` for `host.media.v1`, `host.subtitles.v1`, `host.ai_transform.v1`, `host.plugins.v1`, `host.jobs.v1`, and `host.events.v1`, and conformance coverage (`run_subtitle_provider_conformance`, lifecycle hooks, and `granted_capabilities`).
- Optional secret-free `TranslatorPlugin.resolve_model_pricing` (`backend_type`, `model`, `settings`, optional `default_price_input_per_million`, `default_price_output_per_million`, `ctx`) defaulting to `None`, with a matching optional `MethodSpec` (`secrets=False`) on `bazarr.translator.v1`.
- Optional top-level `option_slots` metadata mapping (`label`, `description`) and `RESERVED_OPTION_SLOTS` (`constructor`, `__proto__`, `prototype`) in `contributions.py` alongside `selectable_options`.
- Shared standard-library `manifest_schema.py` validator, per-file SHA-256 and `bundle_sha256` calculator, and draft 2020-12 JSON Schema generator (`schemas/plugin.schema.json` and packaged `bazarr_plugin_sdk/schemas/plugin.schema.json`) for schema-2 `plugin.json` (including `$schema`, `min_host_version`, `min_sdk_version`, `ui` with optional top-level `entry` plus `pages` and `widgets` slots, `requires_option_slot`, and `requires_provides`, plus `OPTION_SLOT_RE`, `RESERVED_OPTION_SLOTS`, `UI_SLOT_ID_RE`, `UI_SLOT_LABEL_MAX`, `UI_MAX_PAGES`, `UI_MAX_WIDGETS`, `UI_ICON_ALLOWLIST`, `UI_PAGE_KEYS`, `UI_WIDGET_KEYS`, `UI_WIDGET_SIZES`, `UI_WIDGET_HEIGHT_MIN`, `UI_WIDGET_HEIGHT_MAX`, `UI_WIDGET_HEIGHT_DEFAULT`, and `parse_schema_version`) and schema-1 `provider.json`.
- Upfront standard-library PEP 440 and PEP 508 `Requires-Dist` validation for bundled wheels in `validate_baked_wheels` (bounded line length, token count, nesting depth, extras, and 4 MiB metadata reads; rejects direct URLs, invalid wildcards, non-matching versions, and unsatisfied transitive extras) and rejection of non-empty `secret_fields` without `config_schema` on schema-2 `subtitle_provider`.
- Standalone `bazarr-plugin` CLI (`bazarr_plugin_sdk.cli:main`) with `init` (including `--with-ui` using relative `../../_sdk/ui-bridge.v1.js`), `validate`, `hash`, `pack` (deterministic zips with `--update-hashes`, `--wheels-dir`, and symlink-safe output handling), `schema`, `install`, and `dev` (watch loop with pre-pack snapshotting, exponential backoff capped at 30 seconds, snapshot-error throttling, and non-zero `--once` exit on failure), plus package data inclusion for `schemas/*.json` and `ui/*`.
- `--api-key-file` and `--api-key-stdin` (requiring `--yes`) options on `install` and `dev` alongside `BAZARR_API_KEY`, a stderr warning for raw `--api-key`, reactive password confirmation on HTTP `403` `confirm_password` for form and basic login hosts using an in-memory `CookieJar` (`_AuthSession` reused across `dev` polls, keeping stdin, env, or TTY passwords in memory only for the session and never calling `action=logout` on exit), `--username`, mutually exclusive `--password-file` and `--password-stdin` (no raw `--password` flag), `BAZARR_USERNAME` and `BAZARR_PASSWORD`, `--allow-insecure-password`, `Secure` cookie checks over `http://`, fatal exit without retry on `401`, `403`, or `429`, multi-secret redaction (raw, URL-encoded, Basic token, and cookie values), redirect refusal, and an authoritative proxy handler honoring `NO_PROXY` ports and IPv6 addresses without IP-literal suffix matching.
- Zero-dependency browser UI bridge (`bazarr-ui-bridge.v1.js` and `bazarr-ui-bridge.v1.d.ts`, protocol version 1) with document-bound `MessagePort` transfer on `bazarr:plugin-init` (ignoring post-bind `window` messages, keeping `parent.postMessage` fallback only when `event.ports` is absent or empty), idempotent `connect()` until `destroy()` or timeout, synchronous-throw cleanup, automatic `data-color-scheme` and `--bz-*` CSS token application, widened `PluginPanelKind` (`"settings"`, `"media"`, `"page"`, `"dashboard_widget"`), `panelId: string | null`, optional `PluginMediaTarget.entity` (`"league"` or `"event"`), and RPC error `code` preservation.
- Developer guides (`docs/BUILDING_PLUGINS.md`, `docs/UI_BRIDGE.md`, `docs/PUBLISHING.md`, `docs/STABILITY.md`) covering plugin kinds, `option_slots`, `requires_option_slot`, `requires_provides`, per-extension CSP, `MessagePort` handshake, local install, and bundled wheels.

### Changed

- `PluginContext` maps host-call error codes `"unavailable"` to `dependency_unavailable`, `"invalid"` / `"invalid_request"` to `invalid_config`, and `"unauthorized"` / `"forbidden"` to `denied` (preserving the original wire code in `PluginError.reason`) so rethrown host-call errors keep their HTTP status instead of collapsing to `internal`.
- `PluginWorker` forwards `secrets` only when `MethodSpec.secrets` is true and the overridden method accepts `secrets` or `**kwargs`, allowing `SubtitleProviderPlugin.search` and `download` (and `test`) to omit `secrets` when unused.
- `runner.py` returns `unknown_op` cleanly if an optional or declared method is missing or non-callable on a plugin instance.
- Replaced `SearchContext.pinned_workflow_id` with generic `SearchContext.profile_options: dict[str, str]` in `host.py` to align with `option_slots` and `requires_option_slot`.
- Updated `UI_MEDIA_TYPES` (and `PluginMediaTarget.media_type` in `bazarr-ui-bridge.v1.d.ts`) to the six canonical mounted panel types: `movie`, `series`, `episode`, `source`, `sports`, and `sports_event` (delivered with canonical target `media_type: "sports"` and `entity: "event"`; keeping unmounted `source_group` excluded).
- Aligned testing harness event-payload serialization and UTF-8 byte-size checks in `testing/host.py` with the host (`ensure_ascii=False`, `allow_nan=False`, compact separators), and tightened `SubtitleProviderPlugin` conformance checks in `testing/conformance.py` to reject empty search candidates and empty download results while accepting top-level `forced` and `hi` flags.
- Added `packaging>=26.4` to `[project.optional-dependencies].dev` (and updated `.github/workflows/ci.yml` to install `".[dev]"`) for the strict-ASCII `Requirement` parity test, while keeping runtime `dependencies = []` and bumping the package version from `0.2.0` to `0.3.0`.

## 0.2.0

### Added

- `bazarr.extension.v1`, `bazarr.post_processor.v1`, `bazarr.transcriber.v1`, and `bazarr.workflow.v1` plugin kinds and conformance helpers.
- Public `PluginContext.host_call` and `host_call_sync`, typed `HostClient`, spillover helpers, and canonical `contributions` validation.

## 0.1.0

### Added

- Initial `bazarr.translator.v1` contract, worker runner, sandbox bootstrap, error vocabulary, `PluginContext`, and testing harness.
