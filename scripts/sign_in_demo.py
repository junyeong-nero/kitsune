"""A local shop to try `kitsune login` on (#717, docs/api-reference.md#terminal-sign-in).

    uv run python scripts/sign_in_demo.py            # http://127.0.0.1:8717, Ctrl-C stops it

Its sign-in pages behave as real ones do, and the server checks what they send:

    /classic  one form, posted to the server. A wrong password shows the form again, with an error.
    /app      a single-page sign-in: an ID step, a password step and a code step in one document,
              with a spinner between them. Its fields are controlled as a framework's are: the
              page submits its own state, which only an input event the page accepts updates,
              and its button stays disabled until that state is valid. /app?boxes takes the code
              a digit a box, with no button: the last digit submits it.
    /verify   a verification code alone, as a site asks for on a new device.
    /strict   the classic form, on a page that keeps only what a user types (trusted input).
    /account  the page behind the sign-in: it redirects to /classic without a session.

The account is printed when the server starts and is on no page, so nothing an agent reads has it.
Ask an agent to "open http://127.0.0.1:8717/account and tell me my last order": it meets the
sign-in, asks you, and you type the account into `kitsune login <code>`.
tests/test_real_browser_sign_in_demo.py runs that against this site.
"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
from urllib.parse import parse_qsl

ACCOUNT = {"id": "fox@kitsune.demo", "password": "Demo-Passw0rd!", "otp": "246810"}
ORDER = "KD-20417"

STYLE = """<style>
body { font: 16px/1.5 system-ui, sans-serif; background: #f4f6f8; color: #1d2733; margin: 0 }
main { max-width: 360px; margin: 9vh auto; background: #fff; padding: 28px 32px 32px; border-radius: 14px;
       box-shadow: 0 2px 14px rgba(20, 30, 50, .09) }
h1 { font-size: 22px; margin: 0 0 4px } p.sub { margin: 0 0 20px; color: #5a6b7d; font-size: 14px }
label { display: block; font-size: 13px; color: #5a6b7d; margin-top: 12px }
input:not([type=checkbox]) { display: block; width: 100%; box-sizing: border-box; margin-top: 4px; padding: 11px 12px;
       font: inherit; border: 1px solid #c9d2dc; border-radius: 8px }
button { width: 100%; margin-top: 20px; padding: 12px; font: inherit; font-weight: 600; color: #fff;
         background: #e8590c; border: 0; border-radius: 8px }
button:disabled { background: #f0b08c }
.error { margin: 14px 0 0; padding: 9px 12px; background: #fdecea; color: #a4261d; border-radius: 8px; font-size: 14px }
.spinner { margin: 34px auto; width: 30px; height: 30px; border: 3px solid #e3e8ee; border-top-color: #e8590c;
           border-radius: 50%; animation: spin .8s linear infinite }
@keyframes spin { to { transform: rotate(360deg) } }
a { color: #c2410c } ul { padding-left: 18px } li { margin: 8px 0 }
.boxes { display: flex; gap: 8px; margin-top: 6px } .boxes input { text-align: center; padding: 11px 0; margin: 0 }
</style>"""


def page(title, body):
    return f"<!doctype html><meta charset=utf-8><title>{title} - Kitsune Demo Shop</title>{STYLE}<main>{body}</main>"


def classic(action, error="", user=""):
    """The one-form sign-in. Like many sites, it shows a wrong attempt's ID again."""
    return page("Sign in", f"""<h1>Sign in</h1><p class=sub>to Kitsune Demo Shop</p>
<form method=post action={action}>
<label>ID<input name=id value="{user}"></label>
<label>Password<input type=password name=pw></label>
<button>Sign in</button>
{f'<p class=error role=alert>{error}</p>' if error else ''}
</form>""")


def verify(error=""):
    """A verification code alone: the sign-in's second factor on a page of its own."""
    return page("Verify", f"""<h1>Check your phone</h1><p class=sub>We sent a 6-digit code to the number ending in 21.</p>
<form method=post action=/verify>
<label>Verification code<input name=code inputmode=numeric autocomplete=one-time-code maxlength=6></label>
<button>Verify</button>
{f'<p class=error role=alert>{error}</p>' if error else ''}
</form>""")


INDEX = page("Sign-in demo", """<h1>Sign-in demo</h1><p class=sub>Pages to try <code>kitsune login</code> on</p>
<ul><li><a href=/account>Your account</a>: behind the sign-in
<li><a href=/classic>Classic form</a>
<li><a href=/app>Single-page sign-in</a>: ID, password, code
<li><a href=/app?boxes>Single-page sign-in</a>: the code a digit a box
<li><a href=/verify>Verification code only</a>
<li><a href=/strict>Trusted input only</a></ul>""")

STRICT_SCRIPT = "<script>addEventListener('input', e => { if (!e.isTrusted) e.target.value = ''; }, true)</script>"

# The single-page sign-in. A field is controlled as React controls one: the element's own value
# setter records what the page last set, and an input event whose value is that recorded one is
# ignored, so only an event after a native value change reaches the page's state. The state, not the
# DOM, is what a step submits.
APP = page("Sign in", "<div id=root></div>") + """<script>
const state = { step: 'id', value: '', error: '', ticket: null, name: '' };
const STEPS = {
  id: ['ID', 'Next', '<input name=identifier autocomplete=username>', v => v.trim().length > 0],
  password: ['Password', 'Next', '<input type=password name=password autocomplete=current-password>', v => v.length > 0],
  otp: ['Code from your authenticator app', 'Verify',
        '<input name=code inputmode=numeric autocomplete=one-time-code maxlength=6>', v => /^[0-9]{6}$/.test(v)],
};
const root = document.getElementById('root');
const query = new URLSearchParams(location.search);
const wait = query.get('wait'), boxes = query.has('boxes');
const pause = () => new Promise(resolve => setTimeout(resolve, wait === null ? 600 : Number(wait)));

function control(input, onChange) {
  const native = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
  let tracked = input.value;
  Object.defineProperty(input, 'value', {
    configurable: true, get() { return native.get.call(this); },
    set(value) { tracked = String(value); native.set.call(this, value); },
  });
  input.addEventListener('input', () => {
    const value = native.get.call(input);
    if (value === tracked) return;
    tracked = value;
    onChange(value);
  });
}

async function submit() {
  const step = state.step, value = state.value;
  Object.assign(state, { step: 'busy', value: '', error: '' });
  render();
  const reply = await (await fetch('/api/' + step, { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ value, ticket: state.ticket }) })).json();
  await pause();
  Object.assign(state, reply.ok ? { step: reply.next, ticket: reply.ticket, name: reply.name || '' }
    : { step, error: reply.error });
  render();
}

function render() {
  if (state.step === 'busy') { root.innerHTML = '<div class=spinner role=progressbar aria-label=Loading></div>'; return; }
  if (state.step === 'done') {
    root.innerHTML = '<h1>Welcome back, ' + state.name + '</h1><p class=sub>You are signed in.</p>' +
      '<p><a href=/account>Your account</a></p>';
    return;
  }
  const [label, action, field, valid] = STEPS[state.step];
  const error = state.error ? '<p class=error role=alert>' + state.error + '</p>' : '';
  if (state.step === 'otp' && boxes) {
    // A digit a box and no button: each digit moves on to the next box, and the last one submits.
    const digit = '<input inputmode=numeric maxlength=1 size=1 aria-label=Digit>';
    root.innerHTML = '<h1>Sign in</h1><p class=sub>to Kitsune Demo Shop</p><form><label>' + label +
      '</label><div class=boxes>' + digit.repeat(6) + '</div>' + error + '</form>';
    const digits = Array(6).fill(''), inputs = [...root.querySelectorAll('input')];
    inputs.forEach((input, index) => control(input, value => {
      digits[index] = value;
      state.value = digits.join('');
      if (valid(state.value)) submit();
      else if (value) inputs[index + 1]?.focus();
    }));
    root.querySelector('form').addEventListener('submit', event => event.preventDefault());
    return;
  }
  root.innerHTML = '<h1>Sign in</h1><p class=sub>to Kitsune Demo Shop</p><form><label>' + label + field +
    '</label><button disabled>' + action + '</button>' + error + '</form>';
  const input = root.querySelector('input'), button = root.querySelector('button');
  control(input, value => { state.value = value; button.disabled = !valid(value); });
  root.querySelector('form').addEventListener('submit', event => { event.preventDefault(); submit(); });
}
render();
</script>"""


def site():
    """A handler class with sessions and a record of its own, for a server or a test."""

    class SignInDemo(BaseHTTPRequestHandler):
        sessions = set()
        tickets = {}  # ticket -> the steps passed
        attempts = []  # (path, what the page sent, whether it was right), for tests

        def reply(self, status, body, content_type="text/html; charset=utf-8", headers=()):
            data = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(data)

        def redirect(self, location, headers=()):
            self.reply(303, "", headers=(("Location", location), *headers))

        def signed_in(self):
            cookies = dict(part.strip().split("=", 1) for part in (self.headers.get("Cookie") or "").split(";")
                           if "=" in part)
            return cookies.get("session") in self.sessions

        def session(self):
            token = secrets.token_urlsafe(16)
            self.sessions.add(token)
            return ("Set-Cookie", f"session={token}; Path=/; HttpOnly; SameSite=Lax")

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                self.reply(200, INDEX)
            elif path == "/classic":
                self.reply(200, classic("/classic"))
            elif path == "/strict":
                self.reply(200, classic("/strict") + STRICT_SCRIPT)
            elif path == "/app":
                self.reply(200, APP)
            elif path == "/verify":
                self.reply(200, verify())
            elif path == "/account" and self.signed_in():
                self.reply(200, page("Your account", f"<h1>Your account</h1><p class=sub>Welcome back, Fox.</p>"
                                     f"<p>Last order: <b>#{ORDER}</b>, arriving Friday.</p><p><a href=/logout>Sign out</a></p>"))
            elif path == "/account":
                self.redirect("/classic")
            elif path == "/logout":
                self.sessions.clear()
                self.redirect("/")
            else:
                self.send_error(404)

        def do_POST(self):
            path = self.path.split("?")[0]
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
            if path in ("/classic", "/strict"):
                form = dict(parse_qsl(body))
                right = (form.get("id"), form.get("pw")) == (ACCOUNT["id"], ACCOUNT["password"])
                self.attempts.append((path, form, right))
                if right:
                    self.redirect("/account", [self.session()])
                else:
                    script = STRICT_SCRIPT if path == "/strict" else ""
                    user = form.get("id", "").replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
                    self.reply(200, classic(path, "The ID or password is wrong.", user) + script)
            elif path == "/verify":
                sent = dict(parse_qsl(body)).get("code")
                self.attempts.append((path, sent, sent == ACCOUNT["otp"]))
                if sent == ACCOUNT["otp"]:
                    self.redirect("/account", [self.session()])
                else:
                    self.reply(200, verify("That code is not right."))
            elif path in ("/api/id", "/api/password", "/api/otp"):
                sent = json.loads(body or "{}")
                step, value, ticket = path.rsplit("/", 1)[1], sent.get("value"), sent.get("ticket")
                right = value == ACCOUNT[step] and (step == "id" or step in self.tickets.get(ticket, ()))
                self.attempts.append((path, value, right))
                if step == "id":  # like most sites, an unknown ID is not told apart here
                    ticket = secrets.token_urlsafe(8)
                    self.tickets[ticket] = {"password"} if right else set()
                    self.reply(200, json.dumps({"ok": True, "next": "password", "ticket": ticket}), "application/json")
                elif not right:
                    error = "The ID or password is wrong." if step == "password" else "That code is not right."
                    self.reply(200, json.dumps({"ok": False, "error": error}), "application/json")
                elif step == "password":
                    self.tickets[ticket].add("otp")
                    self.reply(200, json.dumps({"ok": True, "next": "otp", "ticket": ticket}), "application/json")
                else:
                    del self.tickets[ticket]
                    self.reply(200, json.dumps({"ok": True, "next": "done", "name": "Fox"}), "application/json",
                               [self.session()])
            else:
                self.send_error(404)

        def log_message(self, *args):
            pass

    return SignInDemo


def main():
    parser = argparse.ArgumentParser(description="A local shop to try `kitsune login` on.")
    parser.add_argument("--port", type=int, default=8717)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", args.port), site())
    print(f"Kitsune Demo Shop: http://127.0.0.1:{args.port}/")
    print(f"  ID        {ACCOUNT['id']}\n  Password  {ACCOUNT['password']}\n  Code      {ACCOUNT['otp']}")
    print("The account is on no page. Ask an agent to open /account, then type it into `kitsune login <code>`.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
