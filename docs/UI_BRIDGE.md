# Sandboxed Plugin UI Bridge (v1)

Bazarr+ can host custom static HTML, CSS, and JavaScript bundled inside a
schema-2 plugin under `ui/`. Every panel runs inside a locked-down sandboxed
iframe and talks to Bazarr+ strictly over `window.postMessage`.

Core Bazarr+ stays plugin-agnostic: it exposes generic mount points for a
plugin's settings panel, media detail and row panels, top-level sidebar pages,
and Discover dashboard widgets, serves static manifest-pinned files under `ui/`,
and forwards validated RPC messages to the plugin worker.

## Manifest Declaration

Declare `ui` in `plugin.json` and include every file under `ui/` in `files`
(run `bazarr-plugin hash --write` after editing assets).

```json
{
  "ui": {
    "entry": "ui/index.html",
    "settings_panel": {
      "entry": "ui/index.html",
      "label": "My Plugin",
      "full_bleed": false
    },
    "media_panel": {
      "label": "My Plugin",
      "icon": "puzzle",
      "media_types": ["movie", "series", "episode", "sports_event"]
    },
    "pages": [
      {
        "id": "overview",
        "label": "Overview",
        "entry": "ui/page.html",
        "icon": "activity",
        "full_bleed": false
      }
    ],
    "widgets": [
      {
        "id": "summary",
        "label": "Summary",
        "size": "half",
        "height": 240
      }
    ]
  }
}
```

Rules enforced by the host and `bazarr-plugin validate`:

- `ui.entry` is optional at the top level, except when `ui.media_panel` is
  declared, when `ui.settings_panel` or any `ui.pages` or `ui.widgets` item
  omits `entry`, or when `ui` is empty. When present, it must be a relative
  POSIX path under `ui/`, must end with `.html`, and must appear in `files`.
  A `settings_panel`-only manifest (or a manifest with only `pages` or
  `widgets`) may omit `ui.entry` when every declared slot provides its own
  `entry`.
- `ui.settings_panel` is optional. Allowed keys:
  - `entry` (optional `.html` path under `ui/`; defaults to `ui.entry`).
  - `label` (optional non-empty string, up to 80 characters).
  - `full_bleed` (optional boolean, default `false`). When `true`, the iframe
    fills the viewport height below the Bazarr+ header; otherwise it uses
    `75dvh` (minimum `520px`).
- `ui.media_panel` is optional. Allowed keys:
  - `label` (required non-empty string, up to 80 characters).
  - `icon` (optional lowercase icon identifier matching
    `^[a-z][a-z0-9_-]{0,31}$`; defaults to `"puzzle"`).
  - `media_types` (required non-empty unique list drawn from the six mounted
    types: `movie`, `series`, `episode`, `source`, `sports`, and
    `sports_event`). `sports` mounts on the league view with
    `entity: "league"`. `sports_event` mounts on the event row modal: the iframe
    receives `target.media_type = "sports_event"` (matching the declared slot
    type), and the host normalizes it to canonical `target.media_type = "sports"`
    and `target.entity = "event"` before binding ownership and invoking Python
    `run_action` (so backend code can forward `target` straight to `host.*`
    calls). `episode` mounts on episode row modals.
    `source_group` has no mounted panel and is not accepted for
    `ui.media_panel`.
- `ui.pages` is optional (1 to 2 objects). Each entry registers a top-level
  sidebar page under the `Plugins` group at `/plugins/<plugin_id>/<id>`.
  Allowed keys:
  - `id` (required unique slug across `ui.pages` matching
    `^[a-z][a-z0-9_-]{0,31}$`, excluding `constructor`, `__proto__`, and
    `prototype`).
  - `label` (required non-empty string, 1 to 48 characters after trimming).
  - `entry` (optional `.html` path under `ui/` declared in `files`; defaults to
    `ui.entry`). Multiple slots may share one HTML file and branch on
    `bridge.panelKind` and `bridge.panelId`.
  - `icon` (optional string from the 16-icon allowlist: `activity`, `bolt`,
    `chart`, `clock`, `file`, `film`, `folder`, `globe`, `list`, `plug`,
    `puzzle`, `search`, `sliders`, `table`, `tv`, `wrench`; defaults to
    `"puzzle"`).
  - `full_bleed` (optional boolean, default `false`).
