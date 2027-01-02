# FAQ

## How is it different from Playwright MCP?

Playwright MCP launches a separate isolated browser—ideal for automated testing. Kitsune connects
to the [Firefox-based browser](browsers.md) you already have open and shares it politely: agent
tabs open in the background and your tabs stay read-only.

If you already have prompts built for Playwright MCP, setting `KITSUNE_SCRIPTING=0` publishes
Playwright MCP's 25 core tools verbatim. See the [benchmark](benchmark.md) for token and tool-call
comparisons.

## How is it different from Firefox DevTools MCP?

[Firefox DevTools MCP](https://github.com/mozilla/firefox-devtools-mcp) excels at debugging and
profiling, and requires launching Firefox with remote-debugging flags. Kitsune connects through a
regular browser extension—no special launch flags or WebDriver required.

## Does it work with Chrome?

Not yet as a supported target. For Chrome, consider a Chromium extension MCP such as
[Browser MCP](https://github.com/BrowserMCP/mcp). See [Supported browsers](browsers.md) for the
Firefox-based browsers Kitsune supports.

## Which agents can use it?

Any MCP client that supports local stdio servers. See
[Register the MCP server](installation.md#2-register-the-mcp-server) for one-command setup (which
also installs the `kitsune-browser` [agent skill](installation.md#agent-skill) for clients that
support skills).

## Will the agent take over the tab I'm using?

No. Agent tabs open in the background (collapsed into a **Kitsune** tab group in Firefox; see
[Agent tab groups](your-tabs.md#agent-tab-groups)), and selecting a tab for the agent never changes
your view. Agents can read your tabs, but writing, navigating, scrolling, or closing them fails
with `user_tab_read_only` unless you approve a handoff.

Note that OS-level trusted clicks and site-initiated popups can still take focus
([Shared browser](api-reference.md#shared-browser)).

## Can I limit what the agent does?

Yes—you can layer several controls:

- **Per-tool approvals:** Choose which tools wait for your OK in extension options (cookies, storage, clipboard, sessions, and history require approval by default).
- **Protected tabs:** Your tabs remain read-only unless you explicitly set `KITSUNE_USER_TABS=writable`.
- **Ask-before-act:** Hold form submits, payment pages, JavaScript, and cookie access until you approve ([Ask-before-act](your-tabs.md#ask-before-act)).
- **Navigation domains:** Block sites in extension options or restrict agent navigation with `KITSUNE_ALLOWED_DOMAINS` / `KITSUNE_DENIED_DOMAINS` ([Navigation domains](security.md#navigation-domains)).

## Can the agent reuse what it worked out on a site?

Yes. Enable site helpers with `KITSUNE_HELPERS=1` (off by default) and ask the agent to save a
helper at `~/.kitsune/helpers/<domain>.py`. Future scripts on that site receive a hint naming its
functions and can import it via `helpers.<domain>`. Because helpers run as local Python hidden from
the calling script, every new or edited helper waits for your approval in the toolbar popup—read it
before approving ([Site helpers](python-api.md#site-helpers)).

## How do I approve a held action?

Clients with elicitation (Claude Code, Codex) prompt you natively. Other clients fall back to a
single-use `confirm_token`: the agent asks you in chat, then retries the call with the token
([Approving held actions](your-tabs.md#approving-held-actions)).

## Is it safe to give an agent my browser?

Treat giving an agent access to a browser profile as giving it access to every account signed into
that profile. Kitsune cannot prevent prompt injection. Use a dedicated profile with only the
accounts your tasks need—see [Security](security.md).

## Does my data leave my machine?

Kitsune's bridge listens only on `127.0.0.1` and requires a local bearer token. However, any page
content the agent reads is sent to your MCP client and its AI model provider.

## Do I need the developer build?

Only if you want agents to run custom JavaScript in pages (`browser_evaluate`). Everyone else
should use the [signed extension](installation.md#1-install-the-browser-extension), which installs
once and auto-updates.

Standard release Firefox does not persist unsigned temporary extensions across restarts without
weakening add-on signature settings. Keeping the signed `.xpi` installed permanently lets Firefox
fall back to it cleanly on restart while you temporarily swap in the
[developer build](installation.md#developer-build) via `about:debugging` whenever `browser_evaluate`
is needed.

## Which platforms are supported?

macOS, Linux, and [Windows](windows.md). OS-level trusted clicks work on macOS, Windows, and Linux
under X11.

## Why can't the agent open "Continue with Google"?

Firefox blocks `window.open` popups triggered by synthetic clicks. Have the agent ask you to click
the button, or use `browser_trusted_click` ([Sign-in popups](troubleshooting.md#sign-in-popups-oauthsso)).

## Is this `kitsune-mcp`?

No, that is an unrelated project. This package is
[`kitsune-browser-mcp`](https://pypi.org/project/kitsune-browser-mcp/) on PyPI and
`io.github.junyeong-nero/kitsune` in the MCP Registry.
