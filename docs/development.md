# Development

## Setup from a checkout

```bash
git clone https://github.com/junyeong-nero/kitsune ~/workspace/kitsune
cd ~/workspace/kitsune
uv sync
```

Register the checkout so the client runs your working tree:

```bash
claude mcp add --scope user kitsune -- uv run --directory ~/workspace/kitsune kitsune
```

In JSON or TOML configs, use `"command": "uv"` with
`["run", "--directory", "/Users/you/workspace/kitsune", "kitsune"]`. Load the extension from
`extension/manifest.json` (the developer build). For the signed variant:

```bash
uv run python scripts/build_extension.py signed   # then load build/extension-signed/manifest.json
```

### Chrome build (proof of concept)

The Chrome MV3 build (#589) connects to the bridge, reads tabs and takes screenshots; request
interception and Firefox-only APIs do not work yet.
It cannot cancel loads, so [navigation domains](security.md#navigation-domains) refuse only explicit
navigations there.

```bash
uv run python scripts/build_extension.py chrome   # then load build/extension-chrome unpacked
```

The bridge accepts it only from the extension IDs in `KITSUNE_CHROME_EXTENSION_IDS`
(comma-separated, [Configuration](configuration.md)): any Chrome extension could otherwise connect
and receive the browser commands. Copy the ID from `chrome://extensions` (an unpacked extension's
ID follows its directory), set the variable in the MCP client's environment, and run
`kitsune-bridge stop` so the next start picks it up.

The bridge serves one extension connection, and the newest replaces the older one. The replaced
extension, in Chrome or Firefox, stays disconnected until you reload it or restart the browser,
instead of taking the bridge back. Chrome restarting the extension's service worker on its own
does not reconnect it.

Screenshots (viewport, element, full page, and the inline previews) use Chrome's
`tabs.captureVisibleTab`, which captures only the tab shown in its window. Firefox's
`tabs.captureTab` captures any tab without showing it, and Kitsune never shows a tab to capture
it. So on Chrome, a capture of a tab that is not shown in its window, such as a tab the agent
opened with `new_tab`, fails with code `background_tab` (`retryable: false`, `state.windowId`).
Nothing is shown or captured, and a discarded tab is not reloaded for it. If the tab is the
agent's, move it into a window of its own (`browser_detach_tab`, or `tab.detach()` in a script),
where it is shown, and capture it there. A user's tab cannot be moved (`user_tab_read_only`), so
the user has to show it. The detached window opens unfocused; that capture was checked in
headless Chromium, not yet in a headed Chrome with the window behind another. Chrome also:

- allows two captures a second, so captures are spaced 600 ms apart (a full page of six
  viewports takes about 3 s);
- captures at the display's pixel ratio, so an element screenshot's `scale` above it is upscaled
  rather than rendered sharper.

To test the installed-package path, build both wheels and run from them:

```bash
uv build --all-packages
uvx --from dist/kitsune_browser_mcp-<version>-py3-none-any.whl \
    --with dist/kitsune_browser-<version>-py3-none-any.whl kitsune
```

## Tests

```bash
uv run python -m unittest discover -s tests -q
for test in tests/*.cjs; do node "$test"; done
```

Python tests cover the MCP tool surface, snapshots, waits and the bridge; the Node harnesses
cover content-script behavior. For an end-to-end check, follow [Try it](try-it.md) with the
extension loaded. Bug reports should include the browser version, `browser_status`'s `build`,
the tool calls and expected versus actual behavior, on a minimal page with secrets redacted.

### Tool definition budgets

Tool definitions are resent with every model request, so their size is tracked.
`uv run python scripts/tool_schema_size.py` reports each tool's compact JSON size, for the legacy
core tools and for the default code-first surface; a test fails until `--update` records changes in
`tests/tool_schema_sizes.json` and `tests/tool_schema_sizes_code_first.json`, and when totals or the
server instructions exceed the budgets in that script. Raise a budget only deliberately. On the
code-first surface, `browser_run_python`'s description is a signature sheet (#691): a caveat goes in
the method's docstring (`help(tab.x)`) and, when the runtime can detect the mistake, in the error
it raises, rather than in the description.

Conventions the tests enforce:

- The `core` tools are Playwright MCP's, published verbatim from
  `src/kitsune/playwright_tools.json` (`tests/test_playwright_tools.py`).
- Kitsune-owned schemas omit pydantic `title`s and publish optional parameters as plain types
  without `null`/`""` defaults; calls are still validated by pydantic
  (`tests/test_tool_schema_titles.py`, `tests/test_tool_schema_optionals.py`).
- Parameters are documented in the schema (`Annotated[..., Field(description=...)]`), not in
  `Args:` blocks. A tool's first paragraph says what it does; the shared action contract (`ref`,
  `element`, `wait`, `expect`, `confirm_token`, `first`) is documented once on `browser_check`
  (`tests/test_tool_first_paragraph.py`).

### Real-browser suites

`tests/test_real_browser*.py` run against a real Firefox, Zen or LibreWolf and are skipped unless
`KITSUNE_E2E_BROWSER` names the binary:

```bash
KITSUNE_E2E_BROWSER=/Applications/Zen.app/Contents/MacOS/zen \
  uv run python -m unittest discover -s tests -p 'test_real_browser*.py' -v
```

Use `-p <file>` to run one suite. Each class starts a headless browser on a temporary profile with
its own bridge and fixture site on spare ports; your profiles and bridge are untouched. See
`tests/real_browser_harness.py` for adding a suite.

Set `KITSUNE_E2E_ARTIFACTS=/some/dir` to keep evidence from failures: each failing test writes a
directory with a `timeline.jsonl` (bridge requests, fixture requests and navigation events on one
clock), tails of `browser.log` and `bridge.log` (tokens redacted), `resources.json` and
`summary.json`.

### Sign-in demo

`uv run python scripts/sign_in_demo.py` serves a local shop on `http://127.0.0.1:8717` to try a
[terminal sign-in](api-reference.md#terminal-sign-in) on: a form that comes back with an error
after a wrong password, a single-page sign-in (ID, password, code) with framework-style fields,
the same with the code typed a digit a box, a page that asks for a verification code alone, and a
page that takes only trusted input. It prints its account when it starts and shows it on no
page. Ask an agent to open `/account` and tell you the last order, then type the account into
`kitsune login <code>`. `tests/test_real_browser_sign_in_demo.py` runs that against the same pages.

## Website

GitHub Pages serves the landing page (`landing/`) at
[junyeong-nero.github.io/kitsune](https://junyeong-nero.github.io/kitsune/) and these docs under
`/docs/`. A push to `main` that touches either deploys both (`.github/workflows/docs.yml`).

```bash
uv run --group docs mkdocs serve                        # docs only, live reload
uv run --only-group docs python scripts/build_site.py   # landing + docs + redirects in _site/
python -m http.server -d _site
```

The docs used to live at the site root, so `build_site.py` writes a redirect page at each old
path. The landing page's copy follows README.md; update both together.

## Releasing

See [Releasing](https://github.com/junyeong-nero/kitsune/blob/main/docs/releasing.md).

## Layout

```
extension/          WebExtension (manifest v2, Gecko)
packages/kitsune-browser-mcp/  The MCP server's PyPI package: pins kitsune-browser[mcp], adds the commands
src/kitsune/        The kitsune-browser package
  server.py         MCP server: registers the tools and publishes the default or legacy list
  tools.py          Kitsune's own agent tools; playwright_tools.py has the core group
  browser.py        Python API (kitsune.connect, Browser, Tab); errors.py has its exceptions
  bridge_client.py  Bridge requests and connection errors; starts the bridge on demand
  bridge.py         Bridge daemon (HTTP API + WebSocket)
  setup.py          `kitsune setup`: client registration and the agent skill (skill/SKILL.md)
  workflows/        Named workflows for browser_workflow
docs/               Documentation site (mkdocs.yml), served under /docs/
landing/            Landing page at the site root; scripts/build_site.py builds both
```

## Credits

Kitsune started as a fork of [ZenLink](https://github.com/JayQuan-McCleary/ZenLink) and
[ZenLink-MCP](https://github.com/JayQuan-McCleary/ZenLink-MCP) by Jay-Quan (MIT).

## License

MIT. See [LICENSE](https://github.com/junyeong-nero/kitsune/blob/main/LICENSE).
