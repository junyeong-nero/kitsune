"""
Kitsune MCP server.
Publishes Kitsune's agent tools (kitsune.tools) as MCP tools for the Kitsune browser extension
(Firefox, Zen and other Gecko browsers). Starts the shared bridge daemon on demand.
"""

import functools
import hashlib
import itertools
import hmac
import inspect
import json
import logging
import math
import os
import re
import secrets
import sys
import time
import weakref
from contextlib import asynccontextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse
from urllib.request import url2pathname

import anyio
from mcp.server.fastmcp import FastMCP, Image as McpImage
from mcp.server.fastmcp.exceptions import ToolError
from mcp.server.lowlevel import NotificationOptions
from mcp.shared.exceptions import McpError
from mcp.types import (CallToolResult, CancelledNotification, CancelledNotificationParams, ClientCapabilities,
                       ImageContent, RootsCapability, ServerNotification, TextContent, ToolAnnotations)
from pydantic import Field, ValidationError

from . import bridge_control, login, playwright_tools, site_helpers, tools
from .bridge_client import BridgeClient
from .errors import failed as _failed  # whether a tool's own result reports failure
from .task_modes import APPROVAL_HEADER, CALL_HEADER, GATEWAY_TOOL_HEADER, TOOL_HEADER, user_tabs
from .tools import DESTRUCTIVE, _on_current_tab
from .waits import RESUME_MAX_WAIT_SECONDS, RESUME_WAIT_SECONDS, resume_wait_seconds


# JSON Schema keywords whose values hold subschemas; everything else is a keyword value.
_SUBSCHEMA_MAPS = frozenset({"properties", "patternProperties", "$defs", "definitions"})
_SUBSCHEMA_LISTS = frozenset({"anyOf", "oneOf", "allOf", "prefixItems"})
_SUBSCHEMAS = frozenset({"items", "additionalProperties", "not"})


def _untitled_schema(schema):
    """Copy of a JSON schema without `title` annotations (#120).

    pydantic titles every argument model and parameter ("browser_clickArguments", "Tab Id")
    from names the schema already carries. `title` is an annotation, so validation is
    unchanged. Only the `title` keyword goes; a parameter named title stays in `properties`.
    """
    if not isinstance(schema, dict):
        return schema
    untitled = {}
    for keyword, value in schema.items():
        if keyword == "title":
            continue
        if keyword in _SUBSCHEMA_MAPS and isinstance(value, dict):
            value = {name: _untitled_schema(subschema) for name, subschema in value.items()}
        elif keyword in _SUBSCHEMA_LISTS and isinstance(value, list):
            value = [_untitled_schema(subschema) for subschema in value]
        elif keyword in _SUBSCHEMAS:
            value = _untitled_schema(value)
        untitled[keyword] = value
    return untitled


_NULL = {"type": "null"}


def _published_parameter(schema: dict) -> dict:
    """A non-required parameter's schema without a nullable anyOf or an empty default (#142).

    `anyOf: [X, {type: null}]` with default null becomes X: the registered model still
    accepts an explicit null, which validates to the same None as omitting the parameter.
    A default of null or "" is what omission already gives, so it is not published.
    """
    variants = schema.get("anyOf")
    if ("default" in schema and schema["default"] is None and isinstance(variants, list)
            and len(variants) == 2 and _NULL in variants):
        (variant,) = [subschema for subschema in variants if subschema != _NULL]
        schema = {**variant, **{keyword: value for keyword, value in schema.items() if keyword != "anyOf"}}
    if "default" in schema and (schema["default"] is None or schema["default"] == ""):
        schema = {keyword: value for keyword, value in schema.items() if keyword != "default"}
    return schema


def _published_schema(schema: dict) -> dict:
    """Input schema as tools/list publishes it: untitled, with plain optional parameters."""
    schema = _untitled_schema(schema)
    if not isinstance(schema.get("properties"), dict):
        return schema
    required = set(schema.get("required", ()))
    return {**schema, "properties": {
        name: parameter if name in required else _published_parameter(parameter)
        for name, parameter in schema["properties"].items()}}


# Shorter parameter descriptions for the retained core tools on the KITSUNE_SCRIPTING surface only (#521):
# inputSchema is most of its definition characters. Names, types, enums, required and defaults stay
# Playwright MCP's; None drops a description. The legacy list stays verbatim. Per-tool entries win.
_SCRIPTING_DESCRIPTIONS: dict[str, dict[str, str | None]] = {
    "*": {"element": "Element description for the approval prompt",
          "target": "Snapshot ref or unique selector",
          "filename": "Save to this workspace-relative file instead"},
    "browser_find": {"text": "Case-insensitive substring; text or regex, not both",
                     "regex": 'Case-sensitive regex; "/x/i" adds flags'},
    "browser_fill_form": {"fields": None, "name": "Field name", "type": None,
                          "value": "checkbox: true/false; combobox: option text"},
    "browser_type": {"text": None, "submit": "Press Enter after",
                     "slowly": "Type one character at a time, for key handlers"},
    "browser_press_key": {"key": "Key name or character, e.g. ArrowLeft or a"},
    "browser_navigate": {"url": None},
    # #691: its schema was longer than its description; enums and names say the rest. #700: tab_id
    # says its default here, as Kitsune's own tools do (tools.TabId); the legacy budget has no room for it.
    "browser_take_screenshot": {"type": None, "filename": "Workspace-relative file",
                                "fullPage": "Not with target", "scale": None,
                                "tab_id": "Default: current tab."},
    "browser_snapshot": {"depth": "Max tree depth",
                         "boxes": "Add [box=x,y,width,height], viewport CSS pixels"},
    "browser_click": {"doubleClick": None, "button": None, "modifiers": None},
    "browser_select_option": {"values": "Option values to select"},
    "browser_wait_for": {"time": "Seconds, at most 30", "text": "Text to appear",
                         "textGone": "Text to disappear"},
}


def _scripting_schema(name: str, schema: dict) -> dict:
    """schema with _SCRIPTING_DESCRIPTIONS applied to its parameters, nested ones too, and no $schema."""
    texts = {**_SCRIPTING_DESCRIPTIONS["*"], **_SCRIPTING_DESCRIPTIONS.get(name, {})}

    def shorten(subschema):
        if not isinstance(subschema, dict):
            return subschema
        result = {keyword: value for keyword, value in subschema.items() if keyword != "$schema"}
        if isinstance(result.get("properties"), dict):
            properties = {}
            for parameter, value in result["properties"].items():
                value = shorten(value)
                if parameter in texts:
                    value = {k: v for k, v in value.items() if k != "description"}
                    if texts[parameter] is not None:
                        value["description"] = texts[parameter]
                properties[parameter] = value
            result["properties"] = properties
        if "items" in result:
            result["items"] = shorten(result["items"])
        return result

    return shorten(schema)


def _listed(tool):
    """A registered tool as tools/list publishes it: the core tools verbatim, with shorter
    parameter descriptions on the scripting surface."""
    playwright = playwright_tools.SCHEMAS.get(tool.name)
    if playwright:
        description = playwright["description"]
        # A deep copy, which SCHEMAS must not share.
        schema = json.loads(json.dumps(playwright["inputSchema"]))
        if SCRIPTING:
            schema = _scripting_schema(tool.name, schema)
        tool = tool.model_copy(update={"annotations": ToolAnnotations(**playwright["annotations"])})
    else:
        description = inspect.cleandoc(tool.description) if tool.description else tool.description
        schema = _published_schema(tool.inputSchema)
    return tool.model_copy(update={"description": description, "inputSchema": schema})


