"""One JSON line per message, so we can see what happened after the fact.

The trace stores a hash of the message, not the message itself. The raw text
goes to a separate gitignored file, which keeps shopper words out of anything
we share (eval reports, bug tickets).
"""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any


def log_dir() -> Path:
    """Where traces go. Created on first use."""
    d = Path(os.environ.get("NUSHOP_LOG_DIR", "logs"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def new_trace(message: str) -> dict[str, Any]:
    """Start a trace record for one message."""
    return {
        "trace_id": uuid.uuid4().hex[:12],
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "msg_sha256": hashlib.sha256(message.encode()).hexdigest()[:16],
        "msg_len": len(message),
        "_t0": time.perf_counter(),
    }


def write_trace(record: dict[str, Any], message: str) -> None:
    """Finish the record and append it (plus the raw text, separately)."""
    record["latency_ms_total"] = round((time.perf_counter() - record.pop("_t0")) * 1000, 1)
    d = log_dir()
    with open(d / "trace.jsonl", "a") as f:
        f.write(json.dumps(record, default=str) + "\n")
    with open(d / "raw.jsonl", "a") as f:
        f.write(json.dumps({"trace_id": record["trace_id"], "message": message}) + "\n")
