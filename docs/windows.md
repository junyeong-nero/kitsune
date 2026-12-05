# Windows

Kitsune runs natively on Windows with the same extension, MCP server, tools and tab
handoff as on macOS and Linux. Install it as in [Installation](installation.md), with the
differences below.

## The data directory is private

The bridge keeps its token, log and lock files in `KITSUNE_HOME` (default
`%USERPROFILE%\.kitsune`). Windows does not honor the POSIX `0700` mode, so the bridge sets
an access list instead: only your account, SYSTEM and Administrators can open the directory
and the token file.

It replaces the directory's access list only when the bridge creates the directory or finds it
empty. If `KITSUNE_HOME` points at a folder that already holds other files, that folder keeps its
permissions, the bridge prints a warning, and only the token file is made private. Point
`KITSUNE_HOME` at a new or empty directory to keep the log and state private too.

The bridge's listeners bind only to `127.0.0.1` and refuse to share their ports with another
program.

## OS clicks check the window at the point

`browser_trusted_click` moves your real pointer and clicks the desktop, so before it clicks, the
bridge checks the top-level window at that point (`WindowFromPoint`). It must belong to a browser
process (`firefox`, `zen` or `librewolf`; set `KITSUNE_BROWSER_PROCESS`, comma separated, for
another) and have the tab's window bounds. Otherwise the call returns `browser_not_at_point` and
nothing is clicked: another app's window, the desktop, another browser window or a browser menu
covering the page, a minimized window, or a headless browser, which has no window on screen. With
`focus=True`, a browser that did not come to the front is refused the same way
(`state.reason: "not_frontmost"`). See
[`browser_trusted_click`](api-reference.md#browser_trusted_clickselector-x0-y0-coordinate_spaceviewport-focusfalse-tab_idnone-firstfalse-restore_pointertrue-buttonleft-click_count1-modifiersnone-hold_ms0)
for the details.

## OS keyboard input

`browser_trusted_type` and `browser_trusted_press_key` type with `SendInput` (#718): text as
Unicode characters, whatever the keyboard layout, and named keys and chords as virtual-key codes.
They click the field first, as a trusted click does, and send each key only while the tab's own
window is the foreground window and the field has the page's focus; otherwise they stop with
`keyboard_focus_lost`. Windows' focus-stealing rules may stop the bridge from bringing the
browser to the front, and the call then returns `browser_not_at_point` without typing, so leave
the browser in front while they run.

- `Meta` is the Windows key, so chords with it are refused (`key_denied`), as are `Alt+Tab`,
  `Shift+Alt+Tab`, `Alt+Escape`, `Control+Escape`, `Alt+Space` and `Control+Shift+Escape`. Use
  `Control+V`, `Control+A` and the other `Control` chords for editing; `clear` selects all with
  `Control+A`.
- A browser run as administrator ignores keys from a bridge that is not (UIPI). When `SendInput`
  inserts fewer events than asked, the call returns `keyboard_input_blocked`; Windows may also
  drop them without saying so, so check the field.

## Limitations

- **OS-level drag**: `browser_trusted_drag` is macOS only and returns `unsupported_platform` on
  Windows.

## Verifying a checkout

Contributors can run the Windows bridge checks from a checkout. Importing the bridge creates its
data directory, so point `KITSUNE_HOME` at a disposable one:

```powershell
$env:KITSUNE_HOME = Join-Path $env:TEMP ('kitsune-tests-' + [guid]::NewGuid())
$env:KITSUNE_TOKEN = 'synthetic-test-token-not-a-real-secret'
uv run --frozen python -m unittest discover -s tests -p test_windows_lifecycle.py -v
uv run --frozen python -m unittest discover -s tests -p test_bridge_lifecycle.py -q
uv run --frozen python -m unittest discover -s tests -p test_bridge_security.py -q
uv run --frozen python -m unittest discover -s tests -p test_bridge_websocket.py -q
node tests/tab_handoff_races.cjs
```

They cover lock contention, PIDs that stay readable while locked, restart after a crash,
refusing to stop an unrelated or recycled PID, the private access lists, signal cleanup,
non-Unicode parent output, independent homes and port takeover. The `Bridge platforms` workflow
runs them on Windows and Linux with Python 3.12 and 3.14.

The real extension's approve, decline, take-back and reconnect journeys run against a disposable
browser profile:

```powershell
$env:KITSUNE_E2E_BROWSER = 'C:\Program Files\Mozilla Firefox\firefox.exe'
uv run --frozen python -m unittest discover -s tests -p test_real_browser_handoff.py -k test_popup_approval -k test_popup_decline -k test_take_back -k test_session_end -k test_client_disconnect -k test_a_bridge_reconnect -k test_an_extension_reload -k test_a_grant_to_one_client -v
```

OS clicks and keys need a visible browser and use the real pointer and keyboard, so their suites
are opt-in twice. Run them while nobody uses the machine:

```powershell
$env:KITSUNE_E2E_TRUSTED_INPUT = '1'
uv run --frozen python -m unittest discover -s tests -p test_real_browser_trusted_click.py -v
uv run --frozen python -m unittest discover -s tests -p test_real_browser_trusted_keys.py -v
uv run --frozen python -m unittest discover -s tests -p test_real_browser_terminal_sign_in.py -k RealBrowserTerminalSignInTrustedTests -v
```

The first clicks a page in a restored and in a maximized window, and checks that a click is refused
under another app's window and in a headless browser. The second types into a field that clears
synthetic input, pastes with `Control+V`, and checks that typing stops when the page moves the
focus or another window comes to the front. The third signs in on a page that clears a filled
value. The workflow's `trusted-input` job runs them in the hosted runner's desktop session (one
1024×768 display at 100% scale). Other display scales and several monitors are not covered there.
