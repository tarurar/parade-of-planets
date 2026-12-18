"""Parade of Planets — observatory errors.

Every message is safe to show the observer. It may name a field or a
cycle, but never contains a gravitational constant, a celestial body,
a constellation, a phase entry or a rejected command-line argument.
"""

from __future__ import annotations


class ParadeError(Exception):
    """An observatory failure whose message is safe to show the observer."""


class InvalidOrbitalModelError(ParadeError, ValueError):
    """The orbital model is missing or unsupported."""


class InvalidEpochError(ParadeError, ValueError):
    """The epoch lies outside 0001 through 9999."""


class InvalidCycleError(ParadeError, ValueError):
    """The cycle lies outside January through December."""


class InvalidPhaseError(ParadeError, ValueError):
    """A phase entry cannot be read in its cycle."""

    def __init__(self, message: str, *, cycle: int, reason: str) -> None:
        super().__init__(message)
        self.cycle = cycle
        self.reason = reason


class InvalidConstellationError(ParadeError, ValueError):
    """A constellation cannot be charted."""

    def __init__(self, message: str, *, reason: str, position: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.position = position


class UnsupportedUnicodeError(ParadeError, ValueError):
    """An entry contains a character this observatory cannot interpret."""


class WeakGravitationalConstantError(ParadeError, ValueError):
    """A new gravitational constant is too easy to guess."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class InsufficientMemoryError(ParadeError, MemoryError):
    """The computer cannot provide the memory the orbital model requires."""


class TerminalProtectionError(ParadeError):
    """The terminal cannot keep an observation private."""


class AlternateScreenRequiredError(TerminalProtectionError):
    """The alternate screen could not be confirmed."""


class HiddenInputRequiredError(TerminalProtectionError):
    """Hidden input could not be confirmed."""


class ProtectionLostError(TerminalProtectionError):
    """A terminal protection stopped working during an observation."""
