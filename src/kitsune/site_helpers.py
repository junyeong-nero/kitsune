"""Site helpers (#743): per-domain Python modules an agent saved, for later scripts on that site.

A helpers directory (KITSUNE_HOME/helpers) holds <domain>.py, e.g. example.com.py, and optional
<domain>.md notes. Kitsune does not create it. A script gets the modules under one name, helpers
(SiteHelpers); a result names the helpers of its tabs' domains once per MCP session (hint).
Helpers are local Python with the same trust as scripts: nothing checks or sandboxes them.
"""
import ast
import os
import re
import sys
import threading
import time
import traceback
import types
from urllib.parse import urlsplit


def attribute(domain: str) -> str:
    """The name a domain's helper has under helpers: dots and hyphens become underscores."""
    return re.sub(r"[.-]", "_", domain)


def available(directory: str | None) -> set[str]:
    """The domains with a helper file in directory; empty when it does not exist."""
    try:
        names = os.listdir(directory) if directory else []
    except OSError:
        return set()
    return {name[:-3] for name in names if name.endswith(".py") and len(name) > 3}


def site_domain(url) -> str | None:
    """A tab's domain for helpers: its http(s) hostname without a leading www., else None."""
    try:
        parts = urlsplit(url) if isinstance(url, str) else None
        host = parts.hostname if parts and parts.scheme in ("http", "https") else None
    except ValueError:
        return None
    if not host:
        return None
    return host[4:] if host.startswith("www.") else host


def helper_domain(domain: str, domains: set[str]) -> str | None:
    """The domain of domain's helper: its own file, else the nearest parent domain's; None without one."""
    if domain in domains:
        return domain
    if ":" in domain or re.fullmatch(r"[\d.]+", domain):
        return None  # an IP address has no parent domain
    labels = domain.split(".")
    return next((parent for parent in (".".join(labels[i:]) for i in range(1, len(labels))) if parent in domains),
                None)


# A hint lists this many of a helper's names, each up to NAME_LIMIT characters, then how many more.
NAMES_LISTED = 8
NAME_LIMIT = 40


def _describe(directory: str, domain: str) -> str | None:
    """One hint clause: the helper's public functions and classes, its notes and its modification date."""
    path = os.path.join(directory, domain + ".py")
    try:
        modified = time.strftime("%Y-%m-%d", time.localtime(os.stat(path).st_mtime))
        with open(path, "rb") as file:
            source = file.read()
    except OSError:
        return None
    try:
        # Parsed, not imported: the MCP server does not run helper code.
        names = [node.name for node in ast.parse(source).body
                 if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
                 and not node.name.startswith("_")]
    except (SyntaxError, ValueError) as error:  # a source that is not UTF-8 is a SyntaxError too
        names = [f"does not parse: line {error.lineno}" if getattr(error, "lineno", None) else "does not parse"]
    shown = [name if len(name) <= NAME_LIMIT else name[:NAME_LIMIT - 1] + "…" for name in names[:NAMES_LISTED]]
    if len(names) > NAMES_LISTED:
        shown.append(f"+{len(names) - NAMES_LISTED} more")
    details = [", ".join(shown)] if shown else []
    if os.path.isfile(os.path.join(directory, domain + ".md")):
        details.append(f"notes {domain}.md")
    details.append(f"modified {modified}")
    name = attribute(domain)
    access = f"helpers.{name}" if name.isidentifier() else f"getattr(helpers, {name!r})"
    return f"{domain} ({'; '.join(details)}) -> help({access})"


def hint(directory: str, urls, shown: set[str]) -> str | None:
    """The helpers line for tabs at urls: each helper domain not in shown, which is then added to it."""
    domains = available(directory)
    found = []
    for url in urls:
        domain = site_domain(url)
        helper = helper_domain(domain, domains) if domain else None
        if helper and helper not in shown and helper not in found:
            found.append(helper)
    clauses = [clause for clause in (_describe(directory, domain) for domain in found) if clause]
    shown.update(found)
    return "; ".join(clauses) or None


class SiteHelpers:
    """Python helpers saved per site, in KITSUNE_HOME's helpers directory (helpers.directory,
    ~/.kitsune/helpers by default).

    <domain>.py, e.g. example.com.py, is helpers.example_com: dots and hyphens become underscores.
    A tab on that domain or its subdomains gets a hint naming it, once per session. Each script
    loads a helper from disk when it first uses it. Write plain functions that take a tab or the
    browser as arguments, e.g. def search(tab, query): ...; keep notes in <domain>.md. Helpers run
    as local Python with the same trust as scripts, and a page can talk an agent into saving bad
    code: read a helper before relying on it. Sites change, so a helper may no longer work.
    KITSUNE_HELPERS=0 turns them off.
    """

    def __init__(self, directory: str | None):
        self.directory = directory
        self._modules = {}
        self._lock = threading.Lock()  # browser.parallel runs threads

    def __repr__(self):
        if self.directory is None:
            return "<site helpers off>"
        names = sorted(attribute(domain) for domain in available(self.directory))
        return f"<site helpers in {self.directory}: {', '.join(names) or 'none'}>"

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        if self.directory is None:
            raise AttributeError("Site helpers are off (KITSUNE_HELPERS=0)")
        with self._lock:
            if name not in self._modules:
                domains = sorted(domain for domain in available(self.directory) if attribute(domain) == name)
                if not domains:
                    raise AttributeError(f"No site helper {name}: {self.directory} has no <domain>.py for it")
                if len(domains) > 1:
                    files = ", ".join(f"{domain}.py" for domain in domains)
                    raise AttributeError(f"Site helper {name} is ambiguous: {files} in {self.directory} all map "
                                         "to it. Rename or remove all but one.")
                self._modules[name] = _load(os.path.join(self.directory, domains[0] + ".py"), f"helpers.{name}")
            return self._modules[name]


def _load(path: str, module_name: str) -> types.ModuleType:
    """The helper file at path as a module, compiled from its current source (no bytecode cache)."""
    module = types.ModuleType(module_name)
    module.__file__ = path
    sys.modules[module_name] = module  # for dataclasses and help()
    try:
        with open(path, "rb") as file:
            exec(compile(file.read(), path, "exec"), module.__dict__)
    except Exception as error:
        sys.modules.pop(module_name, None)
        line = next((frame.lineno for frame in reversed(traceback.extract_tb(error.__traceback__))
                     if frame.filename == path), None)
        where = f" at line {line}" if line else ""
        raise ImportError(f"Site helper {path} failed to import{where}: {type(error).__name__}: {error}") from error
    return module
