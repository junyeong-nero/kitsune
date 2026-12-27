"""One trusted local Python invocation; browser requests go back to the MCP host.

This is not a sandbox. Code has ordinary local Python host access.
"""
import base64
import contextlib
import hashlib
import json as json_module
import re
import sys
import threading
import time
import traceback

from types import MethodType

from .browser import Browser, Tab
from .errors import KitsuneError, TimedOut, failed
from .site_helpers import HelperNotApproved, SiteHelpers

_INPUT = sys.stdin
_OUTPUT = sys.stdout
# How CPython starts the TypeError of a call whose arguments did not bind to the method's parameters.
_UNBOUND_CALL = re.compile(r"(Browser|Tab)\.([A-Za-z]\w*)\(\) ")
# Routes of the actions whose post-action snapshot (the extension's POST_SNAPSHOT_ACTIONS) is taken
# once the page settled: a delta of what the action changed, or the page it loaded. Reads and
# waits are not listed, though /api/snapshot replies have a snapshot key too. /api/submit-form
# waits for the page its submit loads (#586); its snapshot is returned only with navigated.
# Not listed either (#774): /api/scroll, /api/form-fill, /api/back, which return no snapshot.
SNAPSHOT_ACTION_ROUTES = frozenset({
    "/api/click", "/api/double-click", "/api/drag", "/api/type", "/api/fill", "/api/select-option",
    "/api/check", "/api/keypress", "/api/navigate", "/api/hover", "/api/submit-form"})
# The snapshot and the fields that say what it is: a delta or a full page, cut or whole.
_SNAPSHOT_FIELDS = ("snapshot", "snapshot_delta", "no_visible_change", "snapshot_truncated", "snapshot_hint",
                    "navigated")


# Routes whose replies carry screenshot dataUrl bytes (#802).
SCREENSHOT_ROUTES = frozenset({"/api/screenshot", "/api/element-screenshot", "/api/full-page-screenshot"})


# How a PNG and a JPEG start: a result of such bytes is returned to the model as an image (#698).
IMAGE_SIGNATURES = {"png": b"\x89PNG\r\n\x1a\n", "jpeg": b"\xff\xd8\xff"}


def image_format(data) -> str | None:
    """"png" or "jpeg" for bytes that start like one, else None."""
    if not isinstance(data, (bytes, bytearray)):
        return None
    return next((name for name, signature in IMAGE_SIGNATURES.items() if data.startswith(signature)), None)


# #698: a result that holds image bytes next to other values, which is not JSON.
BYTES_RESULT_HINT = ("To return an image, set result to the PNG or JPEG bytes alone: "
                     "result = tab.screenshot(preview=True).")


def _image_result(namespace, client=None) -> dict | None:
    """The script's result as {format, data: base64} when it is PNG or JPEG bytes, else None."""
    raw = namespace.get("result")
    image = image_format(raw)
    if not image:
        return None
    out = {"format": image, "data": base64.b64encode(raw).decode("ascii")}
    if client is not None and client._screenshots:
        digest = hashlib.sha256(raw).hexdigest()
        match = next(
            (shot for shot in reversed(client._screenshots)
             if shot["data"] is raw and shot["digest"] == digest),
            None,
        )
        if match is None:
            match = next(
                (shot for shot in reversed(client._screenshots) if shot["digest"] == digest),
                None,
            )
        if match is not None:
            out["capture"] = match["op_index"]
            if match["omit_unchanged"] is not None:
                out["omit_unchanged"] = match["omit_unchanged"]
    return out


# Threads of one script share the frame stream to the host (#634): a frame is written whole, and a
# call holds the stream until its reply arrives, so each thread reads its own reply. The host runs
# one call at a time; browser.parallel runs tabs concurrently.
_SEND_LOCK = threading.Lock()
_CALL_LOCK = threading.Lock()


def _send(message):
    with _SEND_LOCK:
        _OUTPUT.write(json_module.dumps(message, ensure_ascii=False) + "\n")
        _OUTPUT.flush()


