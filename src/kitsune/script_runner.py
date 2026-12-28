"""Bounded lifecycle for trusted local Python, not a filesystem/network sandbox.

Only the supplied browser object's operations use the host's BridgeClient. Arbitrary
same-user Python can bypass it; enabling this tool grants local code execution.
"""
import asyncio
import base64
import hashlib
import json
import math
import os
import re
import signal
import sys
import tempfile
import threading
import time

import anyio

from . import site_helpers
from .errors import failed, keypress_result
from .script_worker import image_format
from .tool_approvals import ROUTE_TOOLS

CODE_LIMIT = 64000
OUTPUT_LIMIT = 16000  # UTF-8 bytes, shared by printed output and the selected result
OPERATION_LIMIT = 100
# The reply lists this many operations; a longer list is summarized, with the last few (#617).
OPERATIONS_LISTED = 10
OPERATIONS_LAST = 3
# The extension's dialog_hint names the direct tool; a script answers dialogs with its tab (#615).
DIALOG_HINT = ("Kitsune dismissed this dialog because no policy answers dialogs in an agent tab, so the action "
               "that opened it may not have taken effect. To accept it, call tab.handle_dialogs(accept=True) "
               "in a script, then repeat only that action.")
DIALOGS_LISTED = 5
# The script result lists the last this many downloads its actions started (#746).
DOWNLOADS_LISTED = 5
# A load the user's domain limits cancelled, reported as a reply's warning (#745). A read such as
# tab.text() returns only its value, so the script result lists them with their operation.
NAVIGATION_WARNINGS_LISTED = 5
# Replies whose dialogs are the tab's recent ones, not those the request opened.
DIALOG_LIST_ROUTES = frozenset({"/api/handle-dialog"})
# After the deadline a browser call raises ScriptLimit in the script; the worker is killed only
# this many seconds later, so a finally or except can still print what it collected (#618).
STOP_GRACE = 2.0
FRAME_LIMIT = 2 * 1024 * 1024  # internal browser replies, not model-visible output

# Routes that only read the page or wait on it (#568). None is a bridge WRITE_ACTIONS, agent-JavaScript
# or ask-before-act action, so a failed one changed nothing and the script gets its failure as the
# API's exception. Exact spellings only. Not here: /api/wait-for-result (wait_for(js=...)), which
# runs the script's JavaScript in the page, and reads that scroll it (element and full-page captures).
PAGE_READ_ROUTES = frozenset({
    "/api/find", "/api/forms", "/api/page-info", "/api/page-text", "/api/query", "/api/snapshot",
})
READ_ROUTES = PAGE_READ_ROUTES | {
    "/api/wait-for-element", "/api/wait-for-network-idle", "/api/wait-for-text", "/api/wait-for-title",
    "/api/wait-for-url",
}
# Refusals for the user's sake (approval, tab ownership, user activity, permissions, the popup's
# Pause): they stop a script on every route, so it cannot catch its way past one.
USER_STOP_CODES = frozenset({"needs_user", "confirmation_required", "user_tab", "user_tab_read_only", "user_active",
                             "permission_required", "host_permission_denied", "unsupported_target",
                             "paused_by_user"})
# A script the user's Pause stopped (#762): there is no page to inspect until they resume.
PAUSED_HINT = ("The user paused Kitsune: tell them and wait; do not retry or work around it. Earlier operations "
               "remain done; once they resume, run only the remaining work in a new script.")


def _kill_tree(pid):
    """Kill the worker and every process it started."""
    if os.name != "nt":
        try:
            os.killpg(pid, signal.SIGKILL)
        # macOS answers EPERM for a group left with only the exited, unreaped worker (#756); the
        # group is the worker's own (start_new_session), so no live member is left to kill.
        except (ProcessLookupError, PermissionError):
            pass
        return
    # Windows has no process groups: kill the worker's descendants, then the worker.
    import psutil

    try:
        worker = psutil.Process(pid)
        tree = [*worker.children(recursive=True), worker]
    except psutil.NoSuchProcess:
        return
    for member in tree:
        try:
            member.kill()
        except psutil.NoSuchProcess:
            pass


class _Stop(Exception):
    def __init__(self, code, message, **details):
        self.result = {"error": message, "code": code, **details}


def _read(route, body):
    # A find that loads more scrolls the page, which the extension checks as a write.
    return isinstance(route, str) and route in READ_ROUTES and not (
        route == "/api/find" and isinstance(body, dict) and (body.get("loadMore") or body.get("load_more")))


def _catchable(route, body, reply):
    """Whether a failed reply goes back to the script as its exception instead of stopping it (#568)."""
    if not _read(route, body):
        return False
    code = reply.get("code")
    if code in USER_STOP_CODES or "needs_user" in reply:
        return False
    # The bridge's policy refusals (read-only mode, URL allow and deny lists) have no code. Of the
    # failures without one, only an unmet wait (ok false, as Tab.wait_for reads it) is delivered.
    return bool(code) or reply.get("ok") is False


