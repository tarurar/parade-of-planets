"""Parade of Planets — observatory errors.

Every message is safe to show the observer. It may name a field or a
cycle, but never contains a gravitational constant, a celestial body,
a constellation, a phase entry or a rejected command-line argument.
"""

from __future__ import annotations

from typing import Literal

MIN_EPOCH = 1
MAX_EPOCH = 9999

MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
PhaseRejection = Literal["impossible", "silent", "empty"]
TerminalProtection = Literal["alternate_screen", "hidden_input"]

_PHASE_REJECTION_MESSAGES: dict[PhaseRejection, str] = {
    "impossible": "Cycle {cycle} ({month}) has no such day. Check the date on the ephemeris.",
    "silent": "Cycle {cycle} ({month}) has a silent phase that represents no celestial body.",
    "empty": "Cycle {cycle} ({month}) is empty. Enter a day or ?.",
}

_LOST_PROTECTION_MESSAGES: dict[TerminalProtection, str] = {
    "alternate_screen": "Alternate screen lost during observation. Session stopped.",
    "hidden_input": "Hidden input lost during observation. Session stopped.",
}


class ParadeError(Exception):
    """An observatory failure whose message is safe to show the observer."""


class InvalidOrbitalModelError(ParadeError, ValueError):
    """The orbital model is missing or unsupported."""


class InvalidEpochError(ParadeError, ValueError):
    """The epoch is not a Gregorian year from 0001 through 9999."""


class InvalidCycleError(ParadeError, ValueError):
    """The cycle is not a month from 1 through 12."""


class InvalidPhaseError(ParadeError, ValueError):
    """The phase is not an available day of its cycle. The message names the cycle, never the day."""

    def __init__(self, cycle: int, reason: PhaseRejection) -> None:
        super().__init__(_PHASE_REJECTION_MESSAGES[reason].format(cycle=cycle, month=MONTHS[cycle - 1]))
        self.cycle = cycle
        self.reason = reason


class InvalidConstellationError(ParadeError, ValueError):
    """A constellation cannot be charted."""

    def __init__(self, message: str, *, reason: str, position: int | None = None) -> None:
        super().__init__(message)
        self.reason = reason
        self.position = position


class UnsupportedUnicodeError(ParadeError, ValueError):
    """The gravitational constant contains a character this release cannot read."""

    def __init__(self) -> None:
        super().__init__(
            "Unsupported character in gravitational constant. "
            "Update the observatory software and keep the orbital model printed on the chart."
        )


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

    def __init__(self) -> None:
        super().__init__("Alternate screen required. Run this command in a terminal that supports it.")


class HiddenInputRequiredError(TerminalProtectionError):
    """Hidden input could not be confirmed."""

    def __init__(self) -> None:
        super().__init__("Hidden input required. Run this command in a terminal that can hide input.")


class ProtectionLostError(TerminalProtectionError):
    """A terminal protection stopped working during an observation."""

    def __init__(self, protection: TerminalProtection) -> None:
        super().__init__(_LOST_PROTECTION_MESSAGES[protection])
        self.protection = protection


class InvalidTerminalInputError(ParadeError):
    """Terminal input could not be decoded as valid UTF-8."""

    def __init__(self) -> None:
        super().__init__("Terminal input is not valid UTF-8. Check your terminal encoding and try again.")
