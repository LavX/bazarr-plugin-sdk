# Building Bazarr+ Plugins

Bazarr+ runs plugins in isolated worker processes and communicates over a
framed stdio protocol. The host owns media boundaries, credential storage,
atomic file publication, scheduling, and job tracking. Plugins own their
domain logic, workflow execution, sweep iteration, event filtering, and
webhook idempotency (using `ctx.data_dir` for persistent plugin state when
needed), calling back into the host through `ctx.host_call()`.

`bazarr-plugin-sdk` uses only the Python standard library and targets Python
3.10 or newer. Bazarr+ bundles the SDK onto each worker's import path, so a
plugin does not declare it as a runtime dependency.

See also:

- [Sandboxed Plugin UI Bridge](UI_BRIDGE.md) for custom `settings_panel`, `media_panel` (including `episode` and `sports_event`), `pages`, and `widgets` interfaces.
- [Packaging, Installing, and Publishing](PUBLISHING.md) for local zip installs, bundled wheels, and community catalogs.
- [Versioning and Stability Policy](STABILITY.md) for compatibility guarantees and deprecation windows.

## CLI Workflow

Install the SDK into your local development environment to get the
`bazarr-plugin` CLI:

```bash
pip install bazarr-plugin-sdk
```

Scaffold, validate, pack, and iterate against a running Bazarr+ instance:

```bash
# 1. Scaffold a plugin (add --with-ui for a sandboxed settings and media panel)
bazarr-plugin init my_plugin --kind extension --with-ui

# 2. Run the generated LoopbackHost smoke test
pytest my_plugin

# 3. Refresh file SHA-256 digests and bundle_sha256 after editing files
bazarr-plugin hash my_plugin --write

# 4. Validate manifest rules and file digests (use --ignore-hashes while editing)
bazarr-plugin validate my_plugin

# 5. Build a deterministic zip bundle (optional --wheels-dir for offline wheels)
bazarr-plugin pack my_plugin --update-hashes -o my_plugin-0.1.0.zip

# 6. Export your API key (or use --api-key-file / --api-key-stdin with --yes)
export BAZARR_API_KEY="your-api-key"

# Install (or reinstall at the same version while keeping settings)
bazarr-plugin install my_plugin-0.1.0.zip --url http://127.0.0.1:6767 --replace

# Or watch for edits and automatically pack + install --replace
bazarr-plugin dev my_plugin --url http://127.0.0.1:6767 --yes
```

`install` and `dev` read `BAZARR_API_KEY` by default (avoid raw `--api-key`
arguments because they appear in the process list) and refuse HTTP redirects so
`X-API-KEY` is never forwarded unexpectedly.

When login is disabled, zero extra authentication requests are sent. On hosts
with form or basic login enabled, `POST /api/plugins/installations/local`
returns HTTP `403` (`confirm_password`), and both `install` and `dev` reactively
authenticate via `POST /api/system/account` (form mode only) and
`POST /api/system/account/confirm` using an in-memory `CookieJar`, then retry
the upload once:

- Pass `--username` (or set `BAZARR_USERNAME`; otherwise the CLI reads
  `auth.username` from `GET /api/system/settings`, or prompts on an interactive
  TTY). HTTP Basic usernames containing `:` are rejected.
- Supply the password via `--password-file <path>` (re-read whenever
  confirmation refreshes), `--password-stdin` (requires `--yes`, cannot be
  combined with `--api-key-stdin`), `BAZARR_PASSWORD`, or an interactive TTY
  prompt. There is no raw `--password` CLI flag. Only trailing `\r` and `\n`
  characters are stripped from `--password-file` and `--password-stdin`.
- Passwords are never sent over non-loopback `http://` URLs unless
  `--allow-insecure-password` is given (`localhost`, `127.0.0.1`, `::1`, and
  all `https://` URLs work without it). Over `http://`, a `Secure` session
  cookie (or an empty cookie jar after login or confirmation) fails fatally;
  connect over `https://` or set `auth.cookie_secure` to `auto`.