class KitsuneMCP(FastMCP):
    """FastMCP that publishes tool input schemas without generated titles or nullable optionals.

    The core tools are Playwright MCP's: their descriptions, schemas and annotations are
    published verbatim from playwright_tools.json.

    Descriptions are normalized with inspect.cleandoc, so they are the same on every
    supported Python (only 3.13+ strips docstring indentation at compile time, #130).
    Calls are still validated against the registered pydantic argument models.

    Every tool is registered; tools/list shows the published ones (the minimal tool-set, or the
    legacy core group with the gateway tools) and the ones added for the session: by
    browser_tools_publish (#227), or browser_recover once a result needs it (#698).
    """

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        options = self._mcp_server.create_initialization_options

        def initialization_options(notification_options=None, experimental_capabilities=None):
            # tools/list changes only when browser_tools_publish adds tools to a session, or the
            # code-first surface lists browser_recover for it (#698).
            return options(notification_options or NotificationOptions(tools_changed=GATEWAY or SCRIPTING),
                           experimental_capabilities)

        self._mcp_server.create_initialization_options = initialization_options

    def session(self):
        """The MCP session of the request being handled; None outside a request."""
        try:
            return self._mcp_server.request_context.session
        except LookupError:
            return None

    async def all_tools(self) -> dict:
        """Every registered tool by name, as tools/list would publish it."""
        return {tool.name: _listed(tool) for tool in await super().list_tools()}

    async def list_tools(self):
        shown = PUBLISHED_TOOLS | session_tools(self.session())
        return [_handoff_listing(tool) if SCRIPTING and name == "browser_tabs" else tool
                for name, tool in (await self.all_tools()).items() if name in shown]

    async def call_tool(self, name, arguments):
        nested = _mcp_call_active.get()
        token = _mcp_call_active.set(True)
        # The bridge checks the user's per-tool approvals against the tool and its call (#525).
        tool = _current_tool.set(name)
        call = None if nested else _current_call.set(secrets.token_hex(8))
        try:
            result = await self._call_tool(name, arguments)
            if not nested:
                await self._list_on_demand(result)
            return result
        except ToolError as error:
            if not _argument_error(name, error.__cause__):
                raise
            return self._invalid_arguments(name, arguments or {}, error.__cause__)
        finally:
            if call is not None:
                _current_call.reset(call)
            _current_tool.reset(tool)
            _mcp_call_active.reset(token)
            if not nested:
                # One completed MCP call, not each bridge command, gateway dispatch or approval retry.
                # Best effort: no URLs, arguments or results; never start a bridge just for statistics.
                try:
                    await anyio.to_thread.run_sync(functools.partial(
                        _client.post, "/api/mcp-activity", {}, timeout=0.25, start_bridge=False))
                except Exception:
                    pass

    async def _list_on_demand(self, result):
        """List ON_DEMAND_TOOLS for this session the first time a result needs them (_needs_recovery,
        #698), and send notifications/tools/list_changed. Clients that ignore it keep their list: the
        result's hint names the browser_recover call, which answers whether listed or not."""
        session = self.session()
        if (not SCRIPTING or session is None or ON_DEMAND_TOOLS <= session_tools(session)
                or not _needs_recovery(result)):
            return
        _SESSION_TOOLS.setdefault(session, set()).update(ON_DEMAND_TOOLS)
        await session.send_tool_list_changed()

    async def _call_tool(self, name, arguments):
        # Keep old direct calls compatible; listing is discovery, not authorization. Clients that
        # require listed tools can use browser_recover's tool action, with the identical approval path.
        if SCRIPTING and name in GATEWAY_TOOLS and name != "browser_tools_call":
            return _error_result(
                f"{name} is not in the code-first tool-set", "tool_moved_to_python", retryable=False,
                hint=_surface_hint("Use browser_run_python for browser operations. browser_tools_call(name) "
                                   "describes a direct recovery tool. KITSUNE_SCRIPTING=0 restores legacy "
                                   "discovery/publication."),
                state={"tool": name})
        if name == "browser_resume":
            resumed = await self._resume_direct(arguments or {})
            if resumed is not None:
                return resumed
        tab = playwright_tools._current_tab
        if name == "browser_run_python":
            # It sends no request of its own before the script runs, so it asks first.
            refused = await self.tool_approval(name, arguments or {})
            if refused is not None:
                return CallToolResult(content=[_compact_json(refused)], isError=True)
        result = await self._run_tool(name, arguments)
        held = _json_payload(result, '"tool_approval"')
        if held is not None and (held.get("state") or {}).get("detail") == "tool_approval" \
                and "decision" not in held["state"]:
            # The bridge sent nothing: once the user allows the tool, the call runs as if first made.
            refused = await self.tool_approval(held["state"].get("tool") or name, arguments or {})
            if refused is not None:
                return CallToolResult(content=[_compact_json(refused)], isError=True)
            result = await self._run_tool(name, arguments)
        session = self.session()
        elicits = session is not None and _elicits(session)
        if isinstance(result, CallToolResult) and elicits:
            result = await self._approved(session, name, arguments or {}, result)
            if name == "browser_ask_user":
                result = await self._answered(session, result)
        return self._checkpointed(name, arguments or {}, result, elicits, tab)

    async def _run_tool(self, name, arguments):
        if name == "browser_tabs" and (arguments or {}).get("action") == "request" and self.session() is not None:
            params = getattr(self.session(), "client_params", None)
            info = getattr(params, "clientInfo", None)
            try:
                await _client.open_handoff_session(getattr(info, "name", None) or _client.owner_id)
            except Exception:
                return CallToolResult(content=[_compact_json({"error": "Could not establish a live handoff session",
                                                              "code": "session_required"})], isError=True)
            # With elicitation the extension returns the confirm token at once, for _handoff (#494).
            together = tools.handoff_together.set(_elicits(self.session()))
            try:
                return await super().call_tool(name, arguments)
            finally:
                tools.handoff_together.reset(together)
        if name in playwright_tools.SCHEMAS and (arguments or {}).get("filename"):
            # Relative file names resolve against the client's workspace root (#225).
            root = playwright_tools.client_root.set(await first_client_root(self.get_context()))
            try:
                return await super().call_tool(name, arguments)
            finally:
                playwright_tools.client_root.reset(root)
        return await super().call_tool(name, arguments)

    def _invalid_arguments(self, name, arguments, error, called=None) -> CallToolResult:
        """A coded invalid_argument for arguments that fail the tool's schema (#619), not pydantic's text.
        called is how the caller spelled the call when name is the tool behind a browser_recover action."""
        tool = self._tool_manager.get_tool(name)
        accepted = list(tool.parameters.get("properties", {})) if tool is not None else []
        missing = [str(e["loc"][0]) for e in error.errors() if e["type"] == "missing" and e["loc"]]
        invalid = [{"argument": ".".join(map(str, e["loc"])), "error": e["msg"]}
                   for e in error.errors() if e["type"] != "missing"]
        unknown = [key for key in arguments if key not in accepted]
        problems = [f"{argument} is required" for argument in missing] + \
                   [f"{item['argument']}: {item['error']}" for item in invalid]
        hint = "Pass the arguments in state.arguments."
        if "ref" in unknown and "target" in missing:
            hint = 'Pass the ref as target, for example {"target": "e12"}. ' + hint
        if SCRIPTING and called is None and name in TOOL_GROUPS:
            hint += _surface_hint(f' browser_tools_call(name="{name}") without arguments returns its input schema.')
        return _error_result(f"{called or name}: {'; '.join(problems)}", "invalid_argument", retryable=False, hint=hint,
                             state={**({"missing": missing} if missing else {}),
                                    **({"invalid": invalid} if invalid else {}),
                                    **({"unknown": unknown} if unknown else {}), "arguments": accepted})

    def _repeatable(self, name) -> bool:
        """Whether a held call of this tool can be repeated with a confirm token."""
        tool = self._tool_manager.get_tool(name)
        return tool is not None and "confirm_token" in tool.parameters.get("properties", {})

    async def _approved(self, session, name, arguments, result, ask_seconds=None):
        """result of a call on a client with elicitation: a held direct call is asked about and, once
        the user approves, repeated with its token; no token stays in the result (#376).

        Each repeat starts at the held request (playwright_tools.repeat_hold), so a later held
        request of the call (the next field of a payment form) is asked about in turn, and a hold
        the user approved coming back means the repeat no longer matched it. ask_seconds, from
        browser_resume's wait, ends each prompt sooner; 0 asks nothing."""
        repeatable = self._repeatable(name)
        approved = []  # _hold_key of each hold the user approved in this call
        while True:
            held = _json_payload(result)
            if held is None:
                return result
            if not _held_with_token(held) or not repeatable:
                return _with_payload(result, _without_tokens(held))
            if held["state"].get("together"):
                # A handoff request that the toolbar popup asks about too (#494).
                return await self._handoff(session, name, arguments, held)
            if _hold_key(held) in approved:
                # The page or tab changed since the user approved it: ask again on a new call.
                return _with_payload(result, _unapproved(held, None, UNMATCHED_APPROVAL_HINT))
            if approved:
                # A later request of the call, held after the approved one ran: the token it was
                # sent was spent there, which is no reason to report.
                held["state"].pop("tokenRejected", None)
            if ask_seconds is not None and ask_seconds <= 0:
                return _with_payload(result, _unapproved(held, None, UNASKED_APPROVAL_HINT))
            decision = await _ask_user(session, self._mcp_server.request_context, name, arguments, held["state"],
                                       ask_seconds)
            if decision != "approved":
                return _with_payload(result, _unapproved(held, decision, DECISION_HINTS[decision]))
            approved.append(_hold_key(held))
            repeat, hold = _approval_repeat.set(True), playwright_tools.repeat_hold.set(held)
            try:
                result = await self._run_tool(name, {**arguments, "confirm_token": held["state"]["confirmToken"]})
            finally:
                playwright_tools.repeat_hold.reset(hold)
                _approval_repeat.reset(repeat)

    async def tool_approval(self, tool, arguments):
        """None once the user allowed tool for this call, or it needs no approval (#525); else the refusal.

        The toolbar popup asks; on a client with elicitation the client's prompt asks at once too, and the
        first answer counts (as for handoffs, #494). Allow for this session lasts until the bridge restarts."""
        session = self.session()
        try:
            request = self._mcp_server.request_context
        except LookupError:
            request = None
        elicits = session is not None and request is not None and _elicits(session)
        summary = json.dumps({key: value for key, value in arguments.items() if key != "confirm_token"},
                             ensure_ascii=False, default=str)[:APPROVAL_ARGUMENTS_CHARS]
        body = {"tool": tool, "summary": summary}

        def post(timeout, start_bridge=True, **extra):
            return anyio.to_thread.run_sync(functools.partial(
                tools._post, "/api/tool-approval", {**body, **extra}, timeout=timeout, start_bridge=start_bridge),
                abandon_on_cancel=True)

        first = await post(40 if elicits else HANDOFF_WAIT_SECONDS, together=elicits)
        if first.get("ok") is True:
            return None
        state = first.get("state") if isinstance(first.get("state"), dict) else {}
        token = state.get("confirmToken")
        if not (elicits and token):
            return _without_tokens(first)
        body["confirmToken"] = token
        outcome = None
        answering, lost = False, []
        try:
            async with anyio.create_task_group() as group:
                async def popup():
                    nonlocal outcome
                    result = await post(HANDOFF_WAIT_SECONDS, wait=True)
                    if answering and not result.get("ok"):
                        lost.append(result)  # the client's answer, on its way, settles it
                        return
                    outcome = result
                    group.cancel_scope.cancel()  # closes the client's prompt

                group.start_soon(popup)
                asked = anyio.current_time()
                decision = await _ask_tool(session, request, tool, summary, state)
                if decision in ("once", "session") or (decision is not None
                                                     and anyio.current_time() - asked >= CLIENT_POLICY_SECONDS):
                    answering = True
                    answered = await post(45, decision=decision)
                    if (first_answer := _first_answer(answered, lost)) is None:
                        answering = False  # the popup's open wait returns the answer that settled it
                    else:
                        outcome = first_answer
                        group.cancel_scope.cancel()
                elif _sends_progress(request):
                    group.start_soon(_keep_alive, session, request, "Waiting for the user's answer in the browser")
        finally:
            if outcome is None:  # the call was cancelled: the popup stops asking
                with anyio.CancelScope(shield=True):
                    await post(10, start_bridge=False, decision="cancelled")
        return None if isinstance(outcome, dict) and outcome.get("ok") is True else _without_tokens(outcome or first)

    async def _handoff(self, session, name, arguments, held):
        """The answer to a handoff request that the toolbar popup and the client's prompt ask about at once
        (#494): the first the user gives. held is the extension's needs_user with the request's confirm
        token, which the model never sees; the popup asks once this server waits for its answer.

        A submitted Approve or Decline settles the request at any speed. A bare protocol decline/cancel
        has unknown provenance, like a failed/invalid prompt: only the popup can answer it. The concurrent
        wait is bounded by HANDOFF_RESPONSE_SECONDS, then the request is cancelled, never approved. An
        answer in the popup closes the client's prompt; no timing heuristic identifies a human."""
        request = self._mcp_server.request_context
        state = held["state"]
        body = {"tabId": state["tabId"], "reason": arguments.get("reason"), "confirmToken": state["confirmToken"]}

        def post(timeout, start_bridge=True, **extra):
            return anyio.to_thread.run_sync(functools.partial(
                tools._post, "/api/request-tab", {**body, **extra}, timeout=timeout, start_bridge=start_bridge),
                abandon_on_cancel=True)

        outcome = None
        answering, lost = False, []
        try:
            with anyio.move_on_after(HANDOFF_RESPONSE_SECONDS):
                async with anyio.create_task_group() as group:
                    async def popup():
                        nonlocal outcome
                        result = await post(HANDOFF_RESPONSE_SECONDS + HANDOFF_CLEANUP_SECONDS, wait=True)
                        if answering and not result.get("ok"):
                            lost.append(result)  # the client's answer, on its way, settles it
                            return
                        outcome = result
                        group.cancel_scope.cancel()  # closes the client's prompt

                    group.start_soon(popup)
                    decision = await _ask_user(session, request, name, arguments, state,
                                               failed=None, explicit_only=True)
                    if decision is not None:
                        answering = True
                        answered = await post(45, **({} if decision == "approved" else {"decision": decision}))
                        if (first_answer := _first_answer(answered, lost)) is None:
                            answering = False  # the popup's open wait returns the answer that settled it
                        else:
                            outcome = first_answer
                            group.cancel_scope.cancel()
                    elif _sends_progress(request):
                        group.start_soon(_keep_alive, session, request, "Waiting for the user's answer in the browser")
        finally:
            if outcome is None:  # deadline or client cancellation: retire the popup without a new bridge
                with anyio.move_on_after(HANDOFF_CLEANUP_SECONDS, shield=True):
                    await post(HANDOFF_CLEANUP_SECONDS, start_bridge=False, decision="cancelled")
        if outcome is None:
            outcome = _unapproved(held, "cancelled",
                "No approval result was confirmed before the handoff wait ended. Cancellation was requested; "
                "this is not approval or rollback of a racing explicit approval. Check the tab's current ownership; "
                "work in your own tab, or ask the user before requesting handoff again.")
            outcome["error"] = "Tab handoff wait timed out"
            outcome["state"]["waitTimedOut"] = True
        return CallToolResult(content=[_compact_json(_without_tokens(outcome))], isError=_failed(outcome))

    async def _answered(self, session, result, ask_seconds=None):
        """result of browser_ask_user on a client with elicitation: the user's answer in the client's prompt
        (#376). Done is ok with answer "done"; Can't, a dismissed prompt or none within ASK_USER_SECONDS
        (or ask_seconds, from browser_resume's wait; 0 asks nothing) keeps the needs_user stop, with
        state.decision."""
        asked = _json_payload(result, '"agent_request"')
        if asked is None or asked.get("code") != "needs_user":
            return result
        state = asked["state"]
        seconds = ASK_USER_SECONDS if ask_seconds is None else min(ask_seconds, ASK_USER_SECONDS)
        if seconds <= 0:
            return _with_payload(result, {**asked, "hint": UNASKED_REQUEST_HINT})
        one_step = _one_step(session)
        answer = ended = None
        async with anyio.create_task_group() as group:
            async def signed_in_from_a_terminal():
                # `kitsune login` (#717) answers for the user: the prompt closes when it ends.
                nonlocal ended
                while (ended := await anyio.to_thread.run_sync(_terminal_sign_in, state)) is None:
                    await anyio.sleep(PAGE_STATE_POLL_SECONDS)
                group.cancel_scope.cancel()

            if state.get("credential") and type(state.get("tabId")) is int:
                group.start_soon(signed_in_from_a_terminal)
            answer = await _elicit(session, self._mcp_server.request_context, _request_message(state, one_step),
                                   ONE_STEP_SCHEMA if one_step else ASK_USER_SCHEMA, seconds,
                                   "Waiting for the user", "prompt")
            group.cancel_scope.cancel()
        if ended is not None and ended["via"] == "credentials":
            return CallToolResult(content=[_compact_json(_user_done(state, **ended))])
        decision = "declined" if ended is not None else _choice(
            answer, "answer", {"Done": "done", "Can't": "declined"}, "done" if one_step else None)
        if decision == "done":
            return CallToolResult(content=[_compact_json(_user_done(state, "elicitation"))])
        hint = REQUEST_HINTS[decision]
        if decision == "cancelled" and state.get("credential"):
            hint += " " + login.AGENT_HINT.format(code=state["credential"]["code"])
        return _with_payload(result, {**asked, "state": {**state, "decision": decision}, "hint": hint})

    def _checkpointed(self, name, arguments, result, elicits, tab, call=None):
        """result, with call and resume_token when it is a needs_user stop of a direct call that
        browser_resume can continue (#376). call is the checkpoint a resume continues, else the
        audit call id the bridge gave the hold; tab the current tab the call ran on."""
        stopped = _json_payload(result, '"needs_user"')
        if stopped is None or not self._resumable(name, stopped, call, elicits):
            return result
        call = stopped["call"] if call is None else call
        # Without elicitation the result keeps its confirm token; the checkpoint never holds one.
        token = _save_direct_checkpoint(
            call, tool=name, arguments={key: value for key, value in arguments.items() if key != "confirm_token"},
            held={**stopped, "call": call, "state": _without_token(stopped["state"])}, tabId=tab)
        reason = stopped["state"]["reason"]
        hint = RESUME_HINTS[("elicitation" if elicits else "token") if reason == "approval"
                            else "ask" if reason == "agent_request" and elicits else "page"]
        return _with_payload(result, {**stopped, "call": call, "resume_token": token,
                                      "hint": f"{stopped.get('hint') or ''} {hint}".strip()})

    def _resumable(self, name, payload, call=None, elicits=False) -> bool:
        """Whether payload is a direct call's needs_user that browser_resume can continue: an approval
        hold of a tool that takes a confirm token, a stop the page resolves (_page_reason), or
        browser_ask_user's stop the user did not answer Can't to, with elicitation.
        A container's result or one that already has a resume_token is not."""
        state = payload.get("state")
        if (payload.get("code") != "needs_user" or not isinstance(state, dict) or "resume_token" in payload
                or type(payload.get("call") if call is None else call) is not int):
            return False
        if state.get("reason") == "approval":
            return self._repeatable(name)
        if state.get("reason") == "agent_request" and (name != "browser_ask_user" or state.get("decision") == "declined"):
            return False
        return (elicits and state.get("reason") == "agent_request") or _page_reason(state) is not None

    async def _resume_direct(self, arguments):
        """browser_resume of a direct call this server keeps a checkpoint for; None otherwise, so the
        bridge resumes a container call or answers checkpoint_not_found (docs/checkpoint-resume.md).

        The tool runs again with its stored arguments, from the held request: nothing of the call that
        ran ok is sent again, and the held request goes through the current policy, so a resume grants
        nothing a new call would not. An approval hold is asked about again with elicitation, for up to
        wait seconds; without it the hold is checked once: a resume never waits for a hold to lift."""
        try:
            parsed = self._tool_manager.get_tool("browser_resume").fn_metadata.arg_model.model_validate(arguments)
        except ValidationError:  # the tool's own validation reports it
            return None
        call = parsed.call
        checkpoint = _direct_checkpoint(call, parsed.resume_token)
        if checkpoint is None and call in _direct_checkpoints:
            # A container call of a restarted bridge may have the same id: the bridge answers first.
            result = await self._run_tool("browser_resume", arguments)
            if (_json_payload(result, '"checkpoint_not_found"') or {}).get("code") != "checkpoint_not_found":
                return result
            return _error_result(
                "resume_token does not match this call's checkpoint", "resume_token_invalid", retryable=False,
                hint="Nothing was sent. Pass the resume_token from the response that returned this call.",
                state={"call": call})
        if checkpoint is None:
            return None
        name, args, held = checkpoint["tool"], checkpoint["arguments"], checkpoint["held"]
        if parsed.observed:
            return _error_result(
                "observed is for container steps; a direct call has none", "observed_invalid", retryable=True,
                hint="Nothing was sent. Resume without observed: nothing of this call ran past its held request.",
                state={"call": call})
        if args.get("tab_id") is None and playwright_tools._current_tab != checkpoint["tabId"]:
            return _error_result(
                f"The current tab changed since call {call}", "current_tab_changed", retryable=True,
                hint=(f"Nothing was sent. The call acts on the current tab, which was tab {checkpoint['tabId']}: "
                      "make that tab current again (browser_tabs select), then resume, or call the tool again "
                      "for this tab."),
                state={"call": call, "tabId": checkpoint["tabId"], "currentTab": playwright_tools._current_tab})
        # #762: paused, the rerun would be refused and its checkpoint lost; it stays for after the pause.
        if paused := await anyio.to_thread.run_sync(_paused_refusal):
            return CallToolResult(content=[_compact_json(paused)], isError=True)
        del _direct_checkpoints[call]  # claimed while it runs, like a container's
        wait = resume_wait_seconds(parsed.wait)
        session = self.session()
        elicits = session is not None and _elicits(session)
        reason = held["state"]["reason"]
        request = self._mcp_server.request_context if session is not None else None
        if reason == "agent_request" and elicits:
            ended = held["state"].get("credential") and await anyio.to_thread.run_sync(_terminal_sign_in, held["state"])
            if ended:  # typed in a terminal since the prompt went unanswered (#717)
                return _request_ended(held, ended)
            # browser_ask_user asks again in the client's prompt.
            result = await self._run_tool(name, args)
            if isinstance(result, CallToolResult):
                result = await self._answered(session, result, wait)
            return self._checkpointed(name, args, result, elicits, checkpoint["tabId"], call)
        if reason != "approval":
            page = _page_reason(held["state"])  # None: asked with elicitation, now without
            resolved = page and await _page_resolved(session, request, page, held["state"], wait)
            if not resolved:
                stopped = CallToolResult(content=[_compact_json(held)], isError=True)
                return self._checkpointed(name, args, stopped, elicits, checkpoint["tabId"], call)
            if reason == "agent_request":  # what browser_ask_user asked for is gone from the tab, or was typed
                return _request_ended(held, resolved)
        hold = playwright_tools.repeat_hold.set(held)
        try:
            result = await self._run_tool(name, args)
        finally:
            playwright_tools.repeat_hold.reset(hold)
        if isinstance(result, CallToolResult) and elicits:
            result = await self._approved(session, name, args, result, wait)
        return self._checkpointed(name, args, result, elicits, checkpoint["tabId"], call)


