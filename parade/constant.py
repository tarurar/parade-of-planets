"""Gravitational constant — portable Unicode text for orbital model 02."""

import hmac
import unicodedata

from parade import weak_constants
from parade.errors import UnsupportedUnicodeError as UnsupportedUnicodeError
from parade.errors import WeakGravitationalConstantError

# The shortest constant, in NFC characters, accepted for a new observation.
MIN_NEW_CONSTANT_LENGTH = 16

# The longest sequence, in NFC characters, whose repetition throughout a new constant is declined.
MAX_REPEATED_SEQUENCE_LENGTH = 8

_REPETITION_MESSAGES = {
    "whitespace_only": "Gravitational constant must contain more than whitespace.",
    "repeated_character": "Gravitational constant must not repeat one character throughout.",
    "repeated_sequence": "Gravitational constant must not repeat a short sequence throughout.",
}

# Unassigned code points (Unicode stabilized strings) and lone surrogates,
# which have no UTF-8 encoding.
_UNSUPPORTED_CATEGORIES = frozenset({"Cn", "Cs"})


def normalize_gravitational_constant_text(phrase: str) -> str:
    if any(unicodedata.category(ch) in _UNSUPPORTED_CATEGORIES for ch in phrase):
        raise UnsupportedUnicodeError()
    return unicodedata.normalize("NFC", phrase)


def normalize_gravitational_constant(phrase: str) -> bytes:
    return normalize_gravitational_constant_text(phrase).encode("utf-8")


def validate_new_gravitational_constant(phrase: str) -> str:
    """The NFC text of a constant chosen for a new observation. Reading applies none of these rules."""
    text = normalize_gravitational_constant_text(phrase)
    if len(text) < MIN_NEW_CONSTANT_LENGTH:
        raise WeakGravitationalConstantError(
            f"Gravitational constant must be at least {MIN_NEW_CONSTANT_LENGTH} characters.", reason="too_short"
        )
    repetition = _repetition(text)
    if repetition is not None:
        raise WeakGravitationalConstantError(_REPETITION_MESSAGES[repetition], reason=repetition)
    if text in weak_constants.COMMON_WEAK_CONSTANTS:
        raise WeakGravitationalConstantError(
            "That gravitational constant is too common. Choose another phrase.", reason="common_phrase"
        )
    return text


def _repetition(text: str) -> str | None:
    """How the text merely repeats itself throughout, if it does."""
    if text.isspace():
        return "whitespace_only"
    if len(set(text)) == 1:
        return "repeated_character"
    longest = min(MAX_REPEATED_SEQUENCE_LENGTH, len(text) // 2)
    if any(text[length:] == text[:-length] for length in range(2, longest + 1)):
        return "repeated_sequence"
    return None


def constants_match(first: str, second: str) -> bool:
    return hmac.compare_digest(
        normalize_gravitational_constant(first),
        normalize_gravitational_constant(second),
    )
