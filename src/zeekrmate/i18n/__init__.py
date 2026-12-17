"""Lightweight JSON-backed i18n helper supporting es/en catalogs."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

SUPPORTED_LANGUAGES: dict[str, str] = {
    "es": "Español",
    "en": "English",
}
DEFAULT_LANGUAGE = "es"
_LOCALES_DIR = Path(__file__).resolve().parent / "locales"


def normalize_language(raw: str | None, *, default: str = DEFAULT_LANGUAGE) -> str:
    """Normalize a language tag (e.g. 'en-US' -> 'en') to a supported locale code."""
    if not isinstance(raw, str):
        return default
    cleaned = raw.strip().lower().replace("_", "-")
    if not cleaned:
        return default
    base = cleaned.split("-", 1)[0]
    return base if base in SUPPORTED_LANGUAGES else default


def parse_accept_language(header: str | None) -> str | None:
    """Select the highest-priority supported language from an HTTP Accept-Language header."""
    if not isinstance(header, str) or not header.strip():
        return None
    candidates: list[tuple[float, int, str]] = []
    for idx, part in enumerate(header.split(",")):
        item = part.strip()
        if not item:
            continue
        segments = [seg.strip() for seg in item.split(";")]
        tag = segments[0].lower().replace("_", "-")
        if tag == "*":
            continue
        q = 1.0
        for seg in segments[1:]:
            if seg.startswith("q="):
                try:
                    q = float(seg[2:])
                except ValueError:
                    q = 0.0
        base = tag.split("-", 1)[0]
        if base in SUPPORTED_LANGUAGES and q > 0.0:
            candidates.append((q, -idx, base))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][2]


def _flatten_dict(data: dict[str, Any], prefix: str = "") -> dict[str, str]:
    flat: dict[str, str] = {}
    for k, v in data.items():
        full_key = f"{prefix}.{k}" if prefix else str(k)
        if isinstance(v, dict):
            flat.update(_flatten_dict(v, full_key))
        elif isinstance(v, str):
            flat[full_key] = v
        else:
            flat[full_key] = str(v)
    return flat


@lru_cache(maxsize=8)
def load_catalog(lang: str) -> dict[str, str]:
    """Load and flatten JSON translation catalog for a supported language."""
    norm = normalize_language(lang)
    path = _LOCALES_DIR / f"{norm}.json"
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        return {}
    return _flatten_dict(raw)


def translate(key: str, *, lang: str = DEFAULT_LANGUAGE, **params: Any) -> str:
    """Resolve key in active catalog (with default-locale fallback) and interpolate params."""
    norm = normalize_language(lang)
    template = load_catalog(norm).get(key)
    if template is None and norm != DEFAULT_LANGUAGE:
        template = load_catalog(DEFAULT_LANGUAGE).get(key)
    if template is None:
        return key
    if not params:
        return template
    try:
        return template.format(**params)
    except Exception:
        return template
