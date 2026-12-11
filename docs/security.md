# Security

The bridge protects against:

- **Web pages calling the local API.** The HTTP API needs a bearer token and sends no CORS headers.
- **DNS rebinding.** Requests with a `Host` other than `127.0.0.1`/`localhost` are rejected.
- **Pages posing as the extension.** The WebSocket accepts only `moz-extension://` origins, and
  `chrome-extension://` origins of the extension IDs in `KITSUNE_CHROME_EXTENSION_IDS` (unset by
  default; [Chrome build](development.md#chrome-build-proof-of-concept)).

It does not protect against:

- **Prompt injection.** A page can contain instructions, and the agent acts with every account
  you are signed into.
- **Local processes** running as your user, which can read the token.
- **Python scripting.** `browser_run_python` (on by default) runs local Python with host file,
  network and environment access. It is **not a sandbox**: code can bypass the browser API.
  Require approval for it in the extension's options, or set `KITSUNE_SCRIPTING=0` for clients
  you don't trust with local code.
- **Site helpers.** Scripts load the Python in `~/.kitsune/helpers/` ([Site helpers](python-api.md#site-helpers))
  with the same trust as scripts. This makes prompt injection persistent: a page can talk an agent
  into saving code there, and every later session on that site is pointed to that code and may run
  it. Nothing checks a helper's content. Read the
  files before you rely on them; a result's `helpers` line shows when a file last changed. Delete
  a file you don't trust, or set `KITSUNE_HELPERS=0` to turn helpers off.
- **Sensitive page data.** Read tools redact passwords, one-time codes, card numbers, secret-named,
  masked and autofilled fields ([Sensitive-field redaction](api-reference.md#sensitive-field-redaction)),
  but detection is heuristic and `browser_evaluate` can read anything the page can.
- **Typed values outside the bridge.** The audit log redacts typed text and stored secrets
  ([Audit log](api-reference.md#audit-log)), but the page and the client's transcript see them.
- **Sign-ins, beyond keeping them out of the chat.** [`kitsune login`](api-reference.md#terminal-sign-in)
  takes your ID and password in a terminal and fills them only on the origin you confirmed there, so
  they are not in the agent's results, the client's transcript, the audit log or the bridge log.
  It does not hide them from:
    - the page, or a site that looks like the one you meant. A page can talk an agent into asking
      for a sign-in; the site name the terminal shows is the check, and it is yours to make;
    - an agent that runs JavaScript in that page (`browser_evaluate` on the developer build);
    - screenshots and the site itself, for the ID: the password is masked on screen, the ID is not,
      and a site may show it again after a failed sign-in;
    - a local program with the bridge token, which can send the same fill, also to your own tabs.
- **Cookies, storage, sessions and the clipboard.** These tools need your approval by default;
  lift it only for agents you trust with your accounts.
- **History and bookmarks.** Off until you allow it in Kitsune's options. Lookups are scoped
  (30 days by default), redact token-like URL values and are audited
  ([History and bookmarks](api-reference.md#history-and-bookmarks)).
- **Authenticated actions.** MCP annotations are client hints, not approvals.
  [Tool approvals](your-tabs.md#tools-that-need-your-approval) and
  [ask-before-act](your-tabs.md#ask-before-act) hold actions for you. Approval in the client's
  prompt bypasses the agent; the `confirm_token` fallback is a second step, not proof of a human.

Approvals, user-tab protection and `browser_set_policy` are checks, not a sandbox: local programs
with the token are not restricted.

**Recommended:** use a separate browser profile with only the accounts the agent needs (no
banking, mail or work SSO), require approval for actions you want to see first, and treat saved
sessions, screenshots and logs as sensitive. Never paste real secrets into bug reports.
