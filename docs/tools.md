# Tools

Every MCP client can invoke every Kitsune tool—there are no capability groups to wire up.
Per-tool approvals are configured in the browser extension's options
([Your tabs and approvals](your-tabs.md)).

`KITSUNE_SCRIPTING` controls only which tools `tools/list` advertises:

| Setting | Advertised in `tools/list` | `surface` in `browser_status` |
| --- | --- | --- |
| **Default** (unset or `1`) | 2 [code-first tools](#default-tools), plus `browser_recover` once needed | `minimal` |
| **`KITSUNE_SCRIPTING=0`** | 27 [`core` tools](#core-tools) + 3 [gateway tools](#finding-tools-without-a-restart) | `legacy` |

!!! note "Startup validation"
    Any value for `KITSUNE_SCRIPTING` other than `0` or `1`—as well as the removed variables
    `KITSUNE_CAPS`, `KITSUNE_PUBLISH`, and `KITSUNE_MODE`—causes the server to refuse startup.
    Unlisted tool names remain directly callable (`tools/list` is for discovery, not authorization).

## Default tools

By default, Kitsune exposes a minimal **code-first** surface to keep per-turn token overhead low:

| Tool | Purpose |
| --- | --- |
| `browser_run_python` | Run Python to read pages, interact, wait, filter data, manage tabs, and capture screenshots |
| `browser_tabs` | Request a tab handoff (`action: "request"` with `tab_id`, `reason`, optional `confirm_token`) |
| `browser_recover` | Handle what scripts cannot do alone—loaded on demand (see below) |

### On-demand `browser_recover`

`browser_recover` consolidates three recovery actions under a single `action` parameter:

- **`resume`** (`call`, `resume_token`, optional `observed`, `wait`) — continue a stopped call ([`browser_resume`](api-reference.md#browser_resumecall-resume_token-observednone-wait120))
- **`ask`** (`reason`, `message`, optional `tab_id`) — ask the user for help ([`browser_ask_user`](api-reference.md#browser_ask_userreason-message-tab_idnone))
- **`tool`** (`name`, optional `arguments`) — inspect a tool's schema (omit `arguments`) or run one direct tool for approval/recovery (`browser_tools_call`)

To save tokens at session start, `browser_recover` is omitted from `tools/list` until a session
result actually needs it (a `needs_user` stop or page hint, a `resume_token`, or a hint naming
`browser_recover`, such as `dialog_open`). Once triggered, the server adds it to `tools/list` and
emits `notifications/tools/list_changed`. It is always callable even before being listed, and the
legacy tool names (`browser_resume`, `browser_ask_user`, `browser_tools_call`) remain callable directly.

Passing an argument belonging to a different `action` returns `invalid_argument` without sending anything.

### Working with `browser_run_python`

!!! warning "Not a sandbox"
    `browser_run_python` executes local Python with host file and network access.
    Require approval for it in extension options, or set `KITSUNE_SCRIPTING=0` for untrusted clients.
    See [Python scripting through MCP](python-api.md#python-scripting-through-mcp).

Scripts receive two pre-bound objects—`browser` and the currently selected `tab`:

```python
# Hover a menu and inspect what opened
result = tab.hover("#menu")["snapshot"]
```

- **Tabs & screenshots:** Because scripts manage tabs directly (`browser.tabs()`, `browser.new_tab(url)`, `browser.tab(id)`, `tab.close()`), `browser_tabs` only advertises `request` (handoff) and `browser_take_screenshot` is omitted from the default list. Return PNG/JPEG bytes in `result` to send an image to the model:

    ```python
    result = browser.tab(tab_id).screenshot(preview=True)
    ```

    `preview=True` downscales large captures just like `browser_take_screenshot`. *(Both `browser_tabs` and `browser_take_screenshot` still accept all full arguments if called directly.)*
- **Compact feedback:** Every action returns what changed under `snapshot`, and a script that prints nothing and sets no `result` automatically returns its last action's snapshot. Use `help(tab.hover)` to inspect any method signature, and wrap dict entries from `browser.tabs()` with `browser.tab(t["id"])`.
- **Automatic side-channel reports:** Script results also surface triggered `dialogs`, started `downloads`, blocked loads (`navigation_warnings` from [navigation domains](security.md#navigation-domains)), and approved [site helpers](python-api.md#site-helpers) once per site.
- **Approvals inside scripts:** User-tab protection and per-tool approvals apply inside scripts. Tools requiring extension approval pause mid-script. Other approval holds stop the script cleanly without replaying completed work and report `failed_operation.recovery_tool` to run via `browser_recover(action="tool")`. Scripts cannot pass `confirm_token`s and are never checkpointed.

### Python equivalents

| Direct tool | Python equivalent |
| --- | --- |
| `browser_tabs` (`list`, `new`, `select`, `close`) | `browser.tabs()`, `browser.new_tab(url)`, `browser.tab(id)`, `tab.close()` |
| `browser_take_screenshot` | `result = tab.screenshot(preview=True)` |
| `browser_close` | `tab.close()` |
| `browser_hover` | `tab.hover(target)` |
| `browser_drag` | `tab.drag(source, destination)` |
| `browser_drop` | `tab.drop(target, paths=..., data=...)` |
| `browser_file_upload` | `tab.upload_files(paths, target)` |
| `browser_handle_dialog` | `tab.handle_dialogs(accept, prompt_text)` |
| `browser_navigate_back` | `tab.back()` |
| `browser_resize` | `tab.resize_window(width, height)` |
| `browser_console_messages` | `tab.watch_console()`, then `tab.console_logs()` |
| `browser_network_requests` | `tab.network.resources()` |
| `browser_evaluate` | `tab.evaluate(function, target)` *(developer build only)* |

See the full [Python API](python-api.md) for all methods.

## Core tools

When `KITSUNE_SCRIPTING=0`, `tools/list` publishes Playwright MCP's 25 core tools verbatim (from
`src/kitsune/playwright_tools.json`) plus `browser_resume` and `browser_ask_user`. Existing
[Playwright MCP](https://github.com/microsoft/playwright-mcp) prompts work unchanged, returning
Kitsune's compact JSON.

### Differences from Playwright MCP

- **Current tab:** Actions run on the tab chosen by `browser_tabs` `new` or `select` (selecting never switches your view; read-only tabs report `read_only: true`). Without a current tab, reads use the active tab and writes return `no_current_tab` (listing this client's tabs in `state.ownTabs` after a server restart; see [No current tab](api-reference.md#no-current-tab)). A tab opened by an action (like `target=_blank`) becomes current (`current_tab`). `browser_close` closes the current tab, never the browser.
- **Targets:** Accepts snapshot refs (`e12`), CSS selectors, or supported Playwright selectors ([Target selectors](api-reference.md#target-selectors)). Writes require a single match (`ambiguous_target` otherwise). Refs remain valid while their DOM nodes stay attached.
- **Snapshots:** Inline snapshots cap at 12,000 characters (`truncated: true`). Repeated sibling items collapse to `… N more similar items`—snapshot the container ref to expand them, or search them with `browser_find`.
- **Sliders & keys:** `browser_fill_form` `type: "slider"` supports native and ARIA sliders; `browser_press_key` accepts an optional `repeat` (1–100).
- **Dialogs:** Without a dialog policy, agent tabs auto-dismiss dialogs while user tabs display them; actions report them in `dialogs`. `browser_handle_dialog` sets how upcoming dialogs are handled (an already-open dialog returns `dialog_open`).
- **Uploads, JS, console & network:** `browser_file_upload` fills the last-clicked (or only) file input. `browser_evaluate` requires the developer build and runs in the Firefox content script's isolated world rather than the page's main world—resolve relative URLs for `fetch()` to an absolute URL (e.g. `new URL('/path', location.href)`). Console capture begins on first call. Network requests come from Performance Resource Timing (no headers or bodies).
- **Screenshots:** PNG or JPEG (`scale` is ignored). Accepts an extra `tab_id` to capture another tab without selecting or showing it.
- **Unsupported tools:** `browser_emulate_media` and `browser_run_code_unsafe` return `not_supported`.
- **Relative filenames:** Resolved against `KITSUNE_OUTPUT_DIR`, else the client's first `file://` root, else the server working directory.
- **Approvals:** Core schemas omit `confirm_token`, but all tools accept it for non-elicitation clients ([Approving held actions](your-tabs.md#approving-held-actions)).

## Finding tools without a restart

On the legacy surface (`KITSUNE_SCRIPTING=0`), three gateway tools let agents discover and call
unlisted tools dynamically:

| Gateway tool | Purpose |
| --- | --- |
| `browser_tools_search(query, limit=5)` | Search unlisted tools and return their schemas (empty query lists all) |
| `browser_tools_call(name, arguments)` | Invoke any tool directly |
| `browser_tools_publish(names)` | Add tools or groups to this session's `tools/list` |

Gateway calls pass through the exact same validation, approvals, tab protection, and redaction as
direct calls, and record `via` in the audit log. *(Note: your MCP client's own permission prompt may
only display `browser_tools_call`, not the inner tool name.)*

MCP tool annotations (such as read-only or destructive) are client hints only; enforced rules live
in the bridge (`browser_set_policy` and [ask-before-act](api-reference.md#ask-before-act)).

## Tool list

All Kitsune-owned tools accept `tab_id` for background tabs and share the common action contract
(`ref`, `wait`, `expect`, `confirm_token`, `first`) documented under `browser_check`. See the
[API reference](api-reference.md) for parameter details.

| Group | Tools |
| --- | --- |
| `core` | `browser_ask_user`, `browser_click`, `browser_close`, `browser_console_messages`, `browser_drag`, `browser_drop`, `browser_emulate_media`, `browser_evaluate`, `browser_file_upload`, `browser_fill_form`, `browser_find`, `browser_handle_dialog`, `browser_hover`, `browser_navigate`, `browser_navigate_back`, `browser_network_request`, `browser_network_requests`, `browser_press_key`, `browser_resize`, `browser_resume`, `browser_run_code_unsafe`, `browser_select_option`, `browser_snapshot`, `browser_tabs`, `browser_take_screenshot`, `browser_type`, `browser_wait_for` |
| `browse` | `browser_blur`, `browser_check`, `browser_click_and_wait_navigation`, `browser_focus`, `browser_forward`, `browser_scroll`, `browser_submit_form`, `browser_trusted_click`, `browser_trusted_drag`, `browser_trusted_press_key`, `browser_trusted_type` |
| `read` | `browser_dom`, `browser_forms`, `browser_html`, `browser_iframes`, `browser_images`, `browser_links`, `browser_markdown`, `browser_meta`, `browser_page_info`, `browser_page_text`, `browser_query`, `browser_readability`, `browser_structured_data` |
| `inspect` | `browser_bounds`, `browser_computed_style`, `browser_explain_selector`, `browser_full_page_metrics`, `browser_highlight` |
| `tabs` | `browser_close_window`, `browser_create_window`, `browser_detach_tab`, `browser_duplicate_tab`, `browser_focus_window`, `browser_get_zoom`, `browser_keep_alive`, `browser_keep_alive_stop`, `browser_list_tags`, `browser_move_tab`, `browser_mute_tab`, `browser_pin_tab`, `browser_reload_tab`, `browser_resolve_tag`, `browser_set_zoom`, `browser_tag_tab`, `browser_untag_tab`, `browser_wake_tab`, `browser_windows` |
| `automation` | `browser_batch`, `browser_broadcast`, `browser_parallel`, `browser_pool_acquire`, `browser_pool_release`, `browser_retry`, `browser_scheduler`, `browser_sync_barrier`, `browser_tab_pool`, `browser_workflow`, `browser_workflows` |
| `network` | `browser_capture_network`, `browser_downloads`, `browser_intercept` |
| `storage` | `browser_clear_browsing_data`, `browser_clipboard`, `browser_cookies`, `browser_delete_session`, `browser_list_sessions`, `browser_load_session`, `browser_save_session`, `browser_storage` |
| `history` | `browser_bookmarks_search`, `browser_history_search`, `browser_history_visits` *(requires opt-in permission in extension options)* |
| `admin` | `browser_audit`, `browser_cache`, `browser_get_policy`, `browser_health`, `browser_logs`, `browser_reload_extension`, `browser_set_policy`, `browser_status` |
| gateway | `browser_tools_call`, `browser_tools_publish`, `browser_tools_search` *(legacy surface)* |
