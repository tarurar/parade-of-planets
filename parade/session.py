"""Parade of Planets — observation sessions at the protected terminal.

Each command asks for its entries in a ``ProtectedTerminal``. The orbital
model, epoch, cycle and marked phases are typed visibly on the alternate
screen. The gravitational constant, a celestial body and a constellation
are typed hidden and never shown. A new observation asks for the constant
and a confirmation; reading an existing chart asks for it once. A
correctable entry is asked for again with a message that names the field
or cycle but never quotes the entry.
A new observation opens with a reminder to use a different epoch for each
new constellation; it needs no reply, and no earlier epoch is remembered.
Results appear only on the alternate screen, until the observer presses
Enter.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from typing import Final, Literal

from parade.catalog import CONSTELLATION_CATALOG, validate_celestial_body
from parade.constant import (
    constants_match,
    normalize_gravitational_constant_text,
    validate_new_gravitational_constant,
)
from parade.errors import (
    MONTHS,
    InvalidConstellationError,
    InvalidPhaseError,
    ParadeError,
    WeakGravitationalConstantError,
)
from parade.model02 import MAX_CYCLE, MAX_EPOCH, parse_orbital_model, validate_cycle, validate_epoch, validate_phase
from parade.observatory import (
    UNKNOWN_PHASE,
    chart_constellation,
    interpret_phase,
    observe_phase,
    read_constellation_chart,
)
from parade.terminal import ProtectedTerminal

MISSING_CHART: Final[Literal["-"]] = "-"

_WHOLE_NUMBER = re.compile(r"[0-9]{1,9}")

_ENTER_ONE_BODY = "Enter one celestial body: a lowercase letter from a to z, or a space for a void."
_ENTER_CONSTELLATION = "Enter one to twelve celestial bodies: lowercase letters from a to z, or spaces for voids."
_ENTER_PHASES = (
    "A chart holds at most 12 positions. Enter one to twelve marked days separated by commas, such as 24,9,9."
)
_CONSTANTS_DIFFER = "Gravitational constants do not match. Enter both again."
_EPOCH_REMINDER = "Use a different epoch for each new constellation observed with the same gravitational constant."
_COPY_CHECK_PROMPT = "Copy check (enter copied phases, or press Enter to skip): "
_COPY_CHECK_PASSED = "Copy check passed."


def run_observe(terminal: ProtectedTerminal) -> None:
    """Show the phase of one celestial body in a chosen cycle, without showing the body."""
    terminal.write_line(_EPOCH_REMINDER)
    model = prompt_orbital_model(terminal)
    epoch = prompt_epoch(terminal)
    cycle = prompt_cycle(terminal)
    constant = prompt_new_gravitational_constant(terminal)
    body = prompt_celestial_body(terminal)
    phase = observe_phase(body, epoch, cycle, constant, orbital_model=model)
    show_observation_results(terminal, [f"Epoch {epoch:04d}    Cycle {cycle}    Phase {phase}"])


def run_interpret(terminal: ProtectedTerminal) -> None:
    """Show the celestial body, possibly a void, at one marked phase in a chosen cycle."""
    model = prompt_orbital_model(terminal)
    epoch = prompt_epoch(terminal)
    cycle = prompt_cycle(terminal)
    constant = prompt_gravitational_constant(terminal)
    phase = prompt_phase(terminal, epoch, cycle, model)
    body = interpret_phase(phase, epoch, cycle, constant, orbital_model=model)
    show_observation_results(terminal, [f'Epoch {epoch:04d}    Cycle {cycle}    Phase {phase}    "{body}"'])


def run_chart(terminal: ProtectedTerminal) -> None:
    """List the phase to mark in each cycle across consecutive epochs, without showing any constellation."""
    terminal.write_line(_EPOCH_REMINDER)
    model = prompt_orbital_model(terminal)
    epoch = prompt_epoch(terminal)
    constant = prompt_new_gravitational_constant(terminal)
    while epoch <= MAX_EPOCH:
        constellation = prompt_constellation(terminal, epoch)
        if constellation is None:
            return
        chart = chart_constellation(constellation, epoch, constant, orbital_model=model)
        _write_chart(terminal, epoch, model, chart)
        _check_copied_chart(terminal, chart)
        if epoch == MAX_EPOCH:
            terminal.write_line()
            terminal.wait_for_enter("Press Enter to exit")
            return
        epoch += 1


def _write_chart(terminal: ProtectedTerminal, epoch: int, model: str, chart: Sequence[tuple[int, int]]) -> None:
    """List one epoch's phases on the active alternate screen without showing the constellation."""
    terminal.write_line(f"Epoch {epoch:04d}    Orbital model {model}")
    for cycle, phase in chart:
        terminal.write_line(f"{MONTHS[cycle - 1]:<12}{phase:>2}")


