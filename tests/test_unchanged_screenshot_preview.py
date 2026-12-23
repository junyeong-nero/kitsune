"""Opt-in suppression of consecutive identical screenshot previews within a tab (#802).

Verifies default explicit-image preservation, the bytes contract, per-call and env opt-in,
consecutive duplicate vs return-to-previous-state, small visual changes, changed crop/scale/format/
viewport, forced fresh capture, and isolation across clients, tabs, and documents.
"""
import base64
from datetime import timedelta
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import anyio
from mcp import types
from mcp.shared.exceptions import McpError
from mcp.shared.memory import create_connected_server_and_client_session

from kitsune import browser as kitsune_browser, playwright_tools, script_runner, server

TAB_A, TAB_B = 7, 42
PNG_A = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24 + b"STATE_A"
PNG_B = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24 + b"STATE_B"
PNG_1PX = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24 + b"STATE_a"  # single-byte difference from PNG_A
JPEG_A = b"\xff\xd8\xff\xe0" + b"\x00" * 24 + b"STATE_A"


def setUpModule():
    helpers = patch.object(server, "HELPERS_DIRECTORY", None)
    helpers.start()
    unittest.addModuleCleanup(helpers.stop)


class FakeScreenshotBridge:
    """Mutable fake bridge that returns configurable images, documents, bounds, scales, and viewports."""

    def __init__(self):
        self.requests = []
        self.images = {TAB_A: PNG_A, TAB_B: PNG_A}
        self.documents = {TAB_A: "epoch1:7:1", TAB_B: "epoch1:42:2"}
        self.viewport = {TAB_A: (1280, 720), TAB_B: (1280, 720)}
        self.bounds = {
            "#tile": {"x": 16, "y": 96, "width": 96, "height": 64},
            "#copy": {"x": 128, "y": 96, "width": 96, "height": 64},
        }
        self.include_document = True
        self.snapshot_text = '- button "Draft" [ref=e1]'
        self.on_request = None

    def __call__(self, method, route, start_bridge=True, json=None, **kwargs):
        body = dict(json or {})
        self.requests.append((method, route, body))
        if self.on_request is not None:
            self.on_request(method, route, body)
        tab_id = body.get("tabId", TAB_A)
        if route == "/api/snapshot":
            return {"ok": True, "snapshot": self.snapshot_text}
        if route == "/api/navigate":
            # New document generation on every navigation, including same-URL reload.
            prev = self.documents.get(tab_id, f"epoch1:{tab_id}:0")
            prefix, tid, gen = prev.rsplit(":", 2)
            self.documents[tab_id] = f"{prefix}:{tid}:{int(gen) + 1}"
            return {"ok": True, "url": body.get("url", "https://example.test/"), "snapshot": self.snapshot_text}
        if route in ("/api/screenshot", "/api/element-screenshot", "/api/full-page-screenshot"):
            fmt = body.get("format", "png")
            raw = JPEG_A if fmt == "jpeg" else self.images[tab_id]
            mime = "image/jpeg" if fmt == "jpeg" else "image/png"
            data_url = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
            doc = self.documents.get(tab_id) if self.include_document else None
            if route == "/api/screenshot":
                w, h = self.viewport[tab_id]
                return {"ok": True, "tabId": tab_id, **({"document": doc} if doc is not None else {}),
                        "url": f"https://example.test/{tab_id}", "width": w, "height": h, "dataUrl": data_url}
            if route == "/api/element-screenshot":
                selector = body.get("selector") or body.get("ref") or "#tile"
                bounds = dict(self.bounds.get(selector, {"x": 16, "y": 96, "width": 96, "height": 64}))
                scale = body.get("scale", 1)
                return {"ok": True, "tabId": tab_id, **({"document": doc} if doc is not None else {}),
                        "selector": "[data-kitsune-capture-1]", "bounds": bounds, "scale": scale,
                        "segments": 1, "complete": True, "dataUrl": data_url}
            w, h = self.viewport[tab_id]
            return {"ok": True, "tabId": tab_id, **({"document": doc} if doc is not None else {}),
                    "width": w, "height": h * 2, "segments": 2, "truncated": False, "dataUrl": data_url}
        return {"ok": True}