@asynccontextmanager
async def _session_lifespan(server):
    # Low-level Server.run enters this once per MCP session, not once per tool or process.
    try:
        yield {}
    finally:
        await _client.close_handoff_session()


mcp = KitsuneMCP("Kitsune", lifespan=_session_lifespan)


# Removed in #525: every tool is available, and the user chooses which need approval in the extension.
# A configuration that still sets one expects a limit this server no longer applies, so it fails to start.
_REMOVED_SETTINGS = [name for name in ("KITSUNE_CAPS", "KITSUNE_PUBLISH", "KITSUNE_MODE") if name in os.environ]
if _REMOVED_SETTINGS:
    raise ValueError(f"Remove {', '.join(_REMOVED_SETTINGS)} from the MCP server environment: Kitsune no longer "
                     "has capability groups or task modes (#525). Every tool is available; approvals are set "
                     "in the Kitsune extension's options.")

USER_TABS = user_tabs(os.environ.get("KITSUNE_USER_TABS"))
def _scripting(value: str | None) -> bool:
    """The minimal surface with browser_run_python unless KITSUNE_SCRIPTING=0 selects the legacy one (#525)."""
    normalized = (value or "1").strip() or "1"
    if normalized not in {"0", "1"}:
        raise ValueError(f"KITSUNE_SCRIPTING must be 0 or 1, not {value!r}")
    return normalized == "1"


SCRIPTING = _scripting(os.environ.get("KITSUNE_SCRIPTING"))


def _helpers_directory(value: str | None) -> str | None:
    """KITSUNE_HOME/helpers, which scripts load site helpers from (#743), with KITSUNE_HELPERS=1.

    Off by default: a helper is code a later script runs without showing it, so the user opts in.
    """
    normalized = (value or "0").strip() or "0"
    if normalized not in {"0", "1"}:
        raise ValueError(f"KITSUNE_HELPERS must be 0 or 1, not {value!r}")
    return os.path.join(bridge_control.DATA_DIR, "helpers") if normalized == "1" else None


HELPERS_DIRECTORY = _helpers_directory(os.environ.get("KITSUNE_HELPERS"))


def _omit_unchanged_previews(value: str | None) -> bool:
    """Opt-in omission of consecutive identical screenshot previews within a tab (#802).

    Off by default (0): keep explicit previews unchanged until token savings and task correctness
    are evaluated.
    """
    normalized = (value or "0").strip() or "0"
    if normalized not in {"0", "1"}:
        raise ValueError(f"KITSUNE_OMIT_UNCHANGED_PREVIEWS must be 0 or 1, not {value!r}")
    return normalized == "1"


OMIT_UNCHANGED_PREVIEWS = _omit_unchanged_previews(os.environ.get("KITSUNE_OMIT_UNCHANGED_PREVIEWS"))


def _compact_operations(value: str | None) -> bool:
    """Compact ordinary successful same-tab browser_run_python traces (#848, #862).

    On by default (1); set KITSUNE_COMPACT_OPERATIONS=0 to restore per-operation records.
    """
    normalized = (value or "1").strip() or "1"
    if normalized not in {"0", "1"}:
        raise ValueError(f"KITSUNE_COMPACT_OPERATIONS must be 0 or 1, not {value!r}")
    return normalized == "1"


COMPACT_OPERATIONS = _compact_operations(os.environ.get("KITSUNE_COMPACT_OPERATIONS"))

# Code-first surface: composition, which returns images too, plus the handoff request and direct recovery.
# See docs/tools.md.
MINIMAL_TOOLS = frozenset({"browser_tabs", "browser_run_python", "browser_recover"})
# browser_tabs' parameters as the code-first tools/list shows them (#698): a script lists, opens, reads and
# closes tabs (browser.tabs(), browser.new_tab(url), browser.tab(id), tab.close()), and returns a
# screenshot, so the listing has only the handoff request, which a script cannot make. Every action still
# answers a call, and browser_recover's tool action describes all of them.
HANDOFF_PARAMETERS = {"action": {"type": "string", "enum": ["request"]},
                      "tab_id": {"type": "integer", "description": "From browser.tabs()"},
                      "reason": {"type": "string", "description": "Shown to the user"},
                      "confirm_token": {"type": "string", "description": "Approval token"}}


def _handoff_listing(tool):
    """browser_tabs as the code-first tools/list publishes it: the handoff request only."""
    properties = {name: dict(parameter) for name, parameter in HANDOFF_PARAMETERS.items()}
    schema = {**tool.inputSchema, "properties": properties, "required": ["action", "tab_id"]}
    return tool.model_copy(update={"description": "Request a handoff of a tab.", "inputSchema": schema})


# Of those, the ones tools/list leaves out until a result of the session needs them (#698):
# browser_recover is for after a stop, and its definition is resent with every model request.
ON_DEMAND_TOOLS = frozenset({"browser_recover"})
# The legacy tool behind each browser_recover action, and the parameters that action takes (#698).
RECOVER_ACTIONS = {"resume": ("browser_resume", ("call", "resume_token", "observed", "wait")),
                   "ask": ("browser_ask_user", ("reason", "message", "tab_id")),
                   "tool": ("browser_tools_call", ("name", "arguments"))}
_RECOVER_CALL = re.compile(rf"\b({'|'.join(tool for tool, _ in RECOVER_ACTIONS.values())})\b(\()?")
_RECOVER_ACTION = {tool: action for action, (tool, _) in RECOVER_ACTIONS.items()}
# The code-first listing of browser_tabs has only its request action (#698): a tab of the agent's own is
# opened in a script.
NEW_TAB_CALL, SCRIPT_NEW_TAB = "browser_tabs action=new", "browser.new_tab(url) in a script"


def _surface_hint(text: str) -> str:
    """text with each call of browser_resume, browser_ask_user or browser_tools_call as this surface
    publishes it (#698): the hints are worded for the legacy tools, and the code-first surface has
    them as actions of browser_recover. browser_resume(call, resume_token) becomes
    browser_recover(action="resume", call, resume_token); a bare name, browser_recover action=resume.
    browser_tabs action=new, which the code-first list does not show, becomes SCRIPT_NEW_TAB."""
    if not SCRIPTING:
        return text
    return _RECOVER_CALL.sub(lambda match: (f'browser_recover(action="{_RECOVER_ACTION[match[1]]}", ' if match[2]
                                            else f"browser_recover action={_RECOVER_ACTION[match[1]]}"),
                             text.replace(NEW_TAB_CALL, SCRIPT_NEW_TAB))