def _check_copied_chart(terminal: ProtectedTerminal, chart: Sequence[tuple[int, int]]) -> None:
    """Optionally compare hand-copied phases against one epoch's chart without retaining them."""
    while True:
        entry = terminal.read_visible_line(_COPY_CHECK_PROMPT)
        if not entry:
            return
        discrepancies = _copy_check_discrepancies(entry, chart)
        if not discrepancies:
            terminal.write_line(_COPY_CHECK_PASSED)
            return
        for message in discrepancies:
            terminal.write_line(message)


def _copy_check_discrepancies(entry: str, chart: Sequence[tuple[int, int]]) -> list[str]:
    """Return safe discrepancy messages for a hand-copied phase line, or an empty list on match."""
    fields = entry.split(",")
    if len(fields) != len(chart):
        return [_copy_check_count_message(len(chart), len(fields))]
    messages: list[str] = []
    for (cycle, expected), field in zip(chart, fields, strict=True):
        message = _compare_copied_phase(cycle, expected, field)
        if message is not None:
            messages.append(message)
    return messages


def _copy_check_count_message(expected: int, entered: int) -> str:
    """Describe a missing or extra cycle count without echoing the entered line."""
    unit = "phase" if expected == 1 else "phases"
    if entered < expected:
        missing = ", ".join(MONTHS[index] for index in range(entered, expected))
        return f"Expected {expected} {unit}, entered {entered}. Missing {missing}."
    if entered <= MAX_CYCLE:
        extra = ", ".join(MONTHS[index] for index in range(expected, entered))
        return f"Expected {expected} {unit}, entered {entered}. Extra {extra}."
    return f"Expected {expected} {unit}, entered {entered}. Too many cycles entered."


def _compare_copied_phase(cycle: int, expected: int, field: str) -> str | None:
    """Compare one copied day against its expected phase without echoing non-numeric text."""
    month = MONTHS[cycle - 1]
    if not field:
        return f"Invalid entry in {month}: empty entry."
    entered = _whole_number(field)
    if entered == 0:
        return f"Invalid entry in {month}: enter a day number."
    if entered != expected:
        return f"Mismatch in {month}: expected {expected}, entered {entered}."
    return None


def run_read(terminal: ProtectedTerminal) -> None:
    """Show the constellations represented by consecutive charts' marked phases."""
    model = prompt_orbital_model(terminal)
    epoch = prompt_epoch(terminal)
    constant = prompt_gravitational_constant(terminal)
    rows: list[str] = []
    while epoch <= MAX_EPOCH:
        phases = prompt_phases(terminal, epoch, model)
        if phases is None:
            break
        if phases == MISSING_CHART:
            rows.append(f"Epoch {epoch:04d}    [missing]")
        else:
            constellation = read_constellation_chart(phases, epoch, constant, orbital_model=model)
            rows.append(f'Epoch {epoch:04d}    "{constellation}"')
        epoch += 1
    if rows:
        show_observation_results(terminal, rows)


def prompt_orbital_model(terminal: ProtectedTerminal) -> str:
    """Ask for the orbital model printed on the ephemeris until it is one this observatory supports."""
    return _ask(terminal, "Orbital model: ", parse_orbital_model)


def prompt_epoch(terminal: ProtectedTerminal) -> int:
    """Ask for a Gregorian year from 0001 through 9999."""
    return _ask(terminal, "Epoch: ", lambda entry: validate_epoch(_whole_number(entry)))


def prompt_cycle(terminal: ProtectedTerminal) -> int:
    """Ask for a month from 1 through 12."""
    return _ask(terminal, "Cycle: ", lambda entry: validate_cycle(_whole_number(entry)))


def prompt_gravitational_constant(terminal: ProtectedTerminal) -> str:
    """Ask once for the hidden gravitational constant and stop at a character this release cannot read."""
    constant = terminal.read_hidden_line("Gravitational constant: ")
    normalize_gravitational_constant_text(constant)
    return constant