- `ui.widgets` is optional (1 to 2 objects). Each entry renders a dashboard
  widget inside the Discover `Plugins` section. Allowed keys:
  - `id` (required unique slug across `ui.widgets` matching
    `^[a-z][a-z0-9_-]{0,31}$`, excluding `constructor`, `__proto__`, and
    `prototype`).
  - `label` (required non-empty string, 1 to 48 characters after trimming).
  - `entry` (optional `.html` path under `ui/` declared in `files`; defaults to
    `ui.entry`).
  - `size` (optional `"half"` or `"full"`; defaults to `"half"`).
  - `height` (optional integer from `160` to `480` pixels; defaults to `240`).

### `settings_panel` and `settings_page`

To register a plugin in the Bazarr+ Settings menu and persist validated fields,
declare `settings_version`, `settings`, and `settings_page` alongside
`ui.settings_panel`. The host uses `settings_page` to sanitize patches saved
through `save()`, track which fields are secrets (and `host_only`), and define
the allowed `run_action` buttons for `callAction()`. When `ui.settings_panel`
is present, Bazarr+ mounts your iframe in place of the generated form.

### `media_panel` Routes and Target Binding

Bazarr+ exposes two authenticated JSON endpoints (and mounts matching panels on
detail pages only when `panels` is non-empty):

- `GET /api/plugins/media-panels?media_type=<type>`: accepts the six mounted
  types `movie`, `series`, `episode`, `source`, `sports` (league view with
  `entity: "league"`), and `sports_event` (event row modal, canonical target
  `media_type: "sports"` and `entity: "event"`), and returns `400` for other
  values (including unmounted `source_group`). Returns:

  ```json
  {
    "panels": [
      {
        "plugin_id": "my_plugin",
        "label": "My Plugin",
        "icon": "puzzle",
        "url": "/api/plugins/my_plugin/ui/index.html",
        "media_types": ["movie", "series"],
        "version": "0.1.0"
      }
    ]
  }
  ```

- `POST /api/plugins/<plugin_id>/media-panel-action`: accepts:

  ```json
  {
    "action": "ping",
    "target": {"media_type": "movie", "id": 42, "arr_instance_id": 1},
    "params": {}
  }
  ```

  For `sports` league detail pages, `target.entity` is set to `"league"`. For
  `sports_event` row modals, the host resolves and delivers the canonical target
  `{"media_type": "sports", "entity": "event", ...}` so league and event IDs
  stay distinct (matching plugins that declared `sports_event`). The host checks
  that the plugin is active, enabled, and declares `ui.media_panel` matching
  the target (including `episode` and `sports_event`), resolves and validates
  `target` on the server (no raw filesystem paths), and calls `run_action` with
  `{"action", "target", "params", "config"}`. Returns `{"data": result}` with
  HTTP `200`, or `{"error": "..."}` with the mapped status code.

The parent page always injects its own bound `target` when forwarding
`bazarr:plugin-panel-action`. Any `target` property sent from inside the iframe
is ignored so an iframe cannot target a different library item.

### `pages` and `widgets` Routes

Bazarr+ exposes two authenticated JSON endpoints for target-less custom slots:

- `GET /api/plugins/ui-slots`: returns declared `pages` and `widgets` from
  active, enabled plugins (along with their resolved `/api/plugins/<plugin_id>/ui/...`
  URLs, labels, icons, sizes, and heights).
- `POST /api/plugins/<plugin_id>/panel-action`: accepts
  `{"panel_kind": "page", "panel_id": "<id>", "action": "<name>", "params": {}}`
  (with `panel_kind` set to `"page"` or `"dashboard_widget"`) and rejects
  `target` or any unknown key with HTTP `400`. The host verifies that the plugin
  is active, enabled, and declares that exact `ui.pages` or `ui.widgets` slot
  (`404` otherwise), then calls `run_action` without `target`.

## Sandbox and Content Security Policy

Static assets under `ui/` are served from:

```text
GET /api/plugins/<plugin_id>/ui/<asset_path>
```

Allowed extensions: `.html`, `.js`, `.css`, `.svg`, `.json` (maximum `2 MiB`
per file, symlinks refused, files must be listed in `manifest.files`).

Every asset response carries `X-Content-Type-Options: nosniff`,
`Referrer-Policy: no-referrer`, `Cache-Control: no-store`, and a per-extension
`Content-Security-Policy` header:

- `.html` documents:
  `sandbox allow-scripts; default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'none'; object-src 'none'; frame-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'`
- `.svg` files (no script execution):
  `sandbox; default-src 'none'; script-src 'none'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'none'; object-src 'none'; frame-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'`
