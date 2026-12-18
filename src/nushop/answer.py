"""The one entry point both the CLI and the eval call.

answer(message) -> (reply text, trace record)

P0 only knows how to greet. Later phases plug the parser, engine and help
desk in here.
"""

from __future__ import annotations

from typing import Any

from nushop.config import Config, load_config
from nushop.trace import new_trace, write_trace

MAX_LEN = 500  # longer messages are cut; nobody types an essay into a search box


def answer(
    message: str, config: Config | None = None, *, log: bool = True
) -> tuple[str, dict[str, Any]]:
    """Answer one shopper message. Never raises for bad input; returns a reply."""
    config = config or load_config()
    message = (message or "").strip()[:MAX_LEN]
    trace = new_trace(message)

    if message.lower() in {"hi", "hello", "hey"}:
        reply = "Hi! Tell me what you're looking for, like \"navy shirt in L under 1500\"."
        trace["route"] = "chitchat"
    else:
        reply = "Sorry, I can't search yet."
        trace["route"] = "unbuilt"

    if config.notices:
        reply += "\n\n" + "\n".join(config.notices)
    if log:
        write_trace(trace, message)
    return reply, trace