- Cookies and passwords are never written to disk. In `dev`, the CLI reuses one
  in-memory session across polls (keeping a password supplied via
  `--password-stdin`, `BAZARR_PASSWORD`, or TTY prompt in memory for the life of
  the `dev` process so 600-second confirmations can refresh automatically) and
  clears all cached credentials on exit or immediately on `401`, `403`, or
  `429` (exiting fatally without retrying into the lockout window). The CLI
  never calls `action=logout` on exit because that revokes all active browser
  sessions.

Export the draft 2020-12 JSON Schema for editor validation with
`bazarr-plugin schema --output plugin.schema.json`.

## Manifest Compatibility Fields

Schema-2 `plugin.json` manifests accept these optional metadata fields:

- `$schema`: JSON Schema URI for IDE validation and autocomplete (added
  automatically by `bazarr-plugin init`).
- `min_host_version`: minimum Bazarr+ semantic version (for example `"2.8.3"`).
- `min_sdk_version`: minimum `bazarr-plugin-sdk` semantic version (for example
  `"0.3.0"`). Bazarr+ refuses to install a plugin when `min_sdk_version` is
  newer than the SDK version bundled with the host.

Python worker plugins declare `entry_module` (a top-level module name without
`.py`, whose `.py` file must appear in `files`) and `entry_class` (a subclass
name exported by that module). The class must be constructible without
arguments. The host resolves them as `<entry_module>:<entry_class>`.

## Choosing a Plugin Kind

| Class | `kind_api` | `wire_kind` | Default `max_in_flight` | Worker-side secrets |
| --- | --- | --- | --- | --- |
| `PostProcessorPlugin` | `bazarr.post_processor.v1` | `post_processor` | `2` | `options`, `test`, `on_task`, `on_event`, `run_action`, and `request["secrets"]` in `process`; never in `on_webhook`, `migrate`, or lifecycle hooks |
| `ExtensionPlugin` | `bazarr.extension.v1` | `extension` | `4` | `options`, `test`, `on_task`, `on_event`, `run_action`, and `request["secrets"]` in `run`; never in `on_webhook`, `migrate`, or lifecycle hooks |
| `WorkflowPlugin` | `bazarr.workflow.v1` | `workflow` | `4` | None (every method sets `secrets=False`) |
| `SubtitleProviderPlugin` | `bazarr.subtitle_provider.v1` | `subtitle_provider` | `4` | `test`, `search`, and `download` (when declared); never in `describe`, `validate`, or lifecycle hooks |
| `TranslatorPlugin` | `bazarr.translator.v1` | `translator` | `1` | `options`, `test`, and `request["secrets"]` in `translate` |
| `TranscriberPlugin` | `bazarr.transcriber.v1` | `transcriber` | `1` | `options`, `test`, and `request["secrets"]` in `detect_language` and `transcribe` |

Managed container and external plugins use `kind: "service"` (`bazarr.service.v1`)
with an `oci`/`daemon` runtime and `service_spec` (no Python worker class).

Import the base class from its versioned module:

- `bazarr_plugin_sdk.post_processor.v1.PostProcessorPlugin`
- `bazarr_plugin_sdk.extension.v1.ExtensionPlugin`
- `bazarr_plugin_sdk.workflow.v1.WorkflowPlugin`
- `bazarr_plugin_sdk.subtitle_provider.v1.SubtitleProviderPlugin`
- `bazarr_plugin_sdk.translator.v1.TranslatorPlugin`
- `bazarr_plugin_sdk.transcriber.v1.TranscriberPlugin`

Every method may be written as `async def` or plain `def`. Plain methods run on
a worker thread so blocking work does not stall the channel's heartbeat or
cancellation threads. Any method that accepts a `ctx` parameter (or `**kwargs`)
receives the call's `PluginContext`; omitting `ctx` from an override of
`validate` or `contributions` is supported.