- `.js`, `.css`, and `.json` subresources:
  `default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'none'; frame-ancestors 'self'; base-uri 'none'; form-action 'none'`

The Bazarr+ SPA shell HTML also includes `frame-src 'self'` in its
`Content-Security-Policy` so only same-origin iframe documents can be mounted.

The iframe is rendered with `sandbox="allow-scripts"` and
`referrerPolicy="no-referrer"` (without `allow-same-origin`). Because of this:

- Inline `<script>` blocks and `eval()` / `new Function()` are blocked. Put
  your JavaScript in separate files under `ui/` (for example `ui/app.js`).
- `fetch()`, `XMLHttpRequest`, `WebSocket`, nested frames, plugins or objects, and
  external image/font URLs are blocked (`connect-src 'none'`, `frame-src 'none'`,
  `object-src 'none'`). Call the host via the bridge RPC methods instead.
- `localStorage`, `sessionStorage`, and `document.cookie` throw `SecurityError`
  in an opaque-origin sandbox. Never read or write them. Keep transient UI state
  in memory and persistent settings in Bazarr+ via `save()`.
- Forms cannot navigate or submit (`form-action 'none'`). Use button click
  handlers or `event.preventDefault()`.
- Do not navigate the iframe away or call `location.reload()`. Any second `load`
  event or duplicate `bazarr:plugin-ui-ready` message immediately closes the
  `MessagePort` RPC channel and disconnects the panel until the user clicks
  **Reload panel**.

## Loading the Bridge Helper

Bazarr+ serves the zero-dependency ES2020 bridge script shipped inside
`bazarr-plugin-sdk` at `<base>/api/plugins/_sdk/ui-bridge.v1.js`. Because a
top-level plugin page loads from `<base>/api/plugins/<plugin_id>/ui/index.html`,
use a relative path so sub-path reverse proxies (non-root base URLs) keep
working:

```html
<script src="../../_sdk/ui-bridge.v1.js" defer></script>
<script src="app.js" defer></script>
```

For nested pages under `ui/` (such as `ui/sub/index.html`), add one extra `../`
per subdirectory level (for example `../../../_sdk/ui-bridge.v1.js`).

Like `/api/plugins/<plugin_id>/ui/<asset_path>`, this route does not require an
API key so sandboxed iframes can load it. It sets `Content-Type: text/javascript; charset=utf-8`,
`X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and
`Cache-Control: no-store`.

TypeScript declarations ship in the SDK wheel at
`bazarr_plugin_sdk/ui/bazarr-ui-bridge.v1.d.ts` and augment `window.BazarrPluginUI`.

## Quick Example

```js
"use strict";

async function start() {
  const bridge = await window.BazarrPluginUI.connect();

  if (bridge.panelKind === "media") {
    const result = await bridge.callPanelAction("inspect", { verbose: false });
    console.log(bridge.target, result);
    return;
  }

  bridge.onThemeChange((theme) => {
    console.log("Scheme changed to", theme.colorScheme);
  });

  await bridge.save({ note: "Updated from custom UI" });
  bridge.setDirty(false);
  bridge.toast("Saved.", "success");
}