def _has_image(call_result):
    return any(isinstance(item, types.ImageContent) for item in call_result.content)


def _payload(call_result):
    text_items = [item for item in call_result.content if isinstance(item, types.TextContent)]
    return json.loads(text_items[-1].text)


class UnchangedScreenshotPreviewTests(unittest.TestCase):
    def setUp(self):
        self.bridge = FakeScreenshotBridge()
        for patcher in (
            patch.object(server.BridgeClient, "request", side_effect=self.bridge),
            patch.object(playwright_tools, "_current_tab", TAB_A),
            patch.object(server, "OMIT_UNCHANGED_PREVIEWS", False),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_env_var_parser_defaults_off_and_rejects_invalid_values(self):
        self.assertFalse(server._omit_unchanged_previews(None))
        self.assertFalse(server._omit_unchanged_previews(""))
        self.assertFalse(server._omit_unchanged_previews("0"))
        self.assertTrue(server._omit_unchanged_previews("1"))
        with self.assertRaises(ValueError):
            server._omit_unchanged_previews("true")

    def test_tab_screenshot_argument_validation_and_bytes_contract(self):
        class _DirectClient:
            def __init__(self, handler):
                self._handler = handler

            def request(self, method, route, *, json=None, timeout=15):
                return self._handler(method, route, json=json)

        tab = kitsune_browser.Browser(_DirectClient(self.bridge)).tab(TAB_A)
        with self.assertRaisesRegex(ValueError, "omit_unchanged=True requires preview=True"):
            tab.screenshot(omit_unchanged=True)
        with self.assertRaisesRegex(ValueError, "omit_unchanged must be True, False, or None"):
            tab.screenshot(preview=True, omit_unchanged="yes")  # type: ignore[arg-type]
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "shot.png"
            data = tab.screenshot(out_path, preview=True, omit_unchanged=True)
            self.assertIs(type(data), bytes)
            self.assertEqual(data, PNG_A)
            self.assertEqual(out_path.read_bytes(), PNG_A)
        # omit_unchanged is never forwarded to the bridge/extension.
        self.assertEqual(self.bridge.requests[-1][2], {"imagePreview": True, "tabId": TAB_A})

    def test_default_always_returns_images_for_consecutive_repeats(self):
        async def main():
            async with create_connected_server_and_client_session(server.mcp) as session:
                first = await session.call_tool("browser_run_python", {"code": "result = tab.screenshot(preview=True)"})
                second = await session.call_tool("browser_run_python", {"code": "result = tab.screenshot(preview=True)"})
                return first, second

        first, second = anyio.run(main)
        self.assertTrue(_has_image(first))
        self.assertTrue(_has_image(second))
        self.assertNotIn("preview_unchanged", _payload(second))

    def test_opt_in_consecutive_vs_return_to_previous_small_change_and_dom_independence(self):
        async def main():
            async with create_connected_server_and_client_session(server.mcp) as session:
                # 1. Initial capture (State A) -> shown.
                r1 = await session.call_tool("browser_run_python", {
                    "code": "data = tab.screenshot(preview=True, omit_unchanged=True)\n"
                            "print(type(data).__name__, len(data))\nresult = data"})
                # 2. DOM changes while pixels stay identical (State A, consecutive duplicate) -> omitted,
                #    but Python still receives fresh bytes and tab.snapshot() reads the updated DOM.
                self.bridge.snapshot_text = '- button "Saved" [ref=e1]'
                r2 = await session.call_tool("browser_run_python", {
                    "code": "snap = tab.snapshot()\n"
                            "data = tab.screenshot(preview=True, omit_unchanged=True)\n"
                            "print(snap, type(data).__name__, len(data))\nresult = data"})
                # 3. 1-byte / small visual change (State 1px) -> shown!
                self.bridge.images[TAB_A] = PNG_1PX
                r3 = await session.call_tool("browser_run_python", {
                    "code": "result = tab.screenshot(preview=True, omit_unchanged=True)"})
                # 4. Return to previous State A (A -> A -> 1px -> A) -> NOT consecutive, MUST be shown!
                self.bridge.images[TAB_A] = PNG_A
                r4 = await session.call_tool("browser_run_python", {
                    "code": "result = tab.screenshot(preview=True, omit_unchanged=True)"})
                # 5. Another consecutive repeat of State A -> omitted again.
                r5 = await session.call_tool("browser_run_python", {
                    "code": "result = tab.screenshot(preview=True, omit_unchanged=True)"})
                # 6. Forced fresh capture (explicit default or omit_unchanged=False) -> shown!
                r6 = await session.call_tool("browser_run_python", {
                    "code": "result = tab.screenshot(preview=True, omit_unchanged=False)"})
                # 7. browser.last_script reflects preview_unchanged on an omitted call.
                r7 = await session.call_tool("browser_run_python", {
                    "code": "result = tab.screenshot(preview=True, omit_unchanged=True)"})
                r8 = await session.call_tool("browser_run_python", {
                    "code": "result = browser.last_script"})
                return r1, r2, r3, r4, r5, r6, r7, r8

        r1, r2, r3, r4, r5, r6, r7, r8 = anyio.run(main)
        self.assertTrue(_has_image(r1))
        self.assertEqual(_payload(r1)["output"], f"bytes {len(PNG_A)}\n")

        self.assertFalse(_has_image(r2), "consecutive duplicate preview omitted when opted in")
        p2 = _payload(r2)
        self.assertTrue(p2["ok"])
        self.assertTrue(p2["preview_unchanged"])
        self.assertEqual(p2["preview"], {"tab_id": TAB_A, "kind": "viewport", "format": "png",
                                         "bytes": len(PNG_A), "width": 1280, "height": 720})
        self.assertIn("tab.snapshot()", p2["hint"])
        self.assertIn("omit_unchanged=False", p2["hint"])
        self.assertIn('button "Saved"', p2["output"], "DOM read is never skipped or inferred from pixels")
        self.assertIn(f"bytes {len(PNG_A)}", p2["output"], "bytes contract preserved in Python")

        self.assertTrue(_has_image(r3), "small visual change must show fresh image")
        self.assertTrue(_has_image(r4), "return to earlier state must show fresh image")
        self.assertFalse(_has_image(r5), "consecutive repeat after return is omitted")
        self.assertTrue(_has_image(r6), "forced fresh capture must show image")
        self.assertFalse(_has_image(r7))
        self.assertTrue(_payload(r8)["result"]["preview_unchanged"])

    def test_env_opt_in_and_explicit_image_requests_and_forced_capture(self):
        with patch.object(server, "OMIT_UNCHANGED_PREVIEWS", True):
            async def main():
                async with create_connected_server_and_client_session(server.mcp) as session:
                    r1 = await session.call_tool("browser_run_python", {"code": "result = tab.screenshot(preview=True)"})
                    r2 = await session.call_tool("browser_run_python", {"code": "result = tab.screenshot(preview=True)"})
                    # Forced fresh preview via omit_unchanged=False.
                    r3 = await session.call_tool("browser_run_python", {
                        "code": "result = tab.screenshot(preview=True, omit_unchanged=False)"})
                    # Explicit full-resolution capture (preview=False) is never suppressed and resets consecutive state.
                    r4 = await session.call_tool("browser_run_python", {"code": "result = tab.screenshot()"})
                    r5 = await session.call_tool("browser_run_python", {"code": "result = tab.screenshot(preview=True)"})
                    # Direct browser_take_screenshot always returns image and resets consecutive state.
                    r6 = await session.call_tool("browser_take_screenshot", {})
                    r7 = await session.call_tool("browser_run_python", {"code": "result = tab.screenshot(preview=True)"})
                    return r1, r2, r3, r4, r5, r6, r7

            r1, r2, r3, r4, r5, r6, r7 = anyio.run(main)
        self.assertTrue(_has_image(r1))
        self.assertFalse(_has_image(r2), "session env opt-in omits consecutive preview")
        self.assertTrue(_has_image(r3), "omit_unchanged=False forces fresh image under env opt-in")
        self.assertTrue(_has_image(r4), "non-preview explicit screenshot always delivers image")
        self.assertTrue(_has_image(r5), "preview after non-preview capture is not suppressed")
        self.assertTrue(_has_image(r6), "direct browser_take_screenshot always delivers image")
        self.assertTrue(_has_image(r7), "preview after direct browser_take_screenshot is not suppressed")

    def test_isolation_across_sessions_tabs_documents_crops_scales_formats_and_viewports(self):
        with patch.object(server, "OMIT_UNCHANGED_PREVIEWS", True):
            async def main():
                async with create_connected_server_and_client_session(server.mcp) as session_a, \
                        create_connected_server_and_client_session(server.mcp) as session_b:
                    # Baseline on Tab A in session A.
                    s1 = await session_a.call_tool("browser_run_python", {
                        "code": "result = tab.screenshot(preview=True)"})
                    # Different client/session on same tab & document -> MUST show!
                    other_session = await session_b.call_tool("browser_run_python", {
                        "code": "result = tab.screenshot(preview=True)"})
                    # Different tab with identical image bytes -> MUST show; returning to Tab A -> MUST show!
                    other_tab = await session_a.call_tool("browser_run_python", {
                        "code": f"result = browser.tab({TAB_B}).screenshot(preview=True)"})
                    back_to_tab_a = await session_a.call_tool("browser_run_python", {
                        "code": "result = tab.screenshot(preview=True)"})
                    # Same-URL navigation (new document generation, identical pixels) -> MUST show!
                    after_reload = await session_a.call_tool("browser_run_python", {
                        "code": 'tab.navigate("https://example.test/7")\nresult = tab.screenshot(preview=True)'})
                    # Changed viewport size (identical PNG bytes) -> MUST show!
                    self.bridge.viewport[TAB_A] = (1440, 900)
                    after_resize = await session_a.call_tool("browser_run_python", {
                        "code": "result = tab.screenshot(preview=True)"})
                    # Changed format (png -> jpeg) -> MUST show!
                    as_jpeg = await session_a.call_tool("browser_run_python", {
                        "code": 'result = tab.screenshot(format="jpeg", preview=True)'})
                    # Changed capture mode: viewport -> full_page -> element #tile -> element #copy!
                    full_page = await session_a.call_tool("browser_run_python", {
                        "code": "result = tab.screenshot(full_page=True, preview=True)"})
                    tile_1 = await session_a.call_tool("browser_run_python", {
                        "code": 'result = tab.screenshot(target="#tile", preview=True)'})
                    tile_repeat = await session_a.call_tool("browser_run_python", {
                        "code": 'result = tab.screenshot(target="#tile", preview=True)'})
                    # Element moved (same selector, same pixels, changed crop bounds) -> MUST show!
                    self.bridge.bounds["#tile"] = {"x": 20, "y": 96, "width": 96, "height": 64}
                    tile_moved = await session_a.call_tool("browser_run_python", {
                        "code": 'result = tab.screenshot(target="#tile", preview=True)'})
                    # Different target (#copy, identical PNG bytes) -> MUST show!
                    copy_scale_1 = await session_a.call_tool("browser_run_python", {
                        "code": 'result = tab.screenshot(target="#copy", preview=True)'})
                    # Changed scale (scale=2, identical PNG bytes!) -> MUST show!
                    copy_scale_2 = await session_a.call_tool("browser_run_python", {
                        "code": 'import base64\n'
                                'shot = browser.request("/api/element-screenshot", '
                                f'{{"tabId": {TAB_A}, "selector": "#copy", "scale": 2, "imagePreview": True}})\n'
                                'result = base64.b64decode(shot["dataUrl"].split(";base64,", 1)[1])'})
                    # Consecutive repeat at scale=2 -> omitted!
                    copy_scale_2_repeat = await session_a.call_tool("browser_run_python", {
                        "code": 'import base64\n'
                                'shot = browser.request("/api/element-screenshot", '
                                f'{{"tabId": {TAB_A}, "selector": "#copy", "scale": 2, "imagePreview": True}})\n'
                                'result = base64.b64decode(shot["dataUrl"].split(";base64,", 1)[1])'})
                    # Missing document token from bridge -> NEVER suppress!
                    self.bridge.include_document = False
                    no_doc_1 = await session_a.call_tool("browser_run_python", {
                        "code": "result = tab.screenshot(preview=True)"})
                    no_doc_2 = await session_a.call_tool("browser_run_python", {
                        "code": "result = tab.screenshot(preview=True)"})
                    return (s1, other_session, other_tab, back_to_tab_a, after_reload, after_resize,
                            as_jpeg, full_page, tile_1, tile_repeat, tile_moved, copy_scale_1,
                            copy_scale_2, copy_scale_2_repeat, no_doc_1, no_doc_2)

            results = anyio.run(main)
        (s1, other_session, other_tab, back_to_tab_a, after_reload, after_resize,
         as_jpeg, full_page, tile_1, tile_repeat, tile_moved, copy_scale_1,
         copy_scale_2, copy_scale_2_repeat, no_doc_1, no_doc_2) = results

        for label, item in (
            ("initial", s1), ("other session", other_session), ("other tab", other_tab),
            ("back to tab A", back_to_tab_a), ("after reload", after_reload),
            ("after resize", after_resize), ("jpeg format", as_jpeg), ("full_page", full_page),
            ("tile first", tile_1), ("tile moved", tile_moved), ("copy scale 1", copy_scale_1),
            ("copy scale 2", copy_scale_2), ("no doc 1", no_doc_1), ("no doc 2", no_doc_2),
        ):
            self.assertTrue(_has_image(item), f"{label} must deliver an image")

        self.assertFalse(_has_image(tile_repeat), "consecutive identical element preview omitted")
        self.assertEqual(_payload(tile_repeat)["preview"]["target"], "#tile")
        self.assertFalse(_has_image(copy_scale_2_repeat), "consecutive identical scale=2 preview omitted")
        self.assertEqual(_payload(copy_scale_2_repeat)["preview"]["scale"], 2.0)

    def test_multiple_captures_in_one_script_respect_returned_bytes_option(self):
        async def main():
            async with create_connected_server_and_client_session(server.mcp) as session:
                r1 = await session.call_tool("browser_run_python", {
                    "code": "result = tab.screenshot(preview=True, omit_unchanged=True)"})
                # Second capture has omit_unchanged=False even though bytes match the first capture.
                r2 = await session.call_tool("browser_run_python", {
                    "code": "a = tab.screenshot(preview=True, omit_unchanged=True)\n"
                            "b = tab.screenshot(preview=True, omit_unchanged=False)\n"
                            "result = b"})
                # Synthesized/unrelated PNG bytes are never matched to an earlier capture.
                r3 = await session.call_tool("browser_run_python", {
                    "code": f"tab.screenshot(preview=True, omit_unchanged=True)\nresult = {PNG_B!r}"})
                return r1, r2, r3

        r1, r2, r3 = anyio.run(main)
        self.assertTrue(_has_image(r1))
        self.assertTrue(_has_image(r2), "returning the forced capture must deliver the image")
        self.assertTrue(_has_image(r3), "non-capture PNG bytes must deliver the image")

    def test_copy_of_forced_capture_and_raw_request_after_discarded_capture(self):
        with patch.object(server, "OMIT_UNCHANGED_PREVIEWS", True):
            async def main():
                async with create_connected_server_and_client_session(server.mcp) as session:
                    r1 = await session.call_tool("browser_run_python", {
                        "code": "result = tab.screenshot(preview=True)"})
                    # (a) Returning a copy (bytearray or Path.read_bytes) of omit_unchanged=False
                    # must preserve omit_unchanged=False even under KITSUNE_OMIT_UNCHANGED_PREVIEWS=1.
                    r2 = await session.call_tool("browser_run_python", {
                        "code": "raw = tab.screenshot(preview=True, omit_unchanged=False)\n"
                                "result = bytearray(raw)"})
                    with tempfile.TemporaryDirectory() as tmp:
                        shot_path = str(Path(tmp) / "forced.png")
                        r3 = await session.call_tool("browser_run_python", {
                            "code": "from pathlib import Path\n"
                                    f"p = Path({shot_path!r})\n"
                                    "tab.screenshot(p, preview=True, omit_unchanged=False)\n"
                                    "result = p.read_bytes()"})
                    # Consecutive default preview after the copies is still omitted under env opt-in.
                    r4 = await session.call_tool("browser_run_python", {
                        "code": "result = tab.screenshot(preview=True)"})
                    # (b) A discarded tab.screenshot(preview=True, omit_unchanged=True) followed by a
                    # raw browser.request("/api/screenshot", {"imagePreview": False}) with identical
                    # bytes must attribute to the raw non-preview capture (no freed-id misattribution)
                    # and clear _SESSION_LAST_PREVIEW so the next preview is also shown.
                    r5 = await session.call_tool("browser_run_python", {
                        "code": "import base64\n"
                                "tab.screenshot(preview=True, omit_unchanged=True)\n"
                                'shot = browser.request("/api/screenshot", '
                                f'{{"tabId": {TAB_A}, "imagePreview": False}})\n'
                                'result = base64.b64decode(shot["dataUrl"].split(";base64,", 1)[1])'})
                    r6 = await session.call_tool("browser_run_python", {
                        "code": "result = tab.screenshot(preview=True, omit_unchanged=True)"})
                    return r1, r2, r3, r4, r5, r6

            r1, r2, r3, r4, r5, r6 = anyio.run(main)
        self.assertTrue(_has_image(r1))
        self.assertTrue(_has_image(r2), "bytearray copy of omit_unchanged=False must deliver image")
        self.assertTrue(_has_image(r3), "read_bytes copy of omit_unchanged=False must deliver image")
        self.assertFalse(_has_image(r4), "subsequent default preview omitted under env opt-in")
        self.assertTrue(_has_image(r5), "raw non-preview request after discarded preview must deliver image")
        self.assertTrue(_has_image(r6), "preview after raw non-preview request must not be suppressed")

    def test_lost_script_never_omits_or_poisons_session_last_preview(self):
        gate1_entered, gate1 = threading.Event(), threading.Event()
        gate3_entered, gate3 = threading.Event(), threading.Event()
        lost_presented = threading.Event()
        lost_records = []
        orig_present = server._present_script_image

        def spy_present(session, result, image, *, lost=False):
            shown = orig_present(session, result, image, lost=lost)
            if lost and image is not None:
                lost_records.append((bool(shown), dict(result)))
                lost_presented.set()
            return shown

        def on_request(method, route, body):
            if route == "/api/snapshot":
                selector = body.get("selector")
                if selector == "#gate1":
                    gate1_entered.set()
                    gate1.wait(10)
                elif selector == "#gate2":
                    gate1.set()
                    lost_presented.wait(10)
                elif selector == "#gate3":
                    gate3_entered.set()
                    gate3.wait(10)

        self.bridge.on_request = on_request
        with patch.object(server, "_present_script_image", side_effect=spy_present):
            async def main():
                async with create_connected_server_and_client_session(server.mcp) as session:
                    # Case A: lost script finishes BEFORE a newer preview of the same image (A).
                    with self.assertRaises(McpError):
                        await session.call_tool(
                            "browser_run_python",
                            {"code": 'img = tab.screenshot(preview=True, omit_unchanged=True)\n'
                                     'tab.snapshot(target="#gate1")\n'
                                     'result = img'},
                            read_timeout_seconds=timedelta(seconds=0.3),
                        )
                    await anyio.to_thread.run_sync(gate1_entered.wait, 10)
                    # Script 2 marks Script 1 lost, lets Script 1 finish first, then captures PNG_A.
                    r_after_before = await session.call_tool(
                        "browser_run_python",
                        {"code": 'tab.snapshot(target="#gate2")\n'
                                 'result = tab.screenshot(preview=True, omit_unchanged=True)'},
                    )
                    # A normal consecutive repeat after Script 2 is still omitted.
                    r_consecutive = await session.call_tool(
                        "browser_run_python",
                        {"code": "result = tab.screenshot(preview=True, omit_unchanged=True)"},
                    )

                    # Case B: lost script (capturing A) finishes AFTER a newer preview (B),
                    # then a third script captures A (B -> A transition from client's view).
                    lost_presented.clear()
                    self.bridge.images[TAB_A] = PNG_A
                    with self.assertRaises(McpError):
                        await session.call_tool(
                            "browser_run_python",
                            {"code": 'img = tab.screenshot(preview=True, omit_unchanged=True)\n'
                                     'tab.snapshot(target="#gate3")\n'
                                     'result = img'},
                            read_timeout_seconds=timedelta(seconds=0.3),
                        )
                    await anyio.to_thread.run_sync(gate3_entered.wait, 10)
                    self.bridge.images[TAB_A] = PNG_B
                    r_newer_b = await session.call_tool(
                        "browser_run_python",
                        {"code": "result = tab.screenshot(preview=True, omit_unchanged=True)"},
                    )
                    gate3.set()
                    await anyio.to_thread.run_sync(lost_presented.wait, 10)
                    # Client last saw B; lost script finished with A in background. Returning A now
                    # must NOT be suppressed as unchanged.
                    self.bridge.images[TAB_A] = PNG_A
                    r_transition_a = await session.call_tool(
                        "browser_run_python",
                        {"code": "result = tab.screenshot(preview=True, omit_unchanged=True)"},
                    )
                    return r_after_before, r_consecutive, r_newer_b, r_transition_a

            r_after_before, r_consecutive, r_newer_b, r_transition_a = anyio.run(main)

        self.assertEqual(len(lost_records), 2)
        for had_image, reply in lost_records:
            self.assertTrue(had_image, "lost script must never omit its image")
            self.assertNotIn("preview_unchanged", reply)
        self.assertTrue(_has_image(r_after_before), "unseen lost preview must not suppress newer preview")
        self.assertFalse(_has_image(r_consecutive), "normal consecutive repeat still omitted")
        self.assertTrue(_has_image(r_newer_b))
        self.assertTrue(_has_image(r_transition_a), "lost background preview must not suppress B -> A transition")

    def test_protocol_rejects_invalid_capture_and_omit_unchanged_fields(self):
        encoded = base64.b64encode(PNG_A).decode("ascii")
        for bad in (
            {"format": "png", "data": encoded, "omit_unchanged": "yes"},
            {"format": "png", "data": encoded, "capture": -1},
            {"format": "png", "data": encoded, "capture": True},
        ):
            with self.subTest(bad=bad), self.assertRaises(script_runner._Stop) as stopped:
                script_runner._image(bad)
            self.assertEqual(stopped.exception.result["code"], "script_protocol_error")


if __name__ == "__main__":
    unittest.main()
