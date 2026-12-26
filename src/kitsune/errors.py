"""Failed bridge results as exceptions, for the Python API (docs/api-reference.md#action-errors)."""

# The connection codes (docs/api-reference.md#connection-diagnosis) and kitsune.bridge_client's
# bridge_disconnected and bridge_version_mismatch: the bridge or the extension was not reached,
# or dropped the request.
CONNECTION_CODES = frozenset({
    "bridge_unavailable", "token_mismatch", "port_conflict", "bridge_disconnected", "bridge_version_mismatch",
    "extension_disconnected", "extension_version_mismatch", "browser_window_unavailable", "host_permission_denied",
})

# The codes needs_user replaced for approvals, now its state.detail (#376). user_tab is a v0.7.1
# extension's refusal to close a user tab, which the bridge still maps (bridge.APPROVAL_DETAILS).
APPROVAL_DETAILS = frozenset({"confirmation_required", "user_tab"})


def failed(result) -> bool:
    """Whether a result reports failure: a non-empty top-level error or ok=false.

    Warnings accompany successes, and batch/parallel/broadcast/workflow results report
    per-command outcomes that may include completed writes, so neither marks the call failed.
    """
    return isinstance(result, dict) and (bool(result.get("error")) or result.get("ok") is False)


def keypress_result(result, repeat):
    """Normalize older extension replies before the client or script considers a retry."""
    if repeat == 1 or not isinstance(result, dict):
        return result
    if not failed(result) and "repeat" not in result:
        return {"error": "The extension pressed the key once and ignored repeat.",
                "code": "extension_version_mismatch", "retryable": False,
                "hint": "Update and reload the extension. Check the page before pressing again.",
                "state": {"reason": "repeat_unsupported", "pressed": 1}}
    pressed = result.get("pressed")
    if failed(result) and type(pressed) is int and pressed > 0 and result.get("retryable") is not False:
        return {**result, "retryable": False,
                "hint": f"{pressed} of {repeat} presses completed. Check the page; do not replay the sequence."}
    return result


class KitsuneError(Exception):
    """A failed bridge result. code, retryable, hint and state are its action error fields, and
    result is the whole reply, such as the outcome of an unmet expect.

    retryable=False means a write may already have taken effect: inspect the page before
    repeating it. needs_user is the exception: nothing ran, and repeating it needs the user.
    Branch on code, not on the message.
    """

    def __init__(self, result: dict):
        self.result = result
        self.code = result.get("code")
        self.retryable = result.get("retryable")
        self.hint = result.get("hint")
        self.state = result.get("state") or {}
        message = result.get("error") or ("Timed out" if result.get("timedOut") else "The bridge answered ok=false")
        if self.code:
            message += f" [{self.code}]"
        if self.hint:
            message += f"\nHint: {self.hint}"
        super().__init__(message)


class ConfirmationRequired(KitsuneError):
    """The action needs the user's approval and nothing ran (code needs_user, state.reason
    approval, #376). detail is the code it replaces: ask-before-act held it (confirmation_required,
    with hold_reason such as payment_page), or a v0.7.1 extension refused to close a user tab
    (user_tab). User-tab writes are refused with user_tab_read_only, not held for approval.
    message asks the user. Once the user approves, repeat it with confirm=token within expires_in
    seconds; a token works once."""

    @property
    def token(self) -> str | None:
        return self.state.get("confirmToken")

    @property
    def expires_in(self) -> int | None:
        return self.state.get("expiresInSeconds")

    @property
    def detail(self) -> str | None:
        return self.state.get("detail") or (self.code if self.code in APPROVAL_DETAILS else None)

    @property
    def hold_reason(self) -> str | None:
        return self.state.get("holdReason")

    @property
    def message(self) -> str | None:
        return self.state.get("message")


class ConnectionFailed(KitsuneError, ConnectionError):
    """The bridge or the extension was not reached, or dropped the request; retryable says
    whether the request may have run."""


class TimedOut(KitsuneError, TimeoutError):
    """A command, page load or wait did not finish in time; a write may have run (retryable)."""


def raise_for(result):
    """Return result, or raise the KitsuneError subclass of its failure."""
    if not failed(result):
        return result
    code = result.get("code")
    state = result.get("state") or {}
    # A refusal without a token cannot be approved. The codes needs_user replaced (state.detail) are still accepted.
    approval = (code == "needs_user" and state.get("reason") == "approval") or code in APPROVAL_DETAILS
    if approval and state.get("confirmToken"):
        raise ConfirmationRequired(result)
    if code in CONNECTION_CODES:
        raise ConnectionFailed(result)
    if code == "timeout" or result.get("timedOut") is True:
        raise TimedOut(result)
    raise KitsuneError(result)
