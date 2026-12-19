# Packaging, Installing, and Publishing

This guide covers building deterministic plugin bundles, installing local zip
packages into Bazarr+, bundling hashed Python wheels for offline installs,
hosting a community catalog, and releasing `bazarr-plugin-sdk` to PyPI.

## Manifest Integrity and `bundle_sha256`

Every schema-2 `plugin.json` and schema-1 `provider.json` pins every payload
file under `files` using lowercase hexadecimal SHA-256 digests, plus a single
`bundle_sha256` digest over the entire sorted file set:

```python
digest = hashlib.sha256()
for relative_path in sorted(manifest["files"]):
    data = (bundle_root / relative_path).read_bytes()
    digest.update(relative_path.encode("utf-8"))
    digest.update(b"\0")
    digest.update(str(len(data)).encode("ascii"))
    digest.update(b"\0")
    digest.update(data)
    digest.update(b"\0")
bundle_sha256 = digest.hexdigest()
```

Run `bazarr-plugin hash --write [dir]` to update `files` and `bundle_sha256` for
either `plugin.json` or `provider.json`, and `bazarr-plugin validate [dir]` to
verify schema rules, path safety, symlinks, and digests. During active editing,
pass `--ignore-hashes` to check only schema structure and file presence.

`plugin.json` and `provider.json` themselves are never listed inside `files`,
and a schema-2 plugin bundle must not ship a `provider.json` alongside
`plugin.json`.

## Compatibility Fields

Schema-2 manifests support three optional metadata fields for tooling and host
compatibility checks:

- `$schema`: URI pointing to the draft 2020-12 schema
  (`https://raw.githubusercontent.com/LavX/bazarr-plugin-sdk/main/schemas/plugin.schema.json`).
  You can also export a local copy with `bazarr-plugin schema --output plugin.schema.json`.
- `min_host_version`: minimum Bazarr+ semantic version (for example `"2.8.3"`).
- `min_sdk_version`: minimum `bazarr-plugin-sdk` semantic version (for example
  `"0.3.0"`). Bazarr+ refuses to install a plugin whose `min_sdk_version`
  exceeds the SDK version bundled with the host.

## Local Zip Install and Development Loop

Pack a validated directory into a deterministic zip archive (fixed entry
timestamps, sorted members, Unix `0644` permissions):

```bash
bazarr-plugin pack ./my_plugin --update-hashes -o my_plugin-0.1.0.zip
```

If `source` is omitted from the on-disk manifest, `pack` inserts a local source
block into the packed manifest inside the zip without modifying your source
directory:

```json
{
  "source": {
    "type": "local",
    "commit": "0000000000000000000000000000000000000000"
  }
}
```

### Installing with the CLI

```bash
export BAZARR_API_KEY="your-api-key"
bazarr-plugin install ./my_plugin-0.1.0.zip --url http://127.0.0.1:6767 --replace
```