## Optional Lifecycle Hooks

`PostProcessorPlugin`, `ExtensionPlugin`, `WorkflowPlugin`, and
`SubtitleProviderPlugin` inherit five optional lifecycle hooks that default to
no-ops returning `None`. You may implement any subset as `async def` or `def`:

| Hook | Arguments | When called |
| --- | --- | --- |
| `on_install(ctx=None)` | optional `ctx` | After initial installation activates. |
| `on_upgrade(from_version, ctx=None)` | `from_version: str`, optional `ctx` | After upgrading from an earlier installed version. |
| `on_uninstall(ctx=None)` | optional `ctx` | Before removing the plugin. |
| `on_enable(ctx=None)` | optional `ctx` | After enabling the plugin. |
| `on_disable(ctx=None)` | optional `ctx` | After disabling the plugin. |

Lifecycle hooks never receive worker-side secrets (`secrets=False`). The host
logs hook errors as warnings rather than leaving an install, enable, disable, or
uninstall stuck.

## Method Contracts

### `PostProcessorPlugin`

- `describe()` (required): return runtime metadata such as supported subtitle
  formats, presets, and whether `dry_run` preview is supported.
- `validate(config, ctx=None)`: return
  `{"valid": True, "errors": [], "contributions": {}}` or a normalized
  configuration dictionary.
- `migrate(from_version, settings, ctx=None)`: upgrade settings saved under an
  older `settings_version` (default `dict(settings)`). Receives no worker-side
  secrets.
- `contributions(config, ctx=None)`: return dynamic host integrations (default `{}`).
- `options(field, config, secrets, ctx=None)`: return live choices for a settings
  field (default `[]`).
- `test(config, secrets, ctx=None)` (required): confirm readiness or connectivity.
- `process(request, ctx)` (required): transform subtitle content in memory and
  return the processed payload. Never write directly to media directories.
- `on_task(task_id, config, secrets, ctx=None)`: execute a scheduled or manual
  task (default `{"ok": True}`).
- `on_event(event, config, secrets, ctx=None)`: handle a subscribed host or
  custom plugin event (default `{"handled": False}`).
- `on_webhook(request, config, ctx=None)`: handle a host-authenticated inbound
  webhook (default `{"status": 404, "body": {"error": "not_found"}}`). Receives
  no worker-side secrets.
- `run_action(action, config, secrets, target=None, params=None, ctx=None)`:
  execute a manifest-declared settings action or a `media_panel` action.
  `target` and `params` are optional and forwarded only when declared in your
  signature (or `**kwargs`). Default raises `NotImplementedError`.

### `ExtensionPlugin`

- `describe()` (required): return capabilities and runtime metadata.
- `validate(config, ctx=None)`: return
  `{"valid": True, "errors": [], "contributions": {}}`.
- `migrate(from_version, settings, ctx=None)`: upgrade settings saved under an
  older `settings_version` (default `dict(settings)`). Receives no worker-side
  secrets.
- `contributions(config, ctx=None)`: return dynamic host integrations (default `{}`).
- `options(field, config, secrets, ctx=None)`: return live choices (default `[]`).
- `test(config, secrets, ctx=None)`: confirm readiness
  (default `{"ok": True, "message": "Ready"}`).
- `run(request, ctx)`: execute a contributed subtitle or media action
  (default raises `NotImplementedError`).
- `on_task(task_id, config, secrets, ctx)`: run a scheduled or manual task
  (default `{"ok": True}`).
- `on_event(event, config, secrets, ctx)`: handle a subscribed host or custom
  plugin event (default `{"handled": False}`).
- `on_webhook(request, config, ctx)`: handle an inbound webhook verified by the
  host (default `{"status": 404, "body": {"error": "not_found"}}`). Receives no
  worker-side secrets.
- `run_action(action, config, secrets, target=None, params=None, ctx=None)`:
  execute a manifest-declared settings action or a `media_panel` action
  (`target` and `params` are optional). Default raises `NotImplementedError`.

