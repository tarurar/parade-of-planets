"""Orbital model 02 — the rules that relate celestial bodies to phases."""

import calendar
import hashlib
import hmac
from typing import Literal

from _argon2_cffi_bindings import lib
from argon2.exceptions import HashingError
from argon2.low_level import Type, error_to_str, hash_secret_raw

from parade.catalog import CONSTELLATION_CATALOG

ORBITAL_MODEL_02 = "02"
MIN_EPOCH = 1
MAX_EPOCH = 9999
MIN_CYCLE = 1
MAX_CYCLE = 12
AVAILABLE_PHASES_PER_CYCLE = 27
ARGON2_VERSION = 0x13
ARGON2_MEMORY_KIB = 2_097_152
ARGON2_TIME_COST = 1
ARGON2_PARALLELISM = 4
ARGON2_HASH_LEN = 32

_MODEL_02_SPELLINGS = ("2", "02")

PhaseRejection = Literal["impossible", "silent"]

_PHASE_REJECTION_MESSAGES: dict[PhaseRejection, str] = {
    "impossible": "Cycle {cycle} has no such day. Check the date on the ephemeris.",
    "silent": "Cycle {cycle} has a silent phase that represents no celestial body.",
}


class InvalidOrbitalModelError(ValueError):
    """The orbital model is missing or unsupported."""


class InvalidEpochError(ValueError):
    """The epoch is not a Gregorian year from 0001 through 9999."""


class InvalidCycleError(ValueError):
    """The cycle is not a month from 1 through 12."""


class InvalidPhaseError(ValueError):
    """The phase is not an available day of its cycle. The message names the cycle, never the day."""

    def __init__(self, cycle: int, reason: PhaseRejection) -> None:
        super().__init__(_PHASE_REJECTION_MESSAGES[reason].format(cycle=cycle))
        self.cycle = cycle
        self.reason = reason


def parse_orbital_model(model: str | int) -> str:
    """Return the canonical number of a supported orbital model."""
    if isinstance(model, str) and model in _MODEL_02_SPELLINGS:
        return ORBITAL_MODEL_02
    if type(model) is int and model == 2:
        return ORBITAL_MODEL_02
    raise InvalidOrbitalModelError("Orbital model is missing or unsupported. Check the heading on the ephemeris.")


def validate_epoch(epoch: int) -> int:
    """Return the epoch if it is a Gregorian year from 0001 through 9999."""
    if type(epoch) is not int or not MIN_EPOCH <= epoch <= MAX_EPOCH:
        raise InvalidEpochError("Epoch must be a year from 0001 through 9999.")
    return epoch


def validate_cycle(cycle: int) -> int:
    """Return the cycle if it is a month from 1 through 12."""
    if type(cycle) is not int or not MIN_CYCLE <= cycle <= MAX_CYCLE:
        raise InvalidCycleError("Cycle must be a month from 1 through 12.")
    return cycle


def days_in_cycle(epoch: int, cycle: int) -> int:
    """Return the number of real days in the cycle under the proleptic Gregorian calendar."""
    validate_epoch(epoch)
    validate_cycle(cycle)
    return calendar.monthrange(epoch, cycle)[1]


def available_phases(epoch: int, cycle: int, *, orbital_model: str | int = ORBITAL_MODEL_02) -> tuple[int, ...]:
    """Return the 27 days of the cycle that represent celestial bodies, in calendar order."""
    days = _real_days(epoch, cycle, orbital_model)
    ranked = sorted(days, key=lambda day: (_phase_value(epoch, cycle, day), day))
    return tuple(sorted(ranked[:AVAILABLE_PHASES_PER_CYCLE]))


def silent_phases(epoch: int, cycle: int, *, orbital_model: str | int = ORBITAL_MODEL_02) -> tuple[int, ...]:
    """Return the real days of the cycle that represent no celestial body, in calendar order."""
    available = set(available_phases(epoch, cycle, orbital_model=orbital_model))
    return tuple(day for day in _real_days(epoch, cycle, orbital_model) if day not in available)


