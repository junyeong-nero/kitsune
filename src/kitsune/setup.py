"""Register the released MCP server in selected user-level client configs."""

import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import questionary
import tomlkit

from .version import PACKAGE_VERSION

PACKAGE = "kitsune-browser-mcp"
LATEST = f"{PACKAGE}@latest"
SKILL_NAME = "kitsune-browser"
SKILL_SOURCE = Path(__file__).resolve().parent / "skill" / "SKILL.md"
# Setup stamps its version into the frontmatter metadata of the skill it installs (#744). The stamp
# also marks the skill as Kitsune's: setup never replaces or removes a skill without it.
SKILL_VERSION_KEY = "kitsune-version"


@dataclass(frozen=True)
class Client:
    name: str
    config: Path | None
    detected: bool
    skills: Path | None = None  # the user-level skills directory the client reads

    @property
    def label(self) -> str:
        if self.config is None:
            return f"{self.name} (macOS/Windows only)"
        return f"{self.name} ({'detected' if self.detected else 'not detected'})"


def clients() -> list[Client]:
    home = Path.home()

    def directory(var, default):
        return Path(os.environ.get(var) or default).expanduser()

    def client(name, path, binary=None, marker=None, skills=None):
        detected = path is not None and (path.is_file() or (marker or path.parent).is_dir()
                                         or bool(binary and shutil.which(binary)))
        return Client(name, path, detected, skills)

    claude = directory("CLAUDE_CONFIG_DIR", home)
    desktop = None
    if sys.platform == "darwin":
        desktop = home / "Library/Application Support/Claude/claude_desktop_config.json"
    elif sys.platform == "win32":
        desktop = directory("APPDATA", home / "AppData/Roaming") / "Claude/claude_desktop_config.json"
    opencode = directory("XDG_CONFIG_HOME", home / ".config") / "opencode/opencode.json"
    if opencode.with_suffix(".jsonc").is_file():
        opencode = opencode.with_suffix(".jsonc")

    # Codex, Pi, Cursor and OpenCode all read the Agent Skills user directory, so they share one copy: Pi
    # warns about a second skill of the same name in its own directory. Claude Desktop reads none.
    agents = home / ".agents/skills"
    claude_home = directory("CLAUDE_CONFIG_DIR", home / ".claude")
    return [
        client("Claude Code", claude / ".claude.json", "claude", claude_home, claude_home / "skills"),
        client("Codex CLI", directory("CODEX_HOME", home / ".codex") / "config.toml", "codex", skills=agents),
        client("Pi", directory("PI_CODING_AGENT_DIR", home / ".pi/agent") / "mcp.json", "pi", skills=agents),
        client("Claude Desktop", desktop),
        client("Cursor", home / ".cursor/mcp.json", "cursor", skills=agents),
        client("OpenCode", opencode, "opencode", skills=agents),
    ]


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _save(path: Path, original: bytes | None, text: str):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".kitsune-", dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        if os.name == "nt":
            from .private_files import secure_file

            staged.touch()
            secure_file(str(staged))  # before copying other servers' credentials into it
        staged.write_bytes(text.encode("utf-8"))
        if _read(path) != original:
            raise ValueError("config changed during setup; close the client and retry")
        if os.name == "nt" and original is not None:
            import ctypes
            from ctypes import wintypes

            # Preserve the destination ACL. pywin32 312 swaps the two paths in its ReplaceFile wrapper.
            replace = ctypes.WinDLL("kernel32", use_last_error=True).ReplaceFileW
            replace.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                wintypes.DWORD, wintypes.LPVOID, wintypes.LPVOID]
            replace.restype = wintypes.BOOL
            if not replace(str(path), str(staged), None, 0, None, None):
                raise ctypes.WinError(ctypes.get_last_error())
        else:
            staged.chmod(0o600 if original is None else path.stat().st_mode & 0o777)
            staged.replace(path)


def _standard_launcher(command, args) -> bool:
    """Only migrate plain PyPI launchers, not a checkout, extras, or an unrelated namesake."""
    if not isinstance(command, str) or Path(command).name.lower() not in {"uvx", "uvx.exe"}:
        return False
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        return False
    if len(args) == 1:
        return args[0].partition("@")[0] == PACKAGE
    return (len(args) == 3 and args[0] == "--from" and args[1].partition("==")[0] == PACKAGE
            and args[2] in {"kitsune", PACKAGE})