def _surface_hints(value):
    """value, a bridge reply, with _surface_hint applied to every "hint" in it, at any depth, in place.
    A page's own JSON in a reply (an evaluate result, a storage value) is not told apart: a "hint" key
    of it that names one of the three tools is reworded too."""
    if not SCRIPTING:
        return value
    items = value.items() if isinstance(value, dict) else enumerate(value) if isinstance(value, list) else ()
    for key, item in items:
        if key == "hint" and isinstance(item, str):
            value[key] = _surface_hint(item)
        else:
            _surface_hints(item)
    return value


class _SurfaceClient(BridgeClient):
    """BridgeClient whose replies name the recovery calls and the new-tab call of this server's surface
    (#698): the bridge and the extension word their hints for the legacy tools, for a direct call and a
    script alike."""

    def request(self, method: str, endpoint: str, start_bridge: bool = True, **kwargs) -> dict:
        return _surface_hints(super().request(method, endpoint, start_bridge, **kwargs))


# Sent at initialize, and resent by clients with every model request. The core tools keep
# Playwright MCP's descriptions, which cannot say that the browser is shared with its user; without
# this, agents avoid `select` to spare the user's view and work around background tabs instead of
# reading them; every tab is readable, so select takes any tab and only writes are gated (#449).
# Without the hand-off sentence, agents asked in chat instead of clicking a page's own
# hand-off control (#352). scripts/tool_schema_size.py budgets them, so what a result's hint already
# says where the agent needs it is left to that hint (#386, #405): how to answer a needs_user
# (nothing ran; state.message), retrying user_active, recovering from user_tab_read_only and
# no_current_tab (which lists the tabs this client opened before a restart, state.ownTabs), and the
# native-input refusal of a handed-off tab.
_READABLE_RULE = ("Every tab is readable; writes, scroll, hover and focus need your own tab. "
                  if USER_TABS == "read-only" else "")
mcp._mcp_server.instructions = (
    "Shared browser. " + _READABLE_RULE
    + "browser_tabs request asks the user to hand over a tab (DOM writes, no native input). "
      "browser_tabs new opens a background current tab; select makes any tab current without switching "
      "the user's view. "
      "Until new/select (an MCP restart clears current), reads use the viewed tab and writes/navigation "
      "need tab_id. Batch/workflow newTab and tabs opened from current become current. "
      "Prefer page controls, else browser_ask_user, to hand a step to the user.")
if SCRIPTING:
    # Each rule is stated once on the code-first surface (#691, #698). browser_run_python's description
    # has a script's default tab (the current one, else the viewed one), browser.tab(id) and reading,
    # acting and waiting in one call, which stands for "group known actions" with the last sentence here;
    # browser_recover's has what its actions are for; what a direct write does without a current tab is in
    # no_current_tab's hint. Scripts manage tabs (#698), so the view sentence (#449: agents worked around
    # tabs to spare the user's view) is about them, not browser_tabs new and select.
    mcp._mcp_server.instructions = (
        "Shared browser. " + _READABLE_RULE
        + "browser_tabs request asks the user to hand over a tab (DOM writes, no native input). Scripts "
          "open and read tabs without switching the user's view. "
          "Prefer page controls, else browser_recover action=ask, to hand a step to the user. "
          "In scripts, return only what the next step needs; inspect before choosing unknown targets.")

# The tool browser_tools_call is running; its bridge requests name it for the audit log.
_gateway_call: ContextVar[str | None] = ContextVar("kitsune_gateway_call", default=None)
_mcp_call_active: ContextVar[bool] = ContextVar("kitsune_mcp_call_active", default=False)
# The MCP tool being called (the innermost, through the gateway) and the outermost call's random id.
_current_tool: ContextVar[str | None] = ContextVar("kitsune_current_tool", default=None)
_current_call: ContextVar[str | None] = ContextVar("kitsune_current_call", default=None)
# The progress values a request has sent, when more than one keep-alive may run for it.
_progress: ContextVar["itertools.count | None"] = ContextVar("kitsune_progress", default=None)

# Every known tool (core and Kitsune-owned) -> its group.
TOOL_GROUPS: dict[str, str] = {}
# Tools tools/list publishes to every session: the minimal tool-set, or the legacy core group and
# the gateway tools.
PUBLISHED_TOOLS: set[str] = set()
# Tools browser_tools_publish or _list_on_demand added to a session's tools/list; never shared
# between sessions.
_SESSION_TOOLS: "weakref.WeakKeyDictionary[object, set[str]]" = weakref.WeakKeyDictionary()
# The site helper domains a session's script results have named (#743), each once.
_SESSION_HELPERS: "weakref.WeakKeyDictionary[object, set[str]]" = weakref.WeakKeyDictionary()
# A session's earlier browser_run_python calls (#775), in the order they started: {at, reply},
# for a call the client cancelled {at, abandoned: {operations, output}}, and for one still
# running {at}. A client that stops waiting gets no reply: Pi returned only "MCP request timed
# out after 60000ms" for a script that had 120 s. The next reply carries the cancelled ones as
# previous_script, once, and a script reads the one before it as browser.last_script, since a
# client need not cancel what it stops waiting for. _script_before says which are kept.
_SESSION_SCRIPTS: "weakref.WeakKeyDictionary[object, list[dict]]" = weakref.WeakKeyDictionary()
# Last screenshot preview scope+digest shown to each MCP session (#802); never shared across sessions.
_SESSION_LAST_PREVIEW: "weakref.WeakKeyDictionary[object, tuple]" = weakref.WeakKeyDictionary()
UNCHANGED_PREVIEW_HINT = (
    "Preview unchanged from the previous preview for this tab and document; image omitted. "
    "Identical pixels do not mean the DOM or refs are unchanged—read tab.snapshot() for page state, "
    "or call tab.screenshot(preview=True, omit_unchanged=False) for a fresh image.")


def _preview_key(capture: dict | None, image_format_name: str) -> tuple | None:
    """Scope-bound key for a preview capture, or None when scope identity is incomplete."""
    if not isinstance(capture, dict) or capture.get("preview") is not True:
        return None
    tab_id = capture.get("tab_id")
    document = capture.get("document")
    if type(tab_id) is not int or not isinstance(document, str) or not document:
        return None
    return (
        capture.get("route"),
        tab_id,
        document,
        capture.get("target"),
        capture.get("scale"),
        capture.get("requested_format"),
        image_format_name,
        capture.get("geometry"),
        capture.get("digest"),
    )


def _present_script_image(session, result: dict, image: dict | None, *, lost: bool = False) -> list[ImageContent]:
    """Return the ImageContent to attach, or [] when an opted-in consecutive preview is unchanged (#802)."""
    if not image:
        return []
    capture = image.get("capture")
    key = _preview_key(capture, image["format"])
    omit = image.get("omit_unchanged")
    if omit is None:
        omit = OMIT_UNCHANGED_PREVIEWS
    previous = _SESSION_LAST_PREVIEW.get(session) if session is not None else None
    if (not lost and session is not None and result.get("ok") is True and omit is True
            and key is not None and capture is not None and previous == key):
        meta = {
            "tab_id": capture["tab_id"],
            "kind": capture["kind"],
            "format": image["format"],
            "bytes": capture["bytes"],
        }
        if capture.get("width") is not None and capture.get("height") is not None:
            meta["width"] = capture["width"]
            meta["height"] = capture["height"]
        if capture["kind"] == "element":
            target = next((part for part in capture.get("target") or () if part), None)
            if target is not None:
                meta["target"] = target
        if capture.get("scale") not in (None, 1, 1.0):
            meta["scale"] = capture["scale"]
        result["preview_unchanged"] = True
        result["preview"] = meta
        if "hint" not in result:
            result["hint"] = UNCHANGED_PREVIEW_HINT
        return []
    if session is not None:
        if not lost and key is not None:
            _SESSION_LAST_PREVIEW[session] = key
        else:
            _SESSION_LAST_PREVIEW.pop(session, None)
    return [ImageContent(type="image", data=image["data"], mimeType=f"image/{image['format']}")]
# The end of a cancelled script's output that its record keeps.
ABANDONED_OUTPUT_LIMIT = 2000
ABANDONED_HINT = ("The client stopped waiting for your previous browser_run_python call (its MCP request timed out or "
                  "was cancelled), so that script was stopped and its reply never arrived. operations lists every "
                  "call it had sent; nothing after them was sent.{unknown}{earlier} Do not replay that script: check "
                  "the page, then run only what is left. Keep a script's timeout below the client's own request "
                  "timeout.")
RUNNING_HINT = ("Your previous browser_run_python call is still running: the client stopped waiting for it and did "
                "not cancel it, so it runs to its end and may still write to the page. Do not repeat its work. Once "
                "it has ended, at most its timeout after it started, browser.last_script in a new script is its "
                "reply.")


def _last_script(record: dict | None, earlier: list[dict] | None = None) -> dict | None:
    """A session's earlier script as a later one is told of it: its reply, that it is still
    running, or what a cancelled one had done, with the cancelled ones before it as earlier."""
    if record is None:
        return None
    ago = {"seconds_ago": round(time.monotonic() - record["at"])}
    if "reply" in record:
        return {**record["reply"], **ago}
    if "abandoned" not in record:
        return {"ok": False, "code": "script_running", "error": "The previous script has not ended", **ago,
                "hint": RUNNING_HINT}
    from .script_runner import _compact_operations

    def told(record):
        output = record["abandoned"]["output"].decode("utf-8", "ignore")
        return {"ok": False, "code": "client_cancelled", "error": "The client cancelled the call before the script ended",
                "seconds_ago": round(time.monotonic() - record["at"]), "output": output[-ABANDONED_OUTPUT_LIMIT:],
                **({"output_truncated": True} if len(output) > ABANDONED_OUTPUT_LIMIT else {}),
                "operations": _compact_operations(record["abandoned"]["operations"])}
    unknown = any(entry["status"] == "unknown" for entry in record["abandoned"]["operations"])
    return {**told(record), **({"earlier": [told(before) for before in earlier]} if earlier else {}),
            "hint": ABANDONED_HINT.format(
                unknown=" The one marked unknown was in flight and may have taken effect." if unknown else "",
                earlier=" earlier lists the scripts it stopped waiting for before that one, oldest first." if earlier
                else "")}


def _script_before(scripts: list[dict]) -> dict | None:
    """The record that browser.last_script tells a script starting now, from scripts, which this prunes.

    A script that is still running, if there is one: a client seldom runs two scripts of a session
    at once, so it has probably stopped waiting for that one. Such a script is marked lost, and
    once it has ended its record comes before that of any script after it, once: the scripts an
    agent runs while it waits for the lost one must not replace its reply. Else the script that
    ended last.
    """
    def running(record):
        return "reply" not in record and "abandoned" not in record
    for record in scripts:
        if running(record):
            record["lost"] = True
    ended = sorted((record for record in scripts if not running(record)), key=lambda record: record["at"])
    unread = [record for record in ended if record.get("lost") and not record.get("read")]
    before = next((record for record in reversed(scripts) if running(record)), None)
    if before is None and ended:
        before = (unread or ended)[-1]
        before["read"] = True
    # Kept: those still running, the lost ones not yet read, the cancelled ones no reply has
    # carried, and the one that ended last.
    scripts[:] = [record for record in scripts if running(record) or record is ended[-1]
                  or record.get("lost") and not record.get("read")
                  or "abandoned" in record and not record.get("told")]
    return before


def _cancelled_scripts(scripts: list[dict]) -> dict | None:
    """previous_script for a reply: the last script the client cancelled that no reply has carried,
    with those before it. Each is carried once."""
    cancelled = [record for record in scripts if "abandoned" in record and not record.get("told")]
    for record in cancelled:
        record["told"] = True
    return _last_script(cancelled[-1], cancelled[:-1]) if cancelled else None


def session_tools(session) -> set[str]:
    return _SESSION_TOOLS.get(session, set()) if session is not None else set()


def _compact_success_trace(result):
    """Factor out repeated fields only on the wire; leave recovery records untouched."""
    ops = result.get("operations")
    if not result.get("ok") or not isinstance(ops, list) or len(ops) < 2:
        return result
    tab_id = ops[0].get("tab_id")
    if tab_id is None or any(op.keys() != {"route", "status", "tab_id"} or op["status"] != "ok"
                             or op["tab_id"] != tab_id for op in ops):
        return result
    trace = {"status": "ok", "tab_id": tab_id, "routes": [op["route"] for op in ops]}
    return {**result, "operations": trace}


