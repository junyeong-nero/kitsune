"""Draw the README overview animation, assets/demo-overview.svg: three scenes in one looping SVG.

usage: demo_svg.py [OUT.svg]

An illustration, not a recording. It shows what the recordings in docs/recording-the-demo.md show
on live sites, reduced to the three things to know: the agent works in a background tab, a
password goes from your terminal to the page (`kitsune login`), and the agent asks before it
changes a tab of yours. The shapes and colours are the landing page's (landing/style.css).

Everything moves with CSS animations of one length, T, so the loop never drifts. Without
animations (reduced motion, or a renderer that has none) the SVG shows the last scene.
"""
import sys
from html import escape

T = 19.0                # the loop, seconds
END, FADE = 18.2, 0.4   # when the scene clears for the next loop
CW = 7.2                # advance of the 12px monospace; textLength holds every font to it
W, H = 880, 496

GROUND, PAPER, CHROME, CHROME2 = "#f3f5f4", "#ffffff", "#e4e9e7", "#d5ddda"
INK, INK2, FOX, FOX_INK, FOX_TINT, OK = "#0c282a", "#3f5754", "#e8772e", "#a64b0c", "#fcebdf", "#2f6b4a"
FIELD_INK, FIELD2, FOX_LIGHT = "#eef3f1", "#a9c2bb", "#f2a26a"
EASE = "cubic-bezier(.2,.8,.2,1)"
LINE = f'stroke="{INK}" stroke-opacity=".24"'

keyframes = []


def anim(points):
    """Class of a looped animation through (seconds, declarations[, easing to the next point]) points.

    The first point's declarations hold from the loop's start and the last one's to its end.
    """
    points = list(points)
    if points[0][0] > 0:
        points.insert(0, (0, points[0][1]))
    if points[-1][0] < T:
        points.append((T, points[-1][1]))
    name = f"a{len(keyframes)}"
    steps = "".join(f"{p[0] / T * 100:.2f}%{{{p[1]}{';animation-timing-function:' + p[2] if len(p) > 2 else ''}}}"
                    for p in points)
    keyframes.append(f"@keyframes {name}{{{steps}}}")
    return name


def show(t_in, t_out=END, fin=0.25, fout=FADE, dx=0, dy=0):
    """Fades in at t_in, moving in from (dx, dy), and out at t_out."""
    off, on = f"opacity:0;transform:translate({dx}px,{dy}px)", "opacity:1;transform:translate(0px,0px)"
    return anim([(t_in, off, EASE), (t_in + fin, on), (t_out, on), (t_out + fout, off)])


def until(t, fout=0.15, back=None):
    """Shown from the loop's start, fades out at t; `back` fades it in again before the loop ends."""
    points = [(t, "opacity:1"), (t + fout, "opacity:0")]
    return anim(points + ([(back, "opacity:0"), (back + 0.3, "opacity:1")] if back else []))


def text(x, y, s, size=12, fill=INK, weight=400, anchor="start", cls="s", style=""):
    return (f'<text x="{x}" y="{y}" class="{cls}" font-size="{size}" font-weight="{weight}" fill="{fill}" '
            f'text-anchor="{anchor}"{style}>{escape(s)}</text>')


def mono(x, y, s, fill=FIELD2):
    return f'<text x="{x:.1f}" y="{y}" class="m" fill="{fill}" textLength="{len(s) * CW:.1f}">{escape(s)}</text>'


def typed(x, y, s, t0, t1, bg=INK):
    """Text typed from t0 to t1: a cover with the cursor on its edge steps off the text a character at a time."""
    w = len(s) * CW
    cover = anim([(t0, "transform:translateX(0px)", f"steps({len(s)},end)"), (t1, f"transform:translateX({w:.1f}px)"),
                  (t1 + 0.4, f"transform:translateX({w:.1f}px)"), (t1 + 0.41, f"transform:translateX({w + CW + 4:.1f}px)")])
    return (f'<svg x="{x:.1f}" y="{y - 12}" width="{w + CW:.1f}" height="16">{mono(0, 12, s, PAPER)}'
            f'<g class="hs {cover}"><rect width="{w + CW + 2:.1f}" height="16" fill="{bg}"/>'
            f'<rect y="1.5" width="{CW - 1:.1f}" height="13" fill="{FIELD_INK}"/></g></svg>')