def _dismissed(dialog):
    """A confirm or prompt Kitsune dismissed for want of a policy: its action may not have happened."""
    return dialog.get("auto_dismissed") is True and dialog.get("type") != "alert"


def _limit_error(code):
    return (f"Script reached its {OPERATION_LIMIT} browser operations" if code == "script_operation_limit"
            else "Python execution reached its deadline")


# The extension words stale_ref hints for the direct tools (browser_snapshot, browser_tabs). The
# browser_run_python description no longer says which refs outlive a new document (#691), so a
# script's stale_ref says it where the mistake happens.
OTHER_DOCUMENT_REF_HINT = (
    "Refs die when an action loads a new document; only a link's ref is followed to the one same link with "
    "the same destination there, and a field's to the same field back at the same URL. Use a selector, or the "
    "new refs in the navigating action's r['snapshot'] or a new tab.snapshot().")


# The extension and the bridge word failure hints for the direct tools, which the code-first surface
# does not publish; a script's failures name the tab's methods and arguments (#573, #685). In order.
SCRIPT_HINT_FORMS = (
    # A target naming a tab (content.js tabTargetError).
    ("Use browser_tabs action=list, then action=select with an index from that list; then call browser_snapshot. "
     "Do not guess an index from this target. Python browser.tab(id) instead takes an actual ID from browser.tabs().",
     "Use browser.tab(id).snapshot() with an ID from browser.tabs(); do not guess one from this target."),
    ("browser_wait_for the element", "tab.wait_for(target=...)"),
    ("browser_wait_for", "tab.wait_for"),
    ("browser_snapshot", "tab.snapshot()"),
    ("first: true", "first=True"),
)


def _script_hint(reply):
    """A failed reply's hint in a script's terms, None when it has none."""
    state = reply.get("state")
    if reply.get("code") == "stale_ref" and isinstance(state, dict) and state.get("reason") == "other_document":
        return OTHER_DOCUMENT_REF_HINT
    hint = reply.get("hint")
    if not isinstance(hint, str):
        return "Take a new tab.snapshot() and use its refs." if reply.get("code") == "stale_ref" else None
    # The bridge's outcome_not_observed names the tab an action opened (#87).
    hint = re.sub(r"browser_snapshot tab_id=(\d+)", r"browser.tab(\1).snapshot()", hint)
    for direct, script in SCRIPT_HINT_FORMS:
        hint = hint.replace(direct, script)
    return hint


# A call outside READ_ROUTES that found no target, or several, stops the script even where the script
# catches (#776). Agents wrote try/except around a last page's Next link and lost the rows they had
# collected, so the stop names the read that a script can catch before the call.
TARGET_MISS_CODES = frozenset({"not_found", "ambiguous_target"})
TARGET_MISS_HINT = (
    "try/except cannot catch this failure: it stops the script. Where a target may be missing (a last page's "
    "Next link), check it first with a read, which a script can catch: try: tab.wait_for(target=..., "
    "timeout=500), then except KitsuneError: to go on without it. For a text= or role= target it also raises "
    "when several match. Earlier operations may have taken effect. Inspect the page; do not replay the whole "
    "script.")
# #841: ambiguous actions refused dispatch because several elements matched; a CSS wait checks existence, not uniqueness.
AMBIGUOUS_TARGET_HINT = (
    "try/except cannot catch this failure: it stops the script. Verify a candidate ref or use a narrower "
    "selector; a CSS tab.wait_for(target=...) checks existence, not uniqueness. Earlier operations may have "
    "taken effect. Inspect the page; do not replay the whole script.")

NOTHING_WRITTEN_HINT = "Nothing was written: every operation was a read or a navigation. Fix the script and run it again."
# #839: an uncaught catchable read failure with no prior write, batch, or unknown dispatch.
READ_FAILURE_HINT = (
    "Nothing was written. See failed_operation for details before correcting the script.")
READ_BUDGET_HINT = (
    "Check browser.calls_left and browser.seconds_left before each page (navigate + text costs 2 calls); "
    "print or set result as you go with short rows and the next index to resume.")
PARALLEL_HINT = (
    "For independent reads only, see help(browser.parallel). Start with 2 agent-owned tabs; "
    "keep writes and state-dependent steps serial.")
REPEATED_READ_HINT = (
    "Check browser.calls_left and browser.seconds_left; print bounded progress and next index as you go. "
    "For independent reads only, see help(browser.parallel); keep writes and state-dependent steps serial.")


def _write_progress(operations):
    """Expose only operation receipts, never arguments or the script's private variables."""
    progress = {"last_ok": None, "unknown": None}
    for index, entry in enumerate(operations):
        if entry["status"] in ("ok", "unknown"):
            key = "last_ok" if entry["status"] == "ok" else "unknown"
            progress[key] = {"index": index, "route": entry["route"]}
            if "tab_id" in entry:
                progress[key]["tab_id"] = entry["tab_id"]
    return progress


