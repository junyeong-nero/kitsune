"""Measure screenshot preview payload and estimated token costs (#802) in an isolated headless browser.

    KITSUNE_E2E_BROWSER=/Applications/Zen.app/Contents/MacOS/zen \\
        uv run python scripts/screenshot_preview_cost.py [--json] [--count-tokens]

Uses tests/real_browser_harness.py (temporary profile and bridge on spare ports) and the real
MCP browser_run_python server. Compares:
- full viewport previews (default always-send vs opt-in omit_unchanged=True)
- cropped element previews (target="#canvas" and target="#tile", default vs opt-in)
across an 8-step sequence covering consecutive repeats (including DOM-only changes), a 1-CSS-pixel
visual change, a larger visual change, a return to an earlier state, and a forced fresh capture.

Also verifies scope isolation (cross-session, cross-tab, cross-document reload, changed crop,
changed scale with identical PNG bytes) and models the wap-204 pattern (21 previews: 17 unique +
4 repeats) for consecutive vs non-consecutive repeats.

Base64 characters and formula vision-token estimates are NOT billed API usage. Pass --count-tokens
with ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN to count exact input tokens via Anthropic's
count_tokens API.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
from http.server import BaseHTTPRequestHandler
import json
import math
import os
from pathlib import Path
import struct
import sys

from mcp import ClientSession, StdioServerParameters, types
from mcp.client.stdio import stdio_client

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tests"))
import real_browser_harness as harness  # noqa: E402

EDITOR_HTML = """<!doctype html>
<html>
<head>
<meta charset="utf-8">
<title>Canvas Studio</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: system-ui, sans-serif; }
  body { width: 1280px; height: 720px; overflow: hidden; background: #1e2028; color: #e5e7eb; }
  header { height: 44px; background: #262934; border-bottom: 1px solid #353949;
           display: flex; align-items: center; gap: 12px; padding: 0 16px; }
  .workspace { display: flex; height: 676px; }
  aside.layers { width: 220px; background: #232631; border-right: 1px solid #353949; padding: 12px; }
  aside.props { width: 240px; background: #232631; border-left: 1px solid #353949; padding: 12px; }
  main.stage { flex: 1; display: flex; align-items: center; justify-content: center;
               background: repeating-conic-gradient(#2a2d3a 0% 25%, #232631 0% 50%) 50% / 24px 24px;
               position: relative; }
  #canvas { width: 640px; height: 420px; background: #f8fafc; border: 1px solid #94a3b8;
            position: relative; box-shadow: 0 8px 24px rgba(0,0,0,.35); }
  .card { position: absolute; left: 28px; top: 28px; width: 220px; height: 140px;
          border-radius: 10px; background: linear-gradient(135deg, #2563eb, #7c3aed);
          color: white; padding: 16px; }
  .badge { position: absolute; right: 28px; bottom: 28px; width: 180px; height: 90px;
           border-radius: 8px; background: #0f172a; color: #38bdf8; padding: 12px; }
  #tile { position: absolute; left: 28px; bottom: 28px; width: 96px; height: 64px;
          background: #ffffff; border: 1px solid #cbd5e1; }
  #copy { position: absolute; left: 144px; bottom: 28px; width: 96px; height: 64px;
          background: #ffffff; border: 1px solid #cbd5e1; }
  #dot { display: block; width: 1px; height: 1px; margin: 16px; background: #ffffff; }
  #shape { display: none; position: absolute; left: 290px; top: 56px; width: 160px; height: 110px;
           border-radius: 50%; background: #f97316; border: 4px solid #7c2d12; }
  #solid-a { position: absolute; left: 16px; top: 56px; width: 96px; height: 64px; background: #e2e8f0; }
  #solid-b { position: absolute; left: 128px; top: 56px; width: 96px; height: 64px; background: #e2e8f0; }
</style>
</head>
<body>
  <header><strong>Canvas Studio</strong><span>Board 1</span><span>100%</span></header>
  <div class="workspace">
    <aside class="layers">
      <h3>Layers</h3>
      <ul><li>Header Card</li><li>Status Badge</li><li>Draft Tile</li></ul>
      <div id="solid-a"></div>
      <div id="solid-b"></div>
    </aside>
    <main class="stage">
      <div id="canvas">
        <div class="card"><h2>Landing Hero</h2><p>Penpot-like board layout</p></div>
        <div id="shape"></div>
        <div id="tile" role="button" aria-label="Draft"><i id="dot"></i></div>
        <div id="copy"></div>
        <div class="badge"><strong>Metrics</strong><div>17 unique / 4 repeats</div></div>
      </div>
    </main>
    <aside class="props"><h3>Properties</h3><p>W: 640 · H: 420</p><p>Fill: #f8fafc</p></aside>
  </div>
</body>
</html>
"""

STEPS = (
    ("initial", "Initial state A", True),
    ("dom_rename", "DOM aria-label change, identical pixels (consecutive repeat 1)", False),
    ("noop_check", "No-op read/check, identical pixels (consecutive repeat 2)", False),
    ("small_1px", "1-CSS-pixel change on #tile (state B)", True),
    ("draw_shape", "Visible shape added on #canvas (state C)", True),
    ("noop_after_draw", "No-op check after draw (consecutive repeat 3)", False),
    ("undo_to_initial", "Undo back to state A (non-consecutive return to earlier state)", True),
    ("forced_fresh", "Forced fresh capture of state A (omit_unchanged=False)", True),
)


class _EditorSite(BaseHTTPRequestHandler):
    def do_GET(self):
        data = EDITOR_HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format, *args):
        pass


class _Browser(harness.RealBrowserTestCase):
    pass


def image_dimensions(data: bytes) -> tuple[int, int]:
    """Read (width, height) from PNG or JPEG bytes without external imaging libraries."""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        return struct.unpack(">II", data[16:24])
    if data.startswith(b"\xff\xd8"):
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            marker = data[i + 1]
            if marker in (0xC0, 0xC1, 0xC2):
                h, w = struct.unpack(">HH", data[i + 5:i + 9])
                return w, h
            if i + 4 > len(data):
                break
            length = struct.unpack(">H", data[i + 2:i + 4])[0]
            i += 2 + max(length, 2)
    return 0, 0


def estimate_anthropic_image_tokens(width: int, height: int) -> int:
    """Published Anthropic vision formula estimate: scale longest edge to <=1568px, ceil(w*h/750).

    This is a deterministic formula estimate, NOT billed API token usage.
    """
    if width <= 0 or height <= 0:
        return 0
    longest = max(width, height)
    if longest > 1568:
        scale = 1568 / longest
        width = max(1, round(width * scale))
        height = max(1, round(height * scale))
    return math.ceil((width * height) / 750)


def estimate_text_tokens(chars: int) -> int:
    """Rough 4-chars/token estimate for compact JSON text; NOT billed API token usage."""
    return math.ceil(chars / 4) if chars > 0 else 0


def wap204_projection(full_image_b64: int, full_image_est_tokens: int,
                      crop_image_b64: int, crop_image_est_tokens: int,
                      unchanged_json_chars: int, normal_json_chars: int) -> list[dict]:
    """Project the wap-204 pattern (21 previews: 17 unique + 4 repeats) across repeat distributions."""
    rows = []
    delta_text_chars = max(0, unchanged_json_chars - normal_json_chars)
    delta_text_tokens = estimate_text_tokens(delta_text_chars)
    baseline_b64 = 21 * full_image_b64
    baseline_est = 21 * full_image_est_tokens
    rows.append({
        "scenario": "wap-204 baseline (21 full viewport previews, always send)",
        "images_sent": 21,
        "images_omitted": 0,
        "wire_b64_chars": baseline_b64,
        "est_image_plus_delta_tokens": baseline_est,
        "saved_b64_pct": 0.0,
        "saved_est_tokens_pct": 0.0,
    })
    for consecutive in (0, 2, 4):
        sent = 21 - consecutive
        b64 = sent * full_image_b64 + consecutive * delta_text_chars
        est = sent * full_image_est_tokens + consecutive * delta_text_tokens
        rows.append({
            "scenario": f"wap-204 opt-in unchanged ({consecutive}/4 repeats consecutive, {4 - consecutive} return-to-previous)",
            "images_sent": sent,
            "images_omitted": consecutive,
            "wire_b64_chars": b64,
            "est_image_plus_delta_tokens": est,
            "saved_b64_pct": round((1 - b64 / baseline_b64) * 100, 1) if baseline_b64 else 0.0,
            "saved_est_tokens_pct": round((1 - est / baseline_est) * 100, 1) if baseline_est else 0.0,
        })
    crop_b64 = 21 * crop_image_b64
    crop_est = 21 * crop_image_est_tokens
    rows.append({
        "scenario": "wap-204 existing screenshot(target='#canvas', preview=True) (21 sends)",
        "images_sent": 21,
        "images_omitted": 0,
        "wire_b64_chars": crop_b64,
        "est_image_plus_delta_tokens": crop_est,
        "saved_b64_pct": round((1 - crop_b64 / baseline_b64) * 100, 1) if baseline_b64 else 0.0,
        "saved_est_tokens_pct": round((1 - crop_est / baseline_est) * 100, 1) if baseline_est else 0.0,
    })
    return rows


def _step_code(step_name: str, target: str | None, opt_in: bool) -> str:
    lines = []
    if step_name == "dom_rename":
        lines.append('tab.evaluate("el => el.setAttribute(\'aria-label\', \'Saved\')", "#tile")')
        lines.append('snap = tab.snapshot()')
        lines.append('assert \'button "Saved"\' in snap, snap')
    elif step_name == "small_1px":
        lines.append('tab.evaluate("el => el.style.background = \'#000000\'", "#dot")')
    elif step_name == "draw_shape":
        lines.append('tab.evaluate("el => el.style.display = \'block\'", "#shape")')
    elif step_name == "undo_to_initial":
        lines.append('tab.evaluate("el => el.style.background = \'#ffffff\'", "#dot")')
        lines.append('tab.evaluate("el => el.style.display = \'none\'", "#shape")')
    kwargs = ["preview=True"]
    if target is not None:
        kwargs.append(f"target={target!r}")
    if step_name == "forced_fresh":
        kwargs.append("omit_unchanged=False")
    elif opt_in:
        kwargs.append("omit_unchanged=True")
    lines.append(f"img = tab.screenshot({', '.join(kwargs)})")
    lines.append("assert type(img) is bytes and img.startswith((b'\\x89PNG', b'\\xff\\xd8\\xff'))")
    lines.append("print(len(img))")
    lines.append("result = img")
    return "\n".join(lines)


def _count_tokens_api(arms: list[dict], sample_images: dict[str, tuple[str, str]],
                      unchanged_text: str) -> dict | None:
    """Optional exact Anthropic count_tokens measurement when API credentials are present."""
    headers = None
    if key := os.environ.get("ANTHROPIC_API_KEY"):
        headers = {"x-api-key": key}
    elif token := os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        headers = {"authorization": f"Bearer {token}", "anthropic-beta": "oauth-2025-04-20"}
    if not headers:
        return None
    import httpx

    model = "claude-opus-5-5"
    url = "https://api.anthropic.com/v1/messages/count_tokens"
    with httpx.Client() as client:
        def count(content) -> int:
            resp = client.post(url, timeout=60, headers={**headers, "anthropic-version": "2023-06-01"},
                               json={"model": model, "messages": [{"role": "user", "content": content}]})
            resp.raise_for_status()
            return resp.json()["input_tokens"]

        base = count("hi")
        image_tokens = {}
        for label, (mime, b64) in sample_images.items():
            image_tokens[label] = count([{"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}]) - base
        unchanged_tokens = count(unchanged_text) - base
    return {"model": model, "per_image_tokens": image_tokens, "unchanged_json_tokens": unchanged_tokens}


def _first_text(result) -> str:
    return next(c.text for c in result.content if isinstance(c, types.TextContent))


async def _measure_arms(origin: str, bridge_env: dict[str, str], call_bridge) -> tuple[list[dict], dict[str, tuple[str, str]], str, dict]:
    arms = []
    sample_images: dict[str, tuple[str, str]] = {}
    sample_unchanged_json = ""

    def server_params(**extra):
        env = {**bridge_env, "KITSUNE_SCRIPTING": "1", "KITSUNE_HELPERS": "0",
               "KITSUNE_OWNER_ID": "kitsune-802-measure", **extra}
        return StdioServerParameters(command=sys.executable, args=["-m", "kitsune.server"], env=env)

    specs = [
        ("viewport (default)", None, False),
        ("viewport (opt-in omit_unchanged)", None, True),
        ("target=#canvas (default)", "#canvas", False),
        ("target=#canvas (opt-in omit_unchanged)", "#canvas", True),
        ("target=#tile (default)", "#tile", False),
        ("target=#tile (opt-in omit_unchanged)", "#tile", True),
    ]
    for label, target, opt_in in specs:
        async with stdio_client(server_params()) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            opened = await session.call_tool("browser_tabs", {"action": "new", "url": origin + "/editor"})
            assert not opened.isError, opened
            tab_id = json.loads(
                _first_text(await session.call_tool("browser_run_python", {"code": "result = tab.id"}))
            )["result"]
            try:
                call_bridge("/api/resize-window", {"tabId": tab_id, "width": 1280, "height": 800})
                step_rows = []
                for step_name, _, expect_image_when_opt_in in STEPS:
                    res = await session.call_tool("browser_run_python", {
                        "code": _step_code(step_name, target, opt_in)})
                    assert not res.isError, f"{label} / {step_name}: {res}"
                    images = [c for c in res.content if isinstance(c, types.ImageContent)]
                    texts = [c for c in res.content if isinstance(c, types.TextContent)]
                    payload = json.loads(texts[-1].text)
                    decoded_bytes = int(payload["output"].strip())
                    sent_image = bool(images)
                    if opt_in:
                        expected_sent = expect_image_when_opt_in and not (target == "#tile" and step_name == "draw_shape")
                        if target == "#tile" and step_name == "undo_to_initial":
                            expected_sent = True
                        assert sent_image == expected_sent, (
                            f"{label} / {step_name}: expected sent_image={expected_sent}, got {sent_image}")
                    else:
                        assert sent_image, f"{label} / {step_name}: default must always send image"
                    b64_chars = len(images[0].data) if images else 0
                    text_chars = len(texts[-1].text)
                    w, h = image_dimensions(base64.b64decode(images[0].data)) if images else (0, 0)
                    if images and (target or "viewport") not in sample_images:
                        sample_images[target or "viewport"] = (images[0].mimeType, images[0].data)
                    if not images and not sample_unchanged_json:
                        sample_unchanged_json = texts[-1].text
                    step_rows.append({
                        "step": step_name,
                        "sent_image": sent_image,
                        "preview_unchanged": bool(payload.get("preview_unchanged")),
                        "decoded_bytes": decoded_bytes,
                        "wire_image_chars": b64_chars,
                        "wire_text_chars": text_chars,
                        "width": w,
                        "height": h,
                        "est_image_tokens": estimate_anthropic_image_tokens(w, h) if sent_image else 0,
                        "est_text_tokens": estimate_text_tokens(text_chars),
                    })
                arms.append({
                    "arm": label,
                    "target": target or "viewport",
                    "opt_in": opt_in,
                    "dimensions": f"{step_rows[0]['width']}x{step_rows[0]['height']}",
                    "images_sent": sum(1 for r in step_rows if r["sent_image"]),
                    "images_omitted": sum(1 for r in step_rows if not r["sent_image"]),
                    "decoded_bytes": sum(r["decoded_bytes"] for r in step_rows),
                    "wire_image_chars": sum(r["wire_image_chars"] for r in step_rows),
                    "wire_text_chars": sum(r["wire_text_chars"] for r in step_rows),
                    "wire_total_chars": sum(r["wire_image_chars"] + r["wire_text_chars"] for r in step_rows),
                    "est_image_tokens": sum(r["est_image_tokens"] for r in step_rows),
                    "est_text_tokens": sum(r["est_text_tokens"] for r in step_rows),
                    "est_total_tokens": sum(r["est_image_tokens"] + r["est_text_tokens"] for r in step_rows),
                    "steps": step_rows,
                })
            finally:
                call_bridge("/api/close-tab", {"tabId": tab_id})

    # Scope isolation verification against two separate real MCP server processes with env opt-in.
    checks = {}
    params_a = server_params(KITSUNE_OMIT_UNCHANGED_PREVIEWS="1", KITSUNE_OWNER_ID="kitsune-802-client-a")
    params_b = server_params(KITSUNE_OMIT_UNCHANGED_PREVIEWS="1", KITSUNE_OWNER_ID="kitsune-802-client-b")
    async with stdio_client(params_a) as (ra, wa), ClientSession(ra, wa) as session_a, \
            stdio_client(params_b) as (rb, wb), ClientSession(rb, wb) as session_b:
        await session_a.initialize()
        await session_b.initialize()
        await session_a.call_tool("browser_tabs", {"action": "new", "url": origin + "/editor"})
        tab_id = json.loads(
            _first_text(await session_a.call_tool("browser_run_python", {"code": "result = tab.id"}))
        )["result"]
        try:
            first = await session_a.call_tool("browser_run_python", {
                "code": 'result = tab.screenshot(target="#solid-a", preview=True)'})
            checks["initial_shown"] = any(isinstance(c, types.ImageContent) for c in first.content)
            repeat = await session_a.call_tool("browser_run_python", {
                "code": 'result = tab.screenshot(target="#solid-a", preview=True)'})
            checks["consecutive_repeat_omitted"] = not any(isinstance(c, types.ImageContent) for c in repeat.content)
            other_session = await session_b.call_tool("browser_run_python", {
                "code": f'result = browser.tab({tab_id}).screenshot(target="#solid-a", preview=True)'})
            checks["cross_client_shown"] = any(isinstance(c, types.ImageContent) for c in other_session.content)

            other_tab_res = await session_a.call_tool("browser_run_python", {
                "code": f't2 = browser.new_tab({origin + "/editor"!r})\nprint(t2.id)\n'
                        'result = t2.screenshot(target="#solid-a", preview=True)'})
            other_tab_id = int(json.loads([c for c in other_tab_res.content if isinstance(c, types.TextContent)][-1].text)["output"])
            checks["cross_tab_shown"] = any(isinstance(c, types.ImageContent) for c in other_tab_res.content)
            back_tab_a = await session_a.call_tool("browser_run_python", {
                "code": f'browser.tab({other_tab_id}).close()\nresult = tab.screenshot(target="#solid-a", preview=True)'})
            checks["return_to_first_tab_shown"] = any(isinstance(c, types.ImageContent) for c in back_tab_a.content)

            reload_res = await session_a.call_tool("browser_run_python", {
                "code": f'tab.navigate({origin + "/editor"!r})\nresult = tab.screenshot(target="#solid-a", preview=True)'})
            checks["same_url_reload_shown"] = any(isinstance(c, types.ImageContent) for c in reload_res.content)

            changed_crop = await session_a.call_tool("browser_run_python", {
                "code": 'result = tab.screenshot(target="#solid-b", preview=True)'})
            checks["changed_crop_identical_pixels_shown"] = any(isinstance(c, types.ImageContent) for c in changed_crop.content)

            # Halve #solid-b so scale=2 produces the exact same PNG bytes as scale=1!
            scale_2 = await session_a.call_tool("browser_run_python", {
                "code": 'import base64\n'
                        'tab.evaluate("el => el.style.cssText = \'position:absolute;left:128px;top:56px;width:48px;height:32px;background:#e2e8f0\'", "#solid-b")\n'
                        f'shot = browser.request("/api/element-screenshot", {{"tabId": {tab_id}, "selector": "#solid-b", "scale": 2, "imagePreview": True}})\n'
                        'result = base64.b64decode(shot["dataUrl"].split(";base64,", 1)[1])'})
            checks["changed_scale_identical_pixels_shown"] = any(isinstance(c, types.ImageContent) for c in scale_2.content)
            assert all(checks.values()), checks
        finally:
            call_bridge("/api/close-tab", {"tabId": tab_id})
    return arms, sample_images, sample_unchanged_json, checks


def format_report(report: dict) -> str:
    lines = [
        "#802 Screenshot preview cost measurement (isolated headless browser)",
        "Note: wire chars and formula token estimates are NOT billed model tokens.",
        "",
        f"{'Arm':<38}{'Dim':>10}{'Sent':>5}{'Omit':>5}{'Wire chars':>12}{'Saved':>8}{'Est. tokens':>12}{'Saved':>8}",
    ]
    baseline = report["arms"][0]
    for arm in report["arms"]:
        wire_saved = (1 - arm["wire_total_chars"] / baseline["wire_total_chars"]) * 100 if baseline["wire_total_chars"] else 0.0
        tok_saved = (1 - arm["est_total_tokens"] / baseline["est_total_tokens"]) * 100 if baseline["est_total_tokens"] else 0.0
        lines.append(
            f"{arm['arm']:<38}{arm.get('dimensions', ''):>10}{arm['images_sent']:>5}{arm['images_omitted']:>5}"
            f"{arm['wire_total_chars']:>12,}{wire_saved:>7.1f}%{arm['est_total_tokens']:>12,}{tok_saved:>7.1f}%"
        )
    lines.append("")
    lines.append("wap-204 workload model (21 previews: 17 unique + 4 repeats):")
    for row in report["wap204_projection"]:
        lines.append(
            f"  {row['scenario']:<82} sent={row['images_sent']:>2} omit={row['images_omitted']} "
            f"wire={row['wire_b64_chars']:>10,} (-{row['saved_b64_pct']:>4.1f}%) "
            f"est_tok={row['est_image_plus_delta_tokens']:>6,} (-{row['saved_est_tokens_pct']:>4.1f}%)"
        )
    lines.append("")
    lines.append("Scope isolation checks: " + ", ".join(f"{k}={'PASS' if v else 'FAIL'}" for k, v in report["scope_checks"].items()))
    if api := report.get("anthropic_count_tokens"):
        lines.append(f"Anthropic count_tokens ({api['model']}): {api['per_image_tokens']} | unchanged JSON={api['unchanged_json_tokens']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--count-tokens", action="store_true",
                        help="also call Anthropic count_tokens API (requires ANTHROPIC_API_KEY/AUTH_TOKEN)")
    args = parser.parse_args(argv)
    if not harness.BROWSER:
        sys.exit("set KITSUNE_E2E_BROWSER=/path/to/firefox-or-zen")

    site = harness.FixtureServer(_EditorSite)
    try:
        _Browser.setUpClass()
        arms, sample_images, sample_unchanged_json, checks = asyncio.run(
            _measure_arms(site.origin, _Browser.bridge.env, _Browser.call))
    finally:
        _Browser.doClassCleanups()
        site.stop()

    full_step = arms[0]["steps"][0]
    crop_step = arms[2]["steps"][0]
    unchanged_step = next(s for s in arms[1]["steps"] if not s["sent_image"])
    projection = wap204_projection(
        full_image_b64=full_step["wire_image_chars"],
        full_image_est_tokens=full_step["est_image_tokens"],
        crop_image_b64=crop_step["wire_image_chars"],
        crop_image_est_tokens=crop_step["est_image_tokens"],
        unchanged_json_chars=unchanged_step["wire_text_chars"],
        normal_json_chars=full_step["wire_text_chars"],
    )
    report = {
        "arms": arms,
        "wap204_projection": projection,
        "scope_checks": checks,
    }
    if args.count_tokens:
        if counted := _count_tokens_api(arms, sample_images, sample_unchanged_json):
            report["anthropic_count_tokens"] = counted
    print(json.dumps(report, indent=2) if args.json else format_report(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
