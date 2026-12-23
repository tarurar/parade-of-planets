"""The orbital model and epoch printed on the ephemeris, typed at the start of every observation.

The session tests replace the epoch calculation with a recording fake, so
they can show which epochs reach it. The pseudo-terminal sessions run both
entry points and stop before the gravitational constant, so they never
start the calculation.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass

import pytest

from parade import observatory
from parade.session import run_chart, run_interpret, run_observe, run_read
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS, OPENING
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026

if sys.platform != "win32":
    from tests.pty_harness import TerminalSession, VirtualTerminal

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

RUNS: dict[str, Callable[[ProtectedTerminal], None]] = {
    "observe": run_observe,
    "interpret": run_interpret,
    "chart": run_chart,
    "read": run_read,
}
COMMANDS = list(RUNS)

MODEL_CORRECTION = "Orbital model is missing or unsupported. Check the heading on the ephemeris.\n"
EPOCH_CORRECTION = "Epoch must be a year from 0001 through 9999.\n"
RESULTS_FOOTER = "\nPress Enter to exit"
OBSERVATION_CANCELLED = "Observation cancelled.\n"
SHELL = "observer@fictional-observatory:~$ "

# Fictional entries an observer might mistype, distinctive enough to find in any output.
MODEL_SENTINEL = "secret-model-sentinel"
EPOCH_SENTINEL = "epoch-secret-42"

UNSUPPORTED_MODELS = ["", "1", "01", "3", "03", "002", "v1", "model 02", MODEL_SENTINEL]
YEARS_OUTSIDE_THE_CALENDAR = ["0", "0000", "-1", "10000"]
# More digits than Python converts to an integer by default (4300), so length alone must reject them.
TOO_MANY_DIGITS = pytest.param("9" * 5000, id="5000-nines")
NOT_A_YEAR = ["", EPOCH_SENTINEL, "2026.5", "+2026", " 2026", "9999999999999", TOO_MANY_DIGITS, "٢٠٢٦"]

# Entries after the epoch, and the rows they show, for the 2026 reference observations.
# observe and chart make new observations, so they confirm the constant.
REFERENCE_OBSERVATIONS: dict[str, tuple[list[str], list[str]]] = {
    "observe": (["1", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "c"], ["Epoch 2026    Cycle 1    Phase 24"]),
    "interpret": (["3", CAFE_UNDER_STARS, "9"], ['Epoch 2026    Cycle 3    Phase 9    "t"']),
    "chart": (
        [CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", ""],
        [
            "Epoch 2026    Orbital model 02",
            "January     24",
            "February     9",
            "March        9",
            "Copy check (enter copied phases, or press Enter to skip): ",
        ],
    ),
    "read": ([CAFE_UNDER_STARS, "24,9,9", ""], ['Epoch 2026    "cat"']),
}

# January 0001 leaves days 12, 20, 21 and 29 silent, and January 9999 days 1, 17, 24 and 30,
# by the SHA-256 ranking in docs/orbital-model-02.md.
AVAILABLE_JANUARY_DAY = {1: "1", 9999: "2"}

# The next prompt after an accepted epoch.
AFTER_THE_EPOCH = {
    "observe": "Cycle: ",
    "interpret": "Cycle: ",
    "chart": "Gravitational constant: ",
    "read": "Gravitational constant: ",
}


@pytest.fixture
def epoch_calculations(monkeypatch):
    """Record each epoch calculation.

    Serves the recorded 2026 result for the reference constant, and a fixed
    fictional result for any other epoch.
    """
    calculations = []

    def calculate(normalized_constant_bytes, epoch, **kwargs):
        calculations.append(epoch)
        if (normalized_constant_bytes, epoch) == (CAFE_UNDER_STARS.encode(), 2026):
            return CAFE_UNDER_STARS_2026
        return bytes(32)

    monkeypatch.setattr(observatory, "derive_epoch_key", calculate)
    return calculations


@dataclass(frozen=True)
class Session:
    screen: str
    stdout: str
    stderr: str
    normal_screen: str


def _session(capsys, command: str, keys: list[str], *, ending: type[BaseException] | None = None) -> Session:
    """Run one observation on a fake terminal. ``ending`` is the exception expected to stop it early."""
    backend = FakeTerminalBackend(keys=keys)

    with ProtectedTerminal(backend) as terminal:
        if ending is None:
            RUNS[command](terminal)
        else:
            with pytest.raises(ending):
                RUNS[command](terminal)

    captured = capsys.readouterr()
    return Session(backend.screen, captured.out, captured.err, backend.normal_screen)


def _reference_keys(command: str, model: str = "02", *corrections: str) -> list[str]:
    """The keys for the 2026 reference observation, with rejected epochs typed before 2026."""
    entries, _ = REFERENCE_OBSERVATIONS[command]
    return [*keystrokes(model, *corrections, "2026", *entries), "ENTER"]


def _reference_results(command: str) -> str:
    _, rows = REFERENCE_OBSERVATIONS[command]
    if command == "chart":
        return "".join(f"{row}\n" for row in rows) + "Constellation for epoch 2027: \n"
    return "Observation results\n\n" + "".join(f"{row}\n" for row in rows) + RESULTS_FOOTER


def _boundary_entries(command: str, epoch: int) -> tuple[list[str], str]:
    """Entries after the epoch that complete an observation, and the start of its first result row."""
    day = AVAILABLE_JANUARY_DAY[epoch]
    return {
        "observe": (["1", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "c"], f"Epoch {epoch:04d}    Cycle 1    Phase "),
        "interpret": (["1", CAFE_UNDER_STARS, day], f'Epoch {epoch:04d}    Cycle 1    Phase {day}    "'),
        "chart": (
            [CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", *([""] if epoch < 9999 else [])],
            f"Epoch {epoch:04d}    Orbital model 02\nJanuary     ",
        ),
        "read": ([CAFE_UNDER_STARS, day, *([""] if epoch < 9999 else [])], f'Epoch {epoch:04d}    "'),
    }[command]


class TestOrbitalModel:
    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.parametrize("model", ["2", "02"])
    def test_both_spellings_give_the_reference_observation(self, capsys, epoch_calculations, command, model):
        session = _session(capsys, command, _reference_keys(command, model))

        assert session.screen.startswith(f"{OPENING[command]}Orbital model: {model}\nEpoch: 2026\n")
        assert session.screen.endswith(_reference_results(command))
        assert epoch_calculations == [2026]

    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.parametrize("entry", UNSUPPORTED_MODELS)
    def test_missing_or_unsupported_model_asks_to_check_the_heading(self, capsys, epoch_calculations, command, entry):
        keys = keystrokes(entry) + _reference_keys(command)

        session = _session(capsys, command, keys)

        assert session.screen.startswith(
            f"{OPENING[command]}Orbital model: {entry}\n{MODEL_CORRECTION}Orbital model: 02\nEpoch: 2026\n"
        )
        assert session.screen.endswith(_reference_results(command))
        assert epoch_calculations == [2026]

    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.parametrize("entry", ["", "1", "01", "03", MODEL_SENTINEL])
    def test_unsupported_model_starts_no_observation(self, capsys, epoch_calculations, command, entry):
        session = _session(capsys, command, keystrokes(entry), ending=EOFError)

        assert session.screen == f"{OPENING[command]}Orbital model: {entry}\n{MODEL_CORRECTION}Orbital model: "
        assert epoch_calculations == []

    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.usefixtures("epoch_calculations")
    def test_rejected_model_is_never_repeated(self, capsys, command):
        session = _session(capsys, command, keystrokes(MODEL_SENTINEL) + _reference_keys(command))

        assert session.screen.count(MODEL_SENTINEL) == 1
        assert f"Orbital model: {MODEL_SENTINEL}\n{MODEL_CORRECTION}" in session.screen
        assert session.stdout + session.stderr + session.normal_screen == ""


class TestEpoch:
    @pytest.mark.parametrize("command", ["observe", "interpret", "read"])
    @pytest.mark.parametrize(("entry", "epoch"), [("0001", 1), ("1", 1), ("9999", 9999)])
    def test_first_and_last_epochs_complete_an_observation(self, capsys, epoch_calculations, command, entry, epoch):
        entries, first_row = _boundary_entries(command, epoch)

        session = _session(capsys, command, [*keystrokes("02", entry, *entries), "ENTER"])

        assert session.screen.startswith(f"{OPENING[command]}Orbital model: 02\nEpoch: {entry}\n")
        assert f"Observation results\n\n{first_row}" in session.screen
        assert session.screen.endswith(RESULTS_FOOTER)
        assert epoch_calculations == [epoch]

    @pytest.mark.parametrize(
        ("entry", "epoch", "expected_ending"),
        [
            pytest.param("0001", 1, "Constellation for epoch 0002: \n", id="0001"),
            pytest.param("1", 1, "Constellation for epoch 0002: \n", id="1"),
            pytest.param("9999", 9999, RESULTS_FOOTER, id="9999"),
        ],
    )
    def test_first_and_last_epochs_complete_a_chart_session(
        self, capsys, epoch_calculations, entry, epoch, expected_ending
    ):
        entries, first_row = _boundary_entries("chart", epoch)

        session = _session(capsys, "chart", [*keystrokes("02", entry, *entries), "ENTER"])

        assert session.screen.startswith(f"{OPENING['chart']}Orbital model: 02\nEpoch: {entry}\n")
        assert f"Constellation for epoch {epoch:04d}: \n{first_row}" in session.screen
        assert session.screen.endswith(expected_ending)
        assert epoch_calculations == [epoch]

    @pytest.mark.parametrize(
        ("command", "entry", "constants", "prompt"),
        [
            ("chart", "1", 2, "Constellation for epoch 0001: "),
            ("chart", "9999", 2, "Constellation for epoch 9999: "),
            ("read", "1", 1, "Phases for epoch 0001: "),
            ("read", "9999", 1, "Phases for epoch 9999: "),
        ],
    )
    @pytest.mark.usefixtures("epoch_calculations")
    def test_chart_and_read_prompts_show_the_epoch_in_four_digits(self, capsys, command, entry, constants, prompt):
        session = _session(capsys, command, keystrokes("02", entry, *[CAFE_UNDER_STARS] * constants, ""))

        constant_prompts = "Gravitational constant: \n" + "Confirm gravitational constant: \n" * (constants - 1)
        assert session.screen == f"{OPENING[command]}Orbital model: 02\nEpoch: {entry}\n{constant_prompts}{prompt}\n"

    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.parametrize("entry", YEARS_OUTSIDE_THE_CALENDAR + NOT_A_YEAR)
    def test_epoch_outside_the_calendar_is_corrected(self, capsys, epoch_calculations, command, entry):
        session = _session(capsys, command, _reference_keys(command, "02", entry))

        assert session.screen.startswith(
            f"{OPENING[command]}Orbital model: 02\nEpoch: {entry}\n{EPOCH_CORRECTION}Epoch: 2026\n"
        )
        assert session.screen.endswith(_reference_results(command))
        assert epoch_calculations == [2026]

    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.parametrize("entry", ["0000", "10000", EPOCH_SENTINEL])
    def test_rejected_epoch_starts_no_observation(self, capsys, epoch_calculations, command, entry):
        session = _session(capsys, command, keystrokes("02", entry), ending=EOFError)

        assert session.screen == f"{OPENING[command]}Orbital model: 02\nEpoch: {entry}\n{EPOCH_CORRECTION}Epoch: "
        assert epoch_calculations == []

    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.usefixtures("epoch_calculations")
    def test_rejected_epoch_is_never_repeated(self, capsys, command):
        session = _session(capsys, command, _reference_keys(command, "02", EPOCH_SENTINEL))

        assert session.screen.count(EPOCH_SENTINEL) == 1
        assert f"Epoch: {EPOCH_SENTINEL}\n{EPOCH_CORRECTION}" in session.screen
        assert session.stdout + session.stderr + session.normal_screen == ""


@pytest.fixture(params=list(ENTRY_POINTS))
def parade(request: pytest.FixtureRequest) -> list[str]:
    return ENTRY_POINTS[request.param]()


def _shows(prompt: str) -> Callable[[VirtualTerminal], bool]:
    return lambda shown: shown.alternate_screen.endswith(prompt)


@posix_only
class TestAtTheTerminal:
    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.parametrize(("model", "epoch"), [("2", "0001"), ("02", "9999")])
    def test_corrections_then_the_printed_heading(self, tmp_path, parade, command, model, epoch):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", ""),
            ("Orbital model: ", MODEL_SENTINEL),
            ("Orbital model: ", model),
            ("Epoch: ", "10000"),
            ("Epoch: ", EPOCH_SENTINEL),
            ("Epoch: ", epoch),
        ]

        with TerminalSession([*parade, command], terminal, cwd=tmp_path) as session:
            for prompt, entry in entries:
                session.wait_for(_shows(prompt))
                session.type(f"{entry}\r")
            session.wait_for(_shows(AFTER_THE_EPOCH[command]))
            session.type("\x03")
            status = session.wait()

        assert status == 130
        assert terminal.alternate_screen == (
            f"{OPENING[command]}Orbital model: \n{MODEL_CORRECTION}"
            f"Orbital model: {MODEL_SENTINEL}\n{MODEL_CORRECTION}"
            f"Orbital model: {model}\n"
            f"Epoch: 10000\n{EPOCH_CORRECTION}"
            f"Epoch: {EPOCH_SENTINEL}\n{EPOCH_CORRECTION}"
            f"Epoch: {epoch}\n{AFTER_THE_EPOCH[command]}"
        )
        assert terminal.normal_screen == SHELL + OBSERVATION_CANCELLED