def _compact_operations(operations):
    """operations as the reply shows them (#617): a list up to OPERATIONS_LISTED, else a summary.

    A 100-call loop's list was 7,000 characters, three quarters of a failed reply. The summary
    keeps every entry that says something (a failure, an unknown outcome, a remap, another tab)
    and the last ones, each with its index, and counts the rest by route.
    """
    shown = [{key: value for key, value in entry.items() if (key, value) != ("method", "POST")}
             for entry in operations]
    if len(shown) <= OPERATIONS_LISTED:
        return shown
    tabs = [entry.get("tab_id") for entry in shown]
    usual_tab = max(tabs, key=tabs.count)

    def indexed(index):  # the entry, its tab_id left out when it is the summary's
        return {"index": index, **{key: value for key, value in shown[index].items()
                                   if key != "tab_id" or value != usual_tab}}

    notable = [index for index, entry in enumerate(shown)
               if entry["status"] != "ok" or "remapped" in entry or "dialog" in entry
               or entry.get("tab_id") != usual_tab]
    last = [index for index in range(len(shown) - OPERATIONS_LAST, len(shown)) if index not in notable]
    by_route = {}
    for entry in shown:
        by_route[entry["route"]] = by_route.get(entry["route"], 0) + 1
    return {"count": len(shown), "by_route": by_route, **({"tab_id": usual_tab} if usual_tab is not None else {}),
            **({"notable": [indexed(index) for index in notable[:OPERATIONS_LISTED]]} if notable else {}),
            **({"notable_more": len(notable) - OPERATIONS_LISTED} if len(notable) > OPERATIONS_LISTED else {}),
            "last": [indexed(index) for index in last]}


def _without_tokens(value):
    if isinstance(value, dict):
        return {key: _without_tokens(item) for key, item in value.items()
                if key not in ("confirmToken", "confirm_token", "resume_token")}
    if isinstance(value, list):
        return [_without_tokens(item) for item in value]
    return value


def _fit(result, available):
    """result as it fits in available UTF-8 bytes of JSON, and the UTF-8 bytes left out (#570).

    A result over the budget is cut as text: a string to its start, any other value to the start
    of its JSON text. None when no character fits; that counts as a byte or more left out, so an
    empty string that does not fit is marked too.
    """
    serialized = json.dumps(result, ensure_ascii=False)
    if result is None or len(serialized.encode("utf-8")) <= available:
        return result, 0
    text = result if isinstance(result, str) else serialized
    low, high = 0, min(len(text), max(0, available - 2))  # a character takes a byte or more, the quotes two
    while low < high:  # the longest start whose JSON string fits: escapes make it longer than its text
        middle = (low + high + 1) // 2
        if len(json.dumps(text[:middle], ensure_ascii=False).encode("utf-8")) <= available:
            low = middle
        else:
            high = middle - 1
    return text[:low] or None, max(1, len(text.encode("utf-8")) - len(text[:low].encode("utf-8")))


def _same_link(body, reply):
    """The same_element the extension says to follow for body's stale ref (#572), else None.

    The extension sets follow only on a script's own write to a tab this client owns, for the old
    ref of a link whose one same element in the tab's new document is a link with the same
    destination. The marker never reaches the script or the model.
    """
    state = reply.get("state") if isinstance(reply, dict) else None
    same = state.get("same_element") if isinstance(state, dict) else None
    if not isinstance(same, dict) or same.pop("follow", None) is not True:
        return None
    if reply.get("pressed"):
        return None  # Never replay a partially dispatched key sequence.
    if (reply.get("code") != "stale_ref" or state.get("reason") != "other_document" or not isinstance(body, dict)
            or body.get("ref") != state.get("ref") or not isinstance(same.get("ref"), str)):
        return None
    return same


SCREENSHOT_KINDS = {
    "/api/screenshot": "viewport",
    "/api/element-screenshot": "element",
    "/api/full-page-screenshot": "full_page",
}


def _capture_metadata(route, body, reply):
    """Host-observed scope and digest metadata for a screenshot reply (#802), else None."""
    kind = SCREENSHOT_KINDS.get(route)
    if kind is None or not isinstance(reply, dict):
        return None
    data_url = reply.get("dataUrl")
    if not isinstance(data_url, str) or ";base64," not in data_url:
        return None
    _, encoded = data_url.split(";base64,", 1)
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        return None
    req = body if isinstance(body, dict) else {}
    tab_id = reply.get("tabId")
    if type(tab_id) is not int:
        tab_id = None
    document = reply.get("document")
    if not isinstance(document, str) or not document:
        document = None
    bounds = reply.get("bounds") if isinstance(reply.get("bounds"), dict) else None
    if kind == "element":
        geometry = ((bounds.get("x"), bounds.get("y"), bounds.get("width"), bounds.get("height"),
                     reply.get("complete")) if bounds is not None else None)
        target = (req.get("selector"), req.get("ref"), req.get("element"))
        width, height = (bounds.get("width"), bounds.get("height")) if bounds is not None else (None, None)
    elif kind == "full_page":
        geometry = (reply.get("width"), reply.get("height"), reply.get("segments"), reply.get("truncated"))
        target = (None, None, None)
        width, height = reply.get("width"), reply.get("height")
    else:
        geometry = (reply.get("width"), reply.get("height"), reply.get("url"))
        target = (None, None, None)
        width, height = reply.get("width"), reply.get("height")
    raw_scale = reply.get("scale", req.get("scale", 1))
    scale = float(raw_scale) if isinstance(raw_scale, (int, float)) and not isinstance(raw_scale, bool) else raw_scale
    return {
        "route": route,
        "kind": kind,
        "tab_id": tab_id,
        "document": document,
        "target": target,
        "scale": scale,
        "requested_format": req.get("format", "png"),
        "geometry": geometry,
        "preview": req.get("imagePreview") is True,
        "digest": hashlib.sha256(raw).hexdigest(),
        "bytes": len(raw),
        "width": width,
        "height": height,
    }