class ScriptLimit(BaseException):
    """The script reached its call limit or deadline (#618); the call that raised it was not sent.

    Not an Exception, so `except Exception` and `except KitsuneError` let it through while
    `finally` and `except ScriptLimit` still run. code is script_operation_limit or script_timeout.
    Any further browser call stops the script.
    """

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class _Client:
    reply = None  # the last call's reply
    last = None  # (route, reply) of the script's last browser operation

    def __init__(self, calls_left, seconds_left):
        self.calls_left = calls_left
        self.deadline = time.monotonic() + seconds_left
        self._op_count = 0
        self._thread_local = threading.local()
        self._screenshots = []

    def request(self, method, endpoint, *, json=None, timeout=15):
        with _CALL_LOCK:
            _send({"event": "call", "method": method, "route": endpoint, "body": json, "timeout": timeout})
            line = _INPUT.readline()
            if not line:
                raise RuntimeError("The script host disconnected")
            frame = json_module.loads(line)
            if "limit" in frame:
                self.calls_left = 0
                raise ScriptLimit(frame["limit"], frame["error"])
            # The host's clock: its deadline moves while the user is asked to approve a tool.
            op_index = self._op_count
            self._op_count += 1
            self._thread_local.last_op = op_index
            self.calls_left -= 1
            self.deadline = time.monotonic() + frame["seconds_left"]
            reply = self.reply = frame["reply"]
            self.last = (endpoint, reply)
            if endpoint in SCREENSHOT_ROUTES and isinstance(reply, dict) and not failed(reply):
                data_url = reply.get("dataUrl")
                if isinstance(data_url, str) and ";base64," in data_url:
                    try:
                        decoded = base64.b64decode(data_url.split(";base64,", 1)[1], validate=True)
                    except (ValueError, TypeError):
                        decoded = None
                    if decoded is not None:
                        self._screenshots.append({
                            "op_index": op_index,
                            "digest": hashlib.sha256(decoded).hexdigest(),
                            "data": None,
                            "omit_unchanged": None,
                        })
            return reply

    def note_screenshot(self, data: bytes, *, omit_unchanged: bool | None = None):
        """Associate returned screenshot bytes with the operation that captured them (#802)."""
        op_index = getattr(self._thread_local, "last_op", None)
        if op_index is not None:
            digest = hashlib.sha256(data).hexdigest()
            with _CALL_LOCK:
                for record in reversed(self._screenshots):
                    if record["op_index"] == op_index:
                        record["data"] = data
                        record["digest"] = digest
                        record["omit_unchanged"] = omit_unchanged
                        return
                self._screenshots.append({
                    "op_index": op_index,
                    "digest": digest,
                    "data": data,
                    "omit_unchanged": omit_unchanged,
                })

    def helper(self, domain):
        """The bytes of a site helper as the user approved them (#764). The host reads and checks the
        file, so the script runs what was checked. Not a browser call: it does not count as one."""
        with _CALL_LOCK:
            _send({"event": "helper", "domain": domain})
            line = _INPUT.readline()
            if not line:
                raise RuntimeError("The script host disconnected")
            reply = json_module.loads(line)["helper"]
        if "source" not in reply:
            raise HelperNotApproved(reply)
        return base64.b64decode(reply["source"])


class _ScriptBrowser(Browser):
    _last_script = None

    @property
    def last_script(self) -> dict | None:
        """The reply of this session's script that ended last, as the client was sent it, with
        seconds_ago; None when there was none (#775). For a call whose reply never arrived, because
        the MCP client stopped waiting. A script it cancelled has code client_cancelled and the
        operations it had sent. One it did not cancel runs to its end: while it runs this is
        {code: script_running}, as it was when this script started, and once it has ended a new
        script reads its reply here, before that of any script run meanwhile. Read it and the
        page before repeating a write; do not replay that script."""
        return self._last_script

    @property
    def calls_left(self) -> int:
        """Browser calls this script may still make before ScriptLimit."""
        return max(0, self.client.calls_left)

    @property
    def seconds_left(self) -> float:
        """Seconds until the script's deadline; a call after it raises ScriptLimit."""
        return max(0.0, round(self.client.deadline - time.monotonic(), 1))


def _last_action_snapshot(last):
    """The result of a script that printed nothing and assigned no result (#575): the snapshot its
    last browser operation returned, when that was a successful action (SNAPSHOT_ACTION_ROUTES),
    under last_action, its route. Agents ran such scripts and then read the whole page to see what
    changed. Nothing is read for it: these are the reply's own fields, so the snapshot keeps its
    cap and redaction. None after a read, a wait or an action without a snapshot, and when the
    reply does not show that the page settled first.
    """
    route, reply = last or (None, None)
    if (route not in SNAPSHOT_ACTION_ROUTES or not isinstance(reply, dict) or failed(reply)
            or not isinstance(reply.get("snapshot"), str)):
        return None
    # navigate waits for its load. The others settle only on the delta path, which marks its
    # snapshot a delta or the page a navigation loaded; a full snapshot on request
    # (KITSUNE_POST_ACTION_SNAPSHOT=full) or of a page still loading may show the page as it was.
    if route != "/api/navigate" and reply.get("snapshot_delta") is not True and (
            "navigated" not in reply or reply.get("navigation_pending")):
        return None
    fields = _SNAPSHOT_FIELDS
    if route == "/api/fill" and "fill_focus" in reply:
        fields += ("fill_focus", "hint")
    if route == "/api/drag" and "resize" in reply:
        fields += ("resize", "hint")  # A tree delta alone cannot confirm textarea dimensions.
    return {"last_action": route, **{field: reply[field] for field in fields if field in reply}}


class _Output:
    written = False  # whether the script printed anything, to stdout or stderr

    def write(self, text):
        if text:
            _Output.written = True
        for start in range(0, len(text), 4096):
            _send({"event": "output", "text": text[start:start + 4096]})
        return len(text)

    def flush(self):
        pass


