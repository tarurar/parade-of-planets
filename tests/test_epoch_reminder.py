"""The advice to choose a new epoch for each new constellation, shown once when a new observation starts.

The sessions replace the epoch calculation with a recording fake, so they
run quickly and show which epochs reach it.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from parade import observatory
from parade.cli import main
from parade.print.cli import main as print_main
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.pdf_layout import read_pages
from tests.test_cli import EPOCH_REMINDER
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026

MODEL_CORRECTION = "Orbital model is missing or unsupported. Check the heading on the ephemeris.\n"
EPOCH_CORRECTION = "Epoch must be a year from 0001 through 9999.\n"
CYCLE_CORRECTION = "Cycle must be a month from 1 through 12.\n"
TOO_SHORT = "Gravitational constant must be at least 16 characters.\n"
MISMATCH = "Gravitational constants do not match. Enter both again.\n"
BODY_CORRECTION = "Enter one celestial body: a lowercase letter from a to z, or a space for a void.\n"
CONSTELLATION_CORRECTION = "Enter one to twelve celestial bodies: lowercase letters from a to z, or spaces for voids.\n"
RESULTS_FOOTER = "\nPress Enter to exit"
DISMISS = ["ENTER"]

# Entries for the 2026 reference observations, and the rows they show.
OBSERVATIONS: dict[str, tuple[list[str], list[str]]] = {
    "observe": (["02", "2026", "1", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "c"], ["Epoch 2026    Cycle 1    Phase 24"]),
    "interpret": (["02", "2026", "3", CAFE_UNDER_STARS, "9"], ['Epoch 2026    Cycle 3    Phase 9    "t"']),
    "chart": (
        ["02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", ""],
        [
            "Epoch 2026    Orbital model 02",
            "January     24",
            "February     9",
            "March        9",
            "Copy check (enter copied phases, or press Enter to skip): ",
        ],
    ),
    "read": (["02", "2026", CAFE_UNDER_STARS, "24,9,9", ""], ['Epoch 2026    "cat"']),
}
REFERENCE_EPOCH_RESULTS = {(CAFE_UNDER_STARS.encode(), 2026): CAFE_UNDER_STARS_2026}
NEW_OBSERVATIONS = ["observe", "chart"]
READINGS = ["interpret", "read"]

# A short constant, then a confirmation that differs, then a matching pair.
CORRECTED_CONSTANT = ["quiet comet pat", CAFE_UNDER_STARS, "cafe under stars", CAFE_UNDER_STARS, CAFE_UNDER_STARS]

# Every correction a new observation can ask for, each followed by an accepted entry.
CORRECTED_OBSERVATIONS: dict[str, tuple[list[str], list[str]]] = {
    "observe": (
        ["03", "02", "10000", "2026", "13", "1", *CORRECTED_CONSTANT, "Q", "c"],
        [MODEL_CORRECTION, EPOCH_CORRECTION, CYCLE_CORRECTION, TOO_SHORT, MISMATCH, BODY_CORRECTION],
    ),
    "chart": (
        ["03", "02", "10000", "2026", *CORRECTED_CONSTANT, "Cat", "cat", "", ""],
        [MODEL_CORRECTION, EPOCH_CORRECTION, TOO_SHORT, MISMATCH, CONSTELLATION_CORRECTION],
    ),
}


@pytest.fixture
def epoch_calculations(monkeypatch):
    """Record the epoch of each calculation and serve the recorded 2026 result for the reference constant."""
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
    output: str
    backend: FakeTerminalBackend


def _session(capsys, command: str, entries: list[str]) -> Session:
    dismiss = [] if command == "chart" else DISMISS
    backend = FakeTerminalBackend(keys=keystrokes(*entries) + dismiss)

    status = main([command], terminal=lambda: backend)

    captured = capsys.readouterr()
    return Session(status, backend.screen, captured.out + captured.err + backend.normal_screen, backend)


def _results(command: str) -> str:
    _, rows = OBSERVATIONS[command]
    if command == "chart":
        return "".join(f"{row}\n" for row in rows) + "Constellation for epoch 2027: \n"
    return "Observation results\n\n" + "".join(f"{row}\n" for row in rows) + RESULTS_FOOTER


def _single_line(text: str) -> str:
    """The text with every run of whitespace, line breaks included, as one space."""
    return " ".join(text.split())


@pytest.mark.usefixtures("epoch_calculations")
@pytest.mark.parametrize("command", NEW_OBSERVATIONS)
class TestNewObservation:
    def test_reminder_comes_before_the_first_prompt_and_needs_no_reply(self, capsys, command):
        entries, _ = OBSERVATIONS[command]

        session = _session(capsys, command, entries)

        assert session.status == 0
        assert session.screen.startswith(EPOCH_REMINDER + "Orbital model: 02\nEpoch: 2026\n")
        assert session.screen.endswith(_results(command))
        assert list(session.backend.keys) == []

    def test_reminder_is_shown_once_through_every_correction(self, capsys, command):
        entries, corrections = CORRECTED_OBSERVATIONS[command]

        session = _session(capsys, command, entries)

        assert session.status == 0
        assert [session.screen.count(correction) for correction in corrections] == [1] * len(corrections)
        assert session.screen.startswith(EPOCH_REMINDER + "Orbital model: 03\n" + MODEL_CORRECTION)
        assert session.screen.count(EPOCH_REMINDER) == 1
        assert session.screen.endswith(_results(command))

    def test_same_epoch_and_constant_again_is_neither_reported_nor_refused(
        self, capsys, tmp_path, monkeypatch, epoch_calculations, command
    ):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("HOME", str(tmp_path))
        entries, _ = OBSERVATIONS[command]
        first = _session(capsys, command, entries)

        second = _session(capsys, command, entries)

        assert second.status == 0
        assert second.screen == first.screen
        assert second.screen.count(EPOCH_REMINDER) == 1
        assert second.screen.endswith(_results(command))
        assert second.output == ""
        assert epoch_calculations == [2026, 2026]
        assert list(tmp_path.iterdir()) == []


class TestNoReminder:
    @pytest.mark.usefixtures("epoch_calculations")
    @pytest.mark.parametrize("command", READINGS)
    def test_reading_shows_no_reminder(self, capsys, command):
        entries, _ = OBSERVATIONS[command]

        session = _session(capsys, command, entries)

        assert session.status == 0
        assert session.screen.startswith("Orbital model: 02\nEpoch: 2026\n")
        assert "different epoch" not in session.screen
        assert session.screen.endswith(_results(command))

    @pytest.mark.parametrize(
        "arguments",
        [
            ["--help"],
            ["-h"],
            *[[command, flag] for command in [*NEW_OBSERVATIONS, *READINGS] for flag in ("--help", "-h")],
        ],
        ids=" ".join,
    )
    def test_help_shows_no_reminder(self, capsys, arguments):
        status = main(arguments, terminal=FakeTerminalBackend)

        captured = capsys.readouterr()
        assert status == 0
        assert captured.out.startswith("usage: parade")
        assert "different epoch" not in _single_line(captured.out + captured.err)

    def test_blank_printing_shows_no_reminder(self, capsys, tmp_path):
        ephemeris = tmp_path / "ephemeris.pdf"

        print_main(["--start", "2026", "--years", "2", "--output", str(ephemeris)])

        captured = capsys.readouterr()
        printed = " ".join(text.text for page in read_pages(str(ephemeris)) for text in page.texts)
        assert "2026" in printed
        assert "different epoch" not in _single_line(captured.out + captured.err + printed)

    def test_blank_printing_help_shows_no_reminder(self, capsys):
        with pytest.raises(SystemExit) as exited:
            print_main(["--help"])

        captured = capsys.readouterr()
        assert exited.value.code == 0
        assert captured.out.startswith("usage: parade-print")
        assert "different epoch" not in _single_line(captured.out + captured.err)