def bars(x, y, widths, fill=CHROME):
    return "".join(f'<rect x="{x}" y="{y + 16 * i}" width="{w}" height="8" rx="4" fill="{fill}"/>'
                   for i, w in enumerate(widths))


def window(x, y, w, h, fill):
    return (f'<rect x="{x}" y="{y + 4}" width="{w}" height="{h}" rx="10" fill="{INK}" opacity=".07"/>'
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="{fill}"/>')


def floating(x, y, w, h, stroke):
    return (f'<rect x="{x}" y="{y + 6}" width="{w}" height="{h}" rx="10" fill="{INK}" opacity=".08"/>'
            f'<rect x="{x}" y="{y + 2}" width="{w}" height="{h}" rx="10" fill="{INK}" opacity=".06"/>'
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="10" fill="{PAPER}" {stroke}/>')


def pill(x, y, w, label, h=24):
    return (f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{h / 2}" fill="{OK}"/>'
            + text(x + w / 2, y + h / 2 + 4, label, 11.5, PAPER, 500, "middle"))


def lock(x, y, fill):
    return (f'<g transform="translate({x} {y})"><rect y="5" width="10" height="8" rx="1.5" fill="{fill}"/>'
            f'<path d="M2 5V3.5a3 3 0 0 1 6 0V5" fill="none" stroke="{fill}" stroke-width="1.4"/></g>')


# The toolbar button: landing/assets/kitsune-icon.svg.
ICON = """<linearGradient id="ib" x1="0" y1="0" x2="96" y2="96" gradientUnits="userSpaceOnUse"><stop stop-color="#101F22"/><stop offset="1" stop-color="#183C37"/></linearGradient>
<linearGradient id="if" x1="20" y1="20" x2="74" y2="78" gradientUnits="userSpaceOnUse"><stop stop-color="#FFBD73"/><stop offset="1" stop-color="#EF753E"/></linearGradient>
<g id="icon"><rect width="96" height="96" rx="22" fill="url(#ib)"/><path d="M16 51L12 19L36 32Q48 28 60 32L84 19L81 52L61 72Q48 83 35 72Z" fill="url(#if)"/><path d="M18 28L21 45L30 35Z" fill="#763E36"/><path d="M78 28L66 35L76 45Z" fill="#763E36"/><path d="M16 51C28 51 37 57 48 68C42 76 38 76 31 70Z" fill="#FFF0DC"/><path d="M81 52C69 49 59 58 48 68C53 76 58 76 64 70Z" fill="#FFF0DC"/><path d="M26 52Q32 58 38 53M59 53Q65 58 71 52" stroke="#343D33" stroke-width="3" stroke-linecap="round" fill="none"/><path d="M44 66Q48 64 52 66L49 70Q48 71 47 70Z" fill="#343D33"/></g>"""


def browser():
    """Your browser: your notes tab in front, the agent's tab beside it, its page in a card, and the toolbar popup."""
    notes = (
        text(44, 140, "Trip notes", 22, INK, 600, cls="h") + bars(44, 156, [176, 150, 112])
        + text(44, 228, "Last order", 12.5, INK, 600)
        + f'<g class="hs {until(15.9, 0.2, END + FADE)}"><rect x="44" y="238" width="196" height="44" rx="8" fill="none" '
          f'{LINE} stroke-dasharray="4 4"/>' + text(56, 264, "Nothing here yet", 12, INK2, style=' font-style="italic"') + "</g>"
        + f'<g class="{show(15.95)}"><rect x="44" y="238" width="196" height="44" rx="8" fill="{FOX_TINT}" '
          f'class="hs {anim([(15.95, "opacity:1"), (17.8, "opacity:0")])}"/>'
          f'<rect x="44" y="238" width="196" height="44" rx="8" fill="none" {LINE}/>'
        + text(56, 257, "KD-20417", 13, INK, 600) + text(56, 273, "Arrives Friday", 11.5, INK2) + "</g>"
        + bars(44, 304, [190, 160, 176, 96]))

    field = f'width="212" height="26" rx="6" fill="{PAPER}"'
    filled = show(11.6, 13.5, fin=0.15)
    card = (
        f'<g class="hs {show(3.5, 13.2, fout=0.3, dy=-6)}">' + floating(262, 106, 244, 206, f'stroke="{FOX}" stroke-width="1.5"')
        + f'<circle cx="280" cy="124" r="5" fill="{FOX}"/>' + text(292, 128, "shop.example", 12, INK, 600)
        + text(494, 128, "background tab", 10, FOX_INK, 500, "end")
        + f'<path d="M262 138H506" {LINE}/>'
        # The sign-in the agent meets.
        + f'<g class="{until(12.0)}">' + text(278, 162, "Sign in", 15, INK, 600)
        + text(278, 180, "ID", 10.5, INK2) + f'<rect x="278" y="185" {field} {LINE}/>'
        + text(278, 226, "Password", 10.5, INK2) + f'<rect x="278" y="231" {field} {LINE}/>'
        + f'<g class="{filled}">' + text(288, 202, "fox@shop.example", 12) + text(288, 249, "••••••••••", 13) + "</g>"
        + f'<g class="{show(11.6, 11.95, fin=0.1, fout=0.15)}" fill="none" stroke="{OK}" stroke-width="1.5">'
          '<rect x="278" y="185" width="212" height="26" rx="6"/><rect x="278" y="231" width="212" height="26" rx="6"/></g>'
        + f'<g class="{anim([(11.82, "opacity:1"), (11.9, "opacity:.55"), (12.0, "opacity:1")])}">'
          f'<rect x="278" y="270" width="212" height="28" rx="6" fill="{INK}"/>'
        + text(384, 288.5, "Sign in", 12, PAPER, 600, "middle") + "</g></g>"
        # The page behind it.
        + f'<g class="{show(12.15, 13.5)}"><circle cx="289" cy="165" r="10" fill="{OK}"/>'
          f'<path d="M284 165.5l3.5 3.5 6.5-7" fill="none" stroke="{PAPER}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>'
        + text(307, 170, "Signed in", 15, INK, 600) + text(278, 204, "Last order", 10.5, INK2)
        + text(278, 225, "KD-20417", 15, INK, 600) + text(278, 243, "Arrives Friday", 12, INK2)
        + bars(278, 262, [180, 140]) + "</g></g>")

    card_text = (text(320, 175, "Claude Code", 10.5, INK2) + text(320, 196, "Trip notes", 13, INK, 600)
                 + text(320, 210, "notes.example/trip", 10.5, INK2))
    popup = (
        f'<g class="{show(14.1, dy=-6)}">' + floating(296, 104, 212, 214, LINE)
        + f'<text x="310" y="129" class="s" font-size="15" font-weight="600" fill="{INK}">Kitsune<tspan fill="#db8049">.</tspan></text>'
        + text(494, 129, "Connected", 11, OK, anchor="end")
        + f'<rect x="308" y="142" width="188" height="112" rx="10" fill="none" {LINE}/>'
        + f'<g class="hs {until(15.6)}">' + text(320, 161, "Tab access request", 10.5, OK, 600) + card_text
        + text(350, 238, "Decline", 11.5, OK, 500, "middle") + pill(380, 222, 108, "Approve handoff")
        + f'<circle cx="434" cy="234" r="14" fill="{PAPER}" class="c {anim([(15.44, "opacity:0;transform:scale(.3)"), (15.45, "opacity:.6;transform:scale(.3)"), (15.6, "opacity:0;transform:scale(1.6)")])}"/></g>'
        + f'<g class="{show(15.65, fin=0.15)}">' + text(320, 161, "Handed off", 10.5, OK, 600) + card_text
        + pill(412, 222, 76, "Take back") + "</g>"
        + text(310, 278, "Agent tabs", 12, INK, 600) + '<rect x="472" y="266" width="24" height="17" rx="8" fill="#e2ece5"/>'
        + text(484, 278.5, "1", 11, INK, anchor="middle")
        + f'<rect x="308" y="288" width="188" height="22" rx="11" fill="none" {LINE}/>'
        + text(402, 303, "Close agent tabs", 11, OK, 500, "middle") + "</g>")

    pointer = anim([(14.5, "opacity:0;transform:translate(470px,352px)"),
                    (14.7, "opacity:1;transform:translate(470px,352px)", "cubic-bezier(.4,0,.2,1)"),
                    (15.35, "opacity:1;transform:translate(440px,232px)"), (16.6, "opacity:1;transform:translate(440px,232px)"),
                    (16.9, "opacity:0;transform:translate(440px,232px)")])
    return (
        window(20, 20, 500, 380, CHROME) + '<g clip-path="url(#bw)">'
        + f'<path d="M28 56V33a7 7 0 0 1 7-7h136a7 7 0 0 1 7 7v23z" fill="{PAPER}"/>'
        + f'<rect x="40" y="35" width="12" height="12" rx="3" fill="{OK}"/>' + text(60, 45.5, "Trip notes", 12.5)
        + f'<g class="{show(2.9, dx=-10)}"><circle cx="200" cy="41" r="5" fill="{FOX}"/>'
        + text(212, 45.5, "shop.example", 12.5, INK2) + f'<rect x="294" y="33" width="46" height="16" rx="8" fill="{FOX_TINT}"/>'
        + text(317, 44.5, "agent", 10, FOX_INK, 600, "middle") + "</g>"
        + f'<rect x="20" y="56" width="500" height="42" fill="{PAPER}"/><path d="M20 98H520" stroke="{INK}" stroke-opacity=".14"/>'
        + "".join(f'<circle cx="{cx}" cy="77" r="5" fill="{CHROME2}"/>' for cx in (40, 60, 80))
        + f'<rect x="98" y="65" width="364" height="24" rx="6" fill="{GROUND}"/>' + text(110, 81, "notes.example/trip", 12, INK2)
        + '<use href="#icon" transform="translate(474 63) scale(.2917)"/>'
        + f'<g class="hs {show(13.7, 15.6, fin=0.2, fout=0.15, dy=3)}"><circle cx="500" cy="88" r="7.5" fill="{FOX}"/>'
        + text(500, 91.5, "1", 10, INK, 600, "middle") + "</g>"
        + f'<rect x="20" y="98" width="500" height="302" fill="{PAPER}"/>' + notes + card + popup + "</g>"
        + f'<rect x="20" y="20" width="500" height="380" rx="10" fill="none" {LINE}/>'
        + f'<path class="hs {pointer}" d="M0 0V15.5L4.2 11.8 7 18.2 9.6 17 6.8 10.9H12.4Z" fill="{INK}" stroke="{PAPER}" '
          'stroke-width="1.2" stroke-linejoin="round"/>')


def terminals():
    """The agent's chat above, your own terminal below. What you type below never appears above."""
    def chip(x, y, w, label, fill, fg, opacity):
        return (f'<rect x="{x}" y="{y}" width="{w}" height="16" rx="8" fill="{fill}" opacity="{opacity}"/>'
                + text(x + w / 2, y + 11.5, label, 10, fg, 600, "middle"))

    def said(y, s, t):
        return f'<g class="{show(t)}"><circle cx="554" cy="{y - 4}" r="3.5" fill="{FOX}"/>{mono(566, y, s)}</g>'

    clears = until(END, FADE)
    command = "kitsune login abcd-efgh"
    agent = (
        window(536, 20, 324, 206, INK) + mono(550, 40, "claude") + chip(800, 29, 48, "agent", FOX, FOX_LIGHT, ".2")
        + f'<path d="M536 52H860" stroke="{FIELD_INK}" stroke-opacity=".18"/>' + mono(550, 74, ">")
        + f'<g class="{clears}">' + typed(566, 74, "Add my last shop order to my notes", 0.5, 2.0) + "</g>"
        + said(98, "Opens shop.example in the background", 2.6) + said(118, "The page asks for a sign-in", 4.3)
        + f'<g class="{show(5.6)}">' + mono(566, 142, "Sign in with:", PAPER) + mono(566 + 14 * CW, 142, command, FOX_LIGHT) + "</g>"
        + said(166, "Signed in. Reads your last order", 12.4) + said(186, 'Asks for your tab "Trip notes"', 13.6)
        + said(206, "Adds the order to your notes", 16.1))

    typing = [(9.9, "opacity:1", "steps(1,end)")]
    typing += [(10.0 + 0.1 * i, f"opacity:{'.25' if i % 2 == 0 else '1'}", "steps(1,end)") for i in range(10)]
    you = (
        window(536, 238, 324, 162, INK) + mono(550, 258, "your terminal") + chip(810, 247, 38, "you", FIELD_INK, FIELD_INK, ".16")
        + f'<path d="M536 270H860" stroke="{FIELD_INK}" stroke-opacity=".18"/>' + mono(550, 292, "$")
        + f'<g class="{clears}">' + typed(550 + 2 * CW, 292, command, 6.3, 7.4) + "</g>"
        + f'<g class="{show(7.7)}">' + mono(550, 312, "Sign in to shop.example? [y/N]") + typed(550 + 31 * CW, 312, "y", 8.3, 8.34) + "</g>"
        + f'<g class="{show(8.7)}">' + mono(550, 332, "ID:") + typed(550 + 4 * CW, 332, "fox@shop.example", 8.9, 9.7) + "</g>"
        # A password is not echoed: the cursor flickers as keys go in and no character shows.
        + f'<g class="{show(9.9)}">' + mono(550, 352, "Password:") + lock(622, 340.5, FIELD2)
        + f'<rect x="638" y="341.5" width="{CW - 1:.1f}" height="13" fill="{FIELD_INK}" class="hs {anim(typing + [(11.0, "opacity:0")])}"/></g>'
        + f'<g class="{show(12.1)}">' + mono(550, 372, "Submitted. The agent goes on.") + "</g>")

    # The password leaves your terminal at its own line for the page, past the agent.
    a, b = "translate(490px,335px)", "translate(292px,234px)"
    travels = anim([(10.95, f"opacity:0;transform:{a}"), (11.05, f"opacity:1;transform:{a}", "cubic-bezier(.5,0,.2,1)"),
                    (11.6, f"opacity:1;transform:{b}"), (11.75, f"opacity:0;transform:{b}")])
    secret = (
        f'<path class="hs {show(10.95, 11.7, fin=0.1, fout=0.2)}" d="M536 348L346 248" stroke="{OK}" stroke-width="1.5" '
        'stroke-dasharray="3 5" stroke-linecap="round" fill="none"/>'
        f'<g class="hs {travels}"><rect width="54" height="20" rx="10" fill="{OK}"/>' + lock(8, 3.5, PAPER)
        + text(24, 14.5, "••••", 11, PAPER) + "</g>")
    return agent + you + secret


def captions():
    scenes = [(0.3, 5.3, "The agent works in a background tab. Your tab stays in front."),
              (5.6, 13.1, "You type your password in a terminal. The agent never sees it."),
              (13.4, 18.5, "It asks before changing your tab. You approve, and can take it back.")]
    out = "".join(f'<rect x="{398 + 30 * i}" y="466" width="24" height="4" rx="2" fill="{CHROME2}"/>' for i in range(3))
    for i, (t0, t1, line) in enumerate(scenes):
        on = show(t0, t1, fin=0.3, fout=0.3)
        static = "" if i == len(scenes) - 1 else "hs "   # without animations, the last scene's caption
        out += (f'<g class="{static}{on}">' + text(440, 446, line, 18, INK, 600, "middle")
                + f'<rect x="{398 + 30 * i}" y="466" width="24" height="4" rx="2" fill="{FOX}"/></g>')
    return out


def main(out="assets/demo-overview.svg"):
    body = browser() + terminals() + captions()
    rules = "".join(f".a{i}{{animation:a{i} {T:g}s linear infinite both}}" for i in range(len(keyframes)))
    style = (
        '.s{font-family:system-ui,-apple-system,"Segoe UI",Helvetica,Arial,sans-serif}'
        '.h{font-family:"Zilla Slab",Rockwell,"Roboto Slab",Georgia,serif}'
        '.m{font:12px ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace}'
        ".c{transform-box:fill-box;transform-origin:center}"
        # What only a moving picture needs stays out of a still one.
        ".hs{display:none}"
        f"@media (prefers-reduced-motion:no-preference){{.hs{{display:inline}}{rules}}}" + "".join(keyframes))
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" role="img" aria-labelledby="t d">'
        '<title id="t">How Kitsune shares your browser with an agent</title>'
        '<desc id="d">An animated illustration in three scenes. The agent opens a shop in a background tab while your '
        "notes tab stays in front. The shop asks for a sign-in: you type your ID and password into your own terminal "
        "with kitsune login, they go to the page, and the agent never sees them. Then the agent asks for your notes "
        "tab, you approve the handoff in the toolbar popup, and it adds the order to your notes.</desc>"
        f'<defs>{ICON}<clipPath id="bw"><rect x="20" y="20" width="500" height="380" rx="10"/></clipPath></defs>'
        f"<style>{style}</style>"
        f'<rect width="{W}" height="{H}" rx="16" fill="{GROUND}"/>{body}</svg>\n')
    with open(out, "w", encoding="utf-8") as f:
        f.write(svg)
    print(out, len(svg.encode()), "bytes,", len(keyframes), "animations")


if __name__ == "__main__":
    main(*sys.argv[1:])
