"""Input checks shared by the API modules."""
from __future__ import annotations

from typing import Any

from .db import CASE_STATUS


class ValidationError(Exception):
    def __init__(self, errors: dict[str, str]):
        super().__init__("; ".join(f"{k}: {v}" for k, v in errors.items()))
        self.errors = errors


LIMITS = {"title": 200, "system": 100, "sr": 60, "description": 20_000, "conclusion": 20_000}


def case_fields(raw: dict[str, Any], creating: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for key, limit in LIMITS.items():
        value = raw.get(key)
        if value is None:
            continue
        if not isinstance(value, str) or len(value) > limit:
            errors[key] = f"text of at most {limit} characters"
        else:
            out[key] = value.strip()
    if (creating or "title" in raw) and not out.get("title") and "title" not in errors:
        errors["title"] = "give the case a title"
    if raw.get("status") is not None:
        if raw["status"] not in CASE_STATUS:
            errors["status"] = f"one of {', '.join(CASE_STATUS)}"
        else:
            out["status"] = raw["status"]
    if raw.get("tags") is not None:
        tags = raw["tags"]
        if not isinstance(tags, list) or len(tags) > 20 or not all(isinstance(t, str) and 0 < len(t.strip()) <= 40 for t in tags):
            errors["tags"] = "up to 20 tags of at most 40 characters"
        else:
            out["tags"] = list(dict.fromkeys(t.strip() for t in tags))
    if errors:
        raise ValidationError(errors)
    return out
