# bazarr-plugin-sdk

The contract, developer CLI, manifest schema, and sandboxed UI bridge between a
plugin and the Bazarr+ host. Standard library only, typed, Python 3.10+.

A plugin runs in its own isolated worker process and communicates with Bazarr+
over a framed stdio channel. The Python interface of each plugin kind is the
contract; the wire framing between worker and host is private to this package
and Bazarr+.

Bazarr+ bundles a copy of this package onto every worker's import path, so a
plugin does not list it as a runtime dependency. Install it only to develop,
package, or test a plugin:

```bash
pip install bazarr-plugin-sdk
```

Or install directly from a Git tag:

```bash
pip install git+https://github.com/LavX/bazarr-plugin-sdk@v0.3.0
```

## Documentation

- [Building Plugins](docs/BUILDING_PLUGINS.md): plugin kinds, lifecycle hooks, `contributions()`, `HostClient`, `host.events.v1`, spillover, and testing.
- [UI Bridge](docs/UI_BRIDGE.md): sandboxed `settings_panel`, `media_panel`, `pages`, and `widgets` iframes, `postMessage` v1 protocol, CSP rules, and `--bz-*` tokens.
- [Publishing](docs/PUBLISHING.md): manifest hashes, local zip installs, watch mode, bundled hashed wheels, community catalogs, and PyPI releases.
- [Stability](docs/STABILITY.md): semantic versioning, deprecation windows, and compatibility guarantees toward `1.0.0`.
- [plugin.schema.json](schemas/plugin.schema.json): draft 2020-12 JSON Schema for schema-2 `plugin.json` manifests.

## Plugin Kinds

| Kind | `kind_api` | Base class | Purpose |
| --- | --- | --- | --- |
| `extension` | `bazarr.extension.v1` | `bazarr_plugin_sdk.extension.v1.ExtensionPlugin` | General-purpose plugins: actions, tasks, events, webhooks, and custom UI panels. |
| `post_processor` | `bazarr.post_processor.v1` | `bazarr_plugin_sdk.post_processor.v1.PostProcessorPlugin` | Transform subtitle content in memory with preview support. |
| `workflow` | `bazarr.workflow.v1` | `bazarr_plugin_sdk.workflow.v1.WorkflowPlugin` | Secret-free multi-step pipelines coordinating host capabilities and other plugins. |
| `subtitle_provider` | `bazarr.subtitle_provider.v1` | `bazarr_plugin_sdk.subtitle_provider.v1.SubtitleProviderPlugin` | Search and download subtitles using the schema-2 SDK (legacy schema-1 `provider.json` also remains supported). |
| `translator` | `bazarr.translator.v1` | `bazarr_plugin_sdk.translator.v1.TranslatorPlugin` | Subtitle translation backends with spend reservations, usage reporting, and checkpoints. |
| `transcriber` | `bazarr.transcriber.v1` | `bazarr_plugin_sdk.transcriber.v1.TranscriberPlugin` | Speech-to-text language detection, transcription, and optional managed model assets. |
| `service` | `bazarr.service.v1` | None (declarative `service_spec`) | Managed OCI container daemons or external companion services shared via capabilities. |

## Developer CLI (`bazarr-plugin`)

Installing the package exposes the pure-stdlib `bazarr-plugin` command:

| Command | Description |
| --- | --- |
| `bazarr-plugin init <dir> --kind <kind> [--id ...] [--name ...] [--with-ui]` | Scaffold `plugin.json` (with `$schema`), Python entrypoint, optional `ui/` skeleton, and a `LoopbackHost` pytest test. |
| `bazarr-plugin validate [dir] [--ignore-hashes]` | Validate `plugin.json` or `provider.json`, paths, symlinks, baked wheels, and SHA-256 digests. |
| `bazarr-plugin hash [dir] [--write]` | Compute (and optionally write) per-file SHA-256 and `bundle_sha256` for `plugin.json` or `provider.json`. |
| `bazarr-plugin pack [dir] [-o out.zip] [--update-hashes] [--wheels-dir <dir>]` | Build a deterministic zip bundle, inserting a local `source` block when absent. |
| `bazarr-plugin schema [--output path]` | Print or write the draft 2020-12 JSON Schema for `plugin.json`. |
| `bazarr-plugin install <dir-or-zip> --url <url> [--yes] [--replace]` | Inspect consent, upload to Bazarr+, and poll the install job until completion (reads `BAZARR_API_KEY`, or pass `--api-key-file` / `--api-key-stdin` with `--yes`). |
| `bazarr-plugin dev <dir> --url <url> [--yes] [--interval 1.0]` | Watch bundle files and run `pack` + `install --replace` on every change (reads `BAZARR_API_KEY`, `--api-key-file`, or `--api-key-stdin`). |

Quick start:

```bash
bazarr-plugin init hello_ext --kind extension --with-ui
pytest hello_ext
bazarr-plugin pack hello_ext --update-hashes -o hello_ext-0.1.0.zip
export BAZARR_API_KEY="your-api-key"
bazarr-plugin install hello_ext-0.1.0.zip --url http://127.0.0.1:6767 --replace
```

Prefer `BAZARR_API_KEY`, `--api-key-file`, or `--api-key-stdin` (with `--yes`)
over raw `--api-key` flags, which expose the key in the process list. On
Bazarr+ instances with form or basic login enabled, `install` and `dev` handle
HTTP `403` `confirm_password` reactively using an in-memory `CookieJar` via
`--username` (or `BAZARR_USERNAME`) and `--password-file`, `--password-stdin`
(with `--yes`), `BAZARR_PASSWORD`, or an interactive TTY prompt (no raw
`--password` flag; credentials stay in memory for the `dev` session and are
cleared on exit without calling `action=logout`). See
[docs/BUILDING_PLUGINS.md](docs/BUILDING_PLUGINS.md) for details.

## Quick Example

```python
from bazarr_plugin_sdk import HostClient, PluginContext, PluginError
from bazarr_plugin_sdk.extension.v1 import ExtensionPlugin


class HelloExtension(ExtensionPlugin):
    def describe(self):
        return {"id": "hello_ext", "name": "Hello Extension"}

    def validate(self, config, ctx=None):
        if config.get("note") and len(config["note"]) > 200:
            raise PluginError("invalid_config", "Note is too long", field_errors={"note": "max 200 chars"})
        return {"valid": True, "errors": [], "contributions": {}}

    async def test(self, config, secrets, ctx=None):
        return {"ok": True, "message": "Ready"}

    async def run_action(self, action, config, secrets, target=None, params=None, ctx=None):
        if action == "ping":
            if ctx and ctx.has_capability("host.events.v1"):
                await HostClient(ctx).events.emit("pinged", {"target": target})
            return {"ok": True, "message": config.get("note") or "Pong"}
        return {"ok": False, "message": f"Unknown action: {action}"}
```

In `plugin.json`, declare `"entry_module": "hello_ext"` and
`"entry_class": "HelloExtension"`.

Methods may be `async def` or plain `def`. A plain method runs on its own
thread; use the `_sync` helpers there (`ctx.host_call_sync`, `ctx.reserve_sync`,
`ctx.usage_sync`, `ctx.checkpoint_sync`) and check `ctx.is_cancelled`. In an
`async def` method, cancellation also cancels the task and sets `ctx.cancelled`.

## The Context

