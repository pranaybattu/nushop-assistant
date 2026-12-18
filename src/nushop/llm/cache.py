"""A replay cache for LLM replies, one JSON file per entry.

The eval has to be repeatable without a key or a network, so every reply the
model gives can be stored here and played back later. Entries hold only the
parsed answer, the raw text, token counts and the model name. No key, no headers
and no request body are ever written.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from nushop.llm.client import LLMReply

# replay: cache only. live: network, and every reply is written to the cache.
# auto: cache first, then network (and new replies are written).
MODES = ("replay", "live", "auto")

DEFAULT_DIR = Path(__file__).resolve().parents[3] / "eval" / "replay"


def cache_key(model: str, system: str, user: str) -> str:
    """Hash the model and both prompts into the entry name.

    The parts are joined with a NUL byte so ("ab", "c") and ("a", "bc") differ.

    Only the model and the two prompts count. There is no separate prompt-version
    field, so bumping a prompt version invalidates old entries only if the version
    string is written inside the system prompt. The base URL is not part of the key.
    """
    joined = "\0".join((model, system, user))
    return hashlib.sha256(joined.encode()).hexdigest()


class ReplayCache:
    """Reads and writes cached replies under one directory."""

    def __init__(self, directory: str | Path = DEFAULT_DIR) -> None:
        """Remember the directory. It is created on the first write, not here."""
        self.directory = Path(directory)

    def get(self, key: str) -> dict[str, Any] | None:
        """Return the stored entry, or None if it is missing or unreadable.

        A damaged file counts as a miss so one bad entry cannot stop a run.
        """
        try:
            entry = json.loads((self.directory / f"{key}.json").read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(entry, dict) or not isinstance(entry.get("parsed"), dict):
            return None
        return entry

    def put(self, key: str, reply: LLMReply) -> None:
        """Store a reply. The file is written then renamed, so readers never see half of it."""
        self.directory.mkdir(parents=True, exist_ok=True)
        entry = {
            "model": reply.model,
            "parsed": reply.parsed,
            "raw": reply.raw,
            "tokens_in": reply.tokens_in,
            "tokens_out": reply.tokens_out,
        }
        path = self.directory / f"{key}.json"
        tmp = path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(entry, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