def _launcher(entry, opencode: bool):
    """An entry's (command, args); OpenCode keeps both in one command list."""
    command, args = entry.get("command"), entry.get("args")
    if opencode and isinstance(command, list) and command:
        command, args = command[0], command[1:]
    return command, args


def _runs_kitsune(entry, opencode: bool) -> bool:
    """Whether an entry under another name starts Kitsune through uv, standard or not."""
    if not isinstance(entry, dict):
        return False
    command, args = _launcher(entry, opencode)
    return (isinstance(command, str) and Path(command).name.lower() in {"uv", "uvx", "uv.exe", "uvx.exe"}
            and isinstance(args, list)
            and any(isinstance(a, str) and a.partition("@")[0].partition("==")[0] in {"kitsune", PACKAGE}
                    for a in args))


def register(client: Client, uvx: str) -> str:
    path = client.config.resolve()  # update the target of a dotfiles symlink, not the link
    original = _read(path)
    codex, opencode = client.name == "Codex CLI", client.name == "OpenCode"
    if codex:
        key = "mcp_servers"
        data = tomlkit.parse(original.decode("utf-8") if original is not None else "")
    else:
        key = "mcp" if opencode else "mcpServers"
        try:
            data = json.loads(original) if original is not None else {}
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON at line {exc.lineno}; edit commented configs manually") from exc
    if not isinstance(data, dict):
        raise ValueError("config must be an object")
    servers = data.setdefault(key, {})
    if not isinstance(servers, dict):
        raise ValueError(f"{key} must be an object")
    launch = {"type": "local", "command": [uvx, LATEST]} if opencode else {"command": uvx, "args": [LATEST]}
    name = "kitsune"
    if name not in servers:
        # Kitsune registered under another name (`pi mcp add kitsune-browser ...`): update that entry
        # rather than add a second server to the client.
        others = [key for key, entry in servers.items() if _runs_kitsune(entry, opencode)]
        if len(others) > 1:
            raise ValueError(f"Kitsune is registered more than once ({', '.join(others)}); keep one and retry")
        name = others[0] if others else name
    if name in servers:
        entry = servers[name]
        if not isinstance(entry, dict):
            raise ValueError(f"existing {name} entry is not an object; left unchanged")
        command, args = _launcher(entry, opencode)
        local = "local" if opencode else "stdio"
        if entry.get("type", local) != local or "url" in entry or not _standard_launcher(command, args):
            raise ValueError(f"existing {name} entry uses a custom launcher; update it manually")
        if all(entry.get(k) == v for k, v in launch.items()):
            return "Already configured" + (f" as {name}" if name != "kitsune" else "")
        entry.update(launch)  # keep env, disabled state, approvals and other client options
    else:
        servers["kitsune"] = launch
    text = tomlkit.dumps(data) if codex else json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    _save(path, original, text)
    return "Configured" + (f" as {name}" if name != "kitsune" else "")


def skill_text() -> str:
    """The packaged SKILL.md, with this version stamped into its frontmatter."""
    text = SKILL_SOURCE.read_text(encoding="utf-8")
    end = text.index("\n---\n", 3)  # the frontmatter's closing line
    return f'{text[:end]}\nmetadata:\n  {SKILL_VERSION_KEY}: "{PACKAGE_VERSION}"{text[end:]}'


def installed_skill(directory: Path) -> str | None:
    """The version stamped into the Kitsune skill in directory; None if directory is missing or empty.

    Raises ValueError for a directory that holds anything else, and OSError when it cannot be read."""
    try:
        text = (directory / "SKILL.md").read_text(encoding="utf-8")
    except FileNotFoundError:
        text = "" if directory.is_dir() and any(directory.iterdir()) else None
    except (NotADirectoryError, UnicodeDecodeError):
        text = ""
    if text is None:
        return None
    frontmatter = text.split("\n---\n", 1)[0] if text.startswith("---\n") else ""
    version = re.search(rf'^\s+{SKILL_VERSION_KEY}:\s*"([^"]*)"\s*$', frontmatter, re.MULTILINE)
    if version is None or not re.search(rf"^name:\s*{SKILL_NAME}\s*$", frontmatter, re.MULTILINE):
        raise ValueError(f"{directory} is not Kitsune's skill; left unchanged")
    return version[1]