def prompt_new_gravitational_constant(terminal: ProtectedTerminal) -> str:
    """Ask for a hidden constant for a new observation and a hidden confirmation until the two match.

    A constant too weak for a new observation is asked for again. On a mismatch both entries are
    asked for again. A character this release cannot read, in either entry, stops the session.
    """
    while True:
        constant = _prompt_eligible_constant(terminal)
        if constants_match(constant, terminal.read_hidden_line("Confirm gravitational constant: ")):
            return constant
        terminal.write_line(_CONSTANTS_DIFFER)


def prompt_celestial_body(terminal: ProtectedTerminal) -> str:
    """Ask for one hidden celestial body: a lowercase letter or a void."""
    return _ask(terminal, "Celestial body: ", _celestial_body, hidden=True)


def prompt_phase(terminal: ProtectedTerminal, epoch: int, cycle: int, model: str) -> int:
    """Ask for one marked day until it is an available phase of the cycle."""
    return _ask(
        terminal, "Phase: ", lambda entry: validate_phase(_whole_number(entry), epoch, cycle, orbital_model=model)
    )


def prompt_constellation(terminal: ProtectedTerminal, epoch: int) -> str | None:
    """Ask for a hidden constellation to chart at the epoch. An empty line ends input and gives None."""
    return _ask(terminal, f"Constellation for epoch {epoch:04d}: ", _constellation, hidden=True)


def prompt_phases(terminal: ProtectedTerminal, epoch: int, model: str) -> list[int | str] | Literal["-"] | None:
    """Ask for the marked days of one chart, starting in January.

    A lone ``"-"`` reserves a missing chart. An empty line ends input and gives None.
    """
    return _ask(terminal, f"Phases for epoch {epoch:04d}: ", lambda entry: _phases(entry, epoch, model))


def show_observation_results(terminal: ProtectedTerminal, rows: Sequence[str]) -> None:
    """Show the results on a cleared alternate screen until the observer presses Enter."""
    terminal.clear_screen()
    terminal.write_line("Observation results")
    terminal.write_line()
    for row in rows:
        terminal.write_line(row)
    terminal.write_line()
    terminal.wait_for_enter("Press Enter to exit")


def _ask[T](terminal: ProtectedTerminal, prompt: str, parse: Callable[[str], T], *, hidden: bool = False) -> T:
    """Ask until ``parse`` accepts the entry. Each rejection shows its own safe message, never the entry.

    Only the entry is corrected: a terminal that can no longer protect it stops the observation.
    """
    read = terminal.read_hidden_line if hidden else terminal.read_visible_line
    while True:
        entry = read(prompt)
        try:
            return parse(entry)
        except ParadeError as rejection:
            terminal.write_line(str(rejection))


def _prompt_eligible_constant(terminal: ProtectedTerminal) -> str:
    """Ask until the hidden entry is eligible for a new observation. Never quotes a rejected entry."""
    while True:
        try:
            return validate_new_gravitational_constant(terminal.read_hidden_line("Gravitational constant: "))
        except WeakGravitationalConstantError as rejection:
            terminal.write_line(str(rejection))


def _whole_number(entry: str) -> int:
    """The number written in ASCII digits, or 0, which no epoch, cycle or phase uses."""
    return int(entry) if _WHOLE_NUMBER.fullmatch(entry) else 0


def _celestial_body(entry: str) -> str:
    try:
        validate_celestial_body(entry)
    except ValueError:
        raise ParadeError(_ENTER_ONE_BODY) from None
    return entry


def _constellation(entry: str) -> str | None:
    if not entry:
        return None
    if len(entry) > MAX_CYCLE:
        raise InvalidConstellationError(_ENTER_CONSTELLATION, reason="count", position=MAX_CYCLE + 1)
    if any(body not in CONSTELLATION_CATALOG for body in entry):
        raise InvalidConstellationError(_ENTER_CONSTELLATION, reason="invalid_body")
    return entry


def _phases(entry: str, epoch: int, model: str) -> list[int | str] | Literal["-"] | None:
    if not entry:
        return None
    if entry == MISSING_CHART:
        return MISSING_CHART
    fields = entry.split(",")
    if len(fields) > MAX_CYCLE:
        raise ParadeError(_ENTER_PHASES)
    return [_parse_phase_field(field, epoch, cycle, model) for cycle, field in enumerate(fields, start=1)]


def _parse_phase_field(field: str, epoch: int, cycle: int, model: str) -> int | str:
    if not field:
        raise InvalidPhaseError(cycle, "empty")
    if field == UNKNOWN_PHASE:
        return UNKNOWN_PHASE
    return validate_phase(_whole_number(field), epoch, cycle, orbital_model=model)
