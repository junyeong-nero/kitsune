"""`kitsune login <code>`: type a sign-in into a terminal, not into the browser or the chat (#717).

browser_ask_user(sign_in) gives the agent a code for the sign-in its tab shows. Run on the machine
the browser runs on, this command shows the site the code signs in to and asks to confirm it, reads
the ID, the password and a verification code, and posts them to the local bridge, which has the
extension fill and submit the form (docs/api-reference.md#terminal-sign-in). What is typed here goes
to that request only: not into an argument, the environment or a file, and the agent learns only
how the sign-in ended.
"""
import getpass
import sys
from urllib.parse import urlsplit

from .errors import failed

# For the agent: with the stop that has the code (bridge), and when its prompt went unanswered (server).
AGENT_HINT = ("They can type their ID, password or verification code in a terminal on this machine, so that it "
              "never passes through this chat: `kitsune login {code}` (without an install, `uvx "
              "kitsune-browser-mcp login {code}`). Never ask for a password or a code in your reply.")
# For the user, in the MCP client's prompt.
USER_LINE = ("Or type your ID, password or verification code in a terminal on this machine, not here: "
             "kitsune login {code}")

# A verification code: from an authenticator app, a text message or an email.
LABELS = {"username": "ID", "password": "Password", "otp": "Verification code"}
# Above the bridge's own limit for a fill (bridge.BridgeHandler's /api/credentials route).
REQUEST_SECONDS = 160


def _shown(text) -> str:
    """Page and client text as one printable line: a title cannot move the cursor or fake another line."""
    return "".join(char if char.isprintable() else " " for char in str(text or ""))[:100].strip()


def _read(kind: str) -> str:
    """One field, typed by the user. Only the ID is echoed."""
    return input(f"{LABELS[kind]}: ") if kind == "username" else getpass.getpass(f"{LABELS[kind]}: ")


def _report(result: dict) -> None:
    print(f"Could not sign in: {result.get('error')}", file=sys.stderr)
    if result.get("hint"):
        print(result["hint"], file=sys.stderr)


def main(code: str) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("kitsune login reads the sign-in you type in a terminal; it takes none from a pipe or a file.",
              file=sys.stderr)
        return 2
    from .bridge_client import BridgeClient

    client = BridgeClient()

    def post(op: str, **body) -> dict:
        # Only a bridge that already runs has the request the code names.
        return client.post("/api/credentials", {"op": op, "code": code, **body}, timeout=REQUEST_SECONDS,
                           start_bridge=False)

    request = post("describe")
    if failed(request):
        _report(request)
        return 1
    fields = request["fields"]
    if not fields:
        print("The page shows no sign-in field now. Nothing was typed into it.")
        return 1
    site = urlsplit(request["origin"])
    print("Kitsune sign-in request")
    print(f"  Site    {request['origin']}")
    print(f"  Page    {_shown(request.get('title'))}")
    print(f"  Tab     {request['tabId']}, " + ("YOUR tab: the agent cannot write to it, and this sign-in is the "
                                               "one thing done there" if request.get("userTab")
                                               else "a tab the agent works in"))
    if request.get("client"):
        print(f"  Client  {_shown(request['client'])}")
    if site.scheme != "https":
        print("  Warning: this page is not encrypted (http). What you type can be read on the network.")
    print("Go on only if you asked an agent to sign in to this site. Check the site's name letter by letter.")
    try:
        if input(f"Sign in to {site.hostname}? [y/N] ").strip().lower() not in ("y", "yes"):
            post("decline")
            print("Declined. Nothing was typed into the page.")
            return 1
        while fields:
            print("Press Enter alone to leave a field as it is.")
            values = {kind: value for kind in fields if (value := _read(kind))}
            if not values:
                post("decline")
                print("Nothing entered. Nothing was typed into the page.")
                return 1
            print("Filling the page and waiting for its answer...")
            result = post("fill", values=values)
            values.clear()
            if failed(result):
                _report(result)
                return 1
            if result.get("trusted"):
                print("The page ignored a filled value, so Kitsune typed it with this machine's keyboard.")
            fields = result.get("next")
            if fields:
                print(f"Submitted. The page now asks for: {', '.join(LABELS[kind] for kind in fields)}.")
    except (KeyboardInterrupt, EOFError):
        post("decline")
        print("\nCancelled.")
        return 130
    if result.get("human_check"):
        print("Submitted. The page now shows a verification (CAPTCHA) that only you can pass, in the browser.")
    elif result.get("moved"):
        print(f"Submitted. The tab went on to {_shown(result['moved'])}, which this code does not sign in to. "
              "Ask the agent for a new code if it needs one.")
    elif result["submitted"]:
        print("Submitted. The page shows no sign-in form now. The agent checks the page and goes on.")
    else:
        print("Filled, but the page has no form Kitsune can submit: the agent presses its sign-in button.")
    return 0