def _compact_json(result) -> TextContent:
    """Unindented JSON text: every result is resent with each later model request (#136)."""
    text = json.dumps(result, separators=(",", ":"), ensure_ascii=False, default=str)
    return TextContent(type="text", text=text)


def _mcp_errors(function):
    """Return dict results as compact JSON text; failed results become MCP errors (isError).

    Dicts inside list results (screenshot metadata) are compacted too and a tools.Image becomes
    image content; other items are left to FastMCP.
    """
    @functools.wraps(function)
    def call(*args, **kwargs):
        result = function(*args, **kwargs)
        if isinstance(result, list):
            if any(isinstance(item, tools.Image) for item in result) and (session := mcp.session()) is not None:
                _SESSION_LAST_PREVIEW.pop(session, None)
            return [_compact_json(item) if isinstance(item, dict)
                    else McpImage(data=item.data, format=item.format) if isinstance(item, tools.Image)
                    else item for item in result]
        if not isinstance(result, dict):
            return result
        return CallToolResult(content=[_compact_json(result)], isError=_failed(result))

    if function.__name__ == "browser_tabs":
        @functools.wraps(function)
        async def tabs_call(*args, **kwargs):
            if kwargs.get("action", args[0] if args else "list") == "request":
                # Without elicitation the browser prompt waits 30s. Keep MCP EOF/cancellation runnable so
                # lifespan teardown can revoke the session while this bounded HTTP request is outstanding.
                return await anyio.to_thread.run_sync(functools.partial(call, *args, **kwargs),
                                                     abandon_on_cancel=True)
            return call(*args, **kwargs)
        return tabs_call
    return call


# ── Approval through MCP elicitation (#376, docs/api-reference.md#ask-before-act) ──
# A direct call held for the user's approval (needs_user, state.reason approval) returns a confirm
# token. When the client declared form elicitation at initialize, the server asks the user in the
# client's prompt and, on Approve, repeats the identical call with the token itself, so the model
# never receives a token and cannot approve itself (#374). The repeat tells the bridge so
# (APPROVAL_HEADER), for its audit log. Containers cannot confirm a step (the bridge honors tokens
# on direct calls only): their results lose every token, and a direct call of the held step asks.
# Without elicitation the token stays in the result, a guard against accidents only.

# The prompt closes this long before the token expires, so the repeat still finds it valid.
ELICITATION_MARGIN_SECONDS = 5
# While the prompt is open, a call that sent a progressToken gets a progress notification this
# often, so a client that resets its request timeout on progress keeps waiting.
ELICITATION_PROGRESS_SECONDS = 10
# The prompt shows the call's other arguments up to this many characters.
APPROVAL_ARGUMENTS_CHARS = 500
APPROVAL_SCHEMA = {"type": "object", "required": ["decision"], "properties": {
    "decision": {"type": "string", "title": "Decision", "enum": ["Approve", "Decline"]}}}
# Completion prompts only (#494): the client's own Accept answers Done, its Decline Can't.
# Approval prompts always require an explicit decision field, regardless of client identity.
ONE_STEP_SCHEMA = {"type": "object", "properties": {}}
ONE_STEP_ACCEPT = "Accept or Continue"
# Clients whose completion prompts keep a field to choose in. Codex auto-accepts a prompt without fields when its
# permission prompts are auto-approved (approval_policy never with full access, or a tool set to always
# allow) and declines one with a required field; it submits that field with one Enter.
FIELD_PROMPT_CLIENTS = {"codex-mcp-client"}
# Legacy per-tool approval heuristic (#494/#525); handoffs no longer infer provenance from timing (#540).
CLIENT_POLICY_SECONDS = 1
# Per-tool popup wait: bridge.HANDOFF_WAIT_SECONDS and a margin. Not the handoff response budget.
HANDOFF_WAIT_SECONDS = 135
# Bound the handoff's concurrent prompts, including unsupported/policy-driven clients without a responder.
# Cleanup has its own small bound and never starts a bridge or grants permission.
HANDOFF_RESPONSE_SECONDS = 30
HANDOFF_CLEANUP_SECONDS = 5
DECISION_HINTS = {
    "declined": "The held action did not run: the user declined it in the approval prompt. Do not repeat it; "
                "ask the user what to do instead, or work in a tab of your own.",
    "cancelled": "The held action did not run: the approval prompt was dismissed or timed out without an answer. "
                 "Ask the user whether to go ahead; calling the tool again asks them again.",
}
UNMATCHED_APPROVAL_HINT = ("The action the user approved did not run: repeated, it no longer matched what they "
                           "approved (state.tokenRejected), so the page or tab changed. What the call did before "
                           "it (filled) stays done. Check the page, then call the tool again to ask again.")
CONTAINER_APPROVAL_HINT = ("Nothing ran: this step needs the user's approval, which only a direct call of the tool "
                           "that does it can ask for. Make that call; the user is asked to approve it there.")
# Why a call was held, by state.detail, for the prompt.
_HELD_BECAUSE = {"user_tab": "the agent did not open this tab", "confirmation_required": "ask-before-act"}
# Set while the MCP server repeats a call the user approved in the prompt: its bridge requests carry
# APPROVAL_HEADER.
_approval_repeat: ContextVar[bool] = ContextVar("kitsune_approval_repeat", default=False)


def _elicits(session) -> bool:
    """Whether the client declared form elicitation at initialize (an empty elicitation capability is
    form mode) and this MCP SDK sends it (ServerSession.elicit_form). The SDK sends it on any negotiated
    protocol version; clients declare the capability from 2025-06-18 on."""
    params = session.client_params
    elicitation = getattr(params.capabilities, "elicitation", None) if params is not None else None
    return (hasattr(session, "elicit_form") and elicitation is not None
            and (getattr(elicitation, "form", None) is not None or getattr(elicitation, "url", None) is None))


def _one_step(session) -> bool:
    """Whether the client's prompts are one step (ONE_STEP_SCHEMA): every client not in FIELD_PROMPT_CLIENTS."""
    params = session.client_params
    info = getattr(params, "clientInfo", None) if params is not None else None
    return getattr(info, "name", None) not in FIELD_PROMPT_CLIENTS


def _json_payload(result, marker='"confirmToken"') -> dict | None:
    """The JSON object of a tool result made by _compact_json whose text has marker (by default, that
    names a confirm token), else None."""
    if not isinstance(result, CallToolResult) or len(result.content) != 1 or result.content[0].type != "text":
        return None
    if marker not in result.content[0].text:  # most results: no need to parse them
        return None
    try:
        payload = json.loads(result.content[0].text)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _needs_recovery(result) -> bool:
    """Whether a tool result is one browser_recover continues (#698): at any depth, a needs_user stop
    (a direct call's, or a script's failed_operation), a needs_user hint of the page, a resume_token,
    or a hint that names browser_recover (_surface_hint), such as dialog_open's."""
    def stopped(value) -> bool:
        if isinstance(value, dict):
            return (value.get("code") == "needs_user" or isinstance(value.get("needs_user"), dict)
                    or "resume_token" in value
                    or (isinstance(value.get("hint"), str) and "browser_recover" in value["hint"])
                    or any(stopped(item) for item in value.values()))
        return isinstance(value, list) and any(stopped(item) for item in value)

    content = result.content if isinstance(result, CallToolResult) else result[0] if isinstance(result, tuple) \
        else result
    for item in content if isinstance(content, (list, tuple)) else ():
        text = getattr(item, "text", None)
        if not isinstance(text, str) or not any(marker in text for marker in (
                '"needs_user"', '"resume_token"', "browser_recover")):
            continue  # most results: no need to parse them
        try:
            if stopped(json.loads(text)):
                return True
        except ValueError:
            pass
    return False


def _with_payload(result: CallToolResult, payload: dict) -> CallToolResult:
    return result.model_copy(update={"content": [_compact_json(payload)]})


def _held_with_token(payload) -> bool:
    state = payload.get("state") if isinstance(payload, dict) and payload.get("code") == "needs_user" else None
    return isinstance(state, dict) and state.get("reason") == "approval" and isinstance(state.get("confirmToken"), str)


def _hold_key(held: dict) -> tuple:
    """Which request of the call a hold is: its action and params as the call sent them, whichever
    tab they resolved to; a user_tab hold, which names neither, by its tab."""
    state = held["state"]
    if "params" in state:
        return state.get("detail"), state.get("action"), json.dumps(state["params"], sort_keys=True, default=str)
    return state.get("detail"), state.get("tabId")


def _without_token(state: dict) -> dict:
    return {key: value for key, value in state.items() if key not in ("confirmToken", "expiresInSeconds")}


def _without_tokens(value):
    """value without confirm tokens: each held step it reports asks for a direct call instead."""
    if isinstance(value, list):
        return [_without_tokens(item) for item in value]
    if not isinstance(value, dict):
        return value
    held = _held_with_token(value)
    value = {key: _without_tokens(item) for key, item in value.items() if key != "confirmToken"}
    if held:
        value.update(state={**_without_token(value["state"]), "approval": "elicitation"}, hint=CONTAINER_APPROVAL_HINT)
    return value


def _unapproved(held: dict, decision: str | None, hint: str) -> dict:
    """The held result the user did not approve, without its token."""
    state = {**_without_token(held["state"]), "approval": "elicitation"}
    if decision:
        state["decision"] = decision
    return _without_tokens({**held, "state": state, "hint": hint})


def _approval_message(name: str, arguments: dict, state: dict) -> str:
    """The prompt: what the call does, to which element and tab, with which arguments, and why it was
    held. The model's element description is labeled as the agent's: only the ref or selector is
    what the call acts on."""
    params = state.get("params") if isinstance(state.get("params"), dict) else {}
    target = next((str(value) for value in (arguments.get("target"), arguments.get("ref"), arguments.get("selector"),
                                            params.get("ref"), params.get("selector")) if value), None)
    rest = {key: value for key, value in arguments.items()
            if key not in ("target", "ref", "selector", "element", "confirm_token")}
    rest = json.dumps(rest, ensure_ascii=False, default=str)
    if len(rest) > APPROVAL_ARGUMENTS_CHARS:
        rest = rest[:APPROVAL_ARGUMENTS_CHARS - 1] + "…"
    tab = " - ".join(str(state[key]) for key in ("title", "url") if state.get(key))
    why = _HELD_BECAUSE.get(state.get("detail"), "it needs your approval")
    if state.get("description"):
        why += f": it {state['description']}"
    lines = [state.get("message") or "Allow this action?", f"Tool: {name}"]
    lines += [f"Target: {target}"] if target else []
    lines += [f"Agent's description of the target: {arguments['element']}"] if arguments.get("element") else []
    lines += [f"Arguments: {rest}"] if rest != "{}" else []
    lines += [f"Tab: {tab}"] if tab else []
    lines += [f"Held because {why}."]
    approve = "Approve"
    if state.get("detail") == "tab_handoff":
        lines += [f"{approve} hands this tab to this client until you take it back in the Kitsune popup or the "
                  "session ends. Later writes need no handoff prompt; Decline leaves the tab yours."]
        return "\n".join(lines)
    lines += [f"{approve} runs this action once; Decline leaves it undone."]
    return "\n".join(lines)


async def _keep_alive(session, request, message):
    """Send a progress notification every ELICITATION_PROGRESS_SECONDS, until cancelled."""
    progress_token = request.meta.progressToken
    # One count for a request: a script and an approval prompt inside it both send progress, and
    # the values of one token have to increase (#775).
    sent = _progress.get() or itertools.count(1)
    while True:
        await anyio.sleep(ELICITATION_PROGRESS_SECONDS)
        await session.send_progress_notification(progress_token, next(sent), message=message,
                                                 related_request_id=request.request_id)


def _sends_progress(request) -> bool:
    return request is not None and request.meta is not None and request.meta.progressToken is not None