| Member | Meaning |
| --- | --- |
| `host_call(name, params, ...)` / `host_call_sync` | Invoke a declared `host.*` capability (or use `HostClient(ctx)`). |
| `granted_capabilities`, `has_capability(name)` | `frozenset[str]` of host capabilities granted to this worker. |
| `sdk_version` | Installed `bazarr-plugin-sdk` version string. |
| `progress(done, total, message="")` | Report progress. Thread-safe, throttled, dropped after a cancel. |
| `heartbeat()` | Keep-alive for a long step. |
| `reserve(amount, model)` / `reserve_sync` | Hold the worst-case charge of a paid call. Returns the hold id once stored. |
| `usage(tokens, cost, model, reservations)` / `usage_sync` | Settle holds against actual use. Allowed after a cancel. |
| `checkpoint(data)` / `checkpoint_sync` | Store resumable state. Returns once stored. |
| `cancelled`, `is_cancelled`, `raise_if_cancelled()` | Cancellation signal and guard. |
| `remaining_deadline` | Remaining seconds on the active call deadline, or `None`. |
| `budget` | Spending cap for a paid `test` call. |
| `data_dir`, `temp_dir`, `artifacts_dir` | The plugin's folders (from the worker's environment). |
| `heartbeat_interval` | Seconds the host expects between keep-alives. |
| `logger` | Writes to stderr, which the host collects. |

## Cancelling a Call

- **Per-call isolation**: `ctx.is_cancelled` and `ctx.cancelled` apply only to
  the cancelled request. Each call has its own context, thread, and (for
  `async def`) event loop.
- **Cleanup budget**: After a call finishes or is cancelled, the SDK cancels
  child tasks, closes async generators, and waits for executor threads within a
  shared 3.5-second budget (inside the host's 5-second `cancel_grace`).
- **Worker retirement**: If a task swallows `CancelledError` or outlives the
  budget, the worker returns the reply, refuses new calls with `shutting_down`,
  drains siblings under `wait_grace`, and exits so the host starts a fresh
  worker.

## Files Inside the Sandbox

The worker sandbox refuses metadata-changing calls (`chmod`, `chown`, `utime`,
extended attributes) with `EPERM`. Use `bazarr_plugin_sdk.fs` instead of
`shutil` helpers that copy metadata:

| Instead of | Use |
| --- | --- |
| `shutil.copy`, `shutil.copy2` | `fs.copy_file(src, dst)` |
| `shutil.copytree` | `fs.copy_tree(src, dst)` |
| `shutil.move` | `fs.move(src, dst)` |
| `Path.touch()` | `fs.touch(path)` |
| `Path.write_text`, `write_bytes` | `fs.write_file(path, data)` (atomic) |

## Testing

```python
from bazarr_plugin_sdk.testing import LoopbackHost

def test_ping():
    with LoopbackHost(HelloExtension) as host:
        resp = host.request("run_action", {"action": "ping", "config": {"note": "Hi"}}, secrets={})
        assert resp.ok
        assert resp.value["message"] == "Hi"
```

`LoopbackHost` (in-process) and `ProcessHost` (real isolated worker process)
run the full handshake and expose `recorded_host_calls` plus stateful in-memory
handlers from `default_host_calls()`. See `run_conformance`,
`run_extension_conformance`, `run_post_processor_conformance`,
`run_workflow_conformance`, and `run_subtitle_provider_conformance` in
`bazarr_plugin_sdk.testing`.

## Running a Worker Directly

```text
python -I bazarr_plugin_sdk/_bootstrap.py --entry package.module:Class --path /path/to/bundle
```

Frames travel on the original stdin and stdout. The worker moves descriptor 1
to stderr and descriptor 0 to the null device before importing plugin code so a
stray `print()` cannot corrupt the protocol stream.

## Layout

`_protocol/frames.py` and `_protocol/worker_channel.py` mirror the host's wire
framing. `schemas/plugin.schema.json` and
`src/bazarr_plugin_sdk/schemas/plugin.schema.json` hold the generated draft
2020-12 JSON Schema, and `src/bazarr_plugin_sdk/ui/` holds
`bazarr-ui-bridge.v1.js` and `bazarr-ui-bridge.v1.d.ts`.

MIT licensed.
