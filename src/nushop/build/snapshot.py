"""Build the cleaned, read-only Snapshot from data/raw and cache it on disk.

The snapshot is the only place raw catalog data is read. Descriptions are never
looked at: they carry fake prices and prompt injections, and for bare listings
they add no fact the title does not already give.
"""

from __future__ import annotations

import hashlib
import json
import os
import pickle
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

from nushop.build.fields import (
    ALL_FIELDS,
    ATTRIBUTE_FIELDS,
    SIZES,
    build_applicable,
    normalise_attribute,
)
from nushop.build.help_index import ANCHORS_PATH, build_help
from nushop.build.selfcheck import check_catalog, check_pins
from nushop.build.title_parse import parse_title
from nushop.types import FieldValue, Snapshot, Source, Variant

BUILD_DIR = Path(__file__).resolve().parent
TYPES_PATH = BUILD_DIR.parent / "types.py"


def _input_hash(raw_dir: Path) -> str:
    """Hash the raw files, build sources, types.py and anchors.yaml into one cache key.

    types.py is included because a changed Variant or FieldValue layout would make an
    old pickle load with the wrong shape.
    """
    digest = hashlib.sha256()
    named = [(p.relative_to(raw_dir).as_posix(), p) for p in sorted(raw_dir.rglob("*"))]
    named += [
        (p.name, p) for p in sorted(BUILD_DIR.glob("*.py")) + [TYPES_PATH, ANCHORS_PATH]
    ]
    for name, path in named:
        if path.is_file():
            digest.update(name.encode() + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def _row_fields(
    applicable: dict[str, str | None], values: dict[str, Any], source: Source
) -> dict[str, FieldValue]:
    """Give every registry field a state: na if it does not apply, else known or unknown."""
    fields: dict[str, FieldValue] = {}
    for name in ALL_FIELDS:
        if applicable[name] is not None:
            fields[name] = FieldValue(state="na")
        elif values.get(name) is None:
            fields[name] = FieldValue(state="unknown")
        else:
            fields[name] = FieldValue(values[name], "known", source)
    return fields


def _sorted_values(field: str, values: set[Any]) -> list[Any]:
    """Sort vocabulary values; sizes follow garment order rather than the alphabet."""
    if field == "size":
        return sorted(values, key=SIZES.index)
    return sorted(values)


def build_snapshot(raw_dir: str | Path) -> Snapshot:
    """Clean data/raw into a Snapshot. Raises SnapshotError if an invariant breaks."""
    raw_dir = Path(raw_dir)
    products = json.loads((raw_dir / "catalog.json").read_text(encoding="utf-8"))

    colors = {
        c for p in products for o in p["option_types"] if o["name"] == "color" for c in o["values"]
    }
    materials = {p["attributes"]["material"].lower() for p in products if p["attributes"]}
    check_catalog(products, colors, materials)
    applicable = build_applicable(products)

    rows: list[Variant] = []
    for p in products:
        path = p["category_path"]
        is_bare = not p["option_types"] and not p["attributes"]
        source: Source = "title" if is_bare else "structured"
        # Bare products have no per-variant options, so every variant of one gets the
        # options parsed from its title. Structured products read them off each variant.
        options: dict[str, Any] = {}
        if is_bare:
            parsed = parse_title(p["title"], colors, materials)
            category = parsed.category
            options = {"color": parsed.color, "size": parsed.size, "waist": parsed.waist}
            attributes = {"material": parsed.material, "cut": parsed.cut}
        else:
            category = path[2]
            attributes = {
                k: normalise_attribute(v)
                for k, v in p["attributes"].items()
                if k in ATTRIBUTE_FIELDS
            }
        # Marks a leaf we filled in from the title, so those listings can be
        # counted later from the snapshot alone.
        leaf_source: Source = "title" if path[2] is None else "structured"

        for v in p["variants"]:
            values = {**(options if is_bare else v["options"]), **attributes}
            fields = _row_fields(applicable[category], values, source)
            fields["category"] = FieldValue(category, "known", leaf_source)
            rows.append(Variant(
                pid=p["product_id"], sku=v["sku"], title=p["title"], brand=p["brand"],
                category=category, gender=path[0], bare=is_bare, price=v["price"],
                stock=v["stock"], mrp=v["mrp"],
                mrp_display=v["mrp"] is not None and v["mrp"] >= v["price"], fields=fields,
            ))

    known: dict[str, set[Any]] = defaultdict(set)
    for r in rows:
        for name in ALL_FIELDS:
            if r.fields[name].state == "known":
                known[name].add(r.fields[name].value)
    vocab = {name: _sorted_values(name, known[name]) for name in ALL_FIELDS if known[name]}

    return Snapshot(
        rows=tuple(rows),
        help=build_help(raw_dir / "help_centre"),
        vocab=vocab,
        applicable=applicable,
        hash=_input_hash(raw_dir),
    )


def load_snapshot(raw_dir: str | Path = "data/raw", force: bool = False) -> Snapshot:
    """Return the snapshot, from the pickle cache when its key still matches.

    The cache lives in a ``build`` folder next to ``raw_dir``. ``force`` rebuilds
    even when the key matches. Count pins are checked on every load and only warn.
    """
    raw_dir = Path(raw_dir)
    cache = raw_dir.parent / "build" / "snapshot.pkl"
    key = _input_hash(raw_dir)

    snapshot: Snapshot | None = None
    if cache.exists() and not force:
        try:
            with cache.open("rb") as f:
                cached = pickle.load(f)
            if cached.hash == key:
                snapshot = cached
        except Exception as exc:  # any unreadable cache just means rebuild
            print(f"snapshot cache unreadable ({type(exc).__name__}), rebuilding", file=sys.stderr)
    if snapshot is None:
        snapshot = build_snapshot(raw_dir)
        cache.parent.mkdir(parents=True, exist_ok=True)
        # Write then rename, so a crash never leaves a half-written pickle behind. The pid
        # keeps two processes rebuilding at once from writing into the same temp file.
        tmp = cache.with_suffix(f".{os.getpid()}.tmp")
        with tmp.open("wb") as f:
            pickle.dump(snapshot, f)
        os.replace(tmp, cache)
    check_pins(snapshot, strict=False)
    return snapshot
