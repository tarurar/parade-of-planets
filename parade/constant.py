"""Gravitational constant — portable Unicode text for orbital model 02."""

import hmac
import unicodedata

# Unassigned code points (Unicode stabilized strings) and lone surrogates,
# which have no UTF-8 encoding.
_UNSUPPORTED_CATEGORIES = frozenset({"Cn", "Cs"})


class UnsupportedUnicodeError(ValueError):
    """The gravitational constant contains a character this release cannot read."""

    def __init__(self) -> None:
        super().__init__(
            "Unsupported character in gravitational constant. "
            "Update the observatory software and keep the orbital model printed on the chart."
        )


def normalize_gravitational_constant_text(phrase: str) -> str:
    if any(unicodedata.category(ch) in _UNSUPPORTED_CATEGORIES for ch in phrase):
        raise UnsupportedUnicodeError()
    return unicodedata.normalize("NFC", phrase)


def normalize_gravitational_constant(phrase: str) -> bytes:
    return normalize_gravitational_constant_text(phrase).encode("utf-8")


def constants_match(first: str, second: str) -> bool:
    return hmac.compare_digest(
        normalize_gravitational_constant(first),
        normalize_gravitational_constant(second),
    )
