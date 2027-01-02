# Python API

The `kitsune` package lets you drive your open Firefox-based browser directly from Python through
the same extension and local bridge used by the MCP server. It exposes every capability—including
`storage` and `history`—under the same [shared-browser rules](api-reference.md#shared-browser).

```bash
pip install kitsune-browser      # or: uv add kitsune-browser
```

Make sure the Kitsune browser extension is [installed](installation.md), and keep `kitsune-browser`
on the same version as your MCP clients since they share one bridge.

```python
import kitsune

browser = kitsune.connect()                              # starts the bridge if needed
tab = browser.new_tab("https://news.ycombinator.com")    # opens in the background
for link in tab.query(".titleline > a", fields=["text", "href"], limit=3):
    print(link["text"], link["href"])
tab.close()
```

## Connecting

`kitsune.connect()` starts the shared bridge if none is running, waits for the extension to connect,
and returns a `Browser` instance (or raises `ConnectionFailed`).

| Argument | Default | Effect |
| --- | --- | --- |
| `user_tabs` | `"read-only"` | `"writable"` allows writing your tabs without handoff ([Protecting your tabs](your-tabs.md#protecting-your-tabs)) |
| `confirm` | `None` | Callback deciding held actions; see [Ask-before-act](#ask-before-act) |
| `replace_bridge` | `False` | Replace a running bridge from another build (drops existing clients' state) |

`KITSUNE_HTTP_PORT`, `KITSUNE_TOKEN`, and `KITSUNE_HOME` select the bridge
([Configuration](configuration.md)). Connecting to a bridge from another build raises
`ConnectionFailed` (`bridge_version_mismatch`).

If your application already manages a `BridgeClient`, wrap it via `Browser(existing_client)` to
preserve its identity and permissions. `Browser` is a thin API wrapper, not a sandbox.

## Python scripting through MCP

`browser_run_python(code, timeout=30)` is part of the [default tool surface](tools.md#default-tools).

!!! warning "Local Python—not a sandbox"
    `browser_run_python` runs standard local Python with full host file, environment, subprocess,
    and network access. Approvals and tab protection govern the supplied browser API, not arbitrary
    Python code. Set `KITSUNE_SCRIPTING=0` for clients you do not trust with local code execution.

```python
for target, value in {"#name": "Ada", "#note": "Please review."}.items():
    tab.fill(target, value)
result = tab.snapshot()
```

### Runtime environment and tabs

- **Pre-bound objects:** `browser` is wired into the current MCP session (**do not** call `kitsune.connect()`), and `tab` points to the MCP-selected tab (or your active tab if none is selected). `time`, `re`, and `json` are preloaded; import any other module normally.
- **Tab management:** Scripts handle tab operations directly—`browser.tabs()` returns tab dicts (wrap with `browser.tab(t["id"])`), `browser.new_tab(url)` opens a background tab, `browser.tab(id)` works on any tab without switching your view, and `tab.close()` closes it. Scripts do not change the MCP tab selection.
- **Fresh state per run:** Every call runs with fresh local variables and a temporary working directory (browser tabs persist). Top-level `await` is not supported.
- **Introspection:** In `browser_run_python`, `help(tab.query)`, `help(tab.drag)` and `help(tab.screenshot)` show a signature and short examples. Use `help(tab.query, full=True)` for the complete method documentation. Other objects retain normal Python help. Invalid arguments raise `TypeError` with the signature included. A `NameError` hints to re-fetch tabs via `browser.tab(id)`.

### Returning values and screenshots

- **Output channels:** Return data via `print(...)` or by assigning a JSON-serializable `result`. Intermediate reads are not sent to the model.
- **Returning images:** Assign PNG or JPEG bytes to `result` to send an image directly to the model:

    ```python
    result = browser.tab(tab_id).screenshot(preview=True)
    ```

    `preview=True` downscales captures over ~950,000 base64 characters to JPEG (matching `browser_take_screenshot`), avoiding oversized client payloads. If you only need one control or panel, use `result = tab.screenshot(target="#editor", preview=True)` instead of sending the whole viewport. A crop omits changes outside it.

    Each call still captures fresh bytes and returns `bytes`. By default, returning the same image twice sends it twice. To opt in to omitting consecutive identical previews in `browser_run_python`, pass `omit_unchanged=True` (requires `preview=True`) or set `KITSUNE_OMIT_UNCHANGED_PREVIEWS=1` ([Configuration](configuration.md)). When opted in, a consecutive capture with identical bytes for the same MCP session, tab, document, crop, scale, format, and dimensions omits the image attachment and sets `preview_unchanged: true` with a reminder to read `tab.snapshot()`. A return to an earlier state (`A → B → A`), a small visual change, a new document/reload, a different tab or client, a changed crop/scale, `preview=False`, or `omit_unchanged=False` still sends the image. Identical pixels do not mean the DOM or refs are unchanged; read `tab.snapshot()` to check the controls. See [Screenshot preview costs](benchmark.md#screenshot-preview-costs-802) for measured payload and estimated token tradeoffs.

- **Automatic last-action snapshot:** If a script prints nothing and leaves `result` unassigned (`result = None` counts as assigned), Kitsune automatically returns the post-action snapshot of its last successful action (`click`, `double_click`, `drag`, `type`, `fill`, `select_option`, `check`, `press`, `hover`, `navigate`, or a navigating `submit_form`):
  `{"last_action": "/api/click", "snapshot": "…", "snapshot_delta": true}` along with its [post-action metadata](api-reference.md#post-action-snapshots). Nothing is auto-returned after reads, waits, non-navigating submits, pending navigations, or `KITSUNE_POST_ACTION_SNAPSHOT=full`.
- **Keeping output bounded:** Filter long pages in Python before returning:

    ```python
    links = tab.query("nav a[href]", fields=["text", "href"], limit=200)
    matches = [l for l in links if "delivery" in l.get("text", "").casefold()]
    result = {"matches": matches[:5], "more": len(matches) > 5}
    ```

    Output exceeding the 16,000-byte cap is truncated rather than failed (`ok: true`, `truncated: true`, `dropped_bytes`). `print()` output gets priority up to 16,000 bytes, and `result` receives whatever space remains. Never treat missing items in truncated output as absent from the page—run a smaller read-only query instead.

### Execution limits

| Limit | Value |
| --- | --- |
| Code size | 64,000 bytes |
| Combined `output` + `result` | 16,000 bytes (UTF-8) |
| Browser API calls | 100 per script |
| Timeout | 30 s default, 120 s max (worker killed 2 s past deadline) |

- Check remaining budget with `browser.calls_left` and `browser.seconds_left`.
- **Checkpoint writes.** `timeout` above 120 s is rejected before execution. In a long script, budget
  for both the write and a state check. Print a short checkpoint **after** each verified change. For
  example, on a list that removes an item after archiving it, with stable item IDs:

    ```python
    for item in (17, 23, 35):
        if browser.calls_left < 3 or browser.seconds_left < 6:
            break
        selector = f'#item-{item}'
        if not tab.query(selector):
            break  # already absent or no longer on this page; inspect before continuing
        tab.click(selector + ' button.archive')
        if tab.query(selector):
            break  # effect not yet verified
        print('removed from view:', item)
    ```

    After a write or batch hits the operation limit or deadline, `progress.last_ok` identifies the last
    successful browser reply and `progress.unknown` an in-flight call, each by zero-based operation
    index, route and tab ID when known (`null` if absent). A reply can be a read and does not prove
    the site saved a change. Re-read authoritative state before continuing; never replay the whole loop.

- **What a limit keeps:** everything the script printed, and its `result` variable as it is when the script stops. A `result` that is not JSON, such as a set, is dropped without a word. Other variables are not returned: a list that is only printed after the loop is lost with the loop. So in a loop, print as you go, or set `result` to the collection before the loop and fill it in place. Three stops keep what was printed and not `result`:
    - a browser call made after the limit, in `finally` or after catching `ScriptLimit`: that call stops the script;
    - a script still sleeping or computing 2 s after its deadline, which reaches no browser call and is stopped there;
    - a stop that is not a limit: a failed action or a Python error. Print what would be costly to read again.
- **Bounded batches:** A loop that checks its budget stops itself before a limit, ends `ok`, and says where the next script goes on:

    ```python
    listing = "https://example.com/listings"
    start = 0                              # the next script starts at the "next" this one returned
    tab.navigate(listing)                  # the loop leaves the listing, so every script returns to it
    urls = [row["href"] for row in tab.query("a.listing", ["href"], limit=200)]
    rows = []
    result = {"next": start, "of": len(urls), "rows": rows}   # set first: kept if a limit comes anyway
    for url in urls[start:]:
        if browser.calls_left < 2 or browser.seconds_left < 5 or len(json.dumps(result)) > 12000:
            break                          # a page costs two calls, and a reply holds 16,000 bytes
        tab.navigate(url)
        rows.append(tab.text()[:300])
        result["next"] += 1
    ```

    The two opening calls leave 98 of a script's 100, so one script reads 49 pages, and a slow site reaches the 30 s default deadline sooner: pass `timeout` (up to 120) for a longer batch. `output` and `result` share 16,000 bytes, and a `result` over that is cut to the start of its JSON text: that is why the loop stops at 12,000 and `next` comes before `rows`. Going on by index takes a listing that keeps its order from one script to the next.

- Hitting the 101st call or the deadline raises `ScriptLimit` (`script_operation_limit` or `script_timeout`) without sending the call. Because `ScriptLimit` inherits from `BaseException`, `except Exception` / `except KitsuneError` won't swallow it, while `finally` and `except ScriptLimit` still run so you can print partial progress.
- An in-flight call interrupted by the deadline is marked `unknown` in `operations` (the bridge may still complete it—read the page before retrying writes).
- **The client's own deadline (#775):** `timeout` is the script's deadline. The MCP client has a request timeout of its own, which Kitsune cannot see: a client that waits 60 s returns only its own timeout error for a script that asked for 120 s, with no reply to read. Keep `timeout` below the client's request timeout, or raise the client's. A client that asks for progress is sent a notification every 10 s while a script runs, which keeps a client waiting that resets its timeout on progress. When the client gives up first:
    - **It cancels the call** (clients on the TypeScript SDK do): the script is stopped at once and nothing more is sent. The operation in flight is not recalled; it may still take effect. The next script's reply carries `previous_script`, once: `{"code": "client_cancelled", "operations": [...], "output": "...", "seconds_ago": 4, "hint": "..."}`. `operations` lists every call that script had sent; a call that is not listed was never sent. The one in flight is `unknown` until the bridge has answered it, and stays `unknown` when the wait for that answer timed out; a call that was waiting for the user's approval of its tool is `failed`, since it was not sent again. `output` is the last 2,000 characters it printed. When several scripts were cancelled since the last reply, `previous_script` is the last of them and its `earlier` lists the others, oldest first.
    - **It only stops waiting** (clients on the Python SDK do): the script runs to its end, writes included, and its reply is dropped. Kitsune cannot tell that this happened, so no reply says so unasked.
    - **Either way, do not run the script again.** In a new script, `browser.last_script` is the reply of the script that ended last (or the cancelled one's record), with `seconds_ago`; `None` when there was none. While a script the client stopped waiting for is still running, it is `{"code": "script_running", ...}`: wait, at most that script's `timeout`, and read it in another script. A script that was still running when a later one started comes first once it has ended, so the scripts run while waiting do not take its place. `browser.last_script` is as it was when the script started. Read it, then the page, and run only what is left.

### Errors, approvals, and side-channel reports

- **Catchable read/wait errors:** Failed `text`, `snapshot`, `find`, `query`, `forms`, `info`, and `wait_for` (except `js=`) calls raise `TimedOut` or `KitsuneError` (both preloaded), which scripts may catch to keep going.
- **Fatal stops:** Any other failed API call—and any policy/approval refusal (`needs_user`, read-only tab, `paused_by_user`), reads included—terminates the script immediately (uncatchable). Printed output up to the failure is returned; earlier writes remain applied, so inspect the page and run only the remaining steps.
    - Tools requiring [extension approval](your-tabs.md#tools-that-need-your-approval) pause the script mid-run without consuming timeout budget.
    - Other approval holds stop with `failed_operation.recovery_tool` for `browser_recover(action="tool")`.
    - Script errors and uncaught read/wait failures before any write, batch, or unknown dispatch note that nothing was written so a fixed script can safely rerun; hints automatically reference Python methods (`tab.snapshot()`, `tab.wait_for(...)`), and so does a `stale_ref` error's text (`stale ref, call tab.snapshot() again`).
- **Missing or ambiguous action targets:** An action whose target matches nothing (`not_found`) or several elements (`ambiguous_target`) sends nothing, but it is an action, so it stops the script even inside `try`/`except`; the stop's `hint` says so. For a target that may be missing, check it first with a catchable wait; for `ambiguous_target`, verify a candidate ref or narrow the selector (a CSS `wait_for(target=...)` checks existence only, not uniqueness):

    ```python
    rows = []
    while True:
        rows += tab.query("tr", ["text"])
        try:
            tab.wait_for(target='role=link[name="Next"]', timeout=500)
        except KitsuneError:   # TimedOut on the last page; ambiguous_target lists error.result["state"]["candidates"]
            break
        tab.click('role=link[name="Next"]')
    result = rows
    ```

    A target that is there is found in a few milliseconds; one that is not costs the timeout, once. Give the wait time to read the page: one too short to answer (`timeout=1`) times out even when the target is there. A `text=` or `role=` target resolves as the click does, so the wait raises `ambiguous_target` when several match; a CSS target checks the first match only, so count those with `tab.query(css)`.

- **Smart ref remapping:** When a navigation invalidates a `tab.snapshot()` ref on an agent's own tab, Kitsune automatically follows it if the new page has a unique matching link (same name & URL) or returns to the original URL with a unique matching input (`textbox`, `searchbox`, `combobox`, `spinbutton` with same name, tag, `type`, `name`, `id`), reporting `remapped: {from, to, role, name}`. All other stale refs fail with `stale_ref`. A ref whose element the page rendered again without navigating (`element_removed`) is never followed; when exactly one element with its role and name is where it was, the failure's `state.same_element` and `hint` name that element's ref ([Ref lifetime](api-reference.md#ref-lifetime)).
- **When a toolbar re-renders:** If the page warns that it is still rendering, wait for the expected content (for example, `tab.wait_for(content=True)` while the toolbar is marked busy), then take `tab.snapshot()`. A wait is not a guarantee that the page will stop changing. On `stale_ref`, inspect a fresh snapshot in a new script. Treat `state.same_element` as a candidate, not proof: even a unique “New” button in the same place could now create a folder instead of a file. Check the page, surrounding controls and intended action before explicitly choosing the current ref. If unsure, stop. Do not replay earlier writes.
- **Automatic side-channel fields:** Regardless of what the script prints, the response surfaces recent `dialogs` (plus `dialog_hint` for auto-dismissed confirm/prompt dialogs—call `tab.handle_dialogs(accept=True)` and retry), started `downloads` ([details](api-reference.md#downloads-an-action-starts)), and blocked-domain `navigation_warnings` ([Navigation domains](security.md#navigation-domains))—up to 5 each, tagged with their `operation` index.
- **Operation trace:** `operations` records `{route, status, tab_id}` per call (plus `remapped` and `method: "GET"` when applicable). Above 10 operations it compacts into `{count, by_route, tab_id, notable, last}`. By default (`KITSUNE_COMPACT_OPERATIONS=1`), successful scripts with 2–10 ordinary POST operations on one tab return `{"status":"ok","tab_id":7,"routes":["/api/fill","/api/click"]}` (order and duplicates preserved); set `KITSUNE_COMPACT_OPERATIONS=0` to keep individual per-operation records. Errors, remaps, dialog entries, mixed tabs, GETs and recovery records always keep their original format.

[Setup](installation.md#agent-skill) installs the `kitsune-browser` agent skill
([source](https://github.com/junyeong-nero/kitsune/blob/main/src/kitsune/skill/SKILL.md)), a compact
workflow guide clients load when browser tasks start.

### Site helpers

Site helpers let scripts reuse Python functions saved for specific websites.

!!! warning "Off by default—explicit approval required"
    Set `KITSUNE_HELPERS=1` in your MCP client environment to enable helpers. Because helpers run as
    local Python whose source is not shown in the invoking script, **every helper file (and its
    optional notes file) must be approved in the toolbar popup** before loading—and re-approved
    whenever either file changes by even one byte. Always read the files on disk before approving.

#### Layout and usage

Save one module per domain under `~/.kitsune/helpers/` (`$KITSUNE_HOME/helpers/`—create the directory
yourself):

```text
~/.kitsune/helpers/example.com.py   # accessed as helpers.example_com
~/.kitsune/helpers/example.com.md   # optional notes
```

Write ordinary functions that accept `tab` or `browser`:

```python
# ~/.kitsune/helpers/example.com.py
def search(tab, query):
    """Search the shop and return result titles."""
    tab.fill("input[name=q]", query)
    tab.press("Enter")
    tab.wait_for(target=".results")
    return [r["text"] for r in tab.query(".results h2", fields=["text"])]
```

Call them from any `browser_run_python` script (dots and hyphens become underscores):

```python
result = helpers.example_com.search(tab, "green tea")
```

- **Live reload & discovery:** `helpers.<name>` loads from disk on first access per script. Use `help(helpers.example_com)` to inspect functions and `print(helpers)` to list available helpers.
- **Domain matching:** Matches the tab's hostname (ignoring leading `www.`) or its nearest parent domain (`docs.example.com` → `example.com.py`) on `http`/`https` tabs.
- **Session hint:** The first script result in a session touching a tab with an approved helper adds a one-line `helpers` summary naming its functions, notes file, and modification date:
  `"helpers": "example.com (search; notes example.com.md; modified 2026-12-01) -> help(helpers.example_com)"`.
  *(The tool schema does not advertise helpers—ask your agent to save a helper once it figures out a site.)*

??? note "Approval mechanics and error details"
    - **Approval card:** Triggered in the toolbar popup when a script requests a helper or works on its domain. Shows domain, path, size, last-modified time, whether notes exist, and **Approve** / **Decline** (read the file at the listed path before approving).
    - **Storage & limits:** Decisions are stored in extension storage (not `~/.kitsune/`). Files over 1,000,000 bytes are rejected (`too_large`). Deleting a file prevents loading; click **Decline** in the popup to dismiss its card. All loads (`loadHelper`) and decisions (`helperApproval`) are recorded with file SHA-256 in the [audit log](api-reference.md#audit-log).
    - **Errors:** Unapproved helpers raise `HelperNotApproved` (subclass of `AttributeError` and `KitsuneError`) with `error.state["decision"]` in `pending`, `declined`, `too_large`, or `unchecked`. Missing helpers raise `AttributeError`; broken imports raise `ImportError`.
    - **Not a sandbox:** Approval stops a well-behaved agent from blindly running unreviewed code via Kitsune's hint, but local Python scripts can still `exec` files directly. Treat helpers as starting points—sites change.

## Tabs

### `Browser` tab methods

| Method | Returns |
| --- | --- |
| `tabs()` | `list[dict]` with `id`, `url`, `title`, `active`, `windowId`, `index`, `owned` |
| `new_tab(url="about:blank", wait=True, timeout=15000)` | `Tab` for a new background tab (raises `TimedOut` with `error.result["tabId"]` if DOM isn't parsed in time) |
| `tab(tab_id)` | `Tab` for an existing tab |
| `active_tab()` | The tab currently in view (`ambiguous_target` if multiple windows are open) |

### `Tab` lifecycle methods

| Method | Action |
| --- | --- |
| `close(force=False)` | Close an agent-owned tab (`force=True` bypasses `beforeunload`) |
| `show()` | Switch browser view to this tab |
| `wake()` | Reload a discarded tab |
| `duplicate()` | Open a background copy |
| `pin()`, `mute()`, `zoom()`, `set_zoom(factor)` | Manage tab state |
| `move(window_id=None, index=-1)`, `detach()`, `resize_window(width, height)` | Move or resize window/tab |
| `tag(name)` | Tag the tab (`browser.tags.tab(name)`, `.list()`, `.remove(name)`) |

Also available: `browser.windows` (`list()`, `create(url=None, incognito=False)`, `close(id)`,
`focus(id)`) and `browser.pool` (`create(size, url)`, `acquire()`, `release(tab)`).

## Reading

| `Tab` method | Returns |
| --- | --- |
| `text()` | Visible page text (up to 500,000 chars) |
| `snapshot(target=None, *, max_depth=None, text=False, compact=False)` | Accessibility-style tree with refs ([Snapshots](api-reference.md#browser_snapshottab_idnone-selectornone-refnone-max_depthnone-textfalse)) |
| `markdown(target=None)` | Page or subtree as Markdown (input/textarea targets return their exact value, a code editor its exact lines) |
| `editor(target, selection=False)` | A [code editor](#code-editors)'s lines as they are, with their numbers in the file and what the editor has not mounted. Optionally include the caret or selection. |
| `html(target)` | Element's `outerHTML` (pass `"html"` for the full page) |
| `query(selector, fields=None, *, limit=None)` | Extracted fields from matching elements (default 50 rows, max 500) |
| `find(query)` | Elements matching a plain-English description (e.g., `"login button"`), best first |
| `forms()` | Form fields with labels and values |
| `links(internal_only=False)` | Page links |
| `info()` | URL, title, `readyState`, dimensions, scroll position, recent dialogs. The tab's id is `tab.id`, not a key here |
| `screenshot(path=None, target=None, full_page=False, format="png", preview=False)` | Image bytes (optionally saved to `path`; `preview=True` downscales for models) |
| `evaluate(function, target=None)` | JSON result of a JS function *(developer build only; use `window.wrappedJSObject` for page globals)* |
| `dom(target=None, max_depth=None)` | Interactive elements as nested dicts |
| `images()`, `iframes()`, `meta()`, `structured_data()`, `readability()` | Media, frames, metadata, JSON-LD/Open Graph, main article |

**Reading details and caps:**

- **Redaction & truncation warnings:** Sensitive values are automatically redacted ([Sensitive-field redaction](api-reference.md#sensitive-field-redaction)). Reads clipped by bridge limits emit a `UserWarning`—pass a narrower `target` (or use `snapshot(target, text=True)` / `query()` instead of `text()`).
- **Higher script caps:** Because script reads aren't sent directly to the model, `text()` allows up to 500,000 characters (vs. 20,000 for the direct tool), and `query(..., fields=["value"])` / `forms()` return full values up to 100,000 characters so scripts can read-modify-write fields cleanly. Values still clipped end in `…`, set `valueClipped: True`, and warn.
- **Short refs for display:** `print(tab.snapshot("main", compact=True))` prints `e12 button "Save"` instead of `- button "Save" [ref=e12]`. Use `tab.click("e12")` as usual. This changes only the returned Python string, not the underlying page read, truncation limits or action snapshots. Leave it off when parsing `[ref=…]`.
- **`snapshot()` live regions:** Even with `text=False`, `<output>` and `role="status"` / `"alert"` / `"log"` elements include their text (`status "…"`).
- **`query()` fields & warnings:** Built-in fields are `text` (400 chars), `html` (inner markup), `href` and `src` (always resolved to absolute URLs), `value`, `alt`, `id`, `name`, `bounds` (a list, `[x, y, width, height]`; `tab.bounds(target)` returns a dict), and `attrs`. A row has no `ref`: `tab.snapshot(target)` and `tab.find(text)` list refs. Any other field name is read as an HTML attribute; unknown fields with no matches emit a warning suggesting the right built-in field (e.g., `innerHTML` → `html`, `innerText`/`textContent` → `text`, `className` → `class`). `query()` also warns when results exceed the default 50 or hard 500 cap (not when an explicit `limit` truncates), or when a selector mistakes an ARIA role or snapshot annotation for a tag/attribute.

### Reading many form fields

For a stable section, query the fields together rather than making one call per name. Scope to the
active panel: CSS can also match hidden controls. Preserve duplicate names and distinguish missing,
redacted and empty values. Return only what the next decision needs, not the whole form.

```python
wanted = {'quantity': [], 'price': []}
rows = tab.query('#invoice .active input[name]', fields=['name', 'value'], limit=500)
for row in rows:
    if row.get('name') in wanted:
        wanted[row['name']].append(row)
result = wanted
```

If the read hits the 500-row cap or a field is clipped, narrow the scope before assuming coverage.
Re-read after a change; never combine observations from opposite sides of a write. The isolated
`test_real_browser_query_warnings.py` dense form case compares grouped and individual results and
reports selector-only and end-to-end timing. It does not measure model tokens.

### Selector contract by method

| Method | CSS | Ref (`e12`) | [Playwright-style](api-reference.md#target-selectors) | Matching rule |
| --- | --- | --- | --- | --- |
| Actions (`click`, `fill`, …) | Yes | Yes | Yes | Strict: refuses ambiguous matches |
| `snapshot(target)` | Yes | Yes | Yes | First match |
| `query(selector)` | Yes | No | No | Current document only; for an action's `css >> nth=2`, index the rows: `tab.query(css, limit=500)[2]` (a query lists 50 rows unless told, and at most 500) |
| `wait_for(target=)` | Yes | Yes | Yes | CSS/refs: first visible match; Playwright-style: strict unless `first=True` |

`tab.find(query)` does not take `text`/`regex` arguments like `browser_find`. Filter a scoped read
in Python instead:

```python
import re
lines = tab.snapshot("main", text=True).splitlines()
result = [line for line in lines if re.search(r"원|USD", line)][:10]
```

### Code editors

A code editor such as CodeMirror keeps each line of a file in its own element, so its text has a
shape that the other reads lose: `tab.query(".cm-line", ["text"])` trims each line's indentation,
and the page's Markdown collapses its spaces. `tab.editor(target)` reads an editor with
preformatted text as its lines, each as it is. The target is the editable element (CodeMirror's
`.cm-content`), a part of it, or an element that holds it (`.cm-editor`):

```python
part = tab.editor(".cm-content")
# {"lines": ["import os", "def area(w, h):", "    return w * h"], "numbers": [1, 41, 42],
#  "partial": True, "above": 0, "below": 77, "estimated": False}
```

`tab.markdown(target)` reads an editor as it reads any element, as Markdown: a rich-text editor's
headings, links and lists are what that is for. A `query` whose rows are an editor's lines warns
when the `text` field trimmed their indentation or the editor holds only part of its file.

**The page may hold only part of the file.** An editor of a long file mounts the lines in view and
leaves empty space for the rest; CodeMirror also keeps the line with the cursor, so a read is
often line 1 and then the lines in view. `partial` is then `True`, and `numbers[i]` is the number
of `lines[i]` in the file, from 1, with a jump where lines are left out. `above` and `below`
count the lines before the first and after the last. The numbers come from the height of the
space the editor leaves.

**`estimated` says when not to trust the numbers:**

- the editor wraps long lines, so the height of that space is not a count of lines;
- the editor shows something in place of text: a folded block, or the middle of a very long line.
  Such a stand-in is not read as text and the result counts them in `replaced`. Unfold before
  reading;
- the editor is not displayed, and nothing can be measured (`numbers` is `None`).

**Check `part.get("truncated")` too.** If the bridge cuts a read at 80,000 UTF-16 code units,
`tab.editor` warns and adds `truncated: True`. Even with `partial: False`, the last returned line
may be cut and `numbers` may describe more lines than came back. Discard that read.

**Finding the caret without editing.** `tab.editor('.cm-content', selection=True)['selection']`
reads the focused editor's DOM selection during the same line scan. The result is `None` when the
selection is outside the host, folded, not measurable, truncated or unsupported by the extension.
Masked editors remain unreadable. No focus change, keystroke or clipboard access is needed.

For example, `{'anchor': {'line': 2, 'column': 4}, 'focus': {'line': 1, 'column': 2},
'collapsed': False, 'estimated': False}` is a backwards selection. Lines start at 1; columns count
UTF-16 units from 0, not screen columns (an emoji may take two units). A caret has `collapsed=True`.
Positions in a partially mounted file are marked `estimated=True`; do not use estimates to edit blindly.

**Collecting a numbered file.** For a single window, use `tab.editor` alone. To try to read a
whole file in `browser_run_python`, scroll the editor's own container by less than its height so
successive windows overlap. A scroll does not wait for the editor to mount new lines. Poll for
new *numbers*, not new text or a different last line: even the last line can hold the cursor.

```python
editor, scroller = ".cm-content", ".cm-scroller"
result = {"complete": False, "stop": "budget", "gaps": None, "lines": {}}

def room(calls):
    return browser.calls_left >= calls and browser.seconds_left >= 2

def collect():
    if not room(3):                         # bounds, scroll, read
        return "budget"
    step = max(1, int(tab.bounds(scroller)["height"] * 0.9))
    direction, total, unchanged = "top", None, 0
    while room(2):
        moved = tab.scroll(direction, step, target=scroller)["scrolled_by"]
        if direction == "down" and not moved:
            return "no progress"
        found = result["lines"]
        for _ in range(5 if direction == "top" else 2):
            if not room(1):
                return "budget"
            if moved:
                time.sleep(0.3)
            part = tab.editor(editor)
            if part.get("truncated"):
                return "truncated"
            if part["estimated"] or part["numbers"] is None:
                return "estimated"
            window = dict(zip(part["numbers"], part["lines"]))
            if not window:
                continue
            end = max(window) + part["below"]
            if direction == "top" and moved and end > 1 and not {1, 2} <= window.keys():
                continue                    # line 1 alone may just be the cursor
            if (total is not None and end != total) or any(
                found[n] != window[n] for n in found.keys() & window.keys()
            ):
                return "changed"
            if window.keys() - found.keys():
                break
        else:
            # CodeMirror can scroll through several screens of already mounted lines.
            unchanged += 1
            if direction == "top" or unchanged >= 5:
                return "no progress"
            continue

        unchanged = 0
        total = end
        lines = found | window
        edges = [0, *sorted(lines), total + 1]
        gaps = [[a + 1, b - 1] for a, b in zip(edges, edges[1:]) if b > a + 1]
        if len(json.dumps([gaps, lines])) > 14000:
            return "output budget"
        result.update(lines=lines, gaps=gaps)
        if not gaps:
            return "covered"
        direction = "down"
    return "budget"

result["stop"] = collect()
result["complete"] = result["stop"] == "covered"
```

`gaps` lists the inclusive ranges missing from the accepted reads, including the tail, or is
`None` before the first accepted read. For example, lines 1 and 41–42 with `below: 0` still leave
`[[2, 40]]`. `stop` says why the scan ended. The scan stops after five consecutive downward scrolls
without new lines or when scrolling stops moving. A hidden tab can throttle rendering long enough
for the scan to miss a range or stall. It checks the call and time budgets even on retries
and leaves space in the 16,000-byte reply ([Execution limits](#execution-limits)).

When `complete` is true, `"\n".join(result["lines"][n] for n in sorted(result["lines"]))` gives
the collected text **inside the script** (JSON turns number keys into strings). This means
coverage, not a consistent snapshot. A change in line count or conflicting text at a shared
number stops the scan, but an edit outside the overlap can go unnoticed. **Do not use this scan as
proof that replacing the file is safe.** For missing or uncertain text, use the app's raw view
or download instead. `tab.editor` raises `ValueError` for sensitive text and for an editor that
draws its lines outside an editable element (Monaco).

## Inspecting

| `Tab` method | Returns |
| --- | --- |
| `bounds(target)` | Element bounding box, viewport/page sizes, `inView` |
| `computed_style(target, properties=None)` | Computed CSS properties |
| `explain_selector(selector)` | Match count, sample matches, and suggestions |
| `full_page_metrics()` | Document size, viewport, scroll, device pixel ratio |
| `highlight(target)`, `clear_highlight()` | Visually outline an element |
| `watch_console(enabled=True)`, `console_logs(since=None, level=None)` | Console output |
| `network.start()`, `.requests(since=0)`, `.stop()`, `.clear()`, `.resources()` | Resource-timing network entries (no headers or bodies) |

Request interception: `browser.intercept` (`add(patterns, effect="block")`, `rules()`, `log()`,
`clear()`).

## Acting

Targets accept a ref, CSS selector, or [Playwright-style selector](api-reference.md#target-selectors).
Write actions require a unique match (`ambiguous_target` otherwise; pass `first=True` to pick the
first). `click` and `hover` treat duplicate links pointing to the same URL—or a single stronger
`text=` match—as unambiguous and report `matches` ([Strict selectors](api-reference.md#strict-selectors)).

| `Tab` method | Action |
| --- | --- |
| `navigate(url)`, `back()`, `forward()`, `reload(bypass_cache=False)` | Navigate (`url` may be relative, e.g. `"/deals/48"`; invalid URLs fail with `invalid_url`) |
| `click(target, button=None, modifiers=None, hold_ms=0)`, `double_click(target)` | Synthetic click (`hold_ms` for press-and-hold) |
| `hover(target, duration_ms=0, steps=None)` | Synthetic hover (`duration_ms`/`steps` for hover-intent menus) |
| `fill(target, value)` | Replace a field's value |
| `type(target, text, clear=False)` | Append to input/textarea, or insert at caret in contenteditable |
| `fill_form(fields)` | Fill multiple fields keyed by ref, selector, name, label, or placeholder |
| `press(key, target=None, modifiers=None, text=None, repeat=1)` | `tab.press("ArrowDown", repeat=20)` sends 1–100 presses in one request. Each press resolves the target or current focus again. On partial failure, check `error.result["pressed"]` and the page before continuing; do not replay the sequence. |
| `select_option(target, value, by_text=False)` | Select an `<option>` |
| `check(target, checked=True)`, `uncheck(target)` | Toggle checkbox/radio, including ARIA `checkbox`/`switch`/`radio` ([details](api-reference.md#post-apicheck)) |
| `scroll(direction="down", amount=500, target=None)` | Scroll page or element |
| `submit_form(target=None)` | Submit a form |
| `handle_dialogs(accept=True, prompt_text=None)` | Set policy for upcoming alert/confirm/prompt dialogs |
| `select_text(target)` | Select the text inside one small rendered element, e.g. `tab.select_text('article p:nth-of-type(2)')`. Unlike `highlight`, this sets the page selection. No clipboard access, text or snapshot in the reply. [Limits](api-reference.md#post-apiselect-text) |
| `focus(target)`, `blur(target=None)` | Move or clear focus |
| `drag(source, destination, from_offset=None, to_offset=None)` | HTML5 drag (or pointer events); `(dx, dy)` offsets are relative to each element’s top-left corner ([details](api-reference.md#post-apidrag)). For sortable lists and grids, verify the resulting order: a center drop can insert before or after the destination depending on the layout and handler. Use an explicit `to_offset` only when the intended insertion edge is known. |
| `insert(target, text, html=False, clear=False)` | Insert text/HTML at an editor caret |
| `upload_files(paths, target=None)`, `drop(target, paths=None, data=None)` | Upload files to an input, or simulate drag-and-drop |
| `trusted_click(target=None, …, restore_pointer=True, button="left", click_count=1, modifiers=None, hold_ms=0)` | Real OS-level click; moves your mouse cursor ([details](api-reference.md#browser_trusted_clickselector-x0-y0-coordinate_spaceviewport-focusfalse-tab_idnone-firstfalse-restore_pointertrue-buttonleft-click_count1-modifiersnone-hold_ms0)) |

**Action behavior notes:**

- **Dispatched ≠ succeeded:** `ok: True` only means the event was dispatched. Pass `expect={"text": "Saved"}` to verify the outcome (`outcome_not_observed` on mismatch; [Action outcomes](api-reference.md#action-outcomes)), and `wait=True` to wait until the target is actionable ([Actionability wait](api-reference.md#actionability-wait)).
- **Rich return values:** Actions include `opened_tabs`, `opened_popup` on clicks/hovers ([Opened popups](api-reference.md#opened-popups)), and a delta `snapshot` with refs ([Post-action snapshots](api-reference.md#post-action-snapshots))—avoid extra full `snapshot()` calls when the delta is enough. `scroll`, `fill_form`, `back`, `close` and `handle_dialogs` return no `snapshot`: a scroll does not wait for the page, so read what it brought into view with `wait_for` or a snapshot.
- **Rendering warnings:** If a `navigate`, `new_tab`, or click leaves the page still rendering (empty body, `Loading...`, or `aria-busy`), the result notes `rendering` and emits a one-time warning suggesting `wait_for(content=True)` on the next read (suppressed if you call `wait_for` first or the page finishes rendering before the read).

### Editing and focus

- `fill` replaces the entire value; `type` appends (or inserts at the caret in contenteditable). For caret-sensitive edits in native inputs, use `press` with a character.
- **CodeMirror 6:** The `.cm-content` editing host may hold only part of the document. `fill` (including `fill(target, "")`), `type` or `insert` with `clear=True`, and synthetic Select All [fail before editing](api-reference.md#post-apifill) with `not_editable` (`state.reason: codemirror_document`). Use a whole-document control the page provides instead of clearing and retyping.
- For a focused input, textarea or select, `blur()` reports `blur_observed` when it calls the field's blur method. In a background tab, focus can move without a blur event. Neither an observed event nor a changed field value proves the application saved it.
- A same-page `fill` delta can report `fill_focus: 'detached'` or `'not_focused'`. Re-check the intended control and its value before pressing Enter. `press(target=...)` resolves the target again and can focus its editable field; omitting it uses current focus. `effect` and `prevented` describe input handling, not a durable save. Verify the application's own confirmation or persisted state.

### Settling: read the result, wait for a condition, sleep last

An action does not return at dispatch. `click`, `double_click`, `hover`, `drag`, `press`, `type`,
`fill`, `select_option` and `check` wait for the page to settle, then return what changed in
`r["snapshot"]`:

- at least 400 ms after the action in a visible tab and 1.1 s in a hidden one, where Firefox slows
  page timers (in a visible tab a plain field write has no minimum, nor has a key the page handled
  once it has changed the page);
- then until the page has made no DOM change for 150 ms and the requests the action started are done;
- for at most 1.5 s, or 4 s while such requests are pending.

An action that loads another page, such as a click on a link, also waits for that page, for up to
10 s, and returns its full snapshot with `navigated`. `navigate` and a navigating `submit_form` wait
for the new document and return its snapshot; a `submit_form` the page handles itself settles like
a click. `scroll` and `fill_form` return at once, without a snapshot
([Post-action snapshots](api-reference.md#post-action-snapshots)).

So the page's first reaction needs no `time.sleep`: it is in the result. Settling does not mean
that the app has finished, though. Check the result, then wait for a condition for what comes later:

```python
r = tab.click("text=Place order")
if "Order placed" not in r.get("snapshot", ""):       # the first reaction is here already
    tab.wait_for(text="Order placed", timeout=10000)   # a later one: returns when it is there
```

`r.get`, since a result has no `snapshot` when the page could not be read (`snapshot_error`) or
the bridge runs with `KITSUNE_POST_ACTION_SNAPSHOT=0`, which also turns the settle wait off.

For pagination with a predictable marker **not already present**, verify it with the click instead of
sleeping after each page. For example, if `#current-page` identifies only the active page:

```python
for number in range(2, 6):
    tab.click('#next', expect={'selector': f'#current-page[data-page="{number}"]'})
    print(number, tab.text()[:100])
```

A missed expectation does not mean the click failed to dispatch. Inspect the current state before
continuing; a second Next may skip a page. Do not use text that also appears in a navigation link.
To measure this trade-off locally, run `KITSUNE_E2E_BROWSER=/path/to/firefox uv run python scripts/action_timing.py --pages 30`.
The fixture alternates a one-second post-click pause with `expect` on a unique marker, checks the page
sequence independently and reports median/p95 times. The first reaction and network request can overlap
settling. Quiet time is the age of the last mutation when settling ends, not an extra delay. Do not add
these values together.

- **Delayed rendering:** A confirmation after a slow request, a debounced search, a job the server
  finishes seconds later or a page that polls can change the page after the settle wait has ended.
  Wait for what you expect: `wait_for(text=...)`, `text_gone="Loading"`, `target=`, `url=` for a
  redirect, or `content=True` for a page that is still rendering. A wait returns as soon as its
  condition holds, so a generous `timeout` costs nothing on a quick page, and its `TimedOut` is
  catchable. `text` and `text_gone` match a substring of the whole page's text: `text_gone="Item 1"`
  does not hold while `Item 11` is shown.
- **Virtualized lists:** A long list or grid keeps only the rows near the view in the page, so
  `tab.text()` and `tab.query()` read those and no others. Scroll its container and read again
  until the rows differ, since a scroll does not wait and no wait condition says that the rows
  changed (a list may keep the row that left the view, and a row's text may be part of another's):

    ```python
    result = seen = []                     # set first: a limit keeps result
    rows = None
    while True:
        deadline = time.monotonic() + 8    # hidden tabs can delay a scroll event for several seconds
        while True:
            now = [row["text"] for row in tab.query("#list li", ["text"])]
            if now != rows or time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        if now == rows:
            print('Rows did not change; coverage incomplete. Inspect before scrolling further.')
            break
        rows = now
        seen += [row for row in rows if row not in seen]
        if not tab.scroll("down", 300, target="#list")["scrolled_by"]:
            break                          # the container did not move: the end of the list
    ```

    Scroll by about the container's height. Each poll costs a call. A slow or long list may reach the
    [execution limits](#execution-limits); keep the rows so far in `result` and verify the current
    window before continuing. Rows with the same text are kept once.

- **When a sleep is right:** When nothing on the page says that the work is done (an animation that
  has to finish, a debounce with no visible state, a site's rate limit), `time.sleep` is the tool.
  Keep it short and say why in a comment. A sleep after every action spends the script's deadline
  on waiting the actions have already done.

- **Timing actions from start to start.** A click waits for the UI before returning. If two actions should
  start a given interval apart, keep them in one script and subtract that wait. For example:

  ```python
  interval_s = 3.0
  due = time.monotonic() + interval_s
  tab.click('#start')
  time.sleep(max(0, due - time.monotonic()))
  tab.click('#stop')
  ```

  This is best effort, not a guarantee of page event timing. If the first call takes longer than the
  interval, the second runs without another delay. If a late action would be unsafe, stop instead.
  For a pause measured **after completion** use the full delay, not this pattern.

## Waiting

`tab.wait_for(...)` waits up to `timeout` ms (default `10000`) for one condition, raising `TimedOut`
(`code="timeout"`, `retryable=True`) if it expires:

| Condition | Resolves when |
| --- | --- |
| `target=` | First visible match (CSS/ref) or unambiguous match (Playwright-style, unless `first=True`). Tip: `tab.click(target, wait=True)` waits and clicks in one call. |
| `text=`, `text_gone=` | Visible text contains (or no longer contains) the literal string |
| `url=`, `title=` | URL or title matches a JS regular expression |
| `js=` | JS expression returns a non-empty value *(developer build only)* |
| `network_idle=True` | No new network resource for 500 ms |
| `content=True` | Page has real content (not empty, no standalone loading placeholder, no `aria-busy`) |

A wait needs one of these conditions: `tab.wait_for(timeout=10000)` alone raises `ValueError`. To
pause without a condition, use `time.sleep(seconds)`.

## Batches, parallel tabs, and workflows

| Method | Purpose |
| --- | --- |
| `browser.batch(commands, tab=None)` | Run [batch commands](api-reference.md#post-apibatch) in one request |
| `browser.parallel(sequences)` | Run one command sequence per tab concurrently |
| `browser.workflow(name, variables)` | Run a named workflow (`browser.workflows()` lists available ones) |
| `browser.retry(command, max_attempts=3)` | Retry retryable failures automatically |
| `browser.keep_alive(tabs)` / `stop_keep_alive()` | Prevent background tabs from unloading |
| `browser.broadcast(tabs, command)` | Run one command across multiple tabs |
| `browser.sync_barrier(tabs, predicate)` | Wait for a JS predicate across all given tabs |

Container calls return `results` and `progress` instead of raising on step failures. An incomplete
call returns `call` and `resume_token` for `browser.resume(...)`
([Checkpoint and resume](checkpoint-resume.md)).

!!! tip "Use `browser.parallel` instead of Python threads inside `browser_run_python`"
    Inside `browser_run_python`, browser API calls are serialized—spawning `threading.Thread`s across
    four tabs runs no faster than one tab. Use `browser.parallel` to drive multiple tabs concurrently
    (in local benchmarks, 12 one-second navigations dropped from 13 s with threads to 3.2 s with
    `browser.parallel`).

    - Run `help(browser.parallel)` for a multi-tab reading example.
    - Results are indexed by sequence and step: `r["results"][seq][step]` (unlike `browser.batch`'s `results[0]`).
    - Step failures populate `error` without stopping the sequence; upfront rejections (`tab_required`, `tab_owned`) raise immediately.
    - Shorthand step names `text`, `info`, `back`, and `forward` map to `pageText`, `pageInfo`, `goBack`, and `goForward`.

## Browser data

| Method | Accesses |
| --- | --- |
| `tab.local_storage`, `tab.session_storage` (`.get`, `.set`, `.remove`, `.clear`, `.items`) | Page storage |
| `browser.cookies` (`.get`, `.set`, `.remove`, `.clear`) | Browser cookies |
| `browser.clipboard.read()`, `.write(text)` | System clipboard |
| `browser.downloads.start(url, filename=None)`, `.list(query=None)`, `.cancel(id)` | Downloads |
| `browser.sessions.save(name, urls=None)`, `.load(name)`, `.list()`, `.delete(name)` | Saved cookies and `localStorage` on disk |
| `browser.clear_browsing_data(types, since=None)` | Clear data kinds (e.g., `["cache"]`; `types` is required) |
| `browser.history.search(query="", since=None, limit=20)`, `.visits(url)` | Browsing history, newest first |
| `browser.bookmarks.search(query="", limit=20)` | Bookmarks |

History and bookmarks require enabling **Allow history and bookmarks** in Kitsune's options;
otherwise they raise `permission_required` ([History and bookmarks](api-reference.md#history-and-bookmarks)).

## Errors

Failures raise `KitsuneError` with `code`, `retryable`, `hint`, `state`, and the raw `result`
([Action errors](api-reference.md#action-errors)). Branch on `code`. When `retryable` is `False`, a
write may already have taken effect—inspect the page before repeating it.

| Exception | Raised for |
| --- | --- |
| `ConfirmationRequired` | Action held for approval (`token`, `expires_in`, `message`, `detail`) |
| `ConnectionFailed` (`ConnectionError`) | [Connection errors](api-reference.md#connection-diagnosis), `bridge_disconnected`, `bridge_version_mismatch` |
| `TimedOut` (`TimeoutError`) | Timeouts and expired waits |
| `KitsuneError` | All other errors (`stale_ref`, `ambiguous_target`, `outcome_not_observed`, …) |

## Ask-before-act

With [ask-before-act](api-reference.md#ask-before-act) enabled, held actions raise
`ConfirmationRequired`. Either retry with `confirm=error.token` within `error.expires_in` seconds,
or pass a `confirm` callback to `connect()`:

```python
def ask(held):
    return input(f"{held} -- allow? [y/N] ").strip().lower() == "y"

browser = kitsune.connect(confirm=ask)
```

Writes to user tabs raise `user_tab_read_only` instead—confirmation tokens never override tab
permissions. While Kitsune is [paused](your-tabs.md#pause) in the toolbar popup, every browser call
raises `KitsuneError` (`paused_by_user`); `browser.status()` still answers with `paused: True`.

## Bridge administration

| `Browser` method | Returns |
| --- | --- |
| `status()`, `version()`, `health()` | Connection state, [diagnosis](api-reference.md#connection-diagnosis), and versions |
| `logs(limit=200)`, `audit(limit=100, since=None)` | Bridge log and [audit log](api-reference.md#audit-log) |
| `scheduler()` | Pending commands and active tab locks |
| `policy.get()`, `policy.set(allow=None, deny=None, readonly=None, ask=None, ...)` | Read or update bridge policy |
| `cache(action="status", seconds=None)`, `reload_extension()` | Manage read cache; reload the extension |

Call any raw [HTTP bridge route](api-reference.md#http-bridge-endpoints) via
`browser.request(route, body=None, timeout=15)`, e.g.
`browser.request("/api/full-page-metrics", {"tabId": tab.id})`.
