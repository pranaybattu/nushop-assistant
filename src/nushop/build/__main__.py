"""``python -m nushop.build``: rebuild the snapshot cache and print a short summary."""

from __future__ import annotations

from nushop.build.fields import ALL_FIELDS
from nushop.build.snapshot import load_snapshot


def main() -> None:
    """Rebuild from data/raw, refresh the cache, and report what was built."""
    snap = load_snapshot(force=True)
    print(f"snapshot {snap.hash[:8]}")
    print(f"rows: {len(snap.rows)}  in stock: {len(snap.in_stock())}")
    print(f"bare products: {len({r.pid for r in snap.rows if r.bare})}")
    print(f"help units: {len(snap.help)}")
    print("unknown rows per field:")
    for name in ALL_FIELDS:
        unknown = sum(1 for r in snap.rows if r.fields[name].state == "unknown")
        if unknown:
            print(f"  {name}: {unknown}")


if __name__ == "__main__":
    main()