async def _elicit(session, request, message: str, schema: dict, seconds: float, waiting: str, prompt: str):
    """The client's answer to a form prompt (an ElicitResult), or None when it failed or went unanswered
    for seconds. waiting is the progress message meanwhile; prompt names it when it is closed unanswered."""
    answer = elicitation_id = None
    answered = False
    waited = anyio.move_on_after(seconds)
    try:
        async with anyio.create_task_group() as group:
            if _sends_progress(request):
                group.start_soon(_keep_alive, session, request, waiting)
            with waited:
                # The id the SDK's send_request gives the elicitation request, to cancel it unanswered.
                elicitation_id = getattr(session, "_request_id", None)
                try:
                    answer = await session.elicit_form(message, schema, related_request_id=request.request_id)
                except (McpError, ValueError):  # the client failed it, or answered outside the schema
                    pass
                answered = True
            group.cancel_scope.cancel()
    finally:
        if not answered and elicitation_id is not None:
            # Timed out, or the client cancelled the tool call: close the client's prompt, as an answer
            # after this counts for nothing.
            reason = f"The {prompt} timed out" if waited.cancelled_caught else "The tool call was cancelled"
            with anyio.CancelScope(shield=True):
                try:
                    await session.send_notification(ServerNotification(CancelledNotification(
                        params=CancelledNotificationParams(requestId=elicitation_id, reason=reason))),
                        related_request_id=request.request_id)
                except (anyio.BrokenResourceError, anyio.ClosedResourceError):  # the client is gone
                    pass
    return answer


def _choice(answer, field: str, choices: dict, accepted: str | None = None, failed: str | None = "cancelled"):
    """What a prompt's answer chose: accepted on a one-step prompt (accepted given), else choices[its field's
    value]; "declined", "cancelled" (dismissed) or failed (no answer)."""
    if answer is None:
        return failed
    if answer.action == "cancel":
        return "cancelled"
    if answer.action == "decline":
        return "declined"
    if accepted is not None:
        return accepted
    return choices.get((answer.content or {}).get(field), "cancelled")


async def _ask_user(session, request, name: str, arguments: dict, state: dict, limit=None,
                    failed: str | None = "cancelled", explicit_only: bool = False):
    """Ask the user about a held call: "approved", "declined", "cancelled" (dismissed), or failed when the
    prompt failed or got no answer until the token's expiresInSeconds less ELICITATION_MARGIN_SECONDS, or
    limit seconds. explicit_only accepts a submitted field only; bare protocol refusals have no provenance."""
    seconds = max(1, (state.get("expiresInSeconds") or 0) - ELICITATION_MARGIN_SECONDS)
    if limit is not None:
        seconds = min(seconds, limit)
    answer = await _elicit(session, request, _approval_message(name, arguments, state),
                           APPROVAL_SCHEMA, seconds,
                           "Waiting for the user's approval", "approval prompt")
    choices = {"Approve": "approved", "Decline": "declined"}
    if explicit_only:
        if answer is None or answer.action != "accept":
            return failed
        return choices.get((answer.content or {}).get("decision"), failed)
    return _choice(answer, "decision", choices, failed=failed)


def _first_answer(answered: dict, lost: list) -> dict | None:
    """The result once the client's answer reached the extension (#494, #525); None to take the popup's.

    Either side's reply can come back first. The popup's wait returning "cancelled" only means the
    client's answer settled the request, which answered reports (an approval, or the decline it
    gave); a decline the user gave in the popup first stands. answered "cancelled" while the popup's
    wait is still open means the popup settled it: that wait returns its answer (None)."""
    if answered.get("ok"):
        return answered
    popup = lost[0] if lost else None
    if popup is not None and (popup.get("state") or {}).get("decision") not in (None, "cancelled"):
        return popup
    if popup is None and (answered.get("state") or {}).get("decision") == "cancelled":
        return None
    return answered


# Per-tool approvals (#525): Allow once, Allow for this session, or Decline.
TOOL_APPROVAL_SCHEMA = {"type": "object", "required": ["decision"], "properties": {
    "decision": {"type": "string", "title": "Decision",
                 "enum": ["Allow once", "Allow for this session", "Decline"]}}}


async def _ask_tool(session, request, tool: str, summary: str, state: dict):
    """Ask the user to allow tool: "once", "session", "declined", "cancelled", or None (no answer)."""
    seconds = max(1, (state.get("expiresInSeconds") or 0) - ELICITATION_MARGIN_SECONDS)
    lines = [f"Allow the agent to use {tool}?", f"Arguments: {summary}" if summary not in ("", "{}") else None,
             "You require approval for this tool in the Kitsune extension's options.",
             "Allow once allows it for this call; Decline does not run it.",
             "Allow for this session also allows its later calls from this client."]
    answer = await _elicit(session, request, "\n".join(line for line in lines if line),
                           TOOL_APPROVAL_SCHEMA, seconds,
                           "Waiting for the user's approval", "approval prompt")
    return _choice(answer, "decision", {"Allow once": "once", "Allow for this session": "session",
                                        "Decline": "declined"}, failed=None)


# ── browser_ask_user (#376, docs/api-reference.md#browser_ask_userreason-message-tab_idnone) ──
# The bridge answers browser_ask_user with a needs_user stop (reason agent_request). On a client with
# form elicitation the server asks the user in the client's prompt, Done (Accept) or Can't (Decline)
# (_answered); without it the stop returns at once, for the agent to ask in its reply.
ASK_USER_SECONDS = RESUME_WAIT_SECONDS
ASK_USER_SCHEMA = {"type": "object", "required": ["answer"], "properties": {
    "answer": {"type": "string", "title": "Answer", "enum": ["Done", "Can't"]}}}
REQUEST_HINTS = {
    "declined": "The user answered that they cannot do it. Do not ask again for the same thing; tell them what "
                "you could not finish, or ask what to do instead.",
    "cancelled": "The prompt was dismissed or timed out without an answer. Ask the user in your reply.",
}
UNASKED_REQUEST_HINT = _surface_hint("browser_resume asked nothing with wait=0. Resume with a wait to ask the "
                                     "user in the client's prompt.")


def _request_message(state: dict, one_step: bool = False) -> str:
    """The prompt: the agent's message, labeled as the agent's, and its tab. one_step names the client's
    Accept and Decline instead of the Done and Can't choices."""
    tab = " - ".join(str(state[key]) for key in ("title", "url") if state.get(key))
    lines = [f"The agent asks: {state.get('message')}"] + ([f"Tab: {tab}"] if tab else [])
    if state.get("credential"):
        lines.append(login.USER_LINE.format(code=state["credential"]["code"]))
    done, cannot = (ONE_STEP_ACCEPT, "Decline") if one_step else ("Done", "Can't")
    return "\n".join(lines + [f"{done} tells the agent you did it; {cannot} tells it you could not."])


def _user_done(state: dict, via: str, submitted: bool = True, stayed: bool = False) -> dict:
    """browser_ask_user's result once the user is done: they answered Done in the prompt (via
    "elicitation"), what it asked for is gone from the tab (via "page"), or they typed the sign-in in a
    terminal (via "credentials", #717; submitted false when the page had no form to submit; stayed true
    when the page stayed on the sign-in URL with another input such as a site security check, #741)."""
    hint = ("The sign-in was submitted, but the page stayed on the sign-in URL with another input "
            "(such as a site security check). Check the page (browser_snapshot) and ask the user "
            "to complete it in the browser if needed." if stayed else
            "Check the page (browser_snapshot) before going on." if submitted else
            "The sign-in fields are filled but not submitted: press the page's sign-in button, then "
            "check the page (browser_snapshot).")
    return {"ok": True, "answer": "done", "via": via, "reason": state.get("detail"),
            **({"tabId": state["tabId"]} if "tabId" in state else {}),
            **({} if submitted else {"submitted": False}),
            **({"stayed": True} if stayed else {}),
            "hint": hint}


def _request_ended(held: dict, ended: dict) -> CallToolResult:
    """browser_resume's result for browser_ask_user's stop once it ended (PAGE_STATE_CHECKS): done, or the
    stop with state.decision declined when the user answered no in the terminal (#717)."""
    if ended["via"] == "declined":
        declined = {**held, "state": {**held["state"], "decision": "declined"}, "hint": REQUEST_HINTS["declined"]}
        return CallToolResult(content=[_compact_json(declined)], isError=True)
    return CallToolResult(content=[_compact_json(_user_done(held["state"], **ended))])


# ── Direct-call checkpoints (#376, docs/checkpoint-resume.md#direct-calls) ──
# A direct call that stops on needs_user the user did not resolve in the call (no elicitation, or the
# prompt was declined, dismissed or timed out) keeps a checkpoint in this MCP server, under the bridge's
# rules for container checkpoints: in memory only, at most RESUME_MAX_CHECKPOINTS, each expiring
# RESUME_TTL_SECONDS after its call, holding the tool, its arguments, the held result and the current
# tab, and only a hash of its resume_token. Its call is the audit call id the bridge gave the hold, so
# it names no container call. Another MCP server, or this one after a restart, cannot resume it.
RESUME_MAX_CHECKPOINTS = 20  # bridge.RESUME_MAX_CHECKPOINTS
RESUME_TTL_SECONDS = 30 * 60  # bridge.RESUME_TTL_SECONDS


def _hint_gone(reason: str):
    def gone(state: dict) -> dict | None:
        """How the stop on tab state.tabId ended, else None. {via: "page"}: the tab no longer shows the
        needs_user hint of reason; a failed read is not that. For a sign-in with a code (state.credential,
        #717), how `kitsune login` ended comes first: {via: "credentials", submitted} or {via: "declined"}."""
        code = (state.get("credential") or {}).get("code")
        result = tools._post("/api/needs-user", {"tabId": state["tabId"], **({"credential": code} if code else {})},
                             timeout=10)
        credential = result.get("credential") or {}
        if credential.get("status") == "done":
            return {"via": "credentials", "submitted": credential.get("submitted") is not False,
                    **({"stayed": True} if credential.get("stayed") else {})}
        if credential.get("status") == "declined":
            return {"via": "declined"}
        if credential.get("status") == "started":  # between two pages of the sign-in: not done yet
            return None
        gone = not _failed(result) and (result.get("needs_user") or {}).get("reason") != reason
        return {"via": "page"} if gone else None
    return gone


def _terminal_sign_in(state: dict) -> dict | None:
    """How `kitsune login` ended the sign-in of state.credential, else None: also when the page shows the
    user signed in there, which the client's open prompt is still asked about."""
    ended = PAGE_STATE_CHECKS["sign_in"](state)
    return ended if ended and ended["via"] != "page" else None


# needs_user reasons the page resolves (sign_in, human_check) -> check(state), how it ended once the
# user is done: browser_resume polls it every PAGE_STATE_POLL_SECONDS for up to its wait, then runs the
# call again (browser_ask_user's returns done). A stop without a check (_page_reason) gets no checkpoint.
PAGE_STATE_CHECKS: dict = {reason: _hint_gone(reason) for reason in ("sign_in", "human_check")}
PAGE_STATE_POLL_SECONDS = 1
RESUME_HINTS = {reason: _surface_hint(hint) for reason, hint in {
    "elicitation": "If the user wants it done later, browser_resume(call, resume_token) asks them again in the "
                   "approval prompt and continues the call once they approve.",
    "token": "browser_resume(call, resume_token) checks the hold again and returns at once: it continues the "
             "call only if the hold no longer applies, as calling the tool again would.",
    "page": "Tell the user what to do (state.message), then call browser_resume(call, resume_token): it waits "
            "up to wait seconds for the page to show the user is done, then continues the call.",
    "ask": "browser_resume(call, resume_token) asks the user again in the client's prompt.",
}.items()}
UNASKED_APPROVAL_HINT = _surface_hint("The held action did not run: browser_resume asked nothing with wait=0. "
                                      "Resume with a wait to ask the user in the approval prompt.")
_direct_checkpoints: dict[int, dict] = {}  # call id -> checkpoint, oldest first
_checkpoint_clock = time.monotonic


def _resume_token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _drop_expired_checkpoints() -> None:
    now_s = _checkpoint_clock()
    for call in [c for c, checkpoint in _direct_checkpoints.items() if checkpoint["expires"] <= now_s]:
        del _direct_checkpoints[call]


def _save_direct_checkpoint(call: int, **checkpoint) -> str:
    """Keep a direct call's checkpoint under call, replacing an older one; return its new resume_token."""
    token = secrets.token_urlsafe(24)
    _drop_expired_checkpoints()
    _direct_checkpoints.pop(call, None)
    _direct_checkpoints[call] = {**checkpoint, "token": _resume_token_digest(token),
                                 "expires": _checkpoint_clock() + RESUME_TTL_SECONDS}
    while len(_direct_checkpoints) > RESUME_MAX_CHECKPOINTS:
        del _direct_checkpoints[next(iter(_direct_checkpoints))]
    return token


def _direct_checkpoint(call: int, token: str) -> dict | None:
    """The checkpoint of call whose resume_token is token, else None: a container's call, or another
    MCP server's, goes to the bridge."""
    _drop_expired_checkpoints()
    checkpoint = _direct_checkpoints.get(call)
    if checkpoint is None or not hmac.compare_digest(_resume_token_digest(token), checkpoint["token"]):
        return None
    return checkpoint


