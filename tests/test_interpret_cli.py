"""Interpreting one marked phase in a chosen cycle, without the months before it.

The in-process sessions run ``run_interpret`` on a fake terminal and
replace the epoch calculation with a recording fake, so they can show that
no rejected cycle, phase or constant ever starts it. The pseudo-terminal
sessions drive the installed command and the module. Those that reach a
valid phase run the full 2 GiB orbital model 02 calculation once; those
that stop at a correction or an unsupported character never reach it.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from parade import observatory
from parade.errors import UnsupportedUnicodeError
from parade.observatory import interpret_phase
from parade.session import run_interpret
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026, CAFE_UNDER_STARS_DECOMPOSED

if sys.platform != "win32":
    from tests.pty_harness import TerminalSession, VirtualTerminal, assert_protected_requests

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

SHELL = "observer@fictional-observatory:~$ "
RESULTS_FOOTER = "\nPress Enter to exit"
OBSERVATION_CANCELLED = "Observation cancelled.\n"
UNSUPPORTED_CHARACTER = (
    "Unsupported character in gravitational constant. "
    "Update the observatory software and keep the orbital model printed on the chart."
)
CYCLE_CORRECTION = "Cycle must be a month from 1 through 12.\n"

# Fictional entries an observer might mistype, distinctive enough to find in any output.
CYCLE_SENTINEL = "sentinel-cycle-99"
PHASE_SENTINEL = "sentinel-phase-77"

# A constant far too short for a new observation, still accepted for reading.
SHORT_CONSTANT = "x"
# Epoch result for `x` in 2026, from the reference argon2 command-line tool:
#   printf '%s' 'x' | argon2 parade/02/y/2026 -id -t 1 -k 2097152 -p 4 -l 32 -v 13 -r
SHORT_CONSTANT_2026 = bytes.fromhex("1aef812bd8ec5078f27df6c8ae9805d4ddea815ae5b4095c64ca615a8fe96417")
# The fake serves this fictional epoch result for any other constant or epoch.
FICTIONAL_EPOCH_RESULT = bytes(32)

# Bodies at every available phase of March 2026, ranked by HMAC-SHA256 as in
# docs/orbital-model-02.md with the epoch results above. Days 13, 18, 27 and
# 29 are silent.
MARCH_2026_SHORT_CONSTANT = {
    1: "m", 2: "r", 3: "o", 4: "j", 5: "v", 6: "y", 7: "c", 8: "l", 9: "x",
    10: "e", 11: "p", 12: "t", 14: "s", 15: "i", 16: " ", 17: "n", 19: "g",
    20: "a", 21: "b", 22: "u", 23: "h", 24: "w", 25: "z", 26: "k", 28: "q",
    30: "f", 31: "d",
}  # fmt: skip
MARCH_2026_SILENT = [13, 18, 27, 29]
MARCH_9_2026_FICTIONAL_RESULT = "q"


_MONTHS = (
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


def _impossible(cycle: int) -> str:
    return f"Cycle {cycle} ({_MONTHS[cycle - 1]}) has no such day. Check the date on the ephemeris.\n"


def _silent(cycle: int) -> str:
    return f"Cycle {cycle} ({_MONTHS[cycle - 1]}) has a silent phase that represents no celestial body.\n"


def _results(row: str) -> str:
    return f"Observation results\n\n{row}\n{RESULTS_FOOTER}"


@pytest.fixture
def epoch_calculations(monkeypatch):
    """Record each epoch calculation as (normalized constant, epoch) and serve the recorded results."""
    calculations = []
    recorded = {(CAFE_UNDER_STARS.encode(), 2026): CAFE_UNDER_STARS_2026, (b"x", 2026): SHORT_CONSTANT_2026}

    def calculate(normalized_constant_bytes, epoch, **kwargs):
        calculations.append((normalized_constant_bytes, epoch))
        return recorded.get((normalized_constant_bytes, epoch), FICTIONAL_EPOCH_RESULT)

    monkeypatch.setattr(observatory, "derive_epoch_key", calculate)
    return calculations


@dataclass(frozen=True)
class Session:
    screen: str
    output: str


def _interpret(capsys, keys: list[str], *, ending: type[BaseException] | None = None) -> Session:
    """Run one interpretation on a fake terminal. ``ending`` is the exception expected to stop it early."""
    backend = FakeTerminalBackend(keys=keys)

    with ProtectedTerminal(backend) as terminal:
        if ending is None:
            run_interpret(terminal)
        else:
            with pytest.raises(ending):
                run_interpret(terminal)

    captured = capsys.readouterr()
    return Session(backend.screen, captured.out + captured.err + backend.normal_screen)


class TestChosenCycle:
    @pytest.mark.parametrize(("cycle", "phase", "body"), [("1", "24", "c"), ("2", "9", "a"), ("3", "9", "t")])
    def test_each_cycle_of_the_reference_chart_reads_alone(self, capsys, epoch_calculations, cycle, phase, body):
        keys = [*keystrokes("02", "2026", cycle, CAFE_UNDER_STARS, phase), "ENTER"]

        session = _interpret(capsys, keys)

        assert session.screen == (
            f"Orbital model: 02\nEpoch: 2026\nCycle: {cycle}\nGravitational constant: \nPhase: {phase}\n"
            + _results(f'Epoch 2026    Cycle {cycle}    Phase {phase}    "{body}"')
        )
        assert session.output == ""
        assert epoch_calculations == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_void_is_shown_between_quotes(self, capsys, epoch_calculations):
        keys = [*keystrokes("02", "2026", "1", CAFE_UNDER_STARS_DECOMPOSED, "1"), "ENTER"]

        session = _interpret(capsys, keys)

        assert session.screen.endswith(_results('Epoch 2026    Cycle 1    Phase 1    " "'))
        assert epoch_calculations == [(CAFE_UNDER_STARS.encode(), 2026)]

    @pytest.mark.parametrize("entry", ["0", "13", "-1", "", CYCLE_SENTINEL])
    def test_unsupported_cycle_is_asked_for_again_before_the_constant(self, capsys, epoch_calculations, entry):
        session = _interpret(capsys, keystrokes("02", "2026", entry), ending=EOFError)

        assert session.screen == f"Orbital model: 02\nEpoch: 2026\nCycle: {entry}\n{CYCLE_CORRECTION}Cycle: "
        assert session.output == ""
        assert epoch_calculations == []

    @pytest.mark.parametrize(
        ("epoch", "cycle", "entry", "correction"),
        [
            pytest.param("1900", "2", "29", _impossible(2), id="february-29-1900"),
            pytest.param("2026", "2", "29", _impossible(2), id="february-29-2026"),
            pytest.param("2026", "1", "32", _impossible(1), id="january-32"),
            pytest.param("2026", "3", "0", _impossible(3), id="march-0"),
            pytest.param("2026", "3", "-9", _impossible(3), id="march-minus-9"),
            pytest.param("2026", "3", "", _impossible(3), id="empty"),
            pytest.param("2026", "3", PHASE_SENTINEL, _impossible(3), id="sentinel"),
            pytest.param("2026", "1", "5", _silent(1), id="silent-january-5"),
            pytest.param("2026", "3", "13", _silent(3), id="silent-march-13"),
            pytest.param("1900", "2", "25", _silent(2), id="silent-february-25-1900"),
        ],
    )
    def test_rejected_phase_is_asked_for_again_in_the_same_cycle_before_the_calculation(
        self, capsys, epoch_calculations, epoch, cycle, entry, correction
    ):
        keys = keystrokes("02", epoch, cycle, CAFE_UNDER_STARS, entry)

        session = _interpret(capsys, keys, ending=EOFError)

        assert session.screen == (
            f"Orbital model: 02\nEpoch: {epoch}\nCycle: {cycle}\nGravitational constant: \n"
            f"Phase: {entry}\n{correction}Phase: "
        )
        assert session.output == ""
        assert epoch_calculations == []

    def test_corrected_phase_is_read_with_the_first_constant_entry(self, capsys, epoch_calculations):
        keys = [*keystrokes("02", "2026", "1", CAFE_UNDER_STARS, "5", "32", PHASE_SENTINEL, "1"), "ENTER"]

        session = _interpret(capsys, keys)

        assert session.screen == (
            "Orbital model: 02\nEpoch: 2026\nCycle: 1\nGravitational constant: \n"
            f"Phase: 5\n{_silent(1)}"
            f"Phase: 32\n{_impossible(1)}"
            f"Phase: {PHASE_SENTINEL}\n{_impossible(1)}"
            "Phase: 1\n" + _results('Epoch 2026    Cycle 1    Phase 1    " "')
        )
        assert session.output == ""
        assert epoch_calculations == [(CAFE_UNDER_STARS.encode(), 2026)]


class TestPublicOperation:
    @pytest.mark.parametrize(
        ("constant", "cycle", "phase", "body"),
        [
            (CAFE_UNDER_STARS, 3, 9, "t"),
            (CAFE_UNDER_STARS, 2, 9, "a"),
            (CAFE_UNDER_STARS_DECOMPOSED, 1, 1, " "),
            (SHORT_CONSTANT, 1, 1, "m"),
            (SHORT_CONSTANT, 3, 9, "x"),
        ],
    )
    def test_gives_the_body_the_terminal_shows(self, epoch_calculations, constant, cycle, phase, body):
        recovered = interpret_phase(phase, 2026, cycle, constant)

        assert recovered == body


class TestAnyAcceptedConstant:
    @pytest.mark.parametrize(("phase", "body"), MARCH_2026_SHORT_CONSTANT.items())
    def test_short_constant_reads_every_available_phase_without_a_verdict(
        self, capsys, epoch_calculations, phase, body
    ):
        keys = [*keystrokes("02", "2026", "3", SHORT_CONSTANT, str(phase)), "ENTER"]

        session = _interpret(capsys, keys)

        assert session.screen == (
            f"Orbital model: 02\nEpoch: 2026\nCycle: 3\nGravitational constant: \nPhase: {phase}\n"
            + _results(f'Epoch 2026    Cycle 3    Phase {phase}    "{body}"')
        )
        assert epoch_calculations == [(b"x", 2026)]

    @pytest.mark.parametrize("constant", [SHORT_CONSTANT, CAFE_UNDER_STARS])
    @pytest.mark.parametrize("phase", MARCH_2026_SILENT)
    def test_silent_phase_is_rejected_under_every_constant(self, capsys, epoch_calculations, constant, phase):
        keys = keystrokes("02", "2026", "3", constant, str(phase))

        session = _interpret(capsys, keys, ending=EOFError)

        assert session.screen.endswith(f"Phase: {phase}\n{_silent(3)}Phase: ")
        assert epoch_calculations == []

    @pytest.mark.parametrize(
        ("constant", "normalized"),
        [
            pytest.param(" ", b" ", id="whitespace-only"),
            pytest.param("a" * 16, b"a" * 16, id="repeated-letter"),
            pytest.param("abc" * 6, b"abc" * 6, id="repeated-sequence"),
            pytest.param("0" * 64, b"0" * 64, id="64-zeroes"),
            pytest.param("cafe\u0301", "caf\u00e9".encode(), id="short-decomposed-accent"),
        ],
    )
    def test_constant_is_asked_for_once_without_new_observation_rules(
        self, capsys, epoch_calculations, constant, normalized
    ):
        keys = [*keystrokes("02", "2026", "3", constant, "9"), "ENTER"]

        session = _interpret(capsys, keys)

        assert session.screen == (
            "Orbital model: 02\nEpoch: 2026\nCycle: 3\nGravitational constant: \nPhase: 9\n"
            + _results(f'Epoch 2026    Cycle 3    Phase 9    "{MARCH_9_2026_FICTIONAL_RESULT}"')
        )
        assert epoch_calculations == [(normalized, 2026)]

    def test_unassigned_character_stops_before_the_phase(self, capsys, epoch_calculations):
        keys = keystrokes("02", "2026", "3", f"{CAFE_UNDER_STARS}\u0378", "9")

        backend = FakeTerminalBackend(keys=keys)
        with ProtectedTerminal(backend) as terminal, pytest.raises(UnsupportedUnicodeError) as stopped:
            run_interpret(terminal)

        assert str(stopped.value) == UNSUPPORTED_CHARACTER
        assert backend.screen == "Orbital model: 02\nEpoch: 2026\nCycle: 3\nGravitational constant: \n"
        assert epoch_calculations == []


@pytest.fixture(params=list(ENTRY_POINTS))
def parade(request: pytest.FixtureRequest) -> list[str]:
    return ENTRY_POINTS[request.param]()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """An empty home, temporary and XDG directory, so any file the observatory writes shows up."""
    home = tmp_path / "observer"
    home.mkdir()
    return home


def _environment(workspace: Path) -> dict[str, str]:
    return {
        **os.environ,
        "HOME": str(workspace),
        "USERPROFILE": str(workspace),
        "TMPDIR": str(workspace),
        "XDG_CACHE_HOME": str(workspace),
        "XDG_CONFIG_HOME": str(workspace),
        "XDG_STATE_HOME": str(workspace),
        "XDG_DATA_HOME": str(workspace),
    }


def _files(workspace: Path) -> list[Path]:
    return [path for path in workspace.rglob("*") if path.is_file()]


def _shows_next(prompt: str, after: int) -> Callable[[VirtualTerminal], bool]:
    """The alternate screen has grown past ``after`` characters and now ends with ``prompt``."""
    return lambda shown: len(shown.alternate_screen) > after and shown.alternate_screen.endswith(prompt)


def _type_entries(session: TerminalSession, entries: list[tuple[str, str]]) -> int:
    """Type each entry once its own prompt appears, never at a prompt still showing from the entry before.

    Returns the length of the alternate screen when the last entry was typed.
    """
    shown = -1
    for prompt, entry in entries:
        session.wait_for(_shows_next(prompt, shown))
        shown = len(session.terminal.alternate_screen)
        session.type(f"{entry}\r")
    return shown


@dataclass(frozen=True)
class TerminalReading:
    status: int
    terminal: VirtualTerminal


def _read_at_the_terminal(argv: list[str], entries: list[tuple[str, str]], workspace: Path) -> TerminalReading:
    """Type each entry once its prompt appears, then dismiss the result with a separate Enter."""
    terminal = VirtualTerminal("supported", normal_screen=SHELL)
    with TerminalSession(argv, terminal, cwd=workspace, env=_environment(workspace)) as session:
        shown = _type_entries(session, entries)
        session.wait_for(_shows_next(RESULTS_FOOTER, shown))
        session.type("\r")
        status = session.wait()
    return TerminalReading(status, terminal)


def _cancel_at_the_terminal(
    argv: list[str], entries: list[tuple[str, str]], prompt: str, workspace: Path
) -> TerminalReading:
    """Type each entry once its prompt appears, then press Ctrl-C once the next ``prompt`` appears."""
    terminal = VirtualTerminal("supported", normal_screen=SHELL)
    with TerminalSession(argv, terminal, cwd=workspace, env=_environment(workspace)) as session:
        shown = _type_entries(session, entries)
        session.wait_for(_shows_next(prompt, shown))
        session.type("\x03")
        status = session.wait()
    return TerminalReading(status, terminal)


@posix_only
class TestAtTheTerminal:
    @pytest.mark.parametrize(
        ("model", "constant", "cycle", "phase", "row"),
        [
            pytest.param("02", CAFE_UNDER_STARS, "1", "1", 'Epoch 2026    Cycle 1    Phase 1    " "', id="void"),
            pytest.param(
                "02", CAFE_UNDER_STARS_DECOMPOSED, "3", "9", 'Epoch 2026    Cycle 3    Phase 9    "t"', id="decomposed"
            ),
            pytest.param("2", SHORT_CONSTANT, "1", "1", 'Epoch 2026    Cycle 1    Phase 1    "m"', id="short-constant"),
        ],
    )
    def test_body_appears_only_on_the_alternate_screen(self, parade, workspace, model, constant, cycle, phase, row):
        entries = [
            ("Orbital model: ", model),
            ("Epoch: ", "2026"),
            ("Cycle: ", cycle),
            ("Gravitational constant: ", constant),
            ("Phase: ", phase),
        ]

        reading = _read_at_the_terminal([*parade, "interpret"], entries, workspace)

        assert reading.status == 0
        assert reading.terminal.alternate_screen == (
            f"Orbital model: {model}\nEpoch: 2026\nCycle: {cycle}\nGravitational constant: \nPhase: {phase}\n"
            + _results(row)
        )
        assert reading.terminal.erasures == [True]
        assert_protected_requests(reading.terminal.alternate_screen_requests, min_rechecks=6)
        assert reading.terminal.normal_screen == SHELL
        assert _files(workspace) == []

    def test_unsupported_cycle_is_asked_for_again(self, parade, workspace):
        entries = [("Orbital model: ", "02"), ("Epoch: ", "2026")] + [
            ("Cycle: ", entry) for entry in ("0", "13", "-1", CYCLE_SENTINEL, "3")
        ]

        cancelled = _cancel_at_the_terminal([*parade, "interpret"], entries, "Gravitational constant: ", workspace)

        assert cancelled.status == 130
        assert cancelled.terminal.alternate_screen == (
            "Orbital model: 02\nEpoch: 2026\n"
            f"Cycle: 0\n{CYCLE_CORRECTION}"
            f"Cycle: 13\n{CYCLE_CORRECTION}"
            f"Cycle: -1\n{CYCLE_CORRECTION}"
            f"Cycle: {CYCLE_SENTINEL}\n{CYCLE_CORRECTION}"
            "Cycle: 3\nGravitational constant: "
        )
        assert cancelled.terminal.normal_screen == SHELL + OBSERVATION_CANCELLED
        assert _files(workspace) == []

    def test_rejected_phase_is_asked_for_again_in_the_same_cycle(self, parade, workspace):
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Cycle: ", "1"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Phase: ", "5"),
            ("Phase: ", "32"),
            ("Phase: ", PHASE_SENTINEL),
        ]

        cancelled = _cancel_at_the_terminal([*parade, "interpret"], entries, "Phase: ", workspace)

        assert cancelled.status == 130
        assert cancelled.terminal.alternate_screen == (
            "Orbital model: 02\nEpoch: 2026\nCycle: 1\nGravitational constant: \n"
            f"Phase: 5\n{_silent(1)}"
            f"Phase: 32\n{_impossible(1)}"
            f"Phase: {PHASE_SENTINEL}\n{_impossible(1)}"
            "Phase: "
        )
        assert cancelled.terminal.normal_screen == SHELL + OBSERVATION_CANCELLED
        assert _files(workspace) == []

    def test_unassigned_character_stops_without_revealing_the_constant(self, parade, workspace):
        entries = [("Orbital model: ", "02"), ("Epoch: ", "2026"), ("Cycle: ", "3")]
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        with TerminalSession([*parade, "interpret"], terminal, cwd=workspace, env=_environment(workspace)) as session:
            shown = _type_entries(session, entries)
            session.wait_for(_shows_next("Gravitational constant: ", shown))
            session.type(f"{CAFE_UNDER_STARS}\u0378\r")
            status = session.wait()

        assert status == 1
        assert terminal.alternate_screen == "Orbital model: 02\nEpoch: 2026\nCycle: 3\nGravitational constant: \n"
        assert terminal.normal_screen == f"{SHELL}{UNSUPPORTED_CHARACTER}\n"
        assert _files(workspace) == []