### `WorkflowPlugin`

Every method on `WorkflowPlugin` declares `secrets=False` and
`embed_secrets_in=None`. Workflow plugins coordinate existing host capabilities
and configured plugins without reading credentials directly.

- `describe()` (required): return workflow plugin capabilities.
- `validate(config, ctx=None)`: return
  `{"valid": True, "errors": [], "contributions": {}}`.
- `migrate(from_version, settings, ctx=None)`: upgrade settings saved under an
  older `settings_version` (default `dict(settings)`).
- `contributions(config, ctx=None)` (required): return dynamic host integrations
  derived from `config`.
- `options(field, config, ctx=None)`: return live choices (default `[]`).
- `test(config, ctx=None)` (required): validate stored workflows against live
  host state.
- `match(request, ctx)`: return matching candidates as `{"candidates": []}`.
- `run(request, ctx)` (required): execute a workflow using `ctx.host_call()`.
- `on_task(task_id, config, ctx)`: run a scheduled or manual sweep
  (default `{"processed": 0}`).
- `on_event(event, config, ctx)`: handle a subscribed host or custom plugin
  event (default `{"handled": False}`).
- `on_webhook(request, config, ctx)`: handle a host-authenticated inbound
  webhook (default `{"status": 404, "body": {"error": "not_found"}}`).
- `run_action(action, config, target=None, params=None, ctx=None)`: execute a
  manifest-declared settings action or a `media_panel` action (`target` and
  `params` are optional). Default raises `NotImplementedError`.

### Schema-2 `SubtitleProviderPlugin`

New subtitle providers can be written with `bazarr-plugin-sdk` instead of the
legacy schema-1 `provider.json` format. Set `schema_version: 2`,
`kind: "subtitle_provider"`, `kind_api: "bazarr.subtitle_provider.v1"`, and
`runtime: {"artifact": "python", "process": "worker"}` (alongside
`config_schema`, `secret_fields`, `supported_media`, and `languages`; subtitle
providers declare `config_schema`, not `settings`). Legacy schema-1 providers
remain fully supported.

- `describe()`: return provider metadata.
- `validate(config, ctx=None)`: validate configuration (no secrets).
- `test(config, secrets=None, ctx=None)`: verify connectivity or credentials.
- `search(video, languages, config, ctx=None, *, secrets=None)` (required):
  `languages` is a list of `SubtitleLanguage` dicts (keys: `alpha3`, `alpha2`,
  `country_alpha2`, `script`, `basename`, `ietf`, `hi`, `forced`). Return a list
  of candidate subtitle dicts (or `{"candidates": [...]}`); each candidate's
  `language` may be a string IETF tag or a `SubtitleLanguage` dict with
  `alpha3`.
- `download(subtitle, config, ctx=None, *, secrets=None)` (required): download the
  selected candidate (`{"id", "provider", "provider_payload", "language"}`) and
  return `{"content_b64": ..., "content_sha256": ..., "empty": False}`,
  `{"content": ...}`, `{"archive_b64": ...}`, or `{"empty": True}`.

`secrets` and `ctx` are injected into `test`, `search`, and `download` only when
declared in the method signature (or `**kwargs`).

## Declaring `contributions()`

`contributions(config, ctx=None)` returns a JSON object describing what a plugin
registers with the host. Returning the same object under `"contributions"` in
`validate()` lets the host validate unsaved drafts (such as task schedules and
webhook routes) before saving. The host caches contributions per plugin and
refreshes them on install, activation, config update, disable, and removal.

Top-level keys (omit any unused key):

- `subtitle_actions`: actions attached to existing subtitle entries (for
  example, Subtitle Tools menus, batch runs, and editor preview).
- `media_actions`: actions attached to media items (episodes, movies, sports
  events, and standalone media sources), including actions that do not require
  an existing subtitle.
