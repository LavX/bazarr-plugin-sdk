# Versioning and Stability Policy

This document describes what `bazarr-plugin-sdk` guarantees as a public
contract, what stays private, and how compatibility evolves toward `1.0.0`.

## Semantic Versioning

`bazarr-plugin-sdk` follows Semantic Versioning (`MAJOR.MINOR.PATCH`).

- **Pre-1.0.0 (`0.x.y`)**:
  - Patch releases (`0.3.1`, `0.3.2`) fix bugs, tighten validation messages, or
    update docs without breaking existing plugin code.
  - Minor releases (`0.3.0`, `0.4.0`) may add new plugin kinds, optional methods,
    host capabilities, CLI flags, or schema fields. Breaking changes before
    `1.0.0` are avoided when practical and called out clearly in `CHANGELOG.md`
    with migration steps and at least one minor release of deprecation notice.
- **1.0.0 and later**:
  - Patch releases are bug fixes only.
  - Minor releases are strictly backward-compatible additions.
  - Breaking changes to public APIs or existing `v1` contracts require a new
    major version.

## Public Contract vs. Private Internals

### Stable public surface

The following modules and artifacts make up the contract:

- Top-level exports from `bazarr_plugin_sdk` (`__version__`, `PluginContext`,
  `PluginError`, `HostClient`, and exported error constants).
- Versioned kind base classes and `SPEC` definitions:
  - `bazarr_plugin_sdk.translator.v1` (`bazarr.translator.v1`)
  - `bazarr_plugin_sdk.transcriber.v1` (`bazarr.transcriber.v1`)
  - `bazarr_plugin_sdk.post_processor.v1` (`bazarr.post_processor.v1`)
  - `bazarr_plugin_sdk.sync_engine.v1` (`bazarr.sync_engine.v1`)
  - `bazarr_plugin_sdk.ocr_engine.v1` (`bazarr.ocr_engine.v1`)
  - `bazarr_plugin_sdk.notifier.v1` (`bazarr.notifier.v1`)
  - `bazarr_plugin_sdk.media_source.v1` (`bazarr.media_source.v1`)
  - `bazarr_plugin_sdk.workflow.v1` (`bazarr.workflow.v1`)
  - `bazarr_plugin_sdk.extension.v1` (`bazarr.extension.v1`)
  - `bazarr_plugin_sdk.egress_proxy.v1` (`bazarr.egress_proxy.v1`)
  - `bazarr_plugin_sdk.subtitle_provider.v1` (`bazarr.subtitle_provider.v1`)
- Sandbox-safe helpers in `bazarr_plugin_sdk.fs`.
- Contribution validators in `bazarr_plugin_sdk.contributions`.
- Typed host client facades and capability constants in `bazarr_plugin_sdk.host`.
- Spillover helpers and size constants in `bazarr_plugin_sdk.spillover`.
- Manifest validation, hashing, and schema generation in
  `bazarr_plugin_sdk.manifest_schema`, plus `schemas/plugin.schema.json`.
- The `bazarr-plugin` CLI subcommands and flags in `bazarr_plugin_sdk.cli`.
- The `v1` UI bridge script and TypeScript declarations under
  `bazarr_plugin_sdk/ui/bazarr-ui-bridge.v1.{js,d.ts}` (`protocolVersion: 1`).
- The testing helpers in `bazarr_plugin_sdk.testing` (`LoopbackHost`,
  `ProcessHost`, `default_host_calls`, and `run_*_conformance`).

### Private internals (no stability guarantee)

Everything prefixed with an underscore is private to `bazarr-plugin-sdk` and the
Bazarr+ host, including `_protocol/`, `_bootstrap.py`, `_grace.py`,
`_result.py`, and `_scrub.py`. The binary framing and stdio wire messages
between worker and host may change alongside Bazarr+ releases without a
`kind_api` bump. Plugins must not import underscore-prefixed modules.

## Contract Versioning Axes

Compatibility is versioned independently across four axes so a change in one
area does not force churn in another:

1. **SDK package version (`min_sdk_version`)**: Declare `"min_sdk_version": "0.3.0"`
   in `plugin.json` when your plugin relies on features introduced in `0.3.0`
   (such as `ctx.granted_capabilities`, lifecycle hooks, `host.events.v1`, or
   `bazarr.subtitle_provider.v1`). Bazarr+ refuses to install plugins whose
   `min_sdk_version` is newer than the host's bundled SDK.
2. **Host version (`min_host_version`)**: Declare `"min_host_version": "2.8.3"`
   when your plugin requires host endpoints, capabilities, or behavior added in
   a specific Bazarr+ release.
3. **Kind API (`bazarr.<kind>.v<major>`)**: Existing `v1` methods and required
   parameters stay compatible across `v1` releases. New optional parameters (such
   as `target` and `params` on `run_action`) are passed only when a subclass
   declares them. New optional lifecycle hooks default to no-ops and are ignored
   when unimplemented. Breaking a kind contract introduces `.v2`.
4. **Manifest schema (`schema_version`) and UI bridge (`protocolVersion`)**:
   - Schema-1 (`provider.json`) remains supported for legacy subtitle providers.
   - Schema-2 (`plugin.json`) is additive; unknown top-level keys are ignored by
     the host so newer metadata does not break older hosts.
   - UI bridge `protocolVersion: 1` adds new optional fields and message types
     without removing existing `bazarr:plugin-*` messages. Breaking changes to
     the iframe protocol will be served under a new filename
     (`ui-bridge.v2.js`) and `protocolVersion: 2`.

## Deprecation Windows

- **Pre-1.0.0**: Deprecated methods, fields, or CLI options remain functional
  and documented as deprecated for at least one minor release (minimum 30 days)
  before removal.
- **Post-1.0.0**: Deprecated public APIs remain functional for the remainder of
  the current major version and for at least two minor releases (minimum 90
  days) before removal in the next major release.
- Security fixes (such as tightening path-traversal checks, rejecting unsafe CSS
  values, or refusing malformed manifests) take effect immediately without a
  deprecation window.

## Python Version and Dependency Guarantees

- **Zero runtime dependencies**: `bazarr-plugin-sdk` has `dependencies = []` and
  uses only the Python standard library. It will remain zero-dependency through
  and after `1.0.0` so Bazarr+ can vendor it directly into every isolated worker
  environment.
- **Python compatibility**: The SDK targets Python `3.10` and newer (tested in
  CI across Python 3.10 through 3.14). Managed Bazarr+ plugin workers currently
  target Python `3.13` through `3.15` (`cp313`, `cp314`, `cp315`, or `py3` for
  pure-Python wheels).