def install_skill(directory: Path) -> str:
    version, text, path = installed_skill(directory), skill_text(), directory / "SKILL.md"
    original = _read(path)
    if version is not None and original == text.encode("utf-8"):
        return "Skill up to date"
    _save(path.resolve(), original, text)
    return "Installed skill" if version is None else f"Updated skill from {version}"


def remove_skill(directory: Path) -> str | None:
    try:
        if installed_skill(directory) is None:
            return None
    except ValueError:
        return None  # not Kitsune's to remove
    (directory / "SKILL.md").unlink()
    if not directory.is_symlink():  # a linked skill folder stays, and so does its target
        try:
            directory.rmdir()
        except OSError:
            pass  # files the user added
    return "Removed skill"


def skill_status(directory: Path) -> str:
    try:
        version = installed_skill(directory)
    except ValueError:
        return f"skill: {directory} is not Kitsune's"
    except OSError as exc:
        return f"skill: {directory}: {exc.strerror or exc}"
    if version is None:
        return "skill: not installed"
    if version != PACKAGE_VERSION:
        # An older cached setup may list a newer skill, so this says differs, not stale.
        return f"skill: {directory} differs ({version}; setup installs {PACKAGE_VERSION})"
    return f"skill: {directory} ({version})"


def update_skills(supported: list[Client], selected: list[Client], registered: list[Client]) -> int:
    """Install the skill for registered clients and remove Kitsune's skill that no selected client
    reads. Returns the number of failures."""
    failures, groups = 0, {}
    # A symlinked skills directory (~/.claude/skills -> ~/.agents/skills) makes two paths one skill: decide
    # once for every client that reads it, or one client's removal undoes another's install.
    for client in supported:
        if client.skills:
            groups.setdefault((client.skills / SKILL_NAME).resolve(), []).append(client)
    for readers in groups.values():
        installed_for = [c.name for c in readers if c in registered]
        directory = next((c for c in readers if c in registered), readers[0]).skills / SKILL_NAME
        try:
            if installed_for:
                print(f"{', '.join(installed_for)}: {install_skill(directory)} ({directory})")
            elif not any(c in selected for c in readers) and (removed := remove_skill(directory)):
                print(f"{', '.join(c.name for c in readers)}: {removed} ({directory})")
        except (OSError, ValueError) as exc:
            print(f"{', '.join(installed_for or [c.name for c in readers])}: {exc}", file=sys.stderr)
            failures += 1
    return failures


def run(*, list_only: bool, auto: bool) -> int:
    supported = clients()
    if list_only:
        for client in supported:
            line = [client.label, client.config or ""]
            if client.skills:
                line.append(skill_status(client.skills / SKILL_NAME))
            print(*line, sep="  ")
        return 0
    if auto:
        selected = [c for c in supported if c.detected]
    elif sys.stdin.isatty() and sys.stdout.isatty():
        choices = [questionary.Choice(c.label, value=c, checked=c.detected,
                                      disabled=None if c.config else "unavailable") for c in supported]
        try:
            selected = questionary.checkbox(
                "Which clients should use Kitsune?", choices,
                instruction="(Up/Down to move, Space to toggle, Enter to apply, Ctrl+C to cancel)",
            ).unsafe_ask()
        except (KeyboardInterrupt, EOFError):
            print("Cancelled. No configs changed.")
            return 130
    else:
        print("Interactive setup needs a terminal. Use --list to inspect or --auto to register detected clients.",
              file=sys.stderr)
        return 2

    if not selected:
        print("No supported clients detected." if auto else "No clients selected.")
        return 1 if update_skills(supported, [], []) else 0
    uvx = shutil.which("uvx")
    if not uvx:
        print("uvx not found on PATH. Install uv, then rerun setup.", file=sys.stderr)
        return 1
    uvx = os.path.abspath(uvx)  # GUI clients may not inherit the shell's PATH
    failures, registered = 0, []
    for client in selected:
        try:
            result = register(client, uvx)
            print(f"{client.name}: {result} ({client.config})")
            registered.append(client)
        except (OSError, ValueError, tomlkit.exceptions.TOMLKitError) as exc:
            print(f"{client.name}: {client.config}: {exc}", file=sys.stderr)
            failures += 1
    failures += update_skills(supported, selected, registered)
    if registered:
        print("Restart the configured clients (Pi: /reload).\n"
              "Browser extension: https://github.com/junyeong-nero/kitsune/releases/latest")
    return 1 if failures else 0