def _page_reason(state: dict) -> str | None:
    """The PAGE_STATE_CHECKS entry that tells when a stop on tab state.tabId is resolved, else None: its
    reason, or for browser_ask_user's stop (agent_request) what it asked for, if the tab showed it then
    (state.evidence): otherwise the check could tell nothing."""
    reason = state.get("reason")
    if reason == "agent_request":
        reason = state.get("detail") if state.get("evidence") else None
    return reason if reason in PAGE_STATE_CHECKS and type(state.get("tabId")) is int else None


async def _page_resolved(session, request, reason: str, state: dict, wait: float) -> dict | None:
    """What PAGE_STATE_CHECKS[reason] tells, within wait seconds, once the user is done; else None."""
    check = PAGE_STATE_CHECKS[reason]
    resolved = None
    async with anyio.create_task_group() as group:
        if _sends_progress(request):
            group.start_soon(_keep_alive, session, request, "Waiting for the user")
        with anyio.move_on_after(wait):
            while not (resolved := await anyio.to_thread.run_sync(check, state)):
                await anyio.sleep(PAGE_STATE_POLL_SECONDS)
        group.cancel_scope.cancel()
    return resolved


def _argument_error(name: str, error: BaseException | None) -> bool:
    """Whether error is FastMCP's validation of name's arguments, not an error inside the tool."""
    return isinstance(error, ValidationError) and error.title == f"{name}Arguments"


def _error_result(error: str, code: str, *, retryable: bool, hint: str, state: dict) -> CallToolResult:
    result = {"error": error, "code": code, "retryable": retryable, "hint": hint, "state": state}
    return CallToolResult(content=[_compact_json(result)], isError=True)


# How long a filename call waits for the client's roots/list answer before using the fallback.
ROOTS_TIMEOUT_SECONDS = 5


async def first_client_root(context) -> Path | None:
    """The first file:// root the MCP client lists, or None.

    None without a request (a direct call), with KITSUNE_OUTPUT_DIR set, when the client
    declares no roots capability, lists no file root, fails, or does not answer within
    ROOTS_TIMEOUT_SECONDS.
    """
    if os.environ.get("KITSUNE_OUTPUT_DIR"):
        return None
    try:
        session = context.session
    except ValueError:  # no MCP request
        return None
    if not session.check_client_capability(ClientCapabilities(roots=RootsCapability())):
        return None
    roots = []
    with anyio.move_on_after(ROOTS_TIMEOUT_SECONDS):
        try:
            roots = (await session.list_roots()).roots
        except McpError:
            pass
    for root in roots:
        uri = urlparse(str(root.uri))
        if uri.netloc in ("", "localhost"):  # a file root on this machine
            return Path(url2pathname(uri.path))
    return None


def _register(spec: tools.ToolSpec, function=None) -> None:
    """Register a tool of kitsune.tools; the legacy surface publishes the core group.

    Only the MCP registration marks failures as errors, runs an omitted tab_id on the current
    tab and refuses tab writes without one (no_current_tab); Python callers of kitsune.tools get
    the plain function. function replaces the tool's own
    (browser_status adds this server's tool surface).
    A registered tool outside tools/list stays reachable through the gateway.
    """
    name = spec.function.__name__
    TOOL_GROUPS[name] = spec.group
    annotations = ToolAnnotations(**spec.annotations) if spec.annotations else None
    mcp.tool(annotations=annotations)(_mcp_errors(_on_current_tab(function or spec.function)))
    if spec.group == "core":
        PUBLISHED_TOOLS.add(name)


def _gateway_headers() -> dict:
    """Name the tool browser_tools_call runs on its bridge requests, for the audit log, and the repeat
    of a call the user approved in the client's prompt."""
    name, tool, call = _gateway_call.get(), _current_tool.get(), _current_call.get()
    return {**({GATEWAY_TOOL_HEADER: name} if name else {}),
            **({TOOL_HEADER: tool} if tool else {}), **({CALL_HEADER: call} if call else {}),
            **({APPROVAL_HEADER: "elicitation"} if _approval_repeat.get() else {})}


# Every tool's bridge request carries this server's client and owner ids, user-tab protection
# and approver secret.
_client = tools.client = _SurfaceClient(user_tabs=USER_TABS, extra_headers=_gateway_headers, approver=True)


@functools.wraps(tools.browser_status)
def browser_status(diagnostics: bool = False) -> dict:
    result = tools.browser_status(diagnostics=diagnostics)
    # This server's tool surface (#171).
    result["mcp_tools"] = {"surface": "minimal" if SCRIPTING else "legacy",
                           "client": _client.client_id, "owner": _client.owner_id,
                           **({"unlisted": len(_unlisted_tools())} if GATEWAY else {})}
    return result


# Kitsune's own tools in kitsune.tools' order, then the core group.
for _spec in tools.TOOLS.values():
    _register(_spec, browser_status if _spec.function is tools.browser_status else None)


# ── Tool gateway (#227) ──
# On the legacy surface tools/list starts with the core group and these tools reach the other
# tools in the same connection. They find and run only registered tools of TOOL_GROUPS, through
# the same call_tool a direct call takes, so validation, confirmation, protected tabs, redaction and output roots apply alike. Clients may show only
# the gateway's name and annotations in their prompts: they are not the security boundary.

GATEWAY_TOOLS = frozenset({"browser_tools_search", "browser_tools_call", "browser_tools_publish"})
SEARCH_LIMIT = 10


def _unlisted_tools() -> set[str]:
    """Tools tools/list leaves out when a session starts."""
    return set(TOOL_GROUPS) - PUBLISHED_TOOLS


# The gateway exists only when it reaches something tools/list does not already show.
if SCRIPTING:
    PUBLISHED_TOOLS.intersection_update(MINIMAL_TOOLS)
GATEWAY = not SCRIPTING and bool(_unlisted_tools())


def _gateway_error(error: str, code: str, hint: str, **state) -> CallToolResult:
    result = {"error": error, "code": code, "retryable": False, "hint": hint, **({"state": state} if state else {})}
    return CallToolResult(content=[_compact_json(result)], isError=True)


# Words every tool or query has, which tell tools apart no better than nothing.
_COMMON_WORDS = frozenset({"browser", "the", "a", "an", "of", "to", "in", "on", "and", "or", "for", "with",
                           "is", "it", "this", "that", "by", "as", "at", "from", "i", "me", "my"})


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", text.lower())) - _COMMON_WORDS


def _matches(word: str, words: set[str]) -> bool:
    # "scrolling" finds "scroll": a word of four or more letters also matches by prefix.
    return any(word == other or (min(len(word), len(other)) >= 4 and
                                 (word.startswith(other) or other.startswith(word))) for other in words)


def _ranked(query: set[str], tools: dict[str, str]) -> list[str]:
    """Names of the tools (name -> description) matching the query, best first.

    A word in the name counts three times one in the description, a group name twice; words
    that many of the tools mention count less (inverse document frequency).
    """
    named = {name: _words(name.replace("_", " ")) for name in tools}
    described = {name: _words(description) for name, description in tools.items()}
    scores = dict.fromkeys(tools, 0.0)
    for word in query:
        hits = {name: 3 * _matches(word, named[name]) or _matches(word, described[name]) for name in tools}
        hits = {name: hit + 2 * (word == TOOL_GROUPS[name]) for name, hit in hits.items()}
        weight = math.log((len(tools) + 1) / (sum(map(bool, hits.values())) + 1))
        for name, hit in hits.items():
            scores[name] += weight * hit
    return [name for name in sorted(tools, key=lambda name: (-scores[name], name)) if scores[name] > 0]


def _groups_of(names) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    for name in sorted(names):
        groups.setdefault(TOOL_GROUPS[name], []).append(name)
    return groups


async def browser_tools_search(
    query: Annotated[str, Field(description='Words for what the tool should do, a tool name or a group name; '
                                            '"" lists the tools by group.')],
    limit: Annotated[int, Field(description=f"Most tools to return, 1 to {SEARCH_LIMIT}.")] = 5,
) -> CallToolResult:
    """Find tools this server has but does not list, with the schemas to call them.

    Best matches of the query against tool names, groups and descriptions come first, each
    with its full description, input schema and annotations; `listed` tells whether this
    session's tools/list has it. Run one with browser_tools_call, or add it to tools/list with
    browser_tools_publish. With no match, or an empty query, returns the tool names by group.
    """
    if not 1 <= limit <= SEARCH_LIMIT:
        return _gateway_error(f"limit must be 1 to {SEARCH_LIMIT}", "invalid_argument",
                              f"Pass a limit from 1 to {SEARCH_LIMIT}.")
    tools = await mcp.all_tools()
    candidates = _unlisted_tools()
    found = _ranked(_words(query), {name: tools[name].description or "" for name in candidates})
    if not found:
        return CallToolResult(content=[_compact_json({
            "tools": [], "matches": 0, "groups": _groups_of(candidates),
            "hint": "Search again with a name from groups, or a group name."})])
    listed = session_tools(mcp.session())
    return CallToolResult(content=[_compact_json({
        "tools": [{"name": name, "group": TOOL_GROUPS[name], "listed": name in listed,
                   **tools[name].model_dump(mode="json", exclude_none=True, include={
                       "description", "inputSchema", "annotations"})} for name in found[:limit]],
        "matches": len(found),
        "hint": "Run a tool with browser_tools_call(name, arguments)."})])


async def browser_tools_call(
    name: Annotated[str, Field(description="Tool name, as browser_tools_search returns it.")],
    arguments: Annotated[dict | None, Field(description="The tool's arguments, as its input schema describes.")] = None,
) -> CallToolResult:
    """Run a tool this server has, listed or not, exactly as a direct call to it would.

    Returns that tool's own result: its content (text or images) and error status. Its
    argument validation, confirmation tokens and every other policy apply as
    they do to a direct call; the audit log records that the call came through here.
    """
    if name in GATEWAY_TOOLS:
        return _gateway_error(f"{name} cannot run through " + _surface_hint("browser_tools_call"), "invalid_argument",
                              "Pass a direct tool's name, e.g. browser_click." if SCRIPTING
                              else f"Call {name} directly.")
    if name not in TOOL_GROUPS:
        return _gateway_error(f"Unknown tool: {name}", "unknown_tool",
                              "Use an existing direct tool name; help on the Python method describes its operation."
                              if SCRIPTING else "browser_tools_search lists the tools this server has.")
    if SCRIPTING and arguments is None:
        tool = (await mcp.all_tools())[name]
        return CallToolResult(content=[_compact_json(tool.model_dump(
            mode="json", exclude_none=True, include={"name", "description", "inputSchema", "annotations"}))])
    arguments = arguments or {}
    if "ref" in arguments and "target" not in arguments:
        # Snapshots print [ref=e12]; Playwright MCP calls the argument ref. A tool that takes target
        # gets it there (#619); one with its own ref argument keeps it.
        accepted = (await mcp.all_tools())[name].inputSchema.get("properties", {})
        if "target" in accepted and "ref" not in accepted:
            arguments = {"target": arguments["ref"], **{k: v for k, v in arguments.items() if k != "ref"}}
    token = _gateway_call.set(name)
    try:
        result = await mcp.call_tool(name, arguments)
    except Exception as error:
        # The text a direct call's error result carries (the MCP server's error result).
        return CallToolResult(content=[TextContent(type="text", text=str(error))], isError=True)
    finally:
        _gateway_call.reset(token)
    if isinstance(result, CallToolResult):
        return result
    return CallToolResult(content=list(result[0] if isinstance(result, tuple) else result))


async def browser_tools_publish(
    names: Annotated[list[str], Field(description="Tool names and/or group names.")],
) -> CallToolResult:
    """Add tools, or every tool of a group, to this session's tools/list.

    Sends notifications/tools/list_changed. Clients that do not refresh their tool list on
    it keep the old one: call the tools with browser_tools_call instead. Other sessions'
    lists do not change.
    """
    session = mcp.session()
    if session is None:
        return _gateway_error("browser_tools_publish needs an MCP session", "invalid_argument",
                              "Call it through an MCP client.")
    unlisted = _unlisted_tools()
    requested, refused = set(), []
    for entry in names:
        if entry in tools.GROUPS:
            requested |= {name for name in unlisted if TOOL_GROUPS[name] == entry}
        elif entry in unlisted:
            requested.add(entry)
        elif entry not in PUBLISHED_TOOLS:  # already listed tools need nothing
            refused.append(entry)
    if refused:
        return _gateway_error(f"Not tools or groups this server can add to tools/list: {', '.join(refused)}",
                              "tool_not_published",
                              "browser_tools_search lists the tools this server has.", names=refused)
    shown = _SESSION_TOOLS.setdefault(session, set())
    added = sorted(requested - shown)
    shown |= requested
    if added:
        await session.send_tool_list_changed()
    return CallToolResult(content=[_compact_json({
        "published": added, "notified": bool(added),
        "hint": "Clients that do not refresh tools/list on notifications/tools/list_changed keep their "
                "list; run these with browser_tools_call."})])


