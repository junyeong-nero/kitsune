---
name: kitsune-browser
description: Browse in the user's open Firefox-based browser (Firefox, Zen, LibreWolf) through the Kitsune MCP server (browser_run_python, browser_tabs, browser_recover). Use when a task reads or acts on web pages and the kitsune tools are available.
---

# Kitsune browser

Kitsune drives the browser the user already has open, while they keep using it. You are a guest:
work in your own background tabs, read any tab, and leave the user's view where it is.

- `browser_run_python` does the browsing: reads, actions, waits, tabs and screenshots.
- `browser_tabs` with `action: "request"` asks the user to hand over one of their tabs.
- `browser_recover` may only appear when a script stops. Call it when a hint names it.

Without `browser_run_python` (`KITSUNE_SCRIPTING=0`), use the listed tools instead of this guide.

## Scripts

`browser_run_python(code, timeout=30)` runs trusted local Python, not a sandbox. Use the supplied
`browser`, not `kitsune.connect()`. `tab` is the current tab, else the tab the user is viewing
(`None` with several windows). `time`, `re` and `json` are preloaded. Try `help(tab.query)`.

Each call starts with fresh variables; tabs persist. Keep tab ids and get a tab again with
`browser.tab(tab_id)`. Return data with `print(...)` or a JSON-compatible `result`: 16,000 bytes
in all. Filter in Python and return only what the next step needs. Output over the limit is cut
(`truncated: true`); a match missing from cut output is not missing from the page.

100 browser calls, 30 s by default (120 s max). For writes, reserve calls and time for verification
and print a checkpoint after each verified step. If stopped, inspect the page and `progress.unknown`
before continuing; never replay the loop. For reads, reserve the next page's cost (here 2 calls and 5 s).
Print small rows or update `result` as you go; other locals are lost. In your own tab:

```python
for i in range(start, len(urls)):  # start = 0; resume at the last printed index in the same list
    if browser.calls_left < 2 or browser.seconds_left < 5: break
    tab.navigate(urls[i])
    print(json.dumps([i + 1, tab.text()[:20]]))  # next index, sample
```

## Look, act, verify

**Look.** Inspect before choosing a target you don't know yet:

```python
result = tab.snapshot("main")          # tree with refs such as e12; text=True adds text lines
```

`tab.find("login button")` ranks elements by a description. `tab.query(css, fields=[...], limit=...)`
reads rows of fields. `tab.text()` and `tab.forms()` read text and form fields. On a long page,
read a known region or a bounded list first, then snapshot the section you found.

**Act.** Targets are refs (`e12`), CSS, or `text=` and `role=` selectors. A write needs exactly
one match, else `ambiguous_target`; `first=True` takes the first. `fill` replaces a value,
`type` appends. Other actions: `click`, `fill_form`, `select_option`, `check`, `press`, `hover`,
`scroll`, `navigate`, `back`. Of these, `scroll`, `fill_form` and `back` return no snapshot.

**Verify.** An action waits for the page's first reaction and returns what changed, with refs, in
`r['snapshot']`: read that before you sleep. `ok: True` only means the action was dispatched.

```python
r = tab.click("e15")     # with expect={"text": "Saved"}: outcome_not_observed when it doesn't show
if "Order placed" not in r.get("snapshot", ""):        # what comes later: wait for it, don't sleep
    tab.wait_for(text="Order placed", timeout=10000)   # raises TimedOut
```

A ref dies when the page loads another document. Use the refs in `navigate`'s `r['snapshot']`, or
take a new snapshot, after `stale_ref`.

## Group actions whose targets you know

Once you've seen every field, fill and submit in one script. Return what you need to decide next:

```python
tab.fill("e12", "Ada")
tab.fill("e13", "ada@example.com")
r = tab.click("e15")
result = r["snapshot"]
```

No print or `result` returns the last action's snapshot. Inspect unknown targets in a prior call.
Threads run serially. For independent reads on your own tabs, see `help(browser.parallel)`.

## Tabs

```python
t = browser.new_tab("https://example.com")   # opens in the background
tab_id = t.id
for info in browser.tabs():                   # dicts: id, url, title, active, owned, ...
    print(info["id"], info["title"])
page = browser.tab(tab_id)                    # any tab, without switching the user's view
result = page.screenshot(preview=True)        # bytes as result: the reply shows the image
page.close()                                  # closes a tab a client opened
```

`tab.show()` switches the user's view. Use it only when the user asks.

A result's `helpers` line names Python saved for that site: run `help(helpers.<name>)` before using
it and check what it returns. Save one (`~/.kitsune/helpers/<domain>.py`) only when the user asks;
it loads once helpers are on (`KITSUNE_HELPERS=1`) and the user approved the file in Kitsune's popup.
An action that started a download lists it in `downloads` (id, file name, state).

## The user's tabs

Every tab is readable. Writes, scrolling, hovering, focus, navigation, reload and close on the
user's tabs (and other clients') fail with `user_tab_read_only`. Then either:

- open your own tab with `browser.new_tab(url)`, or
- ask for the tab: `browser_tabs` with `action: "request"`, `tab_id` and a `reason`. The user
  answers in Kitsune's toolbar popup or the client's prompt, within 30 s. An approved tab takes
  DOM actions, not native mouse or keyboard input, and the user's view does not switch.

On your own tabs, the user's input pauses writes with a retryable `user_active`.

## When a script stops

A failed read or wait raises `KitsuneError` or `TimedOut`, which a script can catch. Any other
failed call stops the script, even if caught: `wait_for` a target that may be missing first. So
does a call that needs the user or that policy refuses. Printed output up to the stop is returned.

- Earlier writes stay applied. Observe the page and run only the remaining work; never replay
  the script. After a client error with no reply (an MCP timeout), read `browser.last_script`.
- Follow the error's `hint`. Branch on its `code`. `retryable: false` means a write may have
  taken effect: check the page before repeating it.
- An approval stop's `failed_operation.recovery_tool` names a tool: call `browser_recover` with
  `action: "tool"` and that `name`. Omit `arguments` to see its schema, then pass them.
- A result with `call` and `resume_token` continues with `browser_recover` `action: "resume"`.
- `paused_by_user`: the user paused Kitsune in its toolbar popup. Tell them and wait; don't retry.
- `domain_not_allowed`: the user limits which sites your tabs load. Don't reach the site another
  way; tell the user. A script's `navigation_warnings` lists loads stopped meanwhile.

## When the user is needed

Results carry a `needs_user` hint for a sign-in (`sign_in`), a CAPTCHA (`human_check`) or a
control that ignores synthetic clicks (`trusted_input`). Prefer the page's own controls. Else
call `browser_recover` with `action: "ask"`, a `reason` and a `message` addressed to the user
(and `tab_id`). For a sign-in or CAPTCHA, `action: "resume"` waits until it is gone.

## Signing in

Never ask for a password or a code in your reply. Ask with `reason: "sign_in"` on the tab that
shows the sign-in form. When the page has fields to fill, the result's `state.credential.code`
lets the user type their ID, password or verification code in a terminal on the browser's
machine, so it never passes through the chat:

```text
kitsune login <code>          # without an install: uvx kitsune-browser-mcp login <code>
```

Give the user that command. The ask, or `browser_recover` `action: "resume"` of its stop, returns
`via: "credentials"` once they finish; with `submitted: false` the fields are filled and you
press the page's sign-in button.