document.addEventListener("DOMContentLoaded", () => {
  void start();
});
```

## JavaScript API Reference

`window.BazarrPluginUI.connect(options?)` returns a `Promise<PluginBridge>`.
It is idempotent: calling `connect()` again while a handshake is pending or
after it has resolved returns the exact same promise without sending a second
`bazarr:plugin-ui-ready` message (which would disconnect the panel), until
`bridge.destroy()` is called or the handshake times out.

### Connect Options

| Option | Type | Default | Description |
| --- | --- | --- | --- |
| `timeoutMs` | `number` | `15000` | Milliseconds to wait for the init handshake. |
| `rpcTimeoutMs` | `number` | `60000` | Milliseconds to wait for each RPC reply. |
| `targetOrigin` | `string` | `"*"` | Target origin passed to `parent.postMessage`. |
| `autoApplyTheme` | `boolean` | `true` | Automatically set `data-color-scheme` and CSS tokens on `document.documentElement`. |

### Bridge Properties

`bridge` exposes read-only getters reflecting the latest state (updated after
`save()`, theme changes, and host updates): `init`, `protocolVersion`,
`hostVersion`, `sdkVersion`, `pluginId`, `name`, `kind`, `version`, `enabled`,
`available`, `configured`, `reason`, `panelKind` (`"settings"`, `"media"`,
`"page"`, or `"dashboard_widget"`), `panelId` (`string` slot id for `"page"` and
`"dashboard_widget"`, or `null` otherwise), `target`, `theme` (`{ colorScheme,
tokens, vars }`), `config`, `secretsConfigured`, `trusted`, and `schema`.

### Bridge Methods

| Method | Returns | Description |
| --- | --- | --- |
| `save(config, options?)` | `Promise<PluginSaveResult>` | Save non-secret config. `options` accepts `{ secrets, clearSecrets, timeoutMs }`. |
| `test(config?)` | `Promise<object>` | Run the plugin's `test` action with `config` (defaults to current `bridge.config`). |
| `callAction(action, params?, config?)` | `Promise<object>` | Invoke a manifest-declared `settings_page` action by id. |
| `getOptions(field, values?)` | `Promise<unknown>` | Fetch dynamic choices for a `settings_page` field using draft `values`. |
| `callPanelAction(action, params?)` | `Promise<object>` | Invoke a panel action (against the host-bound `target` on `"media"` panels, or target-less via `panel-action` on `"page"` and `"dashboard_widget"` panels). |
| `toast(message, kind?, title?)` | `void` | Show a Bazarr+ notification (`"info"`, `"success"`, `"warning"`, or `"error"`). |
| `setDirty(dirty)` | `void` | Mark the settings panel as having unsaved changes (triggers `beforeunload` warning; ignored on non-settings panels). |
| `download(filename, content, mimeType?)` | `void` | Ask the host to download an export file (settings host sanitizes JSON downloads up to `16 MiB`). |
| `onThemeChange(fn)` | `() => void` | Subscribe to theme updates; returns an unsubscribe callback. |
| `onUpdate(fn)` | `() => void` | Subscribe to host state updates; returns an unsubscribe callback. |
| `destroy()` | `void` | Remove listeners, clear timers, and reject any pending RPC promises. |

RPC failures reject with an `Error` whose `name` is `"BazarrPluginUIError"` and
optional `code` (`"timeout"`, `"destroyed"`, `"invalid_request"`, or a host
error code).

## `postMessage` Protocol (v1)

The bridge uses `protocolVersion: 1` with a document-bound `MessagePort` RPC
channel. Before the handshake completes, the host trusts the initial
`bazarr:plugin-ui-ready` message solely because `event.source === iframe.contentWindow`
under the SPA shell's `frame-src 'self'` policy (limiting the frame to
same-origin plugin UI documents); once accepted, the transferred `MessagePort`
binds the channel exclusively to that document generation:

1. The iframe sends `bazarr:plugin-ui-ready` **once** via
   `window.parent.postMessage({ type: "bazarr:plugin-ui-ready", protocolVersion: 1 }, "*")`.
2. The host validates `event.source === iframe.contentWindow`, creates a
   `MessageChannel`, and replies with `bazarr:plugin-init` transferring
   `port2` in `event.ports[0]`.
3. `bazarr-ui-bridge.v1.js` binds `event.ports[0]`, calls `port.start()`, sends
   all subsequent messages (`save`, `test`, `action`, `panel-action`, `options`,
   `dirty`, `toast`, `download`) through `port.postMessage(...)`, and ignores
   all further `window` messages. (When `event.ports` is absent or empty in
   minimal standalone test harnesses, the bridge falls back to
   `window.parent.postMessage`.)
4. The host ignores privileged RPC messages sent before the handshake completes
   or over `window` after the handshake. Sending a duplicate
   `bazarr:plugin-ui-ready` or navigating or reloading the iframe immediately
   closes the port and disconnects the panel until the user clicks **Reload
   panel** (which remounts the iframe with a fresh `MessageChannel`).

### Iframe to Host

| `type` | Payload fields | Reply |
| --- | --- | --- |
| `bazarr:plugin-ui-ready` | `protocolVersion: 1` (sent once over `window.parent.postMessage`) | Host sends `bazarr:plugin-init` with transferred `MessagePort` in `event.ports[0]`. |
| `bazarr:plugin-settings-save` | `id`, `config`, `secrets?`, `clearSecrets?` | `bazarr:plugin-rpc-result` |
| `bazarr:plugin-settings-test` | `id`, `config` | `bazarr:plugin-rpc-result` |
| `bazarr:plugin-settings-action` | `id`, `actionId`, `config`, `params?` | `bazarr:plugin-rpc-result` |
| `bazarr:plugin-settings-options` | `id`, `field`, `config` | `bazarr:plugin-rpc-result` |
| `bazarr:plugin-panel-action` | `id`, `action`, `params?` | `bazarr:plugin-rpc-result` |
| `bazarr:plugin-dirty` | `dirty` (boolean) | None |
| `bazarr:plugin-toast` | `message`, `level`, `kind`, `title?` | None |
| `bazarr:plugin-download` | `filename`, `content`, `mimeType?` | None |

Note on `bazarr:plugin-toast`: the bridge sets both `level` (read by Bazarr+
2.8 hosts) and `kind` to the same value (`"info"`, `"success"`, `"warning"`, or
`"error"`).

### Host to Iframe

| `type` | Payload fields |
| --- | --- |
| `bazarr:plugin-init` | `protocolVersion`, `hostVersion?`, `sdkVersion`, `pluginId`, `name`, `kind`, `version`, `enabled`, `available`, `configured`, `reason`, `panelKind`, `panelId?`, `target?`, `theme`, `config`, `secretsConfigured`, `trusted`, `schema?`. The bridge also accepts `bazarr:plugin-ui-init` and guards against double initialization. |
| `bazarr:plugin-theme` | `theme` (`{ colorScheme, tokens, vars }`). Also accepts `bazarr:plugin-ui-theme`. |
| `bazarr:plugin-update` | Partial update of `config`, `secretsConfigured`, `target`, `enabled`, `available`, `configured`, `reason`, `trusted`, `version`, `schema`, or `theme`. Also accepts `bazarr:plugin-ui-update`. Supported by the bridge for forward compatibility; the Bazarr+ 2.8 host currently returns updated config in `save()` replies and remounts media panels when the target changes. |
| `bazarr:plugin-rpc-result` | `id`, `ok` (boolean), `data` (on success), `error` (string or `null`), optional `code`. |

Secrets are never sent to the iframe. The host sends only `secretsConfigured`
(a boolean map showing whether each secret field currently holds a value).

## Theme Tokens (`--bz-*`)

When `autoApplyTheme` is enabled (the default), the bridge sets
`data-color-scheme="dark"` or `"light"` and `style.colorScheme` on
`document.documentElement`, then writes every validated custom property from
`theme.tokens` and `theme.vars`. Values longer than 256 characters or containing
`;`, `{`, `}`, control characters, `url(`, `expression(`, or `@import` are
dropped.

Prefer the canonical `--bz-*` tokens in your stylesheet with dark and light
fallbacks. For compatibility with hosts that supply only one naming set, the
bridge keeps each pair synchronized:

| Canonical `--bz-*` token | Legacy alias | Purpose |
| --- | --- | --- |
| `--bz-surface-base` | `--bg` | Primary page background |
| `--bz-surface-raised` | `--surface` | Secondary panel background |
| `--bz-surface-card` | `--card` | Card or container surface |
| `--bz-surface-card-hover` | `--card-hover` | Hovered card surface |
| `--bz-text-primary` | `--text` | Primary body and heading text |
| `--bz-text-secondary` | `--text-secondary` | Secondary labels and descriptions |
| `--bz-text-tertiary` | `--muted` | Muted metadata and captions |
| `--bz-action-bg` | `--accent` | Primary action button fill |
| `--bz-action-hover` | `--accent-hover` | Primary action hover fill |
| `--bz-action-fg` | `--accent-fg` | Text on primary action fill |
| `--bz-stat-queued` | `--info` | Informational status color |
| `--bz-stat-completed` | `--success` | Success status color |
| `--bz-stat-processing` | `--warning` | Warning or active status color |
| `--bz-stat-failed` | `--danger` | Error or danger status color |
| `--bz-shadow-float` | `--shadow` | Floating overlay shadow |

Additional host tokens forwarded in `theme.tokens` (such as border, radius, and
hover variables) are also applied automatically.

## Handling `callPanelAction` in Python

`run_action` keeps required wire parameters `("action", "config")` and accepts
optional `target` and `params` (forwarded only if your method signature declares
them or `**kwargs`):

```python
async def run_action(self, action, config, secrets, target=None, params=None, ctx=None):
    if action == "inspect" and target is not None:
        return {"ok": True, "media_type": target["media_type"], "id": target["id"]}
    return {"ok": False, "message": f"Unknown action: {action}"}
```

On `WorkflowPlugin`, omit `secrets` because workflow methods never receive
worker-side secrets.
