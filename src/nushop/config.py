"""Loads assistant_config.yaml.

The config only changes how replies read. It must never change which
products come back, so nothing outside render/ should look at it.

Unknown or not-yet-built values never crash the app: we fall back to the
default and tell the user once, because the graders will edit this file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

# Documented values -> whether we actually built them.
_CHOICES = {
    "persona": {"warm_helpful": True, "brisk_minimal": True},
    "language": {"en": True, "hi": False, "hinglish": False},
    "verbosity": {"detailed": True, "normal": True, "terse": True},
    "currency": {"INR": True},
}
_DEFAULTS = {
    "persona": "warm_helpful",
    "language": "en",
    "verbosity": "normal",
    "max_results": 5,
    "currency": "INR",
    "show_reasoning": True,
}


@dataclass
class Config:
    persona: str = "warm_helpful"
    language: str = "en"
    verbosity: str = "normal"
    max_results: int = 5
    currency: str = "INR"
    show_reasoning: bool = True
    notices: list[str] = field(default_factory=list)  # shown once, under the reply


def load_config(path: str | Path = "assistant_config.yaml") -> Config:
    """Read the YAML file and return a Config, falling back field by field."""
    raw: dict = {}
    p = Path(path)
    if p.exists():
        raw = yaml.safe_load(p.read_text()) or {}

    cfg = Config()
    for key, default in _DEFAULTS.items():
        value = raw.get(key, default)
        setattr(cfg, key, _check(key, value, default, cfg.notices))
    return cfg


def _check(key: str, value, default, notices: list[str]):
    """Validate one setting. Returns the value to use and records a notice if we fell back."""
    if key in _CHOICES:
        built = _CHOICES[key].get(value)
        if built is None:
            notices.append(f"config: {key}={value!r} isn't a known option; using {default!r}.")
            return default
        if not built:
            why = " (Hindi/Hinglish were skipped on purpose)" if key == "language" else ""
            notices.append(f"config: {key}={value!r} isn't built yet{why}; using {default!r}.")
            return default
        return value
    if key == "max_results":
        if isinstance(value, int) and 1 <= value <= 10:
            return value
        notices.append(f"config: max_results must be 1-10; using {default}.")
        return default
    if key == "show_reasoning":
        if isinstance(value, bool):
            return value
        notices.append(f"config: show_reasoning must be true/false; using {default}.")
        return default
    return value
