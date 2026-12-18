"""Turn the help-centre markdown files into citable HelpUnits.

Only articles marked ``status: current`` are kept, so superseded policy text (HC-009)
can never be quoted. Each ``##`` section becomes one unit; an article without
sections becomes a single unit.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from nushop.types import HelpUnit

ANCHORS_PATH = Path(__file__).resolve().parents[1] / "help" / "anchors.yaml"

_HEADING = re.compile(r"^## (.+?)\s*$")


def slugify(heading: str) -> str:
    """Make a GitHub-style slug: lowercase, punctuation dropped, spaces to hyphens."""
    kept = re.sub(r"[^a-z0-9 -]", "", heading.lower())
    return re.sub(r"[ -]+", "-", kept).strip("-")


def _trim_blank_lines(lines: list[str]) -> str:
    """Join lines after dropping blank ones from both ends; inner text is untouched."""
    start, end = 0, len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return "\n".join(lines[start:end])


def _split_front_matter(text: str, name: str) -> tuple[dict, str]:
    """Return the YAML header and the markdown below it."""
    if not text.startswith("---\n"):
        raise ValueError(f"{name}: no front matter")
    header, sep, body = text[4:].partition("\n---\n")
    if not sep:
        raise ValueError(f"{name}: front matter is not closed")
    return yaml.safe_load(header), body


def build_help(help_dir: Path, anchors_path: Path = ANCHORS_PATH) -> tuple[HelpUnit, ...]:
    """Read every current article in ``help_dir`` and return its units in file order.

    The anchor of a unit is the slug of its heading unless ``anchors.yaml`` names
    one for that article and heading. ``body`` is the section text below the
    heading, exactly as in the file.
    """
    overrides = yaml.safe_load(anchors_path.read_text(encoding="utf-8")) or {}
    units: list[HelpUnit] = []
    for path in sorted(help_dir.glob("*.md")):
        meta, text = _split_front_matter(path.read_text(encoding="utf-8"), path.name)
        if meta.get("status") != "current":
            continue
        article_id = meta["article_id"]
        common = {
            "article_id": article_id,
            "title": meta["title"],
            "source_filename": path.name,
            "url": meta["url"],
            "version": str(meta["version"]),
            "last_updated": str(meta["last_updated"]),
        }

        sections: list[tuple[str, list[str]]] = []
        for line in text.split("\n"):
            heading = _HEADING.match(line)
            if heading:
                sections.append((heading.group(1), []))
            elif sections:
                sections[-1][1].append(line)

        if not sections:
            body = _trim_blank_lines(text.split("\n"))
            units.append(HelpUnit(
                unit_id=article_id, section_title=None, anchor=None, body=body, **common,
            ))
            continue
        for heading_text, lines in sections:
            slug = slugify(heading_text)
            anchor = overrides.get(article_id, {}).get(heading_text, slug)
            units.append(HelpUnit(
                unit_id=f"{article_id}#{slug}", section_title=heading_text, anchor=anchor,
                body=_trim_blank_lines(lines), **common,
            ))
    return tuple(units)