def _image(image, captures=None):
    """The worker's image result, {format, data: base64}, once its data is the PNG or JPEG it says."""
    raw = b""
    try:
        raw = base64.b64decode(image["data"], validate=True)
        valid = image_format(raw) == image["format"]
    except (ValueError, TypeError, KeyError):  # binascii.Error is a ValueError
        valid = False
    if not valid:
        raise _Stop("script_protocol_error", "Invalid image result")
    omit_unchanged = image.get("omit_unchanged")
    if omit_unchanged is not None and not isinstance(omit_unchanged, bool):
        raise _Stop("script_protocol_error", "Invalid image result")
    capture_index = image.get("capture")
    if capture_index is not None and (type(capture_index) is not int or capture_index < 0):
        raise _Stop("script_protocol_error", "Invalid image result")
    out = {"format": image["format"], "data": image["data"]}
    if captures:
        digest = hashlib.sha256(raw).hexdigest()
        meta = None
        if capture_index is not None:
            candidate = captures.get(capture_index)
            if candidate is not None and candidate["digest"] == digest:
                meta = candidate
        else:
            meta = next((candidate for candidate in reversed(captures.values())
                         if candidate["digest"] == digest), None)
        if meta is not None:
            out["capture"] = meta
    if omit_unchanged is not None:
        out["omit_unchanged"] = omit_unchanged
    return out