You can also pass a plugin directory directly (add `--update-hashes` if you
edited files). Prefer `BAZARR_API_KEY` (or `--api-key-file <path>`, or
`--api-key-stdin` paired with `--yes`) over passing a raw `--api-key` flag so
the key is not exposed in your process list. The CLI never prints the API key,
refuses all HTTP redirects (so `X-API-KEY` cannot be forwarded to another origin
or downgraded from HTTPS to HTTP), and bypasses HTTP proxies on loopback hosts
(`localhost`, `127.0.0.1`, `::1`) as well as hosts matching `NO_PROXY` (honoring
explicit ports against the target's effective port).

> **Note on login-enabled hosts:** When form or basic login is enabled in
> Bazarr+, `POST /api/plugins/installations/local` returns HTTP `403` with
> `code: "confirm_password"`. Both `install` and `dev` handle this reactively
> using an in-memory `CookieJar` (no extra requests when login is disabled).
> Supply `--username` (or `BAZARR_USERNAME`, `auth.username` from
> `GET /api/system/settings`, or an interactive TTY) and a password via
> `--password-file`, `--password-stdin` (with `--yes`, not combined with
> `--api-key-stdin`), `BAZARR_PASSWORD`, or an interactive TTY prompt (there is
> no raw `--password` flag). Pass `--allow-insecure-password` only when
> intentionally targeting a non-loopback `http://` URL. Credentials and cookies
> stay strictly in memory (retained for the `dev` process lifetime to refresh
> expired confirmations and cleared on exit or on `401`, `403`, or `429`), and
> the CLI never calls `action=logout` on exit because doing so revokes all
> browser sessions.

What `bazarr-plugin install` does:

1. Uploads the archive to `POST /api/plugins/installations/local/consent` using
   the multipart field `package` and header `X-API-KEY`.
2. Prints the plugin identity, requested `permissions` (with sandbox marks),
   `external_requirements` (such as `host.*` capabilities), fixed
   `destinations`, and the consent `digest`.
3. Prompts for confirmation unless `--yes` is passed.
4. Uploads the archive to `POST /api/plugins/installations/local` with form
   field `consent=<digest>` and (when `--replace` is given) `replace=true`.
5. Polls `GET /api/system/jobs?id=<job_id>` until the job reaches a terminal
   status (`completed`, `failed`, or `cancelled`).

With `--replace`, Bazarr+ replaces an existing installation even at the exact
same version while preserving saved user settings (and keeping a subtitle
provider enabled when it was already enabled).

### Watch Mode (`dev`)

For rapid iteration against a running Bazarr+ instance:

```bash
export BAZARR_API_KEY="your-api-key"
bazarr-plugin dev ./my_plugin --url http://127.0.0.1:6767 --yes --interval 1.0
```

`dev` performs an initial `pack --update-hashes` plus `install --replace`, then
polls file timestamps, sizes, and SHA-256 digests and reinstalls automatically
whenever a bundle file or manifest changes. On a transient failure in watch
mode, `dev` keeps the last successful snapshot and retries with exponential
backoff (capped at 30 seconds, resetting immediately on any file change). Use
`--once` to run a single cycle (exits non-zero if the install fails).

## Bundling Hashed Python Wheels

Schema-2 plugins should stay standard-library-only when possible. When you need
third-party Python packages, pin the entire transitive dependency closure under
`dependencies.requirements` with exact versions and `sha256:` hashes (no extras,
no version ranges, and no URL requirements):

```json
{
  "dependencies": {
    "requirements": [
      {
        "name": "example-pkg",
        "version": "1.2.3",
        "hashes": [
          "sha256:0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
        ]
      }
    ]
  }
}
```

To create a self-contained bundle that installs without reaching PyPI, download
the matching `.whl` files into a temporary folder and pass `--wheels-dir`:

```bash
pip download --only-binary=:all: --no-deps example-pkg==1.2.3 -d ./wheelhouse
bazarr-plugin pack ./my_plugin --update-hashes --wheels-dir ./wheelhouse -o my_plugin-0.1.0.zip
```

Rules enforced by both `bazarr-plugin` and Bazarr+:

- Every file under `wheels/` must be a `.whl` directly inside `wheels/` (no
  subdirectories, no symlinks).
- Every bundled wheel must match a locked entry in `dependencies.requirements`
  by normalized distribution name, exact version, and `sha256:` digest.
- When `wheels/` is non-empty, every locked dependency in
  `dependencies.requirements` must have at least one wheel present.
- Every `Requires-Dist` marker applying to the current Python interpreter and
  platform (including transitive requested extras) must be satisfied by another
  bundled wheel, and direct URL requirements (`pkg @ https://...`) are refused.
  `bazarr-plugin` validates this with a stdlib-only PEP 508 and PEP 440
  evaluator during `validate` and `pack` (against the Python version and OS
  where the CLI runs, so also check wheels on your target Python version and OS
  if they differ from your workstation). Bazarr+ re-checks `Requires-Dist` on
  install using `packaging` and runs `pip install --no-deps --require-hashes`
  against the local `wheels/` directory.
- Prefer `py3-none-any` wheels. For native or ABI-specific packages, declare
  matching `python_tags` (for example `cp313`, `cp314`, `cp315`) and `platforms`,
  and include wheel hashes for every supported Python ABI and platform (or a
  compatible `abi3` wheel).
- Do not bundle `bazarr-plugin-sdk`; Bazarr+ injects it onto the worker path.
- Do not bundle archive extraction libraries such as `py7zz`, `py7zr`, or
  `rarfile` for subtitle providers; return an `archive_b64` payload and let the
  host extract archives.

## Hosting a Community Catalog

Community and local plugins have access to the same runtime capabilities as
official plugins (`host.media.v1`, `host.subtitles.v1`, `host.ai_transform.v1`,
`host.plugins.v1`, `host.jobs.v1`, `host.events.v1`, custom UI panels, and
Discover). Bazarr+ uses explicit consent summaries (and update-delta consent
whenever a new version adds `permissions`, `destinations`, or
`external_requirements`) rather than blocking user-installed plugins behind a
trust gate.

To publish a community catalog on GitHub:

1. Place schema-1 subtitle providers under `providers/<id>/provider.json` and
   schema-2 plugins under `plugins/<id>/plugin.json`.
2. Pin each manifest's `source` to an immutable 40-character commit SHA:

   ```json
   {
     "source": {
       "type": "github",
       "repo": "your-org/your-bazarr-catalog",
       "ref": "main",
       "commit": "<40-char-git-commit-sha>",
       "path": "plugins/my_plugin"
     }
   }
   ```

3. Keep `files` and `bundle_sha256` up to date in every manifest and avoid
   reusing built-in provider IDs, reserved Bazarr+ settings section names, or
   official catalog plugin IDs (Bazarr+ refuses ID shadowing on install).
4. Publish `catalog.json` (schema-1 feed for `providers/`) and a schema-2 feed
   containing `providers`, `plugins`, and optional `revocations` entries.
5. Note that updates that add new `requires` capabilities (`external_requirements`)
   trigger `needs_consent: true` in Bazarr+'s update delta dialog so users
   explicitly approve the added access before upgrading.

## Publishing `bazarr-plugin-sdk` Releases

`bazarr-plugin-sdk` publishes to PyPI using GitHub Actions OIDC Trusted
Publishing defined in `.github/workflows/publish.yml`.

1. Bump the version in `pyproject.toml` and `src/bazarr_plugin_sdk/__init__.py`,
   and update `CHANGELOG.md`.
2. Verify that `schemas/plugin.schema.json` matches
   `src/bazarr_plugin_sdk/schemas/plugin.schema.json` and
   `bazarr-plugin schema --generate`.
3. Create and push an annotated version tag matching `v*` (for example
   `v0.3.0`).
4. The workflow builds the sdist and wheel with `python -m build`, installs the
   built wheel and runs `pytest` (with `packaging>=26.4` matching the `dev`
   extra), and publishes `dist/*` using `pypa/gh-action-pypi-publish` (pinned to
   a commit SHA in `publish.yml`) under the `pypi` GitHub environment with
   `id-token: write`.