# Keep the complete Python docs available. Only the common geometry lookups get a
# short first view in scripts; generate signatures from the actual bound methods.
_QUICK_HELP = {
    Tab.query: "Native CSS only, not refs; 50 rows by default, max 500. Read a stable panel once: "
               "tab.query('#panel input[name]', fields=['name', 'value', 'bounds']). Group in Python. "
               "bounds is [x, y, width, height] or None, not rect; tab.bounds(target) returns a dict. "
               "Other field names read attributes.",
    Tab.drag: "Offsets are CSS pixels from each element's top left; default center. "
              "tab.drag('#board', '#board', from_offset=(100, 100), to_offset=(300, 300)). "
              "For text use tab.select_text(target). Check resize.handle on an unchanged textarea.",
    Tab.screenshot: "Returns bytes. For a model image use result = tab.screenshot(preview=True). "
                    "Choose target or full_page, not both. A supplied path writes a file.",
}


def _script_help(*args, full=False, **kwargs):
    if not full and len(args) == 1 and not kwargs and isinstance(args[0], MethodType):
        method = args[0]
        tip = _QUICK_HELP.get(method.__func__)
        if tip:
            import inspect
            name = method.__name__
            print(f"Help on method {name}: tab.{name}{inspect.signature(method)}\n{tip}\n"
                  f"Full details: help(tab.{name}, full=True)")
            return
    return help(*args, **kwargs)


def _unbound_call(error):
    """The public Browser or Tab method whose call raised this TypeError before the method ran.

    Wrong, unknown or missing arguments raise at the call, so no traceback frame runs the method.
    A TypeError raised inside a method is about a value, and the signature would not explain it.
    """
    named = _UNBOUND_CALL.match(str(error))
    method = getattr(Tab if named[1] == "Tab" else Browser, named[2], None) if named else None
    code = getattr(method, "__code__", None)
    if code is None:
        return None
    entry = error.__traceback__
    while entry is not None:
        if entry.tb_frame.f_code is code:
            return None
        entry = entry.tb_next
    return method


def main():
    request = json_module.loads(_INPUT.readline())
    client = _Client(request["calls_left"], request["seconds_left"])
    browser = _ScriptBrowser(client)
    browser._last_script = request.get("last_script")  # #775
    browser._rendering.update(request.get("rendering_tabs") or ())  # #682
    # #574: scripts used time, re and json without importing them, after earlier operations had run.
    namespace = {"__name__": "__main__", "browser": browser, "time": time, "re": re, "json": json_module,
                 "help": _script_help,
                 "tab": browser.tab(request["tab_id"]) if request.get("tab_id") is not None else None,
                 # #568: the exceptions a failed read or wait raises, for except clauses.
                 "KitsuneError": KitsuneError, "TimedOut": TimedOut, "ScriptLimit": ScriptLimit,
                 # #743: the per-domain modules in KITSUNE_HOME/helpers, loaded on first use.
                 "helpers": SiteHelpers(request.get("helpers"), client.helper)}
    with contextlib.redirect_stdout(_Output()), contextlib.redirect_stderr(_Output()):
        try:
            exec(compile(request["code"], "<kitsune-script>", "exec"), namespace)
            chosen = "result" in namespace or _Output.written  # result = None is an assignment too
            image = _image_result(namespace, client)
            if image:
                # #698: result = tab.screenshot(preview=True). Other bytes fail as not JSON, as before.
                _send({"event": "done", "image": image})
            else:
                _send({"event": "done", "result": namespace.get("result") if chosen
                       else _last_action_snapshot(client.last)})
        except ScriptLimit as error:
            # #618: what the script had in result, so a stopped loop does not lose it.
            kept = {}
            if image := _image_result(namespace, client):  # #698: not lost to the limit
                kept = {"image": image}
            elif "result" in namespace:
                try:
                    kept = {"result": json_module.loads(json_module.dumps(namespace["result"], ensure_ascii=False))}
                except (TypeError, ValueError):
                    pass
            _send({"event": "done", "error": str(error), "limit": error.code, **kept})
        except BaseException as error:
            message = "".join(traceback.format_exception_only(type(error), error)).strip()
            method = _unbound_call(error) if isinstance(error, TypeError) else None
            if isinstance(error, TypeError) and str(error) == "Object of type bytes is not JSON serializable":
                message += f"\n{BYTES_RESULT_HINT}"
            if method is not None:
                # #524, #574: same-named direct tools and Playwright use different arguments and
                # semantics. Add local help, not aliases, browser calls or retries; keep the
                # original exception visible.
                import inspect  # here, not at the top: every call starts a worker, few fail this way
                message += f"\nPython API: {method.__qualname__}{inspect.signature(method)}"
                if inspect.getdoc(method):
                    message += f"\n{inspect.getdoc(method)}"
            # #568: an uncaught failure of the last call ends the script as that failed operation.
            uncaught_reply = isinstance(error, KitsuneError) and error.result is client.reply
            _send({"event": "done", "error": message, **({"uncaught_reply": True} if uncaught_reply else {}),
                   # #764: an uncaught refusal to load a site helper ends the script as that refusal.
                   **({"helper_refused": error.state.get("domain")} if isinstance(error, HelperNotApproved)
                      else {}),
                   # #668: not UnboundLocalError, a function's own local read before assignment.
                   **({"name_error": True} if type(error) is NameError else {})})


if __name__ == "__main__":
    main()