async def run_python(code, client, *, timeout=30, tab_id=None, approve=None, rendering_tabs=None, helpers=None,
                     used_tabs=None, on_abandon=None, last_script=None):
    """Fresh variables and process; preserve the host client and report every API call.

    Timeout/cancellation stops future mediated calls, not a bridge command already sent.
    No failed call or script is retried. A failed API call stops even a catching script, except
    a refusal for the user's per-tool approval (#525, nothing was sent): approve(tool) asks the
    user, and on True the same request is sent again. The time the user takes does not count
    against timeout. The other exception is a failed read or wait (_catchable, #568): the worker
    raises it in the script, and when the script does not catch it the result is the stop's.
    Output and result over OUTPUT_LIMIT are cut, not failed (#570): the script runs to its end
    and the reply says truncated with the bytes left out. A stale link ref the extension says to
    follow (_same_link, nothing was sent either) is sent once more as a new request with the same
    element's ref, so every check runs on that element; the operation and its reply report
    remapped {from, to, role, name}. The call over OPERATION_LIMIT, or the first after the deadline,
    is not sent: the worker raises ScriptLimit for it (#618), and the next call stops the script.
    The worker is killed STOP_GRACE seconds after the deadline. An uncaught ScriptLimit ends with
    that limit's code and the script's result variable, when it had one. rendering_tabs are tabs
    whose page looked like it was still rendering after a direct navigate or new tab (#682): the
    script's first read of one checks the page and warns, as after its own tab.navigate. The
    worker takes them when the script starts, and the collection is emptied then. A script whose
    result is PNG or JPEG bytes (tab.screenshot(preview=True), #698) returns them under image, as
    {format, data: base64}, for the MCP server to send as image content; other bytes fail as before.
    helpers is the site helpers directory the script's helpers name loads from, None when they are
    off (#743). The worker asks the host for a helper (#764): the host reads the file and sends its
    bytes only when the user approved exactly them (site_helpers.approval), else the refusal, which
    raises in the script; uncaught, it is the script's result (code helper_not_approved, state).
    used_tabs, a set, gets the id of every tab an operation named or opened.
    When the call is cancelled (the MCP client gave up, #775) the worker is killed, so no further
    operation is sent, and on_abandon gets {operations, output}: the live list of what was sent
    and the output so far. The operation in flight is unknown there until the bridge answers it,
    which nothing waits for; its entry then becomes ok or failed. last_script is what the
    script's browser.last_script returns: what the session's script before this one came to.
    """
    if not isinstance(code, str) or not code.strip() or len(code.encode("utf-8")) > CODE_LIMIT:
        return {"error": f"code must be non-empty Python, at most {CODE_LIMIT} UTF-8 bytes",
                "code": "invalid_argument", "retryable": False}
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or not 0 < timeout <= 120:
        return {"error": "timeout must be positive and at most 120 seconds", "code": "invalid_argument", "retryable": False}

    output = bytearray()
    dropped = 0  # UTF-8 bytes of output and result over OUTPUT_LIMIT, left out of the reply
    operations = []
    captures = {}  # operation index -> host-observed screenshot metadata (#802)
    wrote = batched = False  # a batch may contain writes even when the script only intended reads (#669)
    unknown_dispatch = False  # an unknown GET route or unknown-outcome reply keeps conservative warnings (#839)
    blocked_write = False  # an unsent write rules out a read loop, but never counts as sent
    pages_read = set()  # hashes only: count distinct URLs without retaining or reporting them (#800)
    deadline = time.monotonic() + timeout
    delivered = None  # the failed reply the worker's last call got, until its next call
    limited = None  # the ScriptLimit code the worker was sent (#618)
    dialogs = []  # the dialogs the script's actions opened, each with its operation's index (#615)
    downloads = []  # the downloads the script's actions started, each with its operation's index (#746)
    blocked = []  # domain_not_allowed warnings of the script's replies, each with its operation's index (#745)
    name_error = False  # the script ended with an uncaught NameError (#668)
    refusals = {}  # domain -> the refusal of a site helper the script asked for (#764)
    refused = None  # the one of them the script ended with, uncaught
    abandoned = threading.Event()  # the call was cancelled: nobody reads a reply that comes now (#775)

    def request(entry, method, route, body, seconds):
        reply = client.request(method, route, start_bridge=False, timeout=seconds,
                               **({"json": body} if method == "POST" else {}))
        # The bridge's answer, that is: when the wait for it timed out the bridge may still run the
        # call, and it stays unknown, as it does for a script that is not cancelled.
        if abandoned.is_set() and entry["status"] == "unknown" and not (
                isinstance(reply, dict) and reply.get("code") == "timeout"):
            entry["status"] = "failed" if failed(reply) else "ok"
        return reply
    target_miss = None  # "not_found" or "ambiguous_target" when an uncatchable call stopped (#776, #841)
    uncaught_read = False  # an uncaught catchable read/wait failure ended the script (#839)

    def operation_failed(reply):
        if len(json.dumps(reply, ensure_ascii=False).encode("utf-8")) > OUTPUT_LIMIT:
            reply = {"error": str(reply.get("error", "Browser operation failed"))[:1000],
                     "code": str(reply.get("code", ""))[:100], "truncated": True}
        return _Stop("script_operation_failed", "A browser operation failed; the script was stopped",
                     failed_operation=reply)

    def append_output(text):
        # Nothing follows a cut, and a cut never splits a character.
        nonlocal dropped
        encoded = text.encode("utf-8")
        kept = b"" if dropped else encoded[:OUTPUT_LIMIT - len(output)].decode("utf-8", "ignore").encode("utf-8")
        output.extend(kept)
        dropped += len(encoded) - len(kept)

    with tempfile.TemporaryDirectory(prefix="kitsune-script-") as directory:
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "kitsune.script_worker", cwd=directory, start_new_session=True,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},  # frames are UTF-8, not the Windows code page
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=FRAME_LIMIT + 1)

        async def send(message):
            frame = json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n"
            if len(frame) > FRAME_LIMIT:
                if isinstance(message.get("reply"), dict) and "dataUrl" in message["reply"]:
                    # #698: browser_take_screenshot is not listed; its preview is a keyword away.
                    raise _Stop("script_response_limit", "Screenshot too large for a script; use "
                                "tab.screenshot(preview=True), which downscales it")
                raise _Stop("script_response_limit", "Browser response too large; read a smaller subset or use a direct tool")
            process.stdin.write(frame)
            await process.stdin.drain()

        async def stderr():
            while chunk := await process.stderr.read(4096):
                append_output(chunk.decode("utf-8", "replace"))

        async def events():
            nonlocal deadline, delivered, dropped, limited, name_error, refused, target_miss, uncaught_read
            nonlocal wrote, batched, blocked_write, unknown_dispatch
            navigated = {}
            await send({"code": code, "tab_id": tab_id, "calls_left": OPERATION_LIMIT,
                        "seconds_left": deadline - time.monotonic(), "rendering_tabs": sorted(rendering_tabs or ()),
                        "helpers": helpers, "last_script": last_script})
            if rendering_tabs:
                rendering_tabs.clear()
            while line := await process.stdout.readline():
                if len(line) > FRAME_LIMIT:
                    raise _Stop("script_output_limit", "Script message exceeded the output limit")
                message = json.loads(line)
                event = message["event"]
                if event == "output":
                    append_output(message["text"])
                elif event == "done":
                    if "error" in message and limited and message.get("limit") == limited:
                        kept = {}
                        if "image" in message:  # #698: an image result, as a script that ended returns it
                            kept["image"] = _image(message["image"], captures)
                        if "result" in message:
                            kept["result"], cut = _fit(message["result"], OUTPUT_LIMIT - len(output))
                            dropped += cut
                        raise _Stop(limited, _limit_error(limited), **kept)
                    if "error" in message:
                        if message.get("uncaught_reply") and delivered is not None:
                            uncaught_read = True
                            raise operation_failed(delivered)
                        refused = refusals.get(message.get("helper_refused"))
                        if refused is not None:
                            raise _Stop(refused["code"], refused["error"], state=refused["state"])
                        before = dropped
                        name_error = message.get("name_error") is True
                        append_output(message["error"])
                        # An exception the full output has no room for is said here, not lost (#570).
                        raise _Stop("script_error", "Python execution failed; see output" if dropped == before
                                    else "Python execution failed: " + message["error"][:1000])
                    if "image" in message:
                        return {"ok": True, "image": _image(message["image"], captures)}
                    result, cut = _fit(message.get("result"), OUTPUT_LIMIT - len(output))
                    dropped += cut
                    return {"ok": True, **({"result": result} if result is not None else {})}
                elif event == "call":
                    if limited or len(operations) >= OPERATION_LIMIT or time.monotonic() >= deadline:
                        route, body = message.get("route"), message.get("body")
                        if message.get("method") != "GET" and route != "/api/navigate" and not _read(route, body):
                            blocked_write = True
                        if limited:  # a call after its ScriptLimit
                            raise _Stop(limited, _limit_error(limited))
                        limited = "script_operation_limit" if len(operations) >= OPERATION_LIMIT else "script_timeout"
                        delivered = None
                        await send({"limit": limited, "error": _limit_error(limited)})
                        continue
                    method, route, body = message["method"], message["route"], message.get("body")
                    if (method not in ("GET", "POST") or not isinstance(route, str)
                            or not route.startswith("/api/") or len(route) > 256):
                        raise _Stop("script_protocol_error", "Invalid browser request")
                    if body is not None and not isinstance(body, dict):
                        raise _Stop("script_protocol_error", "Browser request body must be an object")
                    if _without_tokens(body) != body:
                        raise _Stop("script_approval_required", "Use a direct tool for user approval or continuation")
                    seconds = message.get("timeout", 15)
                    if not isinstance(seconds, (int, float)) or not math.isfinite(seconds) or seconds <= 0:
                        raise _Stop("script_protocol_error", "Invalid browser timeout")
                    entry = {"method": method, "route": route, "status": "unknown"}
                    if body is not None and type(body.get("tabId")) is int:
                        entry["tab_id"] = body["tabId"]
                    operations.append(entry)
                    if method == "GET" and route not in READ_ROUTES:
                        unknown_dispatch = True
                    if method != "GET" and route != "/api/navigate" and not _read(route, body):
                        if route == "/api/batch":
                            batched = True
                        else:
                            wrote = True
                    remapped = None
                    while True:
                        left = max(0.001, deadline - time.monotonic())
                        reply = await asyncio.to_thread(request, entry, method, route, body, min(seconds, left))
                        # The script's deadline, not the call's own timeout, ended the wait for it.
                        expired = (left < seconds and isinstance(reply, dict) and reply.get("code") == "timeout"
                                   and time.monotonic() >= deadline)
                        if route == "/api/keypress" and body and "repeat" in body:
                            reply = keypress_result(reply, body["repeat"])
                        same = _same_link(body, reply)
                        if same and remapped is None:
                            remapped = entry["remapped"] = {"from": body["ref"], "to": same["ref"],
                                                            "role": same.get("role"), "name": same.get("name")}
                            body = {**body, "ref": same["ref"]}
                            continue
                        state = reply.get("state") if isinstance(reply, dict) else None
                        if not (approve and isinstance(state, dict) and reply.get("code") == "needs_user"
                                and state.get("detail") == "tool_approval" and "decision" not in state):
                            break
                        asked = time.monotonic()
                        # #775: refused and not sent again until the user allows it, so a call
                        # cancelled while the user is asked is not one in flight.
                        entry["status"] = "failed"
                        allowed = await approve(state.get("tool"))
                        entry["status"] = "unknown"
                        deadline += time.monotonic() - asked
                        if allowed is not True:
                            reply = allowed if isinstance(allowed, dict) else reply
                            break
                    if expired:
                        # As before #618 this is the script's timeout and the call's outcome stays
                        # unknown: the bridge may still run it. The script gets ScriptLimit for it.
                        limited, delivered = "script_timeout", None
                        await send({"limit": limited, "error": _limit_error(limited)})
                        continue
                    entry["status"] = "failed" if failed(reply) else "ok"
                    if entry["status"] == "ok" and route in SCREENSHOT_KINDS:
                        if meta := _capture_metadata(route, body, reply):
                            captures[len(operations) - 1] = meta
                    if entry["status"] == "ok" and body and "tab_id" in entry:
                        tab = entry["tab_id"]
                        if route == "/api/navigate" and isinstance(body.get("url"), str):
                            navigated[tab] = hash(body["url"])
                        elif route in PAGE_READ_ROUTES and tab in navigated:
                            pages_read.add(navigated.pop(tab))
                    if used_tabs is not None:
                        opened = reply.get("tabId") if route == "/api/new-tab" and isinstance(reply, dict) else None
                        used_tabs.update(tab for tab in (entry.get("tab_id"), opened) if type(tab) is int)
                    reply = _without_tokens(reply)
                    if remapped and isinstance(reply, dict):
                        reply["remapped"] = remapped
                    if (isinstance(reply, dict) and isinstance(reply.get("dialogs"), list) and reply["dialogs"]
                            and method != "GET" and route not in READ_ROUTES and route not in DIALOG_LIST_ROUTES):
                        # #615: a dismissed confirm reads as a success unless the reply says so. Reads
                        # list the tab's recent dialogs, which an earlier action already reported.
                        shown = [d for d in reply["dialogs"] if isinstance(d, dict)]
                        entry["dialog"] = "dismissed" if any(_dismissed(d) for d in shown) else "shown"
                        dialogs.extend({"operation": len(operations) - 1, **d} for d in shown)
                        if "dialog_hint" in reply:
                            reply["dialog_hint"] = DIALOG_HINT
                    if isinstance(reply, dict) and isinstance(reply.get("downloads"), list):
                        downloads.extend({"operation": len(operations) - 1, **d}
                                         for d in reply["downloads"] if isinstance(d, dict))
                    if (isinstance(reply, dict) and isinstance(reply.get("warning"), dict)
                            and reply["warning"].get("code") == "domain_not_allowed"):
                        blocked.append({"operation": len(operations) - 1, **reply["warning"]})
                    if failed(reply) and not reply.get("pressed") and (hint := _script_hint(reply)) is not None:
                        reply["hint"] = hint
                    if failed(reply) and reply.get("code") == "stale_ref" and isinstance(reply.get("error"), str):
                        # #783: the extension's error names the direct tool beside a hint in the script's terms.
                        reply["error"] = reply["error"].replace("browser_snapshot", "tab.snapshot()")
                    if failed(reply) and (
                            reply.get("code") in ("unknown_outcome", "outcome_not_observed")
                            or (reply.get("code") == "timeout" and reply.get("retryable") is False)):
                        unknown_dispatch = True
                    delivered = reply if failed(reply) and _catchable(route, body, reply) else None
                    if failed(reply) and delivered is None:
                        if reply.get("code") == "needs_user":
                            if route in ROUTE_TOOLS:
                                reply["recovery_tool"] = ROUTE_TOOLS[route]
                            reply["hint"] = ('Use browser_recover(action="tool", name=recovery_tool) to inspect the '
                                             "direct tool, then execute only the held operation with arguments for "
                                             "approval/help. Earlier script operations remain done; never replay them.")
                        reply_code = reply.get("code")
                        target_miss = reply_code if reply_code in TARGET_MISS_CODES and not reply.get("pressed") else None
                        raise operation_failed(reply)
                    await send({"reply": reply, "seconds_left": max(0, deadline - time.monotonic())})
                elif event == "helper":
                    domain = message.get("domain")
                    if (helpers is None or not isinstance(domain, str)
                            or domain not in site_helpers.available(helpers)):
                        raise _Stop("script_protocol_error", "Invalid site helper request")
                    checked = await asyncio.to_thread(site_helpers.approval, helpers, domain, client, load=True)
                    if checked.get("code") == "paused_by_user":  # #762: not a refusal a script can catch
                        raise _Stop("paused_by_user", checked["error"], state=checked.get("state"))
                    if "source" in checked:
                        checked = {"source": base64.b64encode(checked["source"]).decode("ascii")}
                    else:
                        refusals[domain] = checked
                    await send({"helper": checked})
                else:
                    raise _Stop("script_protocol_error", "Unknown script message")
            raise _Stop("script_error", "Python exited without returning a result")

        async def expire():
            # The deadline moves while the user is asked to approve a tool.
            while (left := deadline + STOP_GRACE - time.monotonic()) > 0:
                await asyncio.sleep(left)
            raise asyncio.TimeoutError

        tasks = [asyncio.create_task(events()), asyncio.create_task(stderr())]
        watchdog = asyncio.create_task(expire())
        try:
            gathered = asyncio.gather(*tasks)
            done, _ = await asyncio.wait({gathered, watchdog}, return_when=asyncio.FIRST_COMPLETED)
            if gathered not in done:
                gathered.cancel()
                await asyncio.gather(gathered, return_exceptions=True)
                watchdog.result()
            result, _ = gathered.result()
        except asyncio.TimeoutError:
            result = {"error": "Python execution timed out", "code": "script_timeout"}
        except _Stop as stopped:
            result = stopped.result
        except (ValueError, KeyError, TypeError, OSError) as error:
            result = {"error": f"Script communication failed: {type(error).__name__}", "code": "script_protocol_error"}
        except asyncio.CancelledError:
            abandoned.set()
            if on_abandon is not None:
                on_abandon({"operations": operations, "output": output})
            raise
        finally:
            # Cancelled MCP calls also reach here. Kill the process group before draining its pipes.
            with anyio.CancelScope(shield=True):
                _kill_tree(process.pid)
                for task in (*tasks, watchdog):
                    task.cancel()
                await asyncio.gather(*tasks, watchdog, return_exceptions=True)
                await process.communicate()

    # The runner cannot tell if the next pages depend on prior ones. Teach checkpointing before the
    # first deadline, point to the parallel example for independent reads only, never schedule them,
    # and leave warnings and non-budget failures alone (#800, #816).
    suggest_parallel = not (wrote or batched or blocked_write or blocked or dialogs or downloads or dropped)
    if result.get("ok") and suggest_parallel and len(pages_read) >= 3:
        result["hint"] = REPEATED_READ_HINT
    if not result.get("ok"):
        # Only a needs_user stop is for browser_recover, which the server lists once a result names it (#698).
        stop = (result.get("failed_operation") or {}).get("code")
        held = stop == "needs_user"
        result.update(ok=False, retryable=False,
                      hint="Earlier operations may have taken effect. Inspect the page; do not replay the whole script. "
                           + ("Use browser_recover action=tool for direct approval/recovery, then a new script for "
                              "remaining work." if held else "Run the remaining work in a new script."))
        if "paused_by_user" in (stop, result.get("code")):
            result["hint"] = PAUSED_HINT
        elif target_miss == "ambiguous_target":
            result["hint"] = AMBIGUOUS_TARGET_HINT
        elif target_miss == "not_found":
            result["hint"] = TARGET_MISS_HINT
        elif (uncaught_read and not (wrote or batched or unknown_dispatch or dialogs or downloads)
              and not any(entry["status"] == "unknown" for entry in operations)):
            result["hint"] = READ_FAILURE_HINT
        elif result.get("code") in ("script_operation_limit", "script_timeout") and not wrote:
            prefix = ("Earlier batch steps may have taken effect; do not replay the whole script. " if batched else
                      "Nothing was written: every operation was a read or a navigation. ")
            result["hint"] = prefix + READ_BUDGET_HINT
            if suggest_parallel and any(entry["route"] in PAGE_READ_ROUTES for entry in operations):
                result["hint"] += " " + PARALLEL_HINT
        elif result.get("code") == "script_output_limit":
            result["hint"] = ("Output/result is incomplete. Earlier operations may have taken effect; do not replay "
                              "the whole script or completed writes. In a new read-only script, use "
                              "tab.snapshot(target=..., max_depth=..., text=True) or "
                              "tab.query(CSS, fields=[...], limit=...). Filter locally and return only needed "
                              "evidence. Disclose coverage/truncation: no match in a subset is not page-wide absence.")
        elif result.get("code") == "helper_not_approved":
            result["hint"] = refused["hint"] + (
                " Earlier operations may have taken effect. Inspect the page; do not replay the whole script."
                if wrote or batched else "")
        elif result.get("code") == "script_error" and name_error:
            # #668: most often a name an earlier script defined; each script starts with fresh variables.
            result["hint"] = ("Variables do not carry over between scripts. Get a tab again with browser.tab(id), "
                              "and define values again.")
            if wrote or batched:
                result["hint"] += " Earlier operations may have taken effect. Inspect the page; do not replay the whole script."
            elif operations:
                result["hint"] += " " + NOTHING_WRITTEN_HINT
        elif result.get("code") == "script_error" and not operations:
            # #668: no browser call was sent, so nothing on the page is left to inspect.
            result["hint"] = "No browser operation ran. Fix the script and run it again."
        elif result.get("code") == "script_error" and not (wrote or batched):
            # #680: reads and navigations only, so nothing on the page is left to inspect either.
            result["hint"] = NOTHING_WRITTEN_HINT
    if result.get("code") in ("script_operation_limit", "script_timeout") and (wrote or batched):
        result["progress"] = _write_progress(operations)
        if wrote:
            result["hint"] = ("Earlier operations may have taken effect; do not replay the whole script. "
                              "Check the page for the last change and any unknown operation before continuing. "
                              "An OK reply is not proof of a save. For each step reserve browser.calls_left and "
                              "browser.seconds_left for both the write and verification; print progress after verifying.")
    if blocked:
        result["navigation_warnings"] = blocked[-NAVIGATION_WARNINGS_LISTED:]
    if dialogs:
        result["dialogs"] = dialogs[-DIALOGS_LISTED:]
        if any(_dismissed(d) for d in dialogs):
            result["dialog_hint"] = DIALOG_HINT
    if downloads:
        result["downloads"] = downloads[-DOWNLOADS_LISTED:]
    if dropped:
        selected = result.pop("result", None)  # after the marker, which is read before the cut content
        result.update(truncated=True, dropped_bytes=dropped)
        if result["ok"]:
            result["hint"] = (f"Output/result was cut at {OUTPUT_LIMIT} UTF-8 bytes; dropped_bytes were left out "
                              "(a cut non-string result is the start of its JSON text). The script ran to its "
                              "end and operations shows what was done: do not replay it. No match in the shown "
                              "part is not page-wide absence. For the rest, in a new read-only script use "
                              "tab.snapshot(target=..., max_depth=..., text=True) or "
                              "tab.query(CSS, fields=[...], limit=...) and return only needed evidence.")
        if selected is not None:
            result["result"] = selected
    return {**result, "output": output.decode("utf-8", "ignore"), "operations": _compact_operations(operations)}
