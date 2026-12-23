"""Observation sessions in a protected terminal, from the first prompt to the dismissed result."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from parade import observatory
from parade.cli import main
from parade.errors import InsufficientMemoryError
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import EPOCH_REMINDER, OPENING
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026, CAFE_UNDER_STARS_DECOMPOSED

COMMANDS = ["observe", "interpret", "chart", "read"]
OBSERVATION_CANCELLED = "Observation cancelled.\n"
UNSUPPORTED_CHARACTER = (
    "Unsupported character in gravitational constant. "
    "Update the observatory software and keep the orbital model printed on the chart.\n"
)
MODEL_CORRECTION = "Orbital model is missing or unsupported. Check the heading on the ephemeris.\n"
EPOCH_CORRECTION = "Epoch must be a year from 0001 through 9999.\n"
CYCLE_CORRECTION = "Cycle must be a month from 1 through 12.\n"
BODY_CORRECTION = "Enter one celestial body: a lowercase letter from a to z, or a space for a void.\n"
CONSTELLATION_CORRECTION = "Enter one to twelve celestial bodies: lowercase letters from a to z, or spaces for voids.\n"
PHASES_CORRECTION = (
    "A chart holds at most 12 positions. Enter one to twelve marked days separated by commas, such as 24,9,9.\n"
)
COPY_CHECK_PROMPT = "Copy check (enter copied phases, or press Enter to skip): "
RESULTS_FOOTER = "\nPress Enter to exit"
DISMISS = ["ENTER"]

REFERENCE_EPOCH_RESULTS = {(CAFE_UNDER_STARS.encode(), 2026): CAFE_UNDER_STARS_2026}


@pytest.fixture
def epoch_calculations(monkeypatch):
    """Serve the recorded 2026 epoch result for the reference constant instead of recalculating it."""
    calculations = []

    def calculate(normalized_constant_bytes, epoch, **kwargs):
        calculations.append(epoch)
        return REFERENCE_EPOCH_RESULTS[normalized_constant_bytes, epoch]

    monkeypatch.setattr(observatory, "derive_epoch_key", calculate)
    return calculations


@dataclass(frozen=True)
class Session:
    status: int
    screen: str
    stdout: str
    stderr: str
    backend: FakeTerminalBackend


def _session(capsys, command: str, keys: list[str]) -> Session:
    backend = FakeTerminalBackend(keys=keys)

    status = main([command], terminal=lambda: backend)

    captured = capsys.readouterr()
    return Session(status, backend.screen, captured.out, captured.err, backend)


def _results(*rows: str) -> str:
    return "Observation results\n\n" + "".join(f"{row}\n" for row in rows) + RESULTS_FOOTER


@pytest.mark.usefixtures("epoch_calculations")
class TestObserve:
    @pytest.mark.parametrize(("body", "phase"), [("c", 24), (" ", 1), ("u", 31)])
    def test_shows_the_phase_of_the_body(self, capsys, body, phase):
        keys = keystrokes("02", "2026", "1", CAFE_UNDER_STARS, CAFE_UNDER_STARS, body) + DISMISS

        session = _session(capsys, "observe", keys)

        assert session.status == 0
        assert session.screen == (
            EPOCH_REMINDER + "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Cycle: 1\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Celestial body: \n" + _results(f"Epoch 2026    Cycle 1    Phase {phase}")
        )

    @pytest.mark.parametrize("entry", ["Q", "ca", "", "?"])
    def test_another_entry_is_requested_for_an_unknown_body(self, capsys, epoch_calculations, entry):
        keys = keystrokes("02", "2026", "1", CAFE_UNDER_STARS, CAFE_UNDER_STARS, entry, "c") + DISMISS

        session = _session(capsys, "observe", keys)

        assert session.status == 0
        assert "Celestial body: \n" + BODY_CORRECTION + "Celestial body: \n" in session.screen
        assert session.screen.endswith(_results("Epoch 2026    Cycle 1    Phase 24"))
        assert epoch_calculations == [2026]


@pytest.mark.usefixtures("epoch_calculations")
class TestInterpret:
    @pytest.mark.parametrize(
        ("cycle", "phase", "body"),
        [("3", "9", "t"), ("1", "1", " "), ("1", "24", "c"), ("01", "031", "u")],
    )
    def test_shows_the_body_at_the_phase(self, capsys, cycle, phase, body):
        session = _session(capsys, "interpret", keystrokes("2", "2026", cycle, CAFE_UNDER_STARS, phase) + DISMISS)

        assert session.status == 0
        assert session.screen == (
            f"Orbital model: 2\nEpoch: 2026\nCycle: {cycle}\nGravitational constant: \nPhase: {phase}\n"
            + _results(f'Epoch 2026    Cycle {int(cycle)}    Phase {int(phase)}    "{body}"')
        )

    def test_both_spellings_of_the_accent_read_alike(self, capsys):
        keys = keystrokes("02", "2026", "3", CAFE_UNDER_STARS_DECOMPOSED, "9") + DISMISS

        session = _session(capsys, "interpret", keys)

        assert session.screen.endswith(_results('Epoch 2026    Cycle 3    Phase 9    "t"'))

    @pytest.mark.parametrize(
        ("entry", "correction"),
        [
            ("5", "Cycle 1 (January) has a silent phase that represents no celestial body.\n"),
            ("32", "Cycle 1 (January) has no such day. Check the date on the ephemeris.\n"),
            ("0", "Cycle 1 (January) has no such day. Check the date on the ephemeris.\n"),
            ("x", "Cycle 1 (January) has no such day. Check the date on the ephemeris.\n"),
            ("", "Cycle 1 (January) has no such day. Check the date on the ephemeris.\n"),
        ],
    )
    def test_invalid_phase_is_corrected_before_the_epoch_calculation(
        self, capsys, epoch_calculations, entry, correction
    ):
        keys = keystrokes("02", "2026", "1", CAFE_UNDER_STARS, entry, "24") + DISMISS

        session = _session(capsys, "interpret", keys)

        assert f"Phase: {entry}\n{correction}Phase: 24\n" in session.screen
        assert session.screen.endswith(_results('Epoch 2026    Cycle 1    Phase 24    "c"'))
        assert epoch_calculations == [2026]


@pytest.mark.usefixtures("epoch_calculations")
class TestChart:
    def test_lists_one_phase_per_cycle(self, capsys):
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", "")

        session = _session(capsys, "chart", keys)

        assert session.status == 0
        assert session.screen == (
            EPOCH_REMINDER + "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
            "Epoch 2026    Orbital model 02\n"
            "January     24\n"
            "February     9\n"
            "March        9\n"
            f"{COPY_CHECK_PROMPT}\n"
            "Constellation for epoch 2027: \n"
        )

    @pytest.mark.parametrize("entry", ["abcdefghijklm", "Cat", "c?t", "c-t"])
    def test_another_entry_is_requested_for_an_invalid_constellation(self, capsys, epoch_calculations, entry):
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, entry, "cat", "", "")

        session = _session(capsys, "chart", keys)

        prompt = "Constellation for epoch 2026: \n"
        assert prompt + CONSTELLATION_CORRECTION + prompt in session.screen
        assert session.screen.endswith(f"March        9\n{COPY_CHECK_PROMPT}\nConstellation for epoch 2027: \n")
        assert epoch_calculations == [2026]

    def test_empty_line_ends_without_a_chart(self, capsys, epoch_calculations):
        session = _session(capsys, "chart", keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, ""))

        assert session.status == 0
        assert session.screen.endswith("Constellation for epoch 2026: \n")
        assert epoch_calculations == []


@pytest.mark.usefixtures("epoch_calculations")
class TestRead:
    def test_shows_the_constellation_in_quotes(self, capsys):
        session = _session(capsys, "read", keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", "") + DISMISS)

        assert session.status == 0
        assert session.screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Phases for epoch 2026: 24,9,9\n"
            "Phases for epoch 2027: \n" + _results('Epoch 2026    "cat"')
        )

    @pytest.mark.parametrize(
        ("entry", "correction"),
        [
            ("24,31,9", "Cycle 2 (February) has no such day. Check the date on the ephemeris.\n"),
            ("5,9,9", "Cycle 1 (January) has a silent phase that represents no celestial body.\n"),
            ("1,1,1,1,1,1,1,1,1,1,1,1,1", PHASES_CORRECTION),
        ],
    )
    def test_invalid_line_is_corrected_before_the_epoch_calculation(
        self, capsys, epoch_calculations, entry, correction
    ):
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, entry, "24,9,9", "") + DISMISS

        session = _session(capsys, "read", keys)

        assert f"Phases for epoch 2026: {entry}\n{correction}Phases for epoch 2026: 24,9,9\n" in session.screen
        assert session.screen.endswith(_results('Epoch 2026    "cat"'))
        assert epoch_calculations == [2026]

    def test_empty_line_ends_without_a_reading(self, capsys, epoch_calculations):
        session = _session(capsys, "read", keystrokes("02", "2026", CAFE_UNDER_STARS, ""))

        assert session.status == 0
        assert session.screen.endswith("Phases for epoch 2026: \n")
        assert epoch_calculations == []


class TestSharedPrompts:
    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.parametrize("entry", ["", "03", "1", "002", " 2", "two"])
    def test_unsupported_orbital_model_asks_to_check_the_heading(self, capsys, command, entry):
        session = _session(capsys, command, keystrokes(entry, "02"))

        assert session.screen.startswith(
            f"{OPENING[command]}Orbital model: {entry}\n{MODEL_CORRECTION}Orbital model: 02\nEpoch: "
        )

    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.parametrize("entry", ["0", "0000", "10000", "-1", "abc", "20 26", ""])
    def test_epoch_outside_the_calendar_is_corrected(self, capsys, command, entry):
        session = _session(capsys, command, keystrokes("02", entry, "2026"))

        assert f"Epoch: {entry}\n{EPOCH_CORRECTION}Epoch: 2026\n" in session.screen

    @pytest.mark.parametrize("command", ["observe", "interpret"])
    @pytest.mark.parametrize("entry", ["0001", "1", "9999"])
    def test_first_and_last_epochs_are_accepted(self, capsys, command, entry):
        session = _session(capsys, command, keystrokes("02", entry))

        assert session.screen.endswith(f"Epoch: {entry}\nCycle: ")

    @pytest.mark.parametrize("command", ["observe", "interpret"])
    @pytest.mark.parametrize("entry", ["0", "13", "x", ""])
    def test_cycle_outside_the_year_is_corrected(self, capsys, command, entry):
        session = _session(capsys, command, keystrokes("02", "2026", entry, "12"))

        assert f"Cycle: {entry}\n{CYCLE_CORRECTION}Cycle: 12\nGravitational constant: " in session.screen

    @pytest.mark.parametrize(
        ("command", "entries"),
        [
            pytest.param("observe", ["02", "2026", "1", f"{CAFE_UNDER_STARS}\u0378"], id="observe"),
            pytest.param("interpret", ["02", "2026", "1", f"{CAFE_UNDER_STARS}\u0378"], id="interpret"),
            pytest.param("chart", ["02", "2026", f"{CAFE_UNDER_STARS}\u0378"], id="chart"),
            pytest.param("read", ["02", "2026", f"{CAFE_UNDER_STARS}\u0378"], id="read"),
        ],
    )
    def test_unsupported_character_stops_before_the_next_prompt(self, capsys, monkeypatch, command, entries):
        calculations = []
        monkeypatch.setattr(observatory, "derive_epoch_key", lambda *args, **kwargs: calculations.append(args))

        session = _session(capsys, command, keystrokes(*entries))

        assert session.status == 1
        assert session.stderr == UNSUPPORTED_CHARACTER
        assert session.screen.endswith("Gravitational constant: \n")
        assert calculations == []


@pytest.mark.usefixtures("epoch_calculations")
class TestPrivacy:
    @pytest.mark.parametrize(
        ("command", "entries"),
        [
            ("observe", ["02", "2026", "1", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "c"]),
            ("interpret", ["02", "2026", "3", CAFE_UNDER_STARS, "9"]),
            ("chart", ["02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", ""]),
            ("read", ["02", "2026", CAFE_UNDER_STARS, "24,9,9", ""]),
        ],
    )
    def test_nothing_leaves_the_alternate_screen(self, capsys, command, entries):
        session = _session(capsys, command, keystrokes(*entries) + DISMISS)

        assert session.status == 0
        assert session.stdout == ""
        assert session.stderr == ""
        assert session.backend.normal_screen == ""
        assert session.backend.unprotected_reads == 0
        assert CAFE_UNDER_STARS not in session.screen
        assert not session.backend.on_alternate_screen
        assert not session.backend.input_hidden

    @pytest.mark.parametrize("command", COMMANDS)
    def test_results_are_cleared_onto_a_fresh_screen(self, capsys, command):
        entries = {
            "observe": ["02", "2026", "1", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "c"],
            "interpret": ["02", "2026", "3", CAFE_UNDER_STARS, "9"],
            "chart": ["02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", ""],
            "read": ["02", "2026", CAFE_UNDER_STARS, "24,9,9", ""],
        }[command]

        session = _session(capsys, command, keystrokes(*entries) + DISMISS)

        assert session.backend.erasures == (0 if command == "chart" else 1)

    def test_results_stay_until_enter(self, capsys):
        keys = [*keystrokes("02", "2026", "3", CAFE_UNDER_STARS, "9"), "x", "UP", "ENTER"]

        session = _session(capsys, "interpret", keys)

        assert session.status == 0
        assert session.screen.endswith(RESULTS_FOOTER)
        assert list(session.backend.keys) == []


class TestEndings:
    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.parametrize("ending", [["CTRL_C"], ["EOF"], []])
    def test_cancelling_restores_the_terminal(self, capsys, command, ending):
        session = _session(capsys, command, keystrokes("02", "2026") + list(CAFE_UNDER_STARS[:4]) + ending)

        assert session.status == 130
        assert session.stdout == ""
        assert session.stderr == OBSERVATION_CANCELLED
        assert not session.backend.on_alternate_screen
        assert not session.backend.input_hidden

    @pytest.mark.usefixtures("epoch_calculations")
    def test_cancelling_the_results_restores_the_terminal(self, capsys):
        session = _session(capsys, "read", [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", ""), "CTRL_C"])

        assert session.status == 130
        assert session.stderr == OBSERVATION_CANCELLED
        assert session.backend.normal_screen == ""

    def test_insufficient_memory_stops_without_a_reading(self, capsys, monkeypatch):
        def refuse(*args, **kwargs):
            raise InsufficientMemoryError("Insufficient memory for orbital model 02 (requires 2 GiB).")

        monkeypatch.setattr(observatory, "derive_epoch_key", refuse)

        session = _session(capsys, "read", keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9"))

        assert session.status == 1
        assert session.stderr == "Insufficient memory for orbital model 02 (requires 2 GiB).\n"
        assert "Observation results" not in session.screen
        assert not session.backend.on_alternate_screen

    def test_unexpected_failure_reveals_no_entry(self, capsys, monkeypatch):
        def fail(normalized_constant_bytes, *args, **kwargs):
            raise RuntimeError(normalized_constant_bytes.decode())

        monkeypatch.setattr(observatory, "derive_epoch_key", fail)

        session = _session(capsys, "interpret", keystrokes("02", "2026", "3", CAFE_UNDER_STARS, "9"))

        assert session.status == 1
        assert session.stderr == "Unexpected failure. The observatory stopped.\n"
        assert CAFE_UNDER_STARS not in session.stdout + session.stderr + session.screen
        assert not session.backend.on_alternate_screen
