# Installation

Kitsune works with **Firefox 142+**, **Zen 1.23+**, and **LibreWolf** on macOS, Linux, and
[Windows](windows.md) (see [Supported browsers](browsers.md) for other Gecko-based browsers).

`kitsune-browser-mcp setup` auto-detects **Claude Code**, **Codex CLI**, **Pi**, **Cursor**,
**OpenCode**, and **Claude Desktop** (macOS/Windows).

<a id="2-install-the-browser-extension"></a>

## 1. Install the browser extension

[Download latest release](https://github.com/junyeong-nero/kitsune/releases/latest){ .md-button .md-button--primary }

1. Download **`kitsune-<version>.xpi`** from the release's **Assets** list.
2. Open `about:addons` in Firefox, Zen, or LibreWolf.
3. Click the **gear icon** → **Install Add-on From File…**, then choose the `.xpi` file.
4. Click **Add** when prompted.
5. **Pin Kitsune to the toolbar:** click the **Extensions** (puzzle) button → gear next to
   Kitsune → **Pin to Toolbar**. Tab handoff requests and approval cards appear in this popup.

!!! note "Updates & developer build"
    The signed extension updates itself automatically. If you [pin the server](#pinning-a-version),
    install the `.xpi` from the matching release. Need your agent to run custom JavaScript in pages?
    Use the [developer build](#developer-build) instead.

<a id="1-install-uv"></a>
<a id="1-register-the-mcp-server"></a>
<a id="3-add-kitsune-to-your-agent"></a>

## 2. Register the MCP server

Close any MCP clients you want to configure, then run:

<pre><code><a href="https://docs.astral.sh/uv/getting-started/installation/" title="Install uv (includes uvx)">uvx</a> kitsune-browser-mcp@latest setup</code></pre>

*(If `uvx` isn't on your `PATH`, click the `uvx` link above to install `uv`.)*

Use **↑/↓** and **Space** to adjust the detected clients, then press **Enter** to save. Reopen
the clients you selected (or run `/reload` in Pi).

??? info "Setup flags and config behavior"
    - `--list` prints each supported client, detection status, config path, and
      [skill](#agent-skill) status without writing any files.
    - `--auto` configures all detected clients non-interactively and removes Kitsune's
      [skill](#agent-skill) where no detected client uses it.

    Setup updates the `kitsune` entry in each selected client's user config. Standard PyPI
    commands (including version pins) are updated to `@latest` while preserving settings like
    `env`. Unselected clients are left untouched. For a local checkout, the `[macos]` extra, or
    JSON files with comments/trailing commas, use [manual registration](#manual-registration).

### Agent skill

Setup also installs the `kitsune-browser` agent skill for selected clients that support skills.
It provides a concise guide to browsing with `browser_run_python`. Clients load only its name and
description upfront and read the full guide when a browser task begins.

| Client | Skill path |
| --- | --- |
| Claude Code | `~/.claude/skills/kitsune-browser/SKILL.md` (or `$CLAUDE_CONFIG_DIR/skills/...`) |
| Codex CLI, Pi, Cursor, OpenCode | `~/.agents/skills/kitsune-browser/SKILL.md` (shared copy) |

Claude Desktop does not use skills. Each installed skill records the version that wrote it:
rerunning setup updates outdated copies and removes the skill if no selected client reads it.
A custom `kitsune-browser` skill without setup's version stamp is left untouched and reported.

<a id="4-check-that-it-works"></a>

## 3. Check that it works

Keep your browser open and ask your agent:

> List my open browser tabs.

The Kitsune toolbar popup should show **Connected**. Once your tabs appear, head to
[Try it](try-it.md).

??? question "Not working? Quick check"
    Run this from a terminal to inspect the bridge:

    ```bash
    uvx --from kitsune-browser-mcp kitsune-bridge status
    ```

    - `"status": "stopped"` — verify your [MCP registration](#2-register-the-mcp-server) and restart the client.
    - `"extension_connected": false` — confirm Kitsune is enabled in `about:addons` and the browser is open.
    - `"extension_connected": true` — the connection works; check the tool error's `hint` for next steps.

    See [Troubleshooting](troubleshooting.md#setup-and-installation) for more fixes.

## More setup options

### Manual registration

To configure a client yourself, register the **server** command below (without `setup`).
To install the [agent skill](#agent-skill) manually, copy
[`src/kitsune/skill/SKILL.md`](https://github.com/junyeong-nero/kitsune/blob/main/src/kitsune/skill/SKILL.md)
to `<skills directory>/kitsune-browser/SKILL.md`.

=== "Claude Code"

    ```bash
    claude mcp add --scope user kitsune -- uvx kitsune-browser-mcp@latest
    ```

    Start a new Claude Code session. Pass environment variables with `-e` before `--`
    (for example, `-e KITSUNE_SCRIPTING=0`).

=== "Codex CLI"

    ```bash
    codex mcp add kitsune -- uvx kitsune-browser-mcp@latest
    ```

    Start a new Codex session, or add the entry directly to `~/.codex/config.toml`:

    ```toml
    [mcp_servers.kitsune]
    command = "uvx"
    args = ["kitsune-browser-mcp@latest"]

    [mcp_servers.kitsune.env]  # optional
    KITSUNE_SCRIPTING = "0"
    ```

=== "Pi"

    ```bash
    pi mcp add kitsune -- uvx kitsune-browser-mcp@latest
    ```

    This writes `~/.pi/agent/mcp.json` (pass `--local` for `.pi/mcp.json`). In an active session,
    run `/reload`.

=== "Claude Desktop"

    Merge into `~/Library/Application Support/Claude/claude_desktop_config.json` (macOS) or
    `%APPDATA%\Claude\claude_desktop_config.json` (Windows):

    ```json
    {
      "mcpServers": {
        "kitsune": {
          "command": "uvx",
          "args": ["kitsune-browser-mcp@latest"]
        }
      }
    }
    ```

    Quit and reopen Claude Desktop. If it cannot find `uvx`, replace `"uvx"` with the full path
    from `which uvx` (GUI apps launched from the Dock do not inherit your shell `PATH`). Add an
    `"env": {...}` block next to `args` for environment variables.

=== "Cursor"

    Merge into `~/.cursor/mcp.json`:

    ```json
    {
      "mcpServers": {
        "kitsune": {
          "command": "uvx",
          "args": ["kitsune-browser-mcp@latest"]
        }
      }
    }
    ```

    Restart Cursor. If it cannot find `uvx`, use the full path from `which uvx`. Add `"env": {...}`
    next to `args` for environment variables.

=== "OpenCode"

    Merge into `~/.config/opencode/opencode.json` (or `opencode.jsonc`), or a project's `opencode.json`:

    ```json
    {
      "$schema": "https://opencode.ai/config.json",
      "mcp": {
        "kitsune": {
          "type": "local",
          "command": ["uvx", "kitsune-browser-mcp@latest"],
          "enabled": true
        }
      }
    }
    ```

    Restart OpenCode.

!!! tip "Multiple MCP clients"
    All clients share one local bridge. Register them with the same package source and version
    (see [Extension and server compatibility](#extension-and-server-compatibility)).

### Developer build

Only needed if you want agents to run custom JavaScript inside pages (`browser_evaluate` and JS
batch conditions). Mozilla's add-on policy prohibits arbitrary code execution in signed builds.

| | Signed (`kitsune-<version>.xpi`) | Developer (`kitsune-extension-dev-<version>.zip`) |
| --- | --- | --- |
| Install | Permanent; auto-updates | Temporary; reload after every browser restart |
| Agent JavaScript | Disabled | Enabled |

1. Download and unzip `kitsune-extension-dev-<version>.zip` (or use `extension/` from a git checkout).
2. Open `about:debugging#/runtime/this-firefox`, click **Load Temporary Add-on…**, and pick
   `manifest.json`.

Both builds share an add-on ID, so loading the developer build temporarily replaces the signed one
until you restart the browser. `browser_status` shows the active build under `extension_build`
(`signed` or `dev`).

In Firefox, `browser_evaluate` runs in the content script's isolated world rather than the page's
main world, so `fetch()` calls inside evaluated code should resolve relative URLs to an absolute
URL (e.g. `new URL('/path', location.href)`).

### Pinning a version

Pin a specific PyPI release:

```bash
claude mcp add --scope user kitsune -- uvx --from kitsune-browser-mcp==0.9.4 kitsune
```

Or run an unreleased commit, tag, or branch (pair it with the extension from the same ref):

```bash
claude mcp add --scope user kitsune -- uvx --from "git+https://github.com/junyeong-nero/kitsune.git@<ref>#subdirectory=packages/kitsune-browser-mcp" kitsune
```

### Upgrading

- **Server:** `uvx kitsune-browser-mcp@latest` checks for updates on startup—restart your client to upgrade. If an older config keeps launching a cached version, rerun `setup` (edit manually if you want to keep a version pin). From a checkout: `git pull && uv sync`.
- **Agent skill:** The [agent skill](#agent-skill) does not update automatically with the server. Rerun `setup` after upgrading (`setup --list` flags outdated skills).
- **Bridge:** When an MCP server sees a running bridge from a different `build`, it restarts the bridge automatically (briefly interrupting other clients). Set `KITSUNE_NO_BRIDGE_RESTART=1` to opt out, or manage it directly with `kitsune-bridge status` / `stop`.
- **Extension:** The signed build auto-updates, or you can install a new `.xpi` immediately. Reload the developer build in `about:debugging`. A bridge restart does not reload content scripts—refresh open tabs if needed.

#### Idle shutdown (opt-in)

To automatically stop the bridge daemon after inactivity, set `KITSUNE_BRIDGE_IDLE_TIMEOUT`
(in seconds) in your MCP server environment, or run `kitsune-bridge start --idle-timeout SECONDS`.

- Every HTTP call resets the timer.
- The timer pauses while a request, extension command, or `browser_keep_alive` loop is active.
- The next tool call transparently starts a new bridge.
- Whichever MCP server starts the bridge first determines the timeout.

### Automatic extension updates

The signed build checks
`https://github.com/junyeong-nero/kitsune/releases/latest/download/updates.json` roughly once a day
(or check manually via `about:addons` → gear → **Check for Updates**).

If the extension updates ahead of a cached server, `browser_status` will show `extension_version`
differing from `bridge_version` until you restart the server. If you pin an older server version,
disable automatic updates for Kitsune in `about:addons`.

### Extension and server compatibility

- **Match releases:** Always install the extension and server from the same release or git ref.
- **Use one install source across clients:** A local checkout hashes its `extension/` directory into its `build` ID, which differs from a `uvx` install of the same commit. Mixing sources causes clients to repeatedly restart the bridge. If you intentionally mix sources, set `KITSUNE_NO_BRIDGE_RESTART=1` and manage the bridge manually.

### Trusted clicks on macOS

For `browser_trusted_click` on macOS, install the `kitsune-browser-mcp[macos]` extra or
`brew install cliclick`. See [Trusted clicks](troubleshooting.md#trusted-clicks).

### Running from a checkout

See [Development](development.md).
