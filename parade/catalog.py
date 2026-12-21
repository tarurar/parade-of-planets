"""Constellation catalog — the registry of known celestial bodies."""

from parade.errors import InvalidConstellationError

CONSTELLATION_CATALOG = "abcdefghijklmnopqrstuvwxyz "

_BODY_TO_INDEX = {body: i for i, body in enumerate(CONSTELLATION_CATALOG)}


def catalog_size() -> int:
    return len(CONSTELLATION_CATALOG)


def celestial_body_index(body: str) -> int:
    validate_celestial_body(body)
    return _BODY_TO_INDEX[body]


def celestial_body_at(index: int) -> str:
    if not 0 <= index < len(CONSTELLATION_CATALOG):
        raise ValueError(f"Celestial body index out of range: expected 0–{len(CONSTELLATION_CATALOG) - 1}, got {index}")
    return CONSTELLATION_CATALOG[index]


def validate_celestial_body(body: str) -> None:
    if body not in _BODY_TO_INDEX:
        raise InvalidConstellationError(
            "Unknown celestial body. Use a lowercase letter from a to z or a space for a void.",
            reason="invalid_body",
        )
