"""Observatory — observe and interpret celestial bodies under orbital model 02.

Every operation checks its entries before the memory-intensive epoch
calculation and performs that calculation at most once.
"""

from collections.abc import Sequence

from parade.catalog import validate_celestial_body
from parade.constant import normalize_gravitational_constant
from parade.errors import InvalidConstellationError
from parade.model02 import (
    MAX_CYCLE,
    ORBITAL_MODEL_02,
    derive_epoch_key,
    pair_cycle,
    parse_orbital_model,
    validate_cycle,
    validate_epoch,
    validate_phase,
)


def observe_phase(
    body: str, epoch: int, cycle: int, constant: str, *, orbital_model: str | int = ORBITAL_MODEL_02
) -> int:
    """Return the phase that represents the celestial body in the cycle."""
    parse_orbital_model(orbital_model)
    validate_epoch(epoch)
    validate_cycle(cycle)
    validate_celestial_body(body)
    epoch_key = _epoch_key(constant, epoch, orbital_model)
    body_to_day, _ = pair_cycle(epoch_key, epoch, cycle, orbital_model=orbital_model)
    return body_to_day[body]


def interpret_phase(
    phase: int, epoch: int, cycle: int, constant: str, *, orbital_model: str | int = ORBITAL_MODEL_02
) -> str:
    """Return the celestial body, possibly a void, that the phase represents in the cycle."""
    validate_phase(phase, epoch, cycle, orbital_model=orbital_model)
    epoch_key = _epoch_key(constant, epoch, orbital_model)
    _, day_to_body = pair_cycle(epoch_key, epoch, cycle, orbital_model=orbital_model)
    return day_to_body[phase]


def chart_constellation(
    constellation: str, epoch: int, constant: str, *, orbital_model: str | int = ORBITAL_MODEL_02
) -> list[tuple[int, int]]:
    """Return one (cycle, phase) pair per celestial body, starting in January."""
    parse_orbital_model(orbital_model)
    validate_epoch(epoch)
    _validate_constellation(constellation)
    epoch_key = _epoch_key(constant, epoch, orbital_model)
    return [
        (cycle, pair_cycle(epoch_key, epoch, cycle, orbital_model=orbital_model)[0][body])
        for cycle, body in enumerate(constellation, start=1)
    ]


def read_constellation_chart(
    phases: Sequence[int], epoch: int, constant: str, *, orbital_model: str | int = ORBITAL_MODEL_02
) -> str:
    """Return the constellation that the phases represent, starting in January."""
    parse_orbital_model(orbital_model)
    validate_epoch(epoch)
    _validate_position_count(len(phases), "Chart")
    for cycle, phase in enumerate(phases, start=1):
        validate_phase(phase, epoch, cycle, orbital_model=orbital_model)
    epoch_key = _epoch_key(constant, epoch, orbital_model)
    return "".join(
        pair_cycle(epoch_key, epoch, cycle, orbital_model=orbital_model)[1][phase]
        for cycle, phase in enumerate(phases, start=1)
    )


def _validate_constellation(constellation: str) -> None:
    if not constellation:
        raise InvalidConstellationError("Constellation must have one to twelve positions.", reason="empty")
    if len(constellation) > MAX_CYCLE:
        raise InvalidConstellationError(
            "Constellation must have one to twelve positions.", reason="count", position=MAX_CYCLE + 1
        )
    for body in constellation:
        validate_celestial_body(body)


def _validate_position_count(count: int, subject: str) -> None:
    if not 0 < count <= MAX_CYCLE:
        raise ValueError(f"{subject} must have one to twelve positions.")


def _epoch_key(constant: str, epoch: int, orbital_model: str | int) -> bytes:
    return derive_epoch_key(normalize_gravitational_constant(constant), epoch, orbital_model=orbital_model)