- `tasks`: manual, interval, or 5-field cron tasks surfaced in the host task
  list. The host dispatches them to `on_task(task_id, ...)`.
- `events`: event subscriptions for the four core events
  (`subtitle_downloaded`, `subtitle_upgraded`, `media_imported`,
  `subtitle_missing`) or namespaced custom plugin events matching
  `^plugin\.[a-z][a-z0-9_-]{0,63}\.[a-z][a-z0-9_.-]{0,63}$`. The host dispatches
  matching events to `on_event(event, ...)`.
- `webhooks`: inbound webhook routes authenticated by the host and dispatched
  to `on_webhook(request, config, ctx)`.
- `selectable_options`: mapping from slot name (matching
  `^[a-z][a-z0-9_-]{0,63}$`, such as `fallback_workflow`) to a list of
  selectable entries exposed in host pickers.
- `option_slots` (optional): producer-side metadata mapping from slot name to
  `{"label": "...", "description": "..."}` (label up to 128 characters,
  description up to 256 characters; unknown keys are stripped). When omitted,
  the host falls back to a title-cased label derived from the slot name. Avoid
  reserved JavaScript object keys (`constructor`, `__proto__`, `prototype`).

Use `bazarr_plugin_sdk.contributions.validate_contributions()`,
`validate_schedule()`, and `validate_cron_expression()` to validate drafts with
the same rules as the host (APScheduler 3.x 5-field crontab with Monday=0
through Sunday=6, rejecting `7`, reversed or mixed name-number ranges, steps on
named tokens, non-ASCII digits, and schedules firing more often than every 15
minutes across the 28-year Gregorian cycle).

```python
{
    "subtitle_actions": [
        {"id": "repair", "label": "Repair timing", "supports_preview": True},
    ],
    "media_actions": [
        {"id": "ensure_en", "label": "Ensure English subtitle"},
    ],
    "tasks": [
        {"id": "nightly_sweep", "name": "Nightly sweep", "schedule": {"type": "interval", "hours": 6}},
    ],
    "events": [
        {"event": "subtitle_downloaded", "priority": 100},
        {"event": "plugin.other_plugin.scan_finished", "priority": 200},
    ],
    "webhooks": [
        {"id": "trigger", "enabled": False, "require_signature": True, "secret_field": "webhook_secret"},
    ],
    "selectable_options": {
        "fallback_workflow": [
            {"id": "default", "label": "Default workflow", "description": ""},
        ],
    },
    "option_slots": {
        "fallback_workflow": {
            "label": "Pinned fallback workflow",
            "description": "Workflow invoked by the fallback subtitle provider.",
        },
    },
}
```

### Consuming Option Slots and Plugin Capabilities

A plugin or schema-1 subtitle provider that consumes another plugin's
`selectable_options` slot can declare two optional top-level manifest keys (in
`plugin.json` or `provider.json`):

- `requires_option_slot`: optional slot key string matching
  `^[a-z][a-z0-9_-]{0,63}$` (excluding reserved names `constructor`,
  `__proto__`, and `prototype`), matching a producer's `selectable_options` key.
  The host uses this declaration to track whether each slot has an active
  consumer and to validate per-profile selections passed in
  `search_context["profile_options"]`.
- `requires_provides`: optional list of unique non-empty plugin capability
  strings (such as `["workflow.v1"]`, matching `name.v1` syntax and excluding
  `host.*`) expected to be provided by an active plugin alongside the consumer.

## Calling the Host with `ctx.host_call()` and `HostClient`

Use `await ctx.host_call(name, params, *, timeout=None, cancellable=True)` from
`async def` methods, `ctx.host_call_sync(...)` from plain `def` methods, or the
typed facade `HostClient(ctx)` from `bazarr_plugin_sdk` (or
`bazarr_plugin_sdk.host`), which exposes `.media`, `.subtitles`,
`.ai_transform`, `.plugins`, `.jobs`, and `.events` sub-clients with both async
and `_sync` methods.