if GATEWAY:
    mcp.tool(annotations=ToolAnnotations(title="Search tools", readOnlyHint=True, destructiveHint=False,
                                         idempotentHint=True, openWorldHint=False))(browser_tools_search)
    # Conservative: the tools it runs range up to destructive ones.
    mcp.tool(annotations=ToolAnnotations(title="Call a tool", **DESTRUCTIVE))(browser_tools_call)
    mcp.tool(annotations=ToolAnnotations(title="Publish tools", readOnlyHint=False, destructiveHint=False,
                                         idempotentHint=True, openWorldHint=False))(browser_tools_publish)
    PUBLISHED_TOOLS |= GATEWAY_TOOLS
elif SCRIPTING:
    # Unlisted (#698): browser_recover's tool action runs it, and a direct call by name still answers.
    mcp.tool(annotations=ToolAnnotations(title="Call a tool", **DESTRUCTIVE))(browser_tools_call)


# ── browser_recover (#698) ──
# The code-first surface's one recovery tool: browser_resume, browser_ask_user and browser_tools_call
# as its actions, so the per-tool overhead of a definition is paid once. An action runs the tool
# behind it (RECOVER_ACTIONS) through call_tool, as a direct call of that tool: checkpoints,
# elicitation, per-tool approvals and the audit log see that tool. Its annotations are those of the
# most the tool action can run. tools/list has it once a result of the session needs it
# (ON_DEMAND_TOOLS, _list_on_demand).

async def browser_recover(
    action: Literal["resume", "ask", "tool"],
    call: int | None = None,
    resume_token: str | None = None,
    observed: Annotated[dict[str, str] | None, Field(
        description='resume: container step path ("0.1") -> "applied" or "not_applied"')] = None,
    wait: Annotated[float | None, Field(
        description=f"resume: seconds to wait for the user, 0-{RESUME_MAX_WAIT_SECONDS}")] = None,
    reason: Literal["sign_in", "human_check", "trusted_input", "other"] | None = None,
    message: Annotated[str | None, Field(description="ask: what the user should do, addressed to them")] = None,
    tab_id: Annotated[int | None, Field(description="ask: default current tab")] = None,
    name: Annotated[str | None, Field(description="tool: direct tool, e.g. browser_click")] = None,
    arguments: Annotated[dict | None, Field(description="tool: omit to get its schema; {} for none")] = None,
) -> CallToolResult:
    """When a script cannot go on; not for ordinary browsing.
    resume(call, resume_token): continue the stopped result that has them; nothing that ran ok is sent again.
    ask(reason, message): have the user sign in, pass a CAPTCHA (human_check), click what ignores your
    clicks (trusted_input) or choose (other).
    tool(name, arguments): run only the operation a script stopped on, with normal validation and
    approvals; never replay completed script work."""
    tool, accepted = RECOVER_ACTIONS[action]
    given = {parameter: value for parameter, value in (
        ("call", call), ("resume_token", resume_token), ("observed", observed), ("wait", wait), ("reason", reason),
        ("message", message), ("tab_id", tab_id), ("name", name), ("arguments", arguments)) if value is not None}
    called = f"browser_recover action={action}"
    foreign = [parameter for parameter in given if parameter not in accepted]
    if foreign:
        return _error_result(
            f"{called} does not take {', '.join(foreign)}", "invalid_argument", retryable=False,
            hint=f"Nothing was sent. Pass only the arguments of action {action}, in state.arguments.",
            state={"action": action, "unknown": foreign, "arguments": list(accepted)})
    try:
        mcp._tool_manager.get_tool(tool).fn_metadata.arg_model.model_validate(given)
    except ValidationError as error:
        return mcp._invalid_arguments(tool, given, error, called)
    if action == "tool":
        return await browser_tools_call(**given)
    result = await mcp.call_tool(tool, given)
    if isinstance(result, CallToolResult):
        return result
    return CallToolResult(content=list(result[0] if isinstance(result, tuple) else result))


def _paused_refusal() -> dict | None:
    """The refusal of a command while the user has Kitsune paused (#762), else None. The bridge's
    status says whether; the refusal is the one a read gets, asked for only then. A script does not
    start on it: its local Python would run although every browser call is refused."""
    try:
        status = _client.request("GET", "/api/status", start_bridge=False, timeout=5)
        if not isinstance(status, dict) or status.get("paused") is not True:
            return None
        refusal = _client.request("GET", "/api/tabs", start_bridge=False, timeout=5)
    except Exception:  # no bridge yet, or it stopped: nothing is paused
        return None
    return refusal if isinstance(refusal, dict) and refusal.get("code") == "paused_by_user" else None


def _viewed_tab_id() -> int | None:
    """The one tab the user views, for a script's tab without an MCP selection; None if unclear."""
    try:
        listed = _client.request("GET", "/api/tabs", start_bridge=False, timeout=5)
    except Exception:  # the script then reports tab None, as before
        return None
    active = [tab.get("id") for tab in (listed or {}).get("tabs") or [] if tab.get("active")]
    return active[0] if len(active) == 1 and type(active[0]) is int else None


def _helpers_hint(tab_ids, shown: set[str]) -> str | None:
    """The site helpers line for a script's tabs, naming each helper domain once per session (#743).

    Nothing is requested without a helper file not yet named, so results without one are unchanged.
    A file the user has not approved as it is stays unnamed (#764).
    """
    if not tab_ids or not site_helpers.available(HELPERS_DIRECTORY) - shown:
        return None
    try:
        listed = _client.request("GET", "/api/tabs", start_bridge=False, timeout=5)
    except Exception:
        return None
    urls = {tab.get("id"): tab.get("url") for tab in (listed or {}).get("tabs") or [] if isinstance(tab, dict)}
    return site_helpers.hint(HELPERS_DIRECTORY, [urls.get(tab_id) for tab_id in sorted(tab_ids)], shown, _client)


async def browser_run_python(
    code: Annotated[str, Field(description="Python. Clicks wait for the UI. Time intervals from call start with time.monotonic().",
                               min_length=1, max_length=64000)],
    timeout: Annotated[float, Field(description="Seconds incl. browser calls (max 120). Checkpoint long writes.", gt=0, le=120)] = 30,
) -> CallToolResult:
    """Browse in Python, many steps per call. Trusted local Python with host file/network
    access, NOT a sandbox. Variables reset each call; tabs persist; time/re/json are preloaded. Return
    JSON in result or print it (16 KB in all: filter in Python, state coverage), or an image:
    result = tab.screenshot(preview=True). tab is the current, else the viewed tab (None if several windows).
    browser.tabs() -> list[dict] (id, url, title, owned); browser.tab(t["id"]) -> Tab;
    browser.new_tab(url) -> Tab; tab never changes, so later scripts use browser.tab(tab_id).
    Targets: refs (e12), CSS, text=, role=.
    Reads: tab.snapshot(target=None, max_depth=None, text=False) -> str; text() -> str;
    forms() -> list[dict]; info() -> dict; find(query: a description) -> list[dict];
    query(selector: CSS, fields=None, limit=None: 50) -> list[dict].
    Actions -> dict; r['snapshot'] holds what changed, with refs (the new page after navigating):
    click(target, expect=None); double_click; hover; drag(source, destination); fill(target, value) replaces;
    type(target, text) appends; check(target, True); select_option(target, value, by_text=False);
    press(key, target=None: use focus, repeat=1); navigate(url). No snapshot: fill_form({target: value});
    select_text(target); scroll('down', 500, target=None); back(); close();
    handle_dialogs(accept=True) before a confirm to accept (else dismissed).
    wait_for(text= | text_gone= | target= | url=, timeout=10000) -> dict; raises TimedOut.
    Example: tab.fill('e12', 'Ada'); r = tab.click('e15'); result = r['snapshot'].
    A script that prints nothing and sets no result returns its last action's snapshot.
    See help(tab.query). Max 100 calls. A failed read or wait raises
    KitsuneError (catchable); other failures stop the script: follow the hint, do not replay.
    """
    from .script_runner import run_python
    async def approve(tool):
        # A script request the user's per-tool approval refused (#525): ask, then send it again.
        refused = await mcp.tool_approval(tool, {"via": "browser_run_python"})
        return True if refused is None else refused

    if paused := await anyio.to_thread.run_sync(_paused_refusal):
        return CallToolResult(content=[_compact_json(paused)], isError=True)
    tab_id = playwright_tools._current_tab
    if tab_id is None:
        tab_id = await anyio.to_thread.run_sync(_viewed_tab_id)
    # #682: the rendering state of direct navigates and new tabs reaches the next script that starts.
    used_tabs = {tab_id} if tab_id is not None else set()
    session = mcp.session()
    request = mcp._mcp_server.request_context if session is not None else None
    # #775: this call's record is there while it runs, so a script that starts while a lost one
    # is still running is told that, and not the reply of the script before it.
    scripts = _SESSION_SCRIPTS.setdefault(session, []) if session is not None else []
    last = _last_script(_script_before(scripts))
    mine = {"at": time.monotonic()}
    scripts.append(mine)

    def abandon(record):
        mine.update(at=time.monotonic(), abandoned=record)

    _progress.set(itertools.count(1))  # shared with the keep-alive of an approval prompt in the script
    error = None
    shown: list[ImageContent] = []
    async with anyio.create_task_group() as group:
        # #775: a client that resets its request timeout on progress keeps waiting for a long script.
        if _sends_progress(request):
            group.start_soon(_keep_alive, session, request, "The script is running")
        try:
            result = await run_python(code, _client, timeout=timeout, tab_id=tab_id, approve=approve,
                                      rendering_tabs=tools.rendering_tabs, helpers=HELPERS_DIRECTORY,
                                      used_tabs=used_tabs, on_abandon=abandon, last_script=last)
            image = result.pop("image", None)
            # #698, #802: an image result is image content before the JSON, unless an opted-in
            # consecutive preview matched the previous preview for this tab and document.
            shown = _present_script_image(session, result, image, lost=bool(mine.get("lost")))
            # Before anything is awaited again: a cancellation from here on loses neither record.
            mine.update(at=time.monotonic(), reply=dict(result))
            # Read now, for an operation that was in flight and for a script cancelled while this one ran.
            if cancelled := _cancelled_scripts(scripts):
                result["previous_script"] = cancelled
        except Exception as raised:  # raised as itself below: the task group would wrap it in a group
            error = raised
            scripts[:] = [record for record in scripts if record is not mine]
        group.cancel_scope.cancel()
    if error is not None:
        raise error
    if HELPERS_DIRECTORY:
        named = _SESSION_HELPERS.setdefault(session, set()) if session is not None else set()
        if line := await anyio.to_thread.run_sync(_helpers_hint, used_tabs, named):
            result["helpers"] = line
    if COMPACT_OPERATIONS:
        result = _compact_success_trace(result)
    return CallToolResult(content=[*shown, _compact_json(result)], isError=_failed(result))


# The minimal surface with local Python is the default; KITSUNE_SCRIPTING=0 keeps the legacy list (#525).
if SCRIPTING:
    description = inspect.cleandoc(browser_run_python.__doc__)
    mcp.tool(description=description, annotations=ToolAnnotations(title="Run Python", **DESTRUCTIVE))(browser_run_python)
    mcp.tool(annotations=ToolAnnotations(title="Resume, ask the user or run a direct tool", **DESTRUCTIVE))(
        browser_recover)
    PUBLISHED_TOOLS.add("browser_run_python")  # browser_recover is in ON_DEMAND_TOOLS


# FastMCP logs at INFO through Rich, so every tool call printed a line from the MCP server and
# one from httpx: about 0.6 ms of CPU together (#298). Their warnings and errors still show.
PER_CALL_LOGGERS = ("mcp.server.lowlevel.server", "httpx")


def main():
    """Entry point for the Kitsune MCP server."""
    for name in PER_CALL_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    error = _client.ensure_bridge()  # warm start; tools retry if this fails
    if error:
        print(error, file=sys.stderr)
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
