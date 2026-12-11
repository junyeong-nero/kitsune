"""Code-first scripts manage tabs and return screenshots to the model (#698): browser_take_screenshot is
not listed and browser_tabs lists only the handoff request. The bridge is mocked; the script worker is real."""
import base64
import json
from pathlib import Path
import re
import unittest
from unittest.mock import patch

import anyio
from mcp import types
from mcp.shared.memory import create_connected_server_and_client_session

from kitsune import playwright_tools, script_runner, server

CURRENT_TAB, OPENED_TAB = 7, 42


def setUpModule():
    # #743: script results here do not depend on the developer's ~/.kitsune/helpers.
    helpers = patch.object(server, "HELPERS_DIRECTORY", None)
    helpers.start()
    unittest.addModuleCleanup(helpers.stop)


BACKGROUND = (Path(server.__file__).resolve().parents[2] / "extension" / "background" / "background.js").read_text(
    encoding="utf-8")
# background.js ERROR_HINTS' user_tab_read_only, as the extension sends it.
READ_ONLY_HINT = ("Open a tab of your own with browser_tabs action=new and this URL, or request this tab with "
                  "browser_tabs action=request.")
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16


class FakeBridge:
    """Answers the script's requests: tabs 7 (current) and, once opened, 42; a screenshot of a tab is
    a PNG, its preview a JPEG."""

    def __init__(self):
        self.requests = []
        self.open = [CURRENT_TAB]

    def __call__(self, method, route, start_bridge=True, json=None, **kwargs):
        self.requests.append((method, route, dict(json or {})))
        body = json or {}
        if route == "/api/tabs":
            return {"tabs": [{"id": tab, "url": f"https://example.test/{tab}", "title": f"Tab {tab}",
                              "active": tab == CURRENT_TAB, "owned": tab == OPENED_TAB} for tab in self.open]}
        if route == "/api/new-tab":
            self.open.append(OPENED_TAB)
            return {"ok": True, "tabId": OPENED_TAB, "url": body["url"]}
        if route == "/api/page-info":
            return {"url": f"https://example.test/{body['tabId']}", "title": f"Tab {body['tabId']}"}
        if route == "/api/close-tab":
            self.open.remove(body["tabId"])
            return {"ok": True, "tabId": body["tabId"]}
        if route == "/api/fill":  # the extension's refusal of a write to a user's tab
            return {"error": "This tab is read-only for this client", "code": "user_tab_read_only",
                    "hint": READ_ONLY_HINT, "state": {"tabId": body["tabId"]}}
        if route == "/api/screenshot" and body.get("full"):  # a frame over script_runner.FRAME_LIMIT
            return {"ok": True, "dataUrl": "data:image/png;base64," + "A" * script_runner.FRAME_LIMIT}
        if route == "/api/screenshot":
            image, mime = (JPEG, "jpeg") if body.get("imagePreview") else (PNG, "png")
            return {"ok": True, "dataUrl": f"data:image/{mime};base64," + base64.b64encode(image).decode()}
        return {"ok": True}

    def sent(self, route):
        return [body for _, sent_route, body in self.requests if sent_route == route]


class CodeFirstTabsAndScreenshotsTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue(server.SCRIPTING, "the default surface is code-first")
        self.bridge = FakeBridge()
        # Under the server's _SurfaceClient, which rewords the replies' hints for this surface.
        for patcher in (patch.object(server.BridgeClient, "request", side_effect=self.bridge),
                        patch.object(playwright_tools, "_current_tab", CURRENT_TAB)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_script(self, code):
        async def main():
            async with create_connected_server_and_client_session(server.mcp) as session:
                return await session.call_tool("browser_run_python", {"code": code})
        return anyio.run(main)

    def test_a_script_returns_the_screenshot_of_a_tab_it_opened_as_image_content(self):
        result = self.run_script('opened = browser.new_tab("https://example.test/new")\n'
                                 'result = opened.screenshot(preview=True)')
        self.assertFalse(result.isError)
        image, text = result.content
        self.assertIsInstance(image, types.ImageContent)
        self.assertEqual((image.mimeType, base64.b64decode(image.data)), ("image/jpeg", JPEG))
        reply = json.loads(text.text)
        self.assertTrue(reply["ok"])
        self.assertNotIn("result", reply)
        self.assertNotIn("image", reply, "the image is image content, not base64 in the JSON")
        self.assertEqual([entry["route"] for entry in reply["operations"]], ["/api/new-tab", "/api/screenshot"])
        # The tab the script opened, not the current one, and the preview browser_take_screenshot shows.
        self.assertEqual(self.bridge.sent("/api/screenshot"), [{"imagePreview": True, "tabId": OPENED_TAB}])
        self.assertEqual(playwright_tools._current_tab, CURRENT_TAB, "a script does not change the current tab")

    def test_a_full_resolution_png_is_returned_as_a_png(self):
        result = self.run_script("print('captured'); result = tab.screenshot()")
        image, text = result.content
        self.assertEqual((image.mimeType, base64.b64decode(image.data)), ("image/png", PNG))
        self.assertEqual(json.loads(text.text)["output"], "captured\n")
        self.assertEqual(self.bridge.sent("/api/screenshot"), [{"imagePreview": False, "tabId": CURRENT_TAB}])

    def test_other_bytes_still_fail_as_not_json(self):
        for data in (b"plain bytes", b"GIF89a"):
            with self.subTest(data=data):
                result = self.run_script(f"result = {data!r}")
                self.assertTrue(result.isError)
                self.assertEqual([item.type for item in result.content], ["text"])
                reply = json.loads(result.content[0].text)
                self.assertEqual(reply["code"], "script_error")
                self.assertIn("is not JSON serializable", reply["output"])

    def test_a_result_with_bytes_next_to_other_values_says_how_to_return_an_image(self):
        result = self.run_script("result = {'shot': tab.screenshot(preview=True), 'title': 'x'}")
        reply = json.loads(result.content[0].text)
        self.assertEqual(reply["code"], "script_error")
        self.assertIn("set result to the PNG or JPEG bytes alone: result = tab.screenshot(preview=True)",
                      reply["output"])

    def test_an_image_result_is_kept_when_the_script_reaches_its_call_limit(self):
        # #618 keeps a stopped script's result; an image is not JSON, so it is kept as image content.
        result = self.run_script("result = tab.screenshot(preview=True)\n"
                                 "while True:\n    browser.tabs()")
        self.assertTrue(result.isError)
        image, text = result.content
        self.assertEqual((image.mimeType, base64.b64decode(image.data)), ("image/jpeg", JPEG))
        self.assertEqual(json.loads(text.text)["code"], "script_operation_limit")

    def test_a_screenshot_too_large_for_a_script_names_the_preview(self):
        # browser_take_screenshot, which a direct-tool hint would name, is not listed (#698).
        reply = json.loads(self.run_script("tab._request('/api/screenshot', {'full': True})").content[0].text)
        self.assertEqual(reply["code"], "script_response_limit")
        self.assertIn("tab.screenshot(preview=True)", reply["error"])

    def test_hints_name_browser_new_tab_where_they_named_browser_tabs_new(self):
        # The extension words them for browser_tabs action=new, which the code-first list does not show: the
        # declined or cancelled handoff request, user_tab_read_only, no_tab_opened and the native-input refusal.
        hints = re.findall(r"'[^'\n]*browser_tabs action=new[^'\n]*'", BACKGROUND)
        self.assertEqual(len(hints), 5)
        for hint in hints:
            self.assertNotIn("browser_tabs action=new", server._surface_hint(hint))
            self.assertIn("browser.new_tab(url) in a script", server._surface_hint(hint))
        handoff = server._surface_hints({"error": "declined", "code": "needs_user", "hint": re.search(
            r"const handoffHint = '([^']+)'", BACKGROUND)[1]})
        self.assertEqual(handoff["hint"], "Work in a tab of your own (browser.new_tab(url) in a script), "
                                          "or ask again with browser_tabs action=request.")
        # A script's refused write, through the server's bridge client.
        reply = json.loads(self.run_script("tab.fill('#name', 'Ada')").content[0].text)
        self.assertEqual(reply["failed_operation"]["hint"],
                         "Open a tab of your own with browser.new_tab(url) in a script and this URL, or request this "
                         "tab with browser_tabs action=request.")

    def test_the_host_refuses_an_image_whose_data_is_not_the_format_it_names(self):
        for image in ({"format": "png", "data": base64.b64encode(JPEG).decode()},
                      {"format": "png", "data": "not base64!"}, {"format": "gif", "data": ""}, {"data": ""}):
            with self.subTest(image=image), self.assertRaises(script_runner._Stop) as stopped:
                script_runner._image(image)
            self.assertEqual(stopped.exception.result["code"], "script_protocol_error")

    def test_a_script_lists_opens_selects_and_closes_tabs(self):
        result = self.run_script(
            'before = [t["id"] for t in browser.tabs()]\n'
            'opened = browser.new_tab("https://example.test/new")\n'
            'selected = browser.tab(opened.id)\n'
            'title = selected.info()["title"]\n'
            'closed = selected.close()["ok"]\n'
            'result = {"before": before, "opened": opened.id, "title": title, "closed": closed,\n'
            '          "after": [t["id"] for t in browser.tabs()]}')
        self.assertFalse(result.isError, result.content[0].text)
        reply = json.loads(result.content[0].text)
        self.assertEqual(reply["result"], {"before": [CURRENT_TAB], "opened": OPENED_TAB, "title": f"Tab {OPENED_TAB}",
                                           "closed": True, "after": [CURRENT_TAB]})
        self.assertEqual(self.bridge.sent("/api/close-tab"), [{"tabId": OPENED_TAB}])
        self.assertEqual(playwright_tools._current_tab, CURRENT_TAB)

    def test_browser_tabs_lists_the_handoff_request_and_answers_its_other_actions(self):
        async def main():
            async with create_connected_server_and_client_session(server.mcp) as session:
                listed = {tool.name: tool for tool in (await session.list_tools()).tools}
                answered = await session.call_tool("browser_tabs", {"action": "list"})
                return listed, answered
        listed, answered = anyio.run(main)
        self.assertNotIn("browser_take_screenshot", listed)
        self.assertEqual(listed["browser_tabs"].inputSchema["properties"]["action"]["enum"], ["request"])
        self.assertEqual(listed["browser_tabs"].description, "Request a handoff of a tab.")
        # Unlisted, list still answers a direct call.
        self.assertEqual([tab["index"] for tab in json.loads(answered.content[0].text)["tabs"]], [0])


if __name__ == "__main__":
    unittest.main()
