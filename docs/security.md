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
- **Downloads an action starts.** An action's result lists the files it downloaded: id, file name
  and state, no directory or URL; in ask mode, not the name either. Ids count up through the
  browser's downloads, so a gap between two results' ids shows that other downloads happened
  ([Downloads an action starts](api-reference.md#downloads-an-action-starts)).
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

Report a way around a protection privately, as the
[security policy](https://github.com/junyeong-nero/kitsune/security/policy) describes, not in a
public issue.

## Navigation domains

`KITSUNE_ALLOWED_DOMAINS` and `KITSUNE_DENIED_DOMAINS` limit where agent tabs go. Set them,
comma-separated, in the MCP client's environment, which the bridge inherits, then run
`kitsune-bridge stop` so the next start reads them:

```bash
KITSUNE_ALLOWED_DOMAINS=shop-a.example,shop-b.example
KITSUNE_DENIED_DOMAINS=bank.example
```

An entry matches a host that is the entry or ends in `.` and the entry: `example.com` covers
`docs.example.com`. IP addresses match the same way, so `0.1` covers `127.0.0.1`; write the whole
address. A denied domain wins. An empty allowed list allows every domain but the denied ones. An
invalid value stops the bridge at startup with the variable's name.

The limit applies to top-level `http(s)` loads in the agent's tabs, and in your tabs while you have
handed them over. `browser_tabs` new, `browser_navigate` and duplicating a tab to or of another
domain are refused before anything is sent. Every other load is cancelled by the extension before
its request leaves the browser: a link click, a form post, a server redirect, a script that changes
`location`, a popup an agent tab opens. Nothing loads, and the tab stays on its page. A back or
forward step that the browser serves from its page cache sends no request: when the agent's
`browser_navigate_back` lands on another domain, Kitsune steps the other way again and the call
fails.

The agent sees `domain_not_allowed` (`retryable: false`), with `state.url`, `state.allowedDomains`
and `state.deniedDomains`. A load cancelled while a call that can start one ran fails that call,
such as the click on the link or JavaScript that sets `location`. Any other, such as a timed
redirect, comes as a `warning` with the same fields on the call that ran meanwhile or the next call
to that tab (a `browser_run_python` result lists them in `navigation_warnings`, each with its
`operation` index, since a read such as `tab.text()` returns only its value); after a [terminal sign-in](api-reference.md#terminal-sign-in), whose result goes to
your terminal, the agent's next call to that tab carries it. A blocked popup stays open
as an empty agent tab; close it by `state.tabId`. `browser_status` and `browser_get_policy` show
the lists. `browser_set_policy(allowed_domains=..., denied_domains=...)` can only tighten them: add
denied domains, or narrow the allowed list. Anything else fails with `policy_locked`; only you
widen them, through the environment.

It limits where the agent goes, not every request a page makes:

- Your own tabs are not limited, and pages you open load as usual.
- Images, scripts, frames, fetches, WebSockets and beacons of an allowed page reach any domain.
  An allowed page can still send data elsewhere.
- `about:`, `data:`, `file:` and extension pages are not limited.
- Downloads, cookies and other tools that take a URL without loading it are not limited.
- With `KITSUNE_USER_TABS=writable`, explicit URLs to your tabs (`browser_navigate`, a duplicate)
  are refused, but back, forward and reload of your tabs, and what those pages load afterwards, are
  not checked.
- Tabs the agent opened before the bridge started with the lists are limited once the extension
  connects. The lists stay in the extension until the next bridge connects.
- Pages already open when the lists arrive or narrow are not unloaded. A back or forward step a
  page starts itself (`history.back()`) and the page cache serves is not checked.
- The [Chrome build](development.md#chrome-build-proof-of-concept) cannot cancel loads: only
  explicit navigations are refused.