Inspect runtime capabilities and SDK version on `PluginContext`:

- `ctx.granted_capabilities`: `frozenset[str]` of host capabilities granted to
  this worker (populated from `BAZARR_HOST_CALLS` or from the test host).
- `ctx.has_capability(name)`: convenience check returning
  `name in ctx.granted_capabilities`.
- `ctx.sdk_version`: installed `bazarr-plugin-sdk` version string.

Call options and deadlines:

- `timeout` and `ctx.remaining_deadline`: `ctx.remaining_deadline` reports the
  remaining seconds on the current request's deadline (or `None` when
  unbounded). When `timeout` is omitted, `host_call` waits up to
  `ctx.remaining_deadline` (or `HOST_CALL_TIMEOUT`, 60 seconds, if unbounded).
  An explicit `timeout` is not capped at 60 seconds, so multi-minute operations
  work cleanly, and is still clamped to `ctx.remaining_deadline`. If the
  deadline has already elapsed, the call raises `PluginError("timeout", ...)`
  without sending a frame.
- `cancellable`: when `True` (default), a cancelled operation aborts the wait
  promptly and raises `PluginError("cancelled", ...)`. When `False`, the call is
  allowed to complete after cancellation within the worker's post-cancel grace
  budget (for example, to record a final settle step).
- Heartbeats: the worker's heartbeat thread continues sending `HB` frames while
  a method awaits a long host-call acknowledgement.

Declare each required capability in the plugin manifest's `requires` list. The
host checks that the calling plugin is active, enabled, and neither revoked nor
blocked on every call; this applies equally to all user-installed plugins
(official catalog, community catalog, and local packages).

| Capability | Purpose |
| --- | --- |
| `host.media.v1` | Query media items, metadata, profiles, and instance IDs (`resolve_instance`, `get_item`, `list_items`) |
| `host.subtitles.v1` | Read, atomically write, transcribe, translate, run built-in tools, and search subtitles (`read`, `write`, `transcribe`, `translate`, `run_tool`, `search`) |
| `host.ai_transform.v1` | Reuse configured translator connections, models, and LLM transform dispatch without reading raw credentials (`list_connections`, `list_models`, `transform_lines`) |
| `host.plugins.v1` | Discover and invoke other installed, enabled plugins through the host boundary (`catalog`, `list`, `call`) |
| `host.jobs.v1` | Queue and inspect self-targeted host background jobs (`enqueue`, `status`) |
| `host.events.v1` | Emit namespaced custom plugin events (`emit`) to subscribed active plugins |

### Custom Plugin Events (`host.events.v1`)

Declare `"host.events.v1"` in `requires` to emit custom events:

```python
from bazarr_plugin_sdk import HostClient

if ctx.has_capability("host.events.v1"):
    reply = await HostClient(ctx).events.emit("scan_finished", {"checked": 12})
    # reply == {"event": "plugin.<your_plugin_id>.scan_finished", "queued": 1}
```

- Pass only the short event name (`^[a-z][a-z0-9_.-]{0,63}$`). The host always
  prefixes it with `plugin.<caller_id>.` so one plugin cannot spoof another
  plugin's namespace.
- `payload` must be a JSON-serializable mapping (no `NaN` or `Infinity`) of at
  most `32768` UTF-8 bytes.
- Subscribers receive
  `{"event": full_event, "type": full_event, "source_plugin": caller_id, "payload": payload}`
  in `on_event`.
- The emitter itself is skipped (no self-loop), disabled or inactive plugins are
  excluded, and the host tracks call-chain depth (capped at 2) across queued
  async event hops to prevent runaway cycles.

## Error Codes

Host and plugin errors are represented by `PluginError`. Codes in `ERROR_CODES`
keep their code; unknown host codes map to
`PluginError("internal", message, reason=<code>)`. Common codes include:

- `invalid_config` (HTTP `400`)
- `auth_required` (HTTP `401`)
- `budget_exceeded` (HTTP `402`)
- `denied` (HTTP `403`)
- `not_found` (HTTP `404`)
- `conflict` (HTTP `409`)
- `rate_limited` (HTTP `429`, retryable)
- `cancelled` (HTTP `499`)
- `not_configured` (HTTP `503`)
- `dependency_unavailable` (HTTP `503`, retryable)
- `timeout` (HTTP `504`)
- `quota_exhausted`, `declined`, `partial`, `sandbox_blocked`, `internal`

Only `rate_limited` and `dependency_unavailable` are marked `retryable=True`.

## Secrets and `host_only` Fields

Mark any manifest field of `type: "secret"` with `"host_only": true` when only
the host should inspect it, such as an HMAC signing secret for inbound webhooks.
The host strips `host_only` secrets before building worker request frames so
they never enter the worker process.

- `WorkflowPlugin` never receives worker-side secrets on any method.
- `on_webhook`, `migrate`, and all five lifecycle hooks never receive
  worker-side secrets. Verify webhook signatures using a `host_only` secret
  field rather than reading keys in `on_webhook`.

## Settings `run_action` Buttons

Manifest `settings_page` declarations can define interactive action buttons that
target `run_action` (for example, loading a preset, previewing a configuration,
or resetting plugin-local state). The host validates declared string inputs,
calls `run_action(action, config, ...)` with the draft or saved configuration,
and returns the resulting JSON dictionary to the UI. For custom interactive
interfaces, see [UI_BRIDGE.md](UI_BRIDGE.md).

## Automatic Spillover with `BAZARR_PLUGIN_TEMP_DIR`

Control frames carrying `CALL` and `ACK` messages are capped in size. When
`BAZARR_PLUGIN_TEMP_DIR` (`ctx.temp_dir`) is set, the SDK handles spillover
automatically up to `16 MiB` (`SPILLOVER_MAX_BYTES`) whenever combined inline
fields exceed `512 KiB` (`SPILLOVER_INLINE_LIMIT`):

- `ctx.host_call()` and `ctx.host_call_sync()` pack large outgoing `lines` into
  `payload_file` for `host.ai_transform.v1`, large `content_b64`, `srt_b64`, or
  `content` into `request["content_file"]` for `host.plugins.v1`, and top-level
  `content_file` for other capabilities. Replies containing `content_file`,
  `payload_file`, or `result_file` are unpacked automatically before returning.
- The worker runner automatically unpacks incoming `content_file` and
  `payload_file` inside `request` or `payload` before calling plugin methods.
- When you need lower-level access, call the helpers in
  `bazarr_plugin_sdk.spillover` (`validate_filename`, `read_json`, `write_json`,
  `pack_fields`, `unpack_fields`). They enforce single-segment relative
  filenames (no separators, `..`, or NUL bytes), open files with `O_NOFOLLOW`
  and `dir_fd`, write atomically via `os.replace`, and reject non-finite JSON
  constants (`NaN`, `Infinity`, `-Infinity`).

```python
from bazarr_plugin_sdk import HostClient

# Large payloads above 512 KiB spill to ctx.temp_dir and unpack automatically.
host = HostClient(ctx)
reply = await host.ai_transform.transform_lines(
    lines,
    "Fix punctuation without changing meaning.",
    timeout=600.0,
)
updated_lines = reply["lines"]
```

## Example Plugins

### Post-processor

```python
from bazarr_plugin_sdk import PluginContext
from bazarr_plugin_sdk.post_processor.v1 import PostProcessorPlugin


class TrimPostProcessor(PostProcessorPlugin):
    def describe(self):
        return {"formats": ["srt", "vtt"], "dry_run": True}

    def contributions(self, config, ctx=None):
        return {"subtitle_actions": [{"id": "trim", "label": "Trim blank edges"}]}

    async def test(self, config, secrets, ctx=None):
        return {"ok": True}

    async def process(self, request, ctx: PluginContext):
        text = str(request.get("content", "")).strip() + "\n"
        return {"content": text, "format": request.get("format", "srt"), "warnings": []}
```

