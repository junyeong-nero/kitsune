# Configuration

Set environment variables in your MCP client configuration (or in your shell before running the
Python API or `kitsune-bridge`). Bridge-scoped variables are read when the bridge starts—run
`kitsune-bridge stop` after changing them so the next tool call starts a fresh bridge.

## Environment variables

### Core and scripting

| Variable | Default | Description |
| --- | --- | --- |
| `KITSUNE_SCRIPTING` | `1` | `1` publishes the [default 3-tool surface](tools.md#default-tools) with `browser_run_python` (local Python, **not a sandbox**). `0` switches to the [legacy tool list](tools.md#core-tools) without Python. |
| `KITSUNE_HELPERS` | `0` | `1` enables [site helpers](python-api.md#site-helpers) from `~/.kitsune/helpers/` (each file still requires approval in the toolbar popup). When `0`, nothing there is loaded or mentioned. |
| `KITSUNE_COMPACT_OPERATIONS` | `1` | `1` groups ordinary successful same-tab `browser_run_python` operations into an ordered `routes` list with shared `status` and `tab_id`. `0` restores individual per-operation records for clients that expect a list. See [Operation trace](python-api.md). |
| `KITSUNE_OMIT_UNCHANGED_PREVIEWS` | `0` | `1` opts in to omitting the MCP image attachment for consecutive identical `tab.screenshot(preview=True)` results within the same client session, tab, document, crop, scale, and format (`omit_unchanged=False` forces a fresh image; default `0` always sends images). |
| `KITSUNE_OUTPUT_DIR` | Unset | Base directory for relative `filename` arguments (falls back to the client's first `file://` root, then the server's working directory). |
| `KITSUNE_OWNER_ID` | Client process | Tab owner ID (up to 64 characters of `[A-Za-z0-9._:-]`). Set this when launching through a wrapper other than `uv`/`uvx`; clients sharing an ID share tabs ([Tab owners](api-reference.md#tab-owners)). |

### Security and permissions

| Variable | Default | Description |
| --- | --- | --- |
| `KITSUNE_USER_TABS` | `read-only` | Set to `writable` to let this client write your tabs without a handoff ([Protecting your tabs](your-tabs.md#protecting-your-tabs)). |
| `KITSUNE_ASK_BEFORE_ACT` | Unset | `1` starts the bridge with [ask-before-act](your-tabs.md#ask-before-act) locked on. |
| `KITSUNE_ALLOWED_DOMAINS` | Unset (all) | *(Bridge)* Comma-separated domains agent tabs may load ([Navigation domains](security.md#navigation-domains)). |
| `KITSUNE_DENIED_DOMAINS` | Unset | *(Bridge)* Comma-separated domains agent tabs may never load (overrides allowed list). Combines with sites denied in extension options; `browser_set_policy` can only tighten both. |

### History and snapshots

| Variable | Default | Description |
| --- | --- | --- |
| `KITSUNE_HISTORY_ALLOW_DOMAINS` | Unset (all) | Comma-separated domains `history` tools may return ([History and bookmarks](api-reference.md#history-and-bookmarks)). |
| `KITSUNE_HISTORY_DENY_DOMAINS` | Unset | Domains `history` tools never return (overrides allow list). |
| `KITSUNE_HISTORY_MAX_DAYS` | `30` | Maximum lookback window in days for `history` tools (`browser_set_policy` can only tighten all three history limits). |
| `KITSUNE_POST_ACTION_SNAPSHOT` | Deltas | *(Bridge)* `0` disables post-action snapshots, `full` returns full snapshots, `text` includes readable text ([Post-action snapshots](api-reference.md#post-action-snapshots)). |

### Bridge and networking

| Variable | Default | Description |
| --- | --- | --- |
| `KITSUNE_HOME` | `~/.kitsune` *(Windows: `%USERPROFILE%\.kitsune`)* | Data directory (`0700`; [private access list on Windows](windows.md#the-data-directory-is-private)). |
| `KITSUNE_HTTP_PORT` | `47651` | Bridge local HTTP API port. |
| `KITSUNE_WS_PORT` | `47652` | Extension WebSocket port (also update `WS_URL` in `extension/background/background.js`). |
| `KITSUNE_TOKEN` | Unset | Overrides the bearer token stored in `~/.kitsune/token`. |
| `KITSUNE_NO_BRIDGE_RESTART` | Unset | `1` prevents the MCP server from automatically restarting a bridge of another build. |
| `KITSUNE_BRIDGE_IDLE_TIMEOUT` | `0` (never) | Idle seconds before the bridge daemon exits ([Idle shutdown](installation.md#idle-shutdown-opt-in)). |
| `KITSUNE_CHROME_EXTENSION_IDS` | Unset | *(Bridge)* Comma-separated Chrome extension IDs allowed to connect ([Chrome build](development.md#chrome-build-proof-of-concept)). Unset accepts only `moz-extension://`. |
| `KITSUNE_EXTENSION_DIR` | `extension/` (in a checkout) | Developer extension directory checked for unreloaded edits ([Connection diagnosis](api-reference.md#connection-diagnosis)). |

!!! warning "Removed environment variables"
    Setting the legacy variables `KITSUNE_CAPS`, `KITSUNE_PUBLISH`, or `KITSUNE_MODE` prevents the
    server from starting—remove them from your client config. Configure per-tool approvals in the
    extension's options instead.

## Data directory (`~/.kitsune/`)

| Path | Purpose |
| --- | --- |
| `token` | Bearer token for the local HTTP API (`0600`; private ACL on Windows) |
| `bridge.log` | Bridge daemon log output |
| `sessions/` | Saved browser sessions (**contains cookies**—treat as sensitive) |
| `screenshots/` | Saved screenshot files |
| `helpers/` | [Site helpers](python-api.md#site-helpers) (`<domain>.py` and optional `<domain>.md`); not created automatically |
| `ask-before-act-locked` | Sentinel file created while ask-before-act is locked on; delete it to unlock |
