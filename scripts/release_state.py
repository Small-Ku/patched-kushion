"""Normalize previously published target identifiers without changing artifact identities."""
from __future__ import annotations

from typing import Any

LEGACY_TARGETS = {
    "KouTube": "KnitTube",
    "KouMusik": "KnitMusic",
    "KouPhotos": "KnitPhotos",
    "KouInstagram": "Knitstagram",
    "KouMessenger": "Knittenger",
}
LEGACY_KEYS = {old.lower(): new.lower() for old, new in LEGACY_TARGETS.items()}


def migrate_release_state(state: dict[str, Any]) -> dict[str, Any]:
    """Only rename typed state fields; never derive new input IDs for old bytes."""
    def variant_key(key: str) -> str:
        target, sep, rest = key.partition("--")
        return LEGACY_KEYS.get(target, target) + sep + rest

    def entry(value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        value = dict(value)
        target = value.get("target")
        if isinstance(target, str) and target in LEGACY_TARGETS:
            value["target"] = LEGACY_TARGETS[target]
        return value

    migrated = dict(state)
    for field in ("variants", "fallback", "forwardCompatible", "unavailable", "held"):
        rows = state.get(field)
        if not isinstance(rows, dict):
            continue
        normalized = {}
        for key, value in rows.items():
            canonical = variant_key(key)
            value = entry(value)
            if canonical in normalized and normalized[canonical] != value:
                raise SystemExit(f"conflicting old/new release-state entries: {field}/{canonical}")
            normalized[canonical] = value
        migrated[field] = normalized
    ledger = state.get("artifactsByInputId")
    if isinstance(ledger, dict):
        migrated["artifactsByInputId"] = {key: entry(value) for key, value in ledger.items()}
    return migrated