### Extension

```python
from bazarr_plugin_sdk import HostClient, PluginContext
from bazarr_plugin_sdk.extension.v1 import ExtensionPlugin


class AuditExtension(ExtensionPlugin):
    def describe(self):
        return {"name": "Subtitle Audit"}

    def contributions(self, config, ctx=None):
        return {"tasks": [{"id": "scan", "name": "Audit scan", "schedule": {"type": "manual"}}]}

    async def on_task(self, task_id, config, secrets, ctx: PluginContext):
        host = HostClient(ctx)
        summary = await ctx.host_call("host.media.v1", {"op": "list_items", "limit": 25})
        checked = len(summary.get("items", []))
        if ctx.has_capability("host.events.v1"):
            await host.events.emit("scan_finished", {"checked": checked})
        return {"ok": True, "checked": checked}

    async def on_webhook(self, request, config, ctx: PluginContext):
        return {"status": 202, "body": {"accepted": True}}
```

### Workflow

```python
from bazarr_plugin_sdk import HostClient, PluginContext
from bazarr_plugin_sdk.workflow.v1 import WorkflowPlugin


class RepairWorkflow(WorkflowPlugin):
    def describe(self):
        return {"version": 1}

    def contributions(self, config, ctx=None):
        return {
            "media_actions": [{"id": "fetch_and_clean", "label": "Fetch and clean"}],
            "selectable_options": {"fallback_workflow": [{"id": "default", "label": "Default"}]},
        }

    async def test(self, config, ctx=None):
        return {"ok": True}

    async def run(self, request, ctx: PluginContext):
        ctx.raise_if_cancelled()
        ctx.progress(0, 1, "starting workflow")
        result = await HostClient(ctx).subtitles.read(request["target"], request["subtitle_ref"])
        ctx.progress(1, 1, "done")
        return {"ok": True, "subtitle": result}
```

### Schema-2 Subtitle Provider

```python
import base64
import hashlib
from bazarr_plugin_sdk.subtitle_provider.v1 import SubtitleProviderPlugin


class SampleProvider(SubtitleProviderPlugin):
    def describe(self):
        return {"supported_media": ["movie", "episode"], "languages": ["eng"]}

    async def search(self, video, languages, config, ctx=None, *, secrets=None):
        return []

    async def download(self, subtitle, config, ctx=None, *, secrets=None):
        payload = b"1\n00:00:01,000 --> 00:00:02,000\nHello.\n"
        return {
            "empty": False,
            "content_b64": base64.b64encode(payload).decode("ascii"),
            "content_sha256": hashlib.sha256(payload).hexdigest(),
        }
```

## Testing with the Conformance Helpers

`LoopbackHost` (in-process) and `ProcessHost` (real isolated worker process)
populate `ctx.granted_capabilities` from the configured `host_calls` keys,
record every call in `host.recorded_host_calls` as `(capability, payload)`
tuples, and include stateful in-memory handlers via `default_host_calls()` for
`host.media.v1`, `host.subtitles.v1`, `host.ai_transform.v1`,
`host.plugins.v1`, `host.jobs.v1`, and `host.events.v1`.

Use `run_post_processor_conformance`, `run_extension_conformance`,
`run_workflow_conformance`, `run_subtitle_provider_conformance`, or
`run_conformance` from `bazarr_plugin_sdk.testing`:

```python
from bazarr_plugin_sdk.testing import run_workflow_conformance

run_workflow_conformance(
    RepairWorkflow,
    samples={
        "validate": {"args": {"config": {}}},
        "contributions": {"args": {"config": {}}},
        "run": {"args": {"request": {"target": {"media_type": "movie", "id": 1}, "subtitle_ref": {"language": "en"}}}},
    },
    host_calls={"host.subtitles.v1": lambda params: {"format": "srt", "content_b64": ""}},
)
```
