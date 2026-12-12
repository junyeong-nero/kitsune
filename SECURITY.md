# Security policy

## Reporting a vulnerability

Report it privately: open the repository's **Security** tab and choose
[Report a vulnerability](https://github.com/junyeong-nero/kitsune/security/advisories/new).
Please do not open a public issue for it.

Include the Kitsune version, your OS and browser, and the steps that show the problem. Never
paste real tokens, cookies or passwords.

Fixes go into the latest release; older releases are not patched.

## What counts

The [security guide](https://junyeong-nero.github.io/kitsune/docs/security/) lists what the
bridge protects against and what it does not. A report is a vulnerability when it gets around
one of the protections:

- a web page calling the bridge's local HTTP API (the bearer token, and the `Host` check
  against DNS rebinding);
- a web page posing as the extension on the bridge's WebSocket (the extension-origin check);
- an agent tab loading a page that `KITSUNE_ALLOWED_DOMAINS` or `KITSUNE_DENIED_DOMAINS` should
  have stopped, in the cases the guide's
  [Navigation domains](https://junyeong-nero.github.io/kitsune/docs/security/#navigation-domains)
  section says are refused or cancelled;
- a password or ID given to `kitsune login`, or a value the audit log redacts, showing up in a
  tool result, the audit log or the bridge log.

## What does not

These are documented behaviour, not vulnerabilities:

- **`browser_run_python` runs Python.** It executes the code the MCP client sends, with host
  file, network and environment access; the `exec()` in `src/kitsune/script_worker.py` is that
  feature, and it is not a sandbox. Require approval for the tool in the extension's options, or
  set `KITSUNE_SCRIPTING=0`.
- **Site helpers.** Scripts load the Python in `~/.kitsune/helpers/` with the same trust as
  scripts, and a page can talk an agent into saving code there. Nothing checks a helper's
  content; set `KITSUNE_HELPERS=0` to turn helpers off.
- **What navigation domains leave out.** They limit the top-level pages of agent tabs, not the
  requests an allowed page makes, your own tabs, or the other gaps that section lists.
- **Local programs running as you** can read the bridge token and use the API.
- **Prompt injection.** A page can contain instructions for the agent. Tool approvals and
  ask-before-act hold actions for you; they are checks, not a sandbox.

A scanner finding that names one of these, without a way around a protection above, will be
closed with a link to this section.
