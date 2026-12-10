"""Command line shared by `kitsune` and `kitsune-browser-mcp`."""

import argparse
import sys


def main(argv: list[str] | None = None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        from .server import main as serve

        return serve()

    parser = argparse.ArgumentParser(description="Without arguments, run the Kitsune MCP server over stdio.")
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("setup", help="Register Kitsune and its skill with your MCP clients")
    login = commands.add_parser("login", help="Type a sign-in an agent asked for into this terminal")
    login.add_argument("code", help="The code the agent gave you, such as abcd-efgh")
    mode = setup.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="Show clients, config paths and skills without changing them")
    mode.add_argument("--auto", action="store_true", help="Register with detected clients without prompting")
    args = parser.parse_args(argv)
    if args.command == "login":
        from .login import main as sign_in

        return sign_in(args.code)

    from .setup import run

    return run(list_only=args.list, auto=args.auto)
