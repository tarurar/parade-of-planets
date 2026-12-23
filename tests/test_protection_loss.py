"""Observations stop when the alternate screen or hidden input stops working partway through."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import pytest

from parade import observatory
from parade.cli import main
from parade.terminal import TerminalBackend, WindowsTerminalBackend
from tests.fake_kernel32 import DEFAULT_INPUT_MODE, FakeKernel32
from tests.fake_terminal import (
    ALTERNATE_SCREEN_LOST,
    HIDDEN_INPUT_LOST,
    IDLE_POLL,
    FakeTerminalBackend,
    keystrokes,
)
from tests.test_cli import EPOCH_REMINDER
from tests.test_session import REFERENCE_EPOCH_RESULTS

CONSTANT = "café under stars"
LOST_MESSAGES = {
    ALTERNATE_SCREEN_LOST: "Alternate screen lost during observation. Session stopped.\n",
    HIDDEN_INPUT_LOST: "Hidden input lost during observation. Session stopped.\n",
}
RESULTS_FOOTER = "\nPress Enter to exit"

Entries = list[tuple[str, str]]

OBSERVATIONS: dict[str, tuple[Entries, str]] = {
    "observe": (
        [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Cycle: ", "1"),
            ("Gravitational constant: ", CONSTANT),
            ("Confirm gravitational constant: ", CONSTANT),
            ("Celestial body: ", "c"),
        ],
        EPOCH_REMINDER + "Orbital model: 02\n"
        "Epoch: 2026\n"
        "Cycle: 1\n"
        "Gravitational constant: \n"
        "Confirm gravitational constant: \n"
        "Celestial body: \n"
        "Observation results\n\n"
        "Epoch 2026    Cycle 1    Phase 24\n" + RESULTS_FOOTER,
    ),
    "interpret": (
        [
            ("Orbital model: ", "2"),
            ("Epoch: ", "2026"),
            ("Cycle: ", "3"),
            ("Gravitational constant: ", CONSTANT),
            ("Phase: ", "9"),
        ],
        "Orbital model: 2\n"
        "Epoch: 2026\n"
        "Cycle: 3\n"
        "Gravitational constant: \n"
        "Phase: 9\n"
        "Observation results\n\n"
        'Epoch 2026    Cycle 3    Phase 9    "t"\n' + RESULTS_FOOTER,
    ),
    "chart": (
        [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CONSTANT),
            ("Confirm gravitational constant: ", CONSTANT),
            ("Constellation for epoch 2026: ", "cat"),
            ("Copy check (enter copied phases, or press Enter to skip): ", ""),
            ("Constellation for epoch 2027: ", ""),
        ],
        EPOCH_REMINDER + "Orbital model: 02\n"
        "Epoch: 2026\n"
        "Gravitational constant: \n"
        "Confirm gravitational constant: \n"
        "Constellation for epoch 2026: \n"
        "Epoch 2026    Orbital model 02\n"
        "January     24\n"
        "February     9\n"
        "March        9\n"
        "Copy check (enter copied phases, or press Enter to skip): \n"
        "Constellation for epoch 2027: \n",
    ),
    "read": (
        [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CONSTANT),
            ("Phases for epoch 2026: ", "24,9,9"),
            ("Phases for epoch 2027: ", ""),
        ],
        "Orbital model: 02\n"
        "Epoch: 2026\n"
        "Gravitational constant: \n"
        "Phases for epoch 2026: 24,9,9\n"
        "Phases for epoch 2027: \n"
        "Observation results\n\n"
        'Epoch 2026    "cat"\n' + RESULTS_FOOTER,
    ),
}
# Observations that keep results on screen waiting at "Press Enter to exit".
VIEWING_OBSERVATIONS: dict[str, tuple[Entries, str]] = {
    **{command: OBSERVATIONS[command] for command in ("observe", "interpret", "read")},
    "chart": (
        [
            ("Orbital model: ", "02"),
            ("Epoch: ", "9999"),
            ("Gravitational constant: ", CONSTANT),
            ("Confirm gravitational constant: ", CONSTANT),
            ("Constellation for epoch 9999: ", "c"),
            ("Copy check (enter copied phases, or press Enter to skip): ", ""),
        ],
        EPOCH_REMINDER + "Orbital model: 02\n"
        "Epoch: 9999\n"
        "Gravitational constant: \n"
        "Confirm gravitational constant: \n"
        "Constellation for epoch 9999: \n"
        "Epoch 9999    Orbital model 02\n"
        "January     11\n"
        "Copy check (enter copied phases, or press Enter to skip): \n" + RESULTS_FOOTER,
    ),
}
COMMANDS = list(OBSERVATIONS)
LOSSES = list(LOST_MESSAGES)

# What another program on the same Windows console might do, and the protection it takes away.
CONSOLE_LOSSES: dict[str, tuple[Callable[[FakeKernel32], None], str]] = {
    "original-buffer-shown": (FakeKernel32.show_original_buffer, LOST_MESSAGES[ALTERNATE_SCREEN_LOST]),
    "echo-turned-on": (FakeKernel32.turn_echo_on, LOST_MESSAGES[HIDDEN_INPUT_LOST]),
}


def _losses_during_entries(losses: list[str]) -> list[object]:
    return [
        pytest.param(command, index, loss, id=f"{command}-{prompt.rstrip(': ')}-{loss}")
        for command, (entries, _) in OBSERVATIONS.items()
        for index, (prompt, _) in enumerate(entries)
        for loss in losses
    ]


@dataclass(frozen=True)
class Outcome:
    status: int
    stdout: str
    stderr: str


@pytest.fixture
def epoch_calculations(monkeypatch):
    """Serve the recorded 2026 epoch result instead of recalculating it, running ``during`` first."""
    calculations: list[int] = []
    during: list[Callable[[], None]] = []

    def calculate(normalized_constant_bytes, epoch, **kwargs):
        calculations.append(epoch)
        for event in during:
            event()
        return REFERENCE_EPOCH_RESULTS.get((normalized_constant_bytes, epoch), bytes(32))

    monkeypatch.setattr(observatory, "derive_epoch_key", calculate)
    return calculations, during


def _observe(capsys, command: str, backend: TerminalBackend) -> Outcome:
    status = main([command], terminal=lambda: backend)

    captured = capsys.readouterr()
    return Outcome(status, captured.out, captured.err)


def _typed(entries: Entries) -> list[str]:
    return keystrokes(*(entry for _, entry in entries))


def _shown_until(transcript: str, prompt: str) -> str:
    return transcript[: transcript.index(prompt) + len(prompt)]


def _results(transcript: str) -> str:
    if "Observation results" in transcript:
        return transcript[transcript.index("Observation results") :]
    return transcript[transcript.index("Epoch 2026    Orbital model") :]


def _calculated_before(command: str, prompt: str) -> list[int]:
    if command == "read" and prompt == "Phases for epoch 2027: ":
        return [2026]
    if command == "chart" and prompt in (
        "Copy check (enter copied phases, or press Enter to skip): ",
        "Constellation for epoch 2027: ",
    ):
        return [2026]
    return []


def _lost_during_entry(capsys, command: str, index: int, loss: str) -> tuple[Outcome, FakeTerminalBackend]:
    """Lose the protection while the prompt at ``index`` waits, then type the rest and dismiss the results."""
    entries, _ = OBSERVATIONS[command]
    backend = FakeTerminalBackend(keys=[*_typed(entries[:index]), loss, *_typed(entries[index:]), "ENTER"])
    return _observe(capsys, command, backend), backend


class TestLossDuringEntry:
    @pytest.mark.parametrize(("command", "index", "loss"), _losses_during_entries(LOSSES))
    def test_stops_with_a_safe_diagnostic(self, capsys, epoch_calculations, command, index, loss):
        outcome, _ = _lost_during_entry(capsys, command, index, loss)

        assert outcome.status == 1
        assert outcome.stderr == LOST_MESSAGES[loss]
        assert outcome.stdout == ""

    @pytest.mark.parametrize(("command", "index", "loss"), _losses_during_entries(LOSSES))
    def test_accepts_no_further_entry(self, capsys, epoch_calculations, command, index, loss):
        entries, _ = OBSERVATIONS[command]
        calculations, _ = epoch_calculations

        _, backend = _lost_during_entry(capsys, command, index, loss)

        assert list(backend.keys) == [*_typed(entries[index:]), "ENTER"][1:]
        assert calculations == _calculated_before(command, entries[index][0])
        assert backend.unprotected_reads == 0

    @pytest.mark.parametrize(("command", "index", "loss"), _losses_during_entries(LOSSES))
    def test_shows_nothing_more_and_restores_the_terminal(self, capsys, epoch_calculations, command, index, loss):
        entries, transcript = OBSERVATIONS[command]
        prompt, _ = entries[index]

        _, backend = _lost_during_entry(capsys, command, index, loss)

        assert backend.screen == _shown_until(transcript, prompt)
        assert backend.normal_screen == ""
        assert backend.requests == ["enter", "hide", "restore", "leave"]
        assert not backend.on_alternate_screen
        assert not backend.input_hidden


class TestLossDuringCalculation:
    @pytest.mark.parametrize("loss", LOSSES)
    @pytest.mark.parametrize("command", COMMANDS)
    def test_results_are_never_shown(self, capsys, epoch_calculations, command, loss):
        entries, transcript = OBSERVATIONS[command]
        backend = FakeTerminalBackend(keys=[*_typed(entries), "ENTER"])
        _, during = epoch_calculations
        during.append(lambda: backend.lose(loss))

        outcome = _observe(capsys, command, backend)

        assert outcome.status == 1
        assert outcome.stderr == LOST_MESSAGES[loss]
        assert outcome.stdout == ""
        after_calculation = "Phases for epoch 2027: \n" if command == "read" else ""
        expected_keys = {"chart": ["ENTER", "ENTER", "ENTER"], "read": ["ENTER", "ENTER"]}.get(command, ["ENTER"])
        assert backend.screen == transcript.removesuffix(after_calculation + _results(transcript))
        assert backend.erasures == 0
        assert backend.normal_screen == ""
        assert list(backend.keys) == expected_keys


class TestLossWhileViewingResults:
    @pytest.mark.parametrize("loss", LOSSES)
    @pytest.mark.parametrize("command", COMMANDS)
    def test_stops_without_repeating_the_results(self, capsys, epoch_calculations, command, loss):
        entries, transcript = VIEWING_OBSERVATIONS[command]
        backend = FakeTerminalBackend(keys=[*_typed(entries), loss, "ENTER", "ENTER"])

        outcome = _observe(capsys, command, backend)

        assert outcome.status == 1
        assert outcome.stderr == LOST_MESSAGES[loss]
        assert outcome.stdout == ""
        assert backend.screen == transcript
        assert backend.normal_screen == ""
        assert list(backend.keys) == ["ENTER"]
        assert backend.requests == ["enter", "hide", "restore", "leave"]

    @pytest.mark.parametrize("loss", LOSSES)
    @pytest.mark.parametrize("command", COMMANDS)
    def test_idle_loss_while_viewing_results_stops_without_waiting_for_a_key(
        self, capsys, epoch_calculations, command, loss
    ):
        entries, transcript = VIEWING_OBSERVATIONS[command]
        polls = [IDLE_POLL] if loss == HIDDEN_INPUT_LOST else [IDLE_POLL] * 3
        backend = FakeTerminalBackend(keys=[*_typed(entries), loss, *polls, "ENTER"])

        outcome = _observe(capsys, command, backend)

        assert outcome.status == 1
        assert outcome.stderr == LOST_MESSAGES[loss]
        assert outcome.stdout == ""
        assert backend.screen == transcript
        assert list(backend.keys) == ["ENTER"]
        assert backend.requests == ["enter", "hide", "restore", "leave"]


def _console_typing(entries: Entries) -> str:
    return "".join(f"{entry}\r" for _, entry in entries)


def _console_lost_during_entry(capsys, command: str, index: int, loss: str) -> tuple[Outcome, FakeKernel32]:
    """Lose the protection while the prompt at ``index`` waits, then type the rest and dismiss the results."""
    entries, _ = OBSERVATIONS[command]
    console = FakeKernel32(typed=_console_typing(entries) + "\r")
    lose, _ = CONSOLE_LOSSES[loss]
    console.while_waiting[len(_console_typing(entries[:index]))] = lambda: lose(console)
    return _observe(capsys, command, WindowsTerminalBackend(console)), console


class TestWindowsConsoleLossDuringEntry:
    @pytest.mark.parametrize(("command", "index", "loss"), _losses_during_entries(list(CONSOLE_LOSSES)))
    def test_stops_with_a_safe_diagnostic(self, capsys, epoch_calculations, command, index, loss):
        outcome, _ = _console_lost_during_entry(capsys, command, index, loss)

        assert outcome.status == 1
        assert outcome.stderr == CONSOLE_LOSSES[loss][1]
        assert outcome.stdout == ""

    @pytest.mark.parametrize(("command", "index", "loss"), _losses_during_entries(list(CONSOLE_LOSSES)))
    def test_accepts_no_further_entry(self, capsys, epoch_calculations, command, index, loss):
        entries, _ = OBSERVATIONS[command]
        calculations, _ = epoch_calculations

        _, console = _console_lost_during_entry(capsys, command, index, loss)

        assert console.units_read == len(_console_typing(entries[:index])) + 1
        assert console.unread == ""
        assert calculations == _calculated_before(command, entries[index][0])

    @pytest.mark.parametrize(("command", "index", "loss"), _losses_during_entries(list(CONSOLE_LOSSES)))
    def test_shows_nothing_more_and_restores_the_console(self, capsys, epoch_calculations, command, index, loss):
        entries, transcript = OBSERVATIONS[command]
        prompt, _ = entries[index]

        _, console = _console_lost_during_entry(capsys, command, index, loss)

        assert [buffer.text for buffer in console.created_buffers] == [_shown_until(transcript, prompt)]
        assert console.original_buffer.text == ""
        assert console.shows_original_buffer
        assert console.open_handles == set()
        assert console.input_mode == DEFAULT_INPUT_MODE


class TestWindowsConsoleLossWhileViewingResults:
    @pytest.mark.parametrize("loss", list(CONSOLE_LOSSES))
    @pytest.mark.parametrize("command", COMMANDS)
    def test_stops_without_repeating_the_results(self, capsys, epoch_calculations, command, loss):
        entries, transcript = VIEWING_OBSERVATIONS[command]
        console = FakeKernel32(typed=_console_typing(entries) + "\r\r")
        lose, message = CONSOLE_LOSSES[loss]
        console.while_waiting[len(_console_typing(entries))] = lambda: lose(console)

        outcome = _observe(capsys, command, WindowsTerminalBackend(console))

        assert outcome.status == 1
        assert outcome.stderr == message
        assert outcome.stdout == ""
        expected_buffer = transcript if command == "chart" else _results(transcript)
        assert [buffer.text for buffer in console.created_buffers] == [expected_buffer]
        assert console.original_buffer.text == ""
        assert console.units_read == len(_console_typing(entries)) + 1
        assert console.unread == ""
        assert console.shows_original_buffer
        assert console.input_mode == DEFAULT_INPUT_MODE

    @pytest.mark.parametrize("loss", list(CONSOLE_LOSSES))
    @pytest.mark.parametrize("command", COMMANDS)
    def test_idle_loss_while_viewing_results_stops_without_waiting_for_a_key(
        self, capsys, epoch_calculations, command, loss
    ):
        entries, transcript = VIEWING_OBSERVATIONS[command]
        typed = _console_typing(entries)
        console = FakeKernel32(typed=typed)
        lose, message = CONSOLE_LOSSES[loss]
        console.while_waiting[len(typed)] = lambda: lose(console)

        outcome = _observe(capsys, command, WindowsTerminalBackend(console))

        assert outcome.status == 1
        assert outcome.stderr == message
        assert outcome.stdout == ""
        expected_buffer = transcript if command == "chart" else _results(transcript)
        assert [buffer.text for buffer in console.created_buffers] == [expected_buffer]
        assert console.original_buffer.text == ""
        assert console.units_read == len(typed)
        assert console.shows_original_buffer
        assert console.input_mode == DEFAULT_INPUT_MODE
