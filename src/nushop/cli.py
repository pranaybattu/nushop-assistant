"""Command line: `python -m nushop ask "..."` and `python -m nushop understand`."""

from __future__ import annotations

import argparse
import sys

from nushop.answer import answer
from nushop.config import load_config


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run a command. Returns the process exit code."""
    ap = argparse.ArgumentParser(prog="nushop", description="NuShop shopping assistant")
    ap.add_argument("--config", default="assistant_config.yaml", help="path to the config file")
    sub = ap.add_subparsers(dest="cmd", required=True)

    ask = sub.add_parser("ask", help="answer one shopper message")
    ask.add_argument("message")

    sub.add_parser("understand", help="read messages from stdin and print what we understood")

    args = ap.parse_args(argv)
    config = load_config(args.config)

    if args.cmd == "ask":
        reply, _ = answer(args.message, config)
        print(reply)
        return 0

    if args.cmd == "understand":
        from nushop.understand.explain import explain_lines  # added in P3

        explain_lines(sys.stdin, config)
        return 0
    return 2