def validate_phase(phase: int, epoch: int, cycle: int, *, orbital_model: str | int = ORBITAL_MODEL_02) -> int:
    """Return the phase if it is an available day of the cycle.

    Checks the model, epoch, cycle, real date and silent phases in that order.
    Needs no gravitational constant and no epoch calculation.
    """
    days = _real_days(epoch, cycle, orbital_model)
    if type(phase) is not int or phase not in days:
        raise InvalidPhaseError(cycle, "impossible")
    if phase not in available_phases(epoch, cycle, orbital_model=orbital_model):
        raise InvalidPhaseError(cycle, "silent")
    return phase


class InsufficientMemoryError(MemoryError):
    """The computer cannot allocate the memory orbital model 02 requires."""


_MEMORY_ALLOCATION_FAILURE = error_to_str(lib.ARGON2_MEMORY_ALLOCATION_ERROR)


def derive_epoch_key(
    normalized_constant_bytes: bytes, epoch: int, *, orbital_model: str | int = ORBITAL_MODEL_02
) -> bytes:
    """Return the 32-byte epoch result for a gravitational constant already in NFC and UTF-8.

    Uses the fixed 2 GiB profile and never substitutes a smaller one.
    """
    parse_orbital_model(orbital_model)
    validate_epoch(epoch)
    try:
        return hash_secret_raw(
            secret=normalized_constant_bytes,
            salt=f"parade/02/y/{epoch:04d}".encode("ascii"),
            time_cost=ARGON2_TIME_COST,
            memory_cost=ARGON2_MEMORY_KIB,
            parallelism=ARGON2_PARALLELISM,
            hash_len=ARGON2_HASH_LEN,
            type=Type.ID,
            version=ARGON2_VERSION,
        )
    except MemoryError:
        raise _insufficient_memory() from None
    except HashingError as error:
        if str(error) != _MEMORY_ALLOCATION_FAILURE:
            raise
        raise _insufficient_memory() from None


def cycle_body_order(
    epoch_key: bytes, epoch: int, cycle: int, *, orbital_model: str | int = ORBITAL_MODEL_02
) -> tuple[str, ...]:
    """Return the 27 celestial bodies ordered by their orbital signatures for the cycle."""
    _real_days(epoch, cycle, orbital_model)
    ranked = sorted(
        range(len(CONSTELLATION_CATALOG)),
        key=lambda index: (_orbital_signature(epoch_key, epoch, cycle, index), index),
    )
    return tuple(CONSTELLATION_CATALOG[index] for index in ranked)


def pair_cycle(
    epoch_key: bytes, epoch: int, cycle: int, *, orbital_model: str | int = ORBITAL_MODEL_02
) -> tuple[dict[str, int], dict[int, str]]:
    """Pair the ordered bodies with the available days by position, in both directions."""
    bodies = cycle_body_order(epoch_key, epoch, cycle, orbital_model=orbital_model)
    days = available_phases(epoch, cycle, orbital_model=orbital_model)
    return dict(zip(bodies, days, strict=True)), dict(zip(days, bodies, strict=True))


def _insufficient_memory() -> InsufficientMemoryError:
    return InsufficientMemoryError("Insufficient memory for orbital model 02 (requires 2 GiB).")


def _orbital_signature(epoch_key: bytes, epoch: int, cycle: int, index: int) -> bytes:
    text = f"parade/02/body/{epoch:04d}/{cycle:02d}/{index:02d}"
    return hmac.digest(epoch_key, text.encode("ascii"), "sha256")


def _real_days(epoch: int, cycle: int, orbital_model: str | int) -> range:
    parse_orbital_model(orbital_model)
    return range(1, days_in_cycle(epoch, cycle) + 1)


def _phase_value(epoch: int, cycle: int, day: int) -> bytes:
    text = f"parade/02/phase/{epoch:04d}/{cycle:02d}/{day:02d}"
    return hashlib.sha256(text.encode("ascii")).digest()
