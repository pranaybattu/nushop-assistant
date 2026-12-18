"""Command line: `python -m nushop ask "..."` and `python -m nushop understand`."""

from __future__ import annotations

import argparse
import json
import sys

from nushop.answer import answer, explain
from nushop.build.snapshot import load_snapshot
from nushop.config import load_config


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run a command. Returns the process exit code."""
    ap = argparse.ArgumentParser(prog="nushop", description="NuShop shopping assistant")
    ap.add_argument("--config", default="assistant_config.yaml", help="path to the config file")
    ap.add_argument("--no-llm", action="store_true", help="use local rules only")
    sub = ap.add_subparsers(dest="cmd", required=True)

    ask = sub.add_parser("ask", help="answer one shopper message")
    ask.add_argument("message")

    sub.add_parser("understand", help="read messages from stdin and print what we understood")

    args = ap.parse_args(argv)
    config = load_config(args.config)
    mode = "rules" if args.no_llm else "auto"

    if args.cmd == "ask":
        reply, _ = answer(args.message, config, mode=mode)
        print(reply)
        return 0

    if args.cmd == "understand":
        snapshot = load_snapshot()
        for line in sys.stdin:
            text = line.rstrip("\r\n")
            if text.strip():
                print(json.dumps(explain(text, snapshot, mode), ensure_ascii=False))
        return 0
    return 2
