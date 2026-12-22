"""Keeping an observation on a confirmed alternate screen."""

from __future__ import annotations

import sys

import pytest

from parade.cli import main
from parade.errors import AlternateScreenRequiredError, HiddenInputRequiredError, ProtectionLostError
from parade.terminal import PosixTerminalBackend, ProtectedTerminal, WindowsTerminalBackend, system_terminal
from tests.fake_kernel32 import (
    DEFAULT_INPUT_MODE,
    ENABLE_LINE_INPUT,
    FOCUS_EVENT,
    VK_MENU,
    ConsoleEvent,
    FakeKernel32,
    key_event,
)
from tests.fake_terminal import (
    ALTERNATE_SCREEN_LOST,
    HIDDEN_INPUT_LOST,
    IDLE_POLL,
    FakeTerminalBackend,
    keystrokes,
)

ALTERNATE_SCREEN_REQUIRED = "Alternate screen required. Run this command in a terminal that supports it."
HIDDEN_INPUT_REQUIRED = "Hidden input required. Run this command in a terminal that can hide input."
ALTERNATE_SCREEN_LOST_MESSAGE = "Alternate screen lost during observation. Session stopped."
HIDDEN_INPUT_LOST_MESSAGE = "Hidden input lost during observation. Session stopped."
LOSSES = [
    pytest.param(ALTERNATE_SCREEN_LOST, ALTERNATE_SCREEN_LOST_MESSAGE, id="alternate-screen"),
    pytest.param(HIDDEN_INPUT_LOST, HIDDEN_INPUT_LOST_MESSAGE, id="hidden-input"),
]


class _ObservationFailed(Exception):
    pass


class TestProtectedTerminal:
    def test_observation_runs_on_the_confirmed_alternate_screen(self):
        backend = FakeTerminalBackend()

        with ProtectedTerminal(backend):
            observed_on_alternate_screen = backend.on_alternate_screen

        assert observed_on_alternate_screen
        assert not backend.on_alternate_screen

    def test_observation_runs_with_confirmed_hidden_input(self):
        backend = FakeTerminalBackend()

        with ProtectedTerminal(backend):
            observed_with_hidden_input = backend.input_hidden

        assert observed_with_hidden_input
        assert not backend.input_hidden

    def test_unconfirmed_alternate_screen_stops_before_the_observation(self):
        backend = FakeTerminalBackend(confirms=False)
        observations: list[str] = []

        with pytest.raises(AlternateScreenRequiredError) as raised, ProtectedTerminal(backend):
            observations.append("prompt")

        assert observations == []
        assert str(raised.value) == ALTERNATE_SCREEN_REQUIRED
        assert not backend.on_alternate_screen

    def test_unconfirmed_alternate_screen_leaves_input_settings_alone(self):
        backend = FakeTerminalBackend(confirms=False)

        with pytest.raises(AlternateScreenRequiredError), ProtectedTerminal(backend):
            pass

        assert "hide" not in backend.requests

    def test_unavailable_hidden_input_stops_before_the_observation(self):
        backend = FakeTerminalBackend(hides_input=False)
        observations: list[str] = []

        with pytest.raises(HiddenInputRequiredError) as raised, ProtectedTerminal(backend):
            observations.append("prompt")

        assert observations == []
        assert str(raised.value) == HIDDEN_INPUT_REQUIRED
        assert not backend.on_alternate_screen

    def test_missing_protections_report_the_alternate_screen_first(self):
        backend = FakeTerminalBackend(confirms=False, hides_input=False)

        with pytest.raises(AlternateScreenRequiredError), ProtectedTerminal(backend):
            pass

    def test_failed_switch_restores_the_screen_and_propagates(self):
        backend = FakeTerminalBackend(failures={"enter": KeyboardInterrupt()})

        with pytest.raises(KeyboardInterrupt), ProtectedTerminal(backend):
            pass

        assert not backend.on_alternate_screen

    def test_interrupted_hiding_restores_the_terminal_and_propagates(self):
        backend = FakeTerminalBackend(failures={"hide": KeyboardInterrupt()})

        with pytest.raises(KeyboardInterrupt), ProtectedTerminal(backend):
            pass

        assert not backend.input_hidden
        assert not backend.on_alternate_screen

    def test_failed_observation_restores_the_terminal(self):
        backend = FakeTerminalBackend()

        with pytest.raises(_ObservationFailed), ProtectedTerminal(backend):
            raise _ObservationFailed

        assert not backend.input_hidden
        assert not backend.on_alternate_screen

    def test_failed_input_restoration_still_leaves_the_alternate_screen(self):
        backend = FakeTerminalBackend(failures={"restore": OSError()})

        with pytest.raises(OSError), ProtectedTerminal(backend):
            pass

        assert not backend.on_alternate_screen


def _read_hidden(keys: list[str], prompt: str = "Gravitational constant: ") -> tuple[str, FakeTerminalBackend]:
    backend = FakeTerminalBackend(keys=keys)
    with ProtectedTerminal(backend) as terminal:
        entry = terminal.read_hidden_line(prompt)
    return entry, backend


def _read_visible(keys: list[str], prompt: str = "Epoch: ") -> tuple[str, FakeTerminalBackend]:
    backend = FakeTerminalBackend(keys=keys)
    with ProtectedTerminal(backend) as terminal:
        entry = terminal.read_visible_line(prompt)
    return entry, backend


class TestHiddenEntry:
    @pytest.mark.parametrize(
        "typed", ["café under stars", "  café under stars  ", " ", "a  b", "cafe\u0301 under stars"]
    )
    def test_returns_every_character_typed_including_spaces(self, typed):
        entry, _ = _read_hidden(keystrokes(typed))

        assert entry == typed

    def test_shows_only_the_prompt_and_a_new_line(self):
        _, backend = _read_hidden(keystrokes("café under stars"))

        assert backend.screen == "Gravitational constant: \n"
        assert backend.normal_screen == ""

    def test_backspace_removes_the_last_character_without_a_trace(self):
        entry, backend = _read_hidden(["c", "a", "x", "BACKSPACE", "t", "ENTER"], prompt="Celestial body: ")

        assert entry == "cat"
        assert backend.screen == "Celestial body: \n"

    def test_backspace_on_an_empty_entry_changes_nothing(self):
        entry, _ = _read_hidden(["BACKSPACE", "c", "ENTER"])

        assert entry == "c"

    def test_clearing_the_line_starts_the_entry_again_without_a_trace(self):
        entry, backend = _read_hidden(["d", "o", "g", "CLEAR_LINE", "c", "a", "t", "ENTER"], prompt="Celestial body: ")

        assert entry == "cat"
        assert backend.screen == "Celestial body: \n"

    def test_navigation_and_control_keys_are_not_part_of_the_entry(self):
        keys = ["c", "UP", "\t", "a", "UNKNOWN", "ESCAPE", "\x9b", "PAGE_DOWN", "t", "ENTER"]

        entry, backend = _read_hidden(keys)

        assert entry == "cat"
        assert backend.screen == "Gravitational constant: \n"

    def test_unassigned_characters_reach_the_constant_rules(self):
        entry, _ = _read_hidden(keystrokes("star\u0378"))

        assert entry == "star\u0378"

    def test_ctrl_c_cancels_without_reading_further(self):
        backend = FakeTerminalBackend(keys=["c", "a", "CTRL_C", "t", "ENTER"])

        with pytest.raises(KeyboardInterrupt), ProtectedTerminal(backend) as terminal:
            terminal.read_hidden_line("Gravitational constant: ")

        assert list(backend.keys) == ["t", "ENTER"]
        assert backend.screen == "Gravitational constant: "

    def test_end_of_input_cancels_the_entry(self):
        backend = FakeTerminalBackend(keys=["c", "a"])

        with pytest.raises(EOFError), ProtectedTerminal(backend) as terminal:
            terminal.read_hidden_line("Gravitational constant: ")

        assert backend.screen == "Gravitational constant: "

    def test_reads_only_under_both_protections(self):
        _, backend = _read_hidden(keystrokes("café under stars"))

        assert backend.unprotected_reads == 0


class TestVisibleEntry:
    def test_echoes_each_character_on_the_alternate_screen(self):
        entry, backend = _read_visible(keystrokes("2026"))

        assert entry == "2026"
        assert backend.screen == "Epoch: 2026\n"
        assert backend.normal_screen == ""

    def test_backspace_erases_the_last_echoed_character(self):
        entry, backend = _read_visible(["2", "0", "x", "BACKSPACE", "2", "6", "ENTER"])

        assert entry == "2026"
        assert backend.screen == "Epoch: 20x\b \b26\n"

    def test_clearing_the_line_erases_every_echoed_character(self):
        entry, backend = _read_visible(["2", "0", "CLEAR_LINE", "2", "6", "ENTER"])

        assert entry == "26"
        assert backend.screen == "Epoch: 20\b \b\b \b26\n"

    def test_backspace_on_an_empty_entry_echoes_nothing(self):
        entry, backend = _read_visible(["BACKSPACE", "2", "ENTER"])

        assert entry == "2"
        assert backend.screen == "Epoch: 2\n"

    def test_never_echoes_navigation_or_control_keys(self):
        entry, backend = _read_visible(["0", "UP", "\x1b", "\x9b", "\t", "2", "ENTER"], prompt="Orbital model: ")

        assert entry == "02"
        assert backend.screen == "Orbital model: 02\n"

    @pytest.mark.parametrize(("key", "error"), [("CTRL_C", KeyboardInterrupt), ("EOF", EOFError)])
    def test_cancelling_stops_the_entry(self, key, error):
        backend = FakeTerminalBackend(keys=["2", key, "6", "ENTER"])

        with pytest.raises(error), ProtectedTerminal(backend) as terminal:
            terminal.read_visible_line("Epoch: ")

        assert list(backend.keys) == ["6", "ENTER"]


class TestResultDisplay:
    def test_write_line_ends_the_line(self):
        backend = FakeTerminalBackend()

        with ProtectedTerminal(backend) as terminal:
            terminal.write_line("Observation results")
            terminal.write_line()

        assert backend.screen == "Observation results\n\n"

    def test_clearing_erases_the_alternate_screen(self):
        backend = FakeTerminalBackend()

        with ProtectedTerminal(backend) as terminal:
            terminal.clear_screen()

        assert backend.erasures == 1

    def test_waits_for_a_separate_enter(self):
        backend = FakeTerminalBackend(keys=["x", "UP", " ", "ENTER", "y"])

        with ProtectedTerminal(backend) as terminal:
            terminal.wait_for_enter()

        assert backend.screen == "Press Enter to exit"
        assert list(backend.keys) == ["y"]

    def test_waits_with_the_given_prompt(self):
        backend = FakeTerminalBackend(keys=["ENTER"])

        with ProtectedTerminal(backend) as terminal:
            terminal.wait_for_enter("Press Enter to continue")

        assert backend.screen == "Press Enter to continue"

    @pytest.mark.parametrize(("key", "error"), [("CTRL_C", KeyboardInterrupt), ("EOF", EOFError)])
    def test_cancelling_stops_waiting(self, key, error):
        backend = FakeTerminalBackend(keys=[key])

        with pytest.raises(error), ProtectedTerminal(backend) as terminal:
            terminal.wait_for_enter()


class TestOutsideTheProtectedSession:
    @pytest.mark.parametrize(
        "use",
        [
            pytest.param(lambda terminal: terminal.write("Phase 24"), id="write"),
            pytest.param(lambda terminal: terminal.write_line("Phase 24"), id="write_line"),
            pytest.param(lambda terminal: terminal.clear_screen(), id="clear_screen"),
            pytest.param(lambda terminal: terminal.read_hidden_line("Gravitational constant: "), id="read_hidden_line"),
            pytest.param(lambda terminal: terminal.read_visible_line("Epoch: "), id="read_visible_line"),
            pytest.param(lambda terminal: terminal.wait_for_enter(), id="wait_for_enter"),
        ],
    )
    def test_nothing_is_shown_or_read_before_the_protections(self, use):
        backend = FakeTerminalBackend(keys=keystrokes("café under stars"))

        with pytest.raises(RuntimeError):
            use(ProtectedTerminal(backend))

        assert backend.requests == []
        assert backend.screen + backend.normal_screen == ""
        assert backend.erasures == 0
        assert len(backend.keys) == len(keystrokes("café under stars"))

    def test_nothing_is_shown_after_the_session_ends(self):
        backend = FakeTerminalBackend()
        with ProtectedTerminal(backend) as terminal:
            pass

        with pytest.raises(RuntimeError):
            terminal.write("Phase 24")

        assert backend.screen + backend.normal_screen == ""

    def test_nothing_is_shown_when_a_protection_is_refused(self):
        backend = FakeTerminalBackend(hides_input=False)
        terminal = ProtectedTerminal(backend)

        with pytest.raises(HiddenInputRequiredError), terminal:
            pass
        with pytest.raises(RuntimeError):
            terminal.write("Phase 24")

        assert backend.screen + backend.normal_screen == ""


class TestLostProtection:
    @pytest.mark.parametrize(("loss", "message"), LOSSES)
    def test_hidden_entry_stops_without_taking_the_next_key(self, loss, message):
        backend = FakeTerminalBackend(keys=["c", "a", loss, "t", "ENTER"])

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(backend) as terminal:
            terminal.read_hidden_line("Celestial body: ")

        assert str(raised.value) == message
        assert list(backend.keys) == ["ENTER"]
        assert backend.screen == "Celestial body: "
        assert backend.normal_screen == ""

    @pytest.mark.parametrize(("loss", "message"), LOSSES)
    def test_visible_entry_stops_without_echoing_the_next_key(self, loss, message):
        backend = FakeTerminalBackend(keys=["2", "0", loss, "2", "6", "ENTER"])

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(backend) as terminal:
            terminal.read_visible_line("Epoch: ")

        assert str(raised.value) == message
        assert list(backend.keys) == ["6", "ENTER"]
        assert backend.screen == "Epoch: 20"
        assert backend.normal_screen == ""

    @pytest.mark.parametrize(("loss", "message"), LOSSES)
    def test_waiting_at_the_results_stops_on_the_next_key(self, loss, message):
        backend = FakeTerminalBackend(keys=[loss, "ENTER", "y"])

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(backend) as terminal:
            terminal.wait_for_enter()

        assert str(raised.value) == message
        assert list(backend.keys) == ["y"]
        assert backend.normal_screen == ""

    @pytest.mark.parametrize(
        "show",
        [
            pytest.param(lambda terminal: terminal.write("Phase 24"), id="write"),
            pytest.param(lambda terminal: terminal.write_line("Phase 24"), id="write_line"),
            pytest.param(lambda terminal: terminal.clear_screen(), id="clear_screen"),
            pytest.param(lambda terminal: terminal.read_hidden_line("Celestial body: "), id="read_hidden_line"),
            pytest.param(lambda terminal: terminal.read_visible_line("Epoch: "), id="read_visible_line"),
            pytest.param(lambda terminal: terminal.wait_for_enter(), id="wait_for_enter"),
        ],
    )
    @pytest.mark.parametrize(("loss", "message"), LOSSES)
    def test_nothing_is_shown_or_read_once_a_protection_is_gone(self, show, loss, message):
        backend = FakeTerminalBackend(keys=keystrokes("c"))

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(backend) as terminal:
            backend.lose(loss)
            show(terminal)

        assert str(raised.value) == message
        assert backend.screen + backend.normal_screen == ""
        assert backend.erasures == 0
        assert list(backend.keys) == keystrokes("c")

    def test_losing_both_protections_reports_hidden_input(self):
        backend = FakeTerminalBackend()

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(backend) as terminal:
            backend.on_alternate_screen = backend.input_hidden = False
            terminal.write("Phase 24")

        assert str(raised.value) == HIDDEN_INPUT_LOST_MESSAGE

    def test_hidden_input_lost_during_alternate_screen_check_stops_before_prompt(self):
        class _EchoReturnsDuringCheck(FakeTerminalBackend):
            def confirm_alternate_screen(self) -> bool:
                confirmed = super().confirm_alternate_screen()
                self.lose(HIDDEN_INPUT_LOST)
                return confirmed

        backend = _EchoReturnsDuringCheck(keys=keystrokes("secret"))

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(backend) as terminal:
            terminal.read_hidden_line("Gravitational constant: ")

        assert str(raised.value) == HIDDEN_INPUT_LOST_MESSAGE
        assert backend.screen == ""
        assert backend.normal_screen == ""
        assert list(backend.keys) == keystrokes("secret")

    @pytest.mark.parametrize(("loss", "message"), LOSSES)
    def test_session_accepts_nothing_after_the_loss(self, loss, message):
        backend = FakeTerminalBackend(keys=[loss, "ENTER", *keystrokes("c")])

        with ProtectedTerminal(backend) as terminal:
            with pytest.raises(ProtectionLostError):
                terminal.wait_for_enter()
            backend.on_alternate_screen = backend.input_hidden = True
            with pytest.raises(RuntimeError):
                terminal.read_hidden_line("Celestial body: ")

        assert list(backend.keys) == keystrokes("c")
        assert backend.screen == "Press Enter to exit"

    @pytest.mark.parametrize(("loss", "message"), LOSSES)
    def test_leaving_after_a_loss_restores_the_terminal(self, loss, message):
        backend = FakeTerminalBackend(keys=[loss, "ENTER"])

        with pytest.raises(ProtectionLostError), ProtectedTerminal(backend) as terminal:
            terminal.wait_for_enter()

        assert backend.requests == ["enter", "hide", "restore", "leave"]
        assert not backend.input_hidden
        assert not backend.on_alternate_screen

    @pytest.mark.parametrize(("loss", "message"), LOSSES)
    def test_reading_never_starts_after_a_loss(self, loss, message):
        backend = FakeTerminalBackend(keys=["c", loss, "a", "t", "ENTER"])

        with pytest.raises(ProtectionLostError), ProtectedTerminal(backend) as terminal:
            terminal.read_hidden_line("Gravitational constant: ")

        assert backend.unprotected_reads == 0

    @pytest.mark.parametrize(("loss", "message"), LOSSES)
    def test_idle_loss_stops_without_waiting_for_a_key(self, loss, message):
        polls = [IDLE_POLL] if loss == HIDDEN_INPUT_LOST else [IDLE_POLL] * 3
        backend = FakeTerminalBackend(keys=[loss, *polls, "t", "ENTER"])

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(backend) as terminal:
            terminal.read_hidden_line("Gravitational constant: ")

        assert str(raised.value) == message
        assert list(backend.keys) == ["t", "ENTER"]
        assert backend.screen == "Gravitational constant: "
        assert backend.normal_screen == ""

    def test_idle_loss_of_both_protections_checks_hidden_input_first(self):
        backend = FakeTerminalBackend(keys=[ALTERNATE_SCREEN_LOST, HIDDEN_INPUT_LOST, IDLE_POLL, "t"])

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(backend, poll_interval=0.01) as terminal:
            terminal.read_hidden_line("Gravitational constant: ")

        assert str(raised.value) == HIDDEN_INPUT_LOST_MESSAGE
        assert list(backend.keys) == ["t"]

    def test_hidden_input_lost_during_the_idle_alternate_screen_check_stops_before_the_next_key(self):
        class _EchoReturnsDuringIdleCheck(FakeTerminalBackend):
            def confirm_alternate_screen(self) -> bool:
                if self.screen and self.keys[0] == "t":  # the idle polls before the key are over
                    self.lose(HIDDEN_INPUT_LOST)
                return super().confirm_alternate_screen()

        backend = _EchoReturnsDuringIdleCheck(keys=[IDLE_POLL] * 3 + ["t", "ENTER"])

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(backend) as terminal:
            terminal.read_hidden_line("Gravitational constant: ")

        assert str(raised.value) == HIDDEN_INPUT_LOST_MESSAGE
        assert list(backend.keys) == ["t", "ENTER"]
        assert backend.unprotected_reads == 0

    @pytest.mark.parametrize(
        ("flags", "expected"),
        [
            pytest.param({"confirms": False, "failures": {"leave": OSError("boom")}}, AlternateScreenRequiredError),
            pytest.param({"hides_input": False, "failures": {"restore": OSError("boom")}}, HiddenInputRequiredError),
        ],
    )
    def test_startup_cleanup_error_does_not_mask_refusal(self, flags, expected):
        backend = FakeTerminalBackend(**flags)

        with pytest.raises(expected), ProtectedTerminal(backend):
            pass

    def test_protection_loss_not_masked_by_cleanup_errors(self):
        backend = FakeTerminalBackend(
            keys=[HIDDEN_INPUT_LOST, "t"],
            failures={"restore": OSError("restore boom"), "leave": OSError("leave boom")},
        )

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(backend) as terminal:
            terminal.read_hidden_line("Gravitational constant: ")

        assert str(raised.value) == HIDDEN_INPUT_LOST_MESSAGE
        assert backend.requests == ["enter", "hide", "restore", "leave", "restore", "leave"]


class TestWindowsConsole:
    def test_confirmed_switch_shows_the_alternate_buffer(self):
        console = FakeKernel32()

        confirmed = WindowsTerminalBackend(console).enter_alternate_screen()

        assert confirmed
        assert not console.shows_original_buffer

    def test_leaving_shows_the_original_buffer_and_closes_every_handle(self):
        console = FakeKernel32()
        backend = WindowsTerminalBackend(console)
        backend.enter_alternate_screen()

        backend.leave_alternate_screen()

        assert console.shows_original_buffer
        assert console.open_handles == set()

    def test_alternate_buffer_starts_with_the_cursor_home(self):
        console = FakeKernel32(original_cursor=(0, 0))

        WindowsTerminalBackend(console).enter_alternate_screen()

        assert console.buffers[console.active].cursor == (0, 0)

    @pytest.mark.parametrize("original_cursor", [(0, 0), (1, 0), (4, 2)])
    def test_switch_reported_but_not_shown_is_refused(self, original_cursor):
        console = FakeKernel32(shows_activated_buffer=False, original_cursor=original_cursor)

        confirmed = WindowsTerminalBackend(console).enter_alternate_screen()

        assert not confirmed

    @pytest.mark.parametrize(
        "limitation",
        ["console_output", "creates_buffers", "activates_buffers", "positions_cursor", "opens_active_buffer"],
    )
    def test_console_limitation_is_refused_and_cleaned_up(self, limitation):
        console = FakeKernel32(**{limitation: False})
        backend = WindowsTerminalBackend(console)

        confirmed = backend.enter_alternate_screen()
        backend.leave_alternate_screen()

        assert not confirmed
        assert console.shows_original_buffer
        assert console.open_handles == set()

    def test_shown_buffer_that_cannot_be_closed_at_first_confirms_nothing_and_is_closed(self):
        class _RefusesFirstClosing(FakeKernel32):
            def CloseHandle(self, handle: int) -> int:
                self.closes_handles = bool(self.close_attempts)
                return super().CloseHandle(handle)

        console = _RefusesFirstClosing()
        backend = WindowsTerminalBackend(console)

        confirmed = backend.enter_alternate_screen()
        open_after_the_check = set(console.open_handles)
        backend.leave_alternate_screen()

        assert not confirmed
        assert open_after_the_check == set(console.buffers) - {console.active}
        assert console.open_handles == set()

    def test_redirected_output_creates_no_buffer(self):
        console = FakeKernel32(console_output=False)

        WindowsTerminalBackend(console).enter_alternate_screen()

        assert set(console.buffers) == {console.active}

    def test_leaving_without_a_switch_changes_nothing(self):
        console = FakeKernel32()

        WindowsTerminalBackend(console).leave_alternate_screen()

        assert console.shows_original_buffer
        assert console.closed == []


class TestWindowsHiddenInput:
    def test_confirmed_hidden_input_turns_echo_and_line_input_off(self):
        console = FakeKernel32()

        confirmed = WindowsTerminalBackend(console).enable_hidden_input()

        assert confirmed
        assert console.input_mode == 0x01F1

    def test_restoring_brings_back_the_original_input_mode(self):
        console = FakeKernel32()
        backend = WindowsTerminalBackend(console)
        backend.enable_hidden_input()

        backend.restore_input()

        assert console.input_mode == DEFAULT_INPUT_MODE

    def test_restoring_without_hiding_changes_nothing(self):
        console = FakeKernel32(input_mode=0x0003)

        WindowsTerminalBackend(console).restore_input()

        assert console.input_mode == 0x0003

    def test_hidden_input_does_not_depend_on_the_alternate_screen(self):
        console = FakeKernel32(creates_buffers=False)
        backend = WindowsTerminalBackend(console)
        backend.enter_alternate_screen()

        confirmed = backend.enable_hidden_input()

        assert confirmed

    @pytest.mark.parametrize(
        "limitation",
        ["console_input", "reads_input_mode", "sets_input_mode", "disables_echo", "reports_hidden_input"],
    )
    def test_console_that_cannot_hide_input_is_refused_and_left_as_it_was(self, limitation):
        console = FakeKernel32(**{limitation: False})

        confirmed = WindowsTerminalBackend(console).enable_hidden_input()

        assert not confirmed
        assert console.input_mode == DEFAULT_INPUT_MODE


def _hidden_console(console: FakeKernel32) -> WindowsTerminalBackend:
    backend = WindowsTerminalBackend(console)
    assert backend.enter_alternate_screen()
    assert backend.enable_hidden_input()
    return backend


class _OlderConsole(FakeKernel32):
    """A console on an older Windows version, which cannot read without waiting."""

    ReadConsoleInputExW = None


class TestWindowsReadKey:
    @pytest.mark.parametrize(
        ("typed", "keys"),
        [
            pytest.param("cat", ["c", "a", "t"], id="ascii"),
            pytest.param("café", ["c", "a", "f", "é"], id="accent"),
            pytest.param("e\u0301", ["e", "\u0301"], id="combining-accent"),
            pytest.param("🪐x", ["🪐", "x"], id="surrogate-pair"),
            pytest.param(" a ", [" ", "a", " "], id="spaces"),
            pytest.param("\r", ["ENTER"], id="enter"),
            pytest.param("\x08", ["BACKSPACE"], id="backspace"),
            pytest.param("\x7f", ["BACKSPACE"], id="delete"),
            pytest.param("\x03", ["CTRL_C"], id="ctrl-c"),
            pytest.param("\x1a", ["EOF"], id="ctrl-z"),
            pytest.param("\x1b", ["CLEAR_LINE"], id="escape"),
            pytest.param("\x15", ["CLEAR_LINE"], id="ctrl-u"),
            pytest.param("\ud83ex", ["\ud83e", "x"], id="lone-high-surrogate"),
            pytest.param("\ud83e", ["\ud83e", "EOF"], id="high-surrogate-at-the-end"),
        ],
    )
    def test_reads_one_character_or_key_at_a_time(self, typed, keys):
        backend = _hidden_console(FakeKernel32(typed=typed))

        read = [backend.read_key() for _ in keys]

        assert read == keys

    def test_reads_nothing_beyond_the_key(self):
        console = FakeKernel32(typed="ca")

        _hidden_console(console).read_key()

        assert console.unread == "a"

    def test_ctrl_d_reads_as_end_of_file(self):
        backend = _hidden_console(FakeKernel32(typed="\x04"))

        assert backend.read_key() == "EOF"

    def test_redirected_input_cannot_be_read(self):
        backend = WindowsTerminalBackend(FakeKernel32(console_input=False, typed="cat"))
        backend.enable_hidden_input()

        with pytest.raises(OSError):
            backend.read_key()

    def test_repeat_count_is_honored_for_characters_spaces_and_navigation(self):
        events = [
            key_event("a"),
            key_event(" ", repeat_count=3),
            key_event("b"),
            key_event("a", repeat_count=3),
            key_event("b"),
            key_event(virtual_key=0x28, repeat_count=2),
        ]
        backend = _hidden_console(FakeKernel32(events=events))

        keys = [backend.read_key() for _ in range(11)]

        assert keys == ["a", " ", " ", " ", "b", "a", "a", "a", "b", "DOWN", "DOWN"]

    @pytest.mark.parametrize(
        ("events", "keys"),
        [
            pytest.param([key_event("é", virtual_key=VK_MENU, key_down=False)], ["é"], id="accent"),
            pytest.param(
                [
                    key_event("\ud83e", virtual_key=VK_MENU, key_down=False),
                    key_event("\ude90", virtual_key=VK_MENU, key_down=False),
                ],
                ["🪐"],
                id="surrogate-pair",
            ),
            pytest.param(
                [key_event("é", virtual_key=VK_MENU, key_down=False, repeat_count=2)], ["é", "é"], id="repeated"
            ),
        ],
    )
    def test_character_composed_with_alt_arrives_when_alt_is_released(self, events, keys):
        backend = _hidden_console(FakeKernel32(events=events))

        read = [backend.read_key() for _ in keys]

        assert read == keys
        assert backend.read_key() == "EOF"

    def test_entry_with_a_character_composed_with_alt_arrives_whole(self):
        events = [
            *(key_event(character) for character in "caf"),
            key_event(virtual_key=VK_MENU),
            key_event("é", virtual_key=VK_MENU, key_down=False),
            *(key_event(character) for character in " under stars\r"),
        ]
        console = FakeKernel32(events=events)

        with ProtectedTerminal(WindowsTerminalBackend(console)) as protected:
            entry = protected.read_hidden_line("Gravitational constant: ")

        assert entry == "café under stars"

    @pytest.mark.parametrize(
        "released",
        [
            pytest.param(key_event("x", virtual_key=0x58, key_down=False), id="letter"),
            pytest.param(key_event(virtual_key=VK_MENU, key_down=False), id="alt-alone"),
            pytest.param(key_event(virtual_key=0x28, key_down=False), id="arrow"),
        ],
    )
    def test_ordinary_key_release_is_ignored(self, released):
        backend = _hidden_console(FakeKernel32(events=[released, key_event("a")]))

        assert backend.read_key() == "a"

    def test_pending_repeats_are_discarded_on_restore(self):
        console = FakeKernel32(events=[key_event("a", repeat_count=3)])
        backend = _hidden_console(console)

        first = backend.read_key()
        backend.restore_input()
        second = backend.read_key()

        assert first == "a"
        assert second == "EOF"

    def test_lone_high_surrogate_buffered_char_is_cleared_on_protection_loss(self):
        console = FakeKernel32(typed="\ud800x")
        console.while_waiting[1] = console.turn_echo_on
        backend = WindowsTerminalBackend(console)

        with pytest.raises(ProtectionLostError), ProtectedTerminal(backend) as protected:
            protected.read_hidden_line("Constellation: ")

        assert backend.read_key() == "EOF"

    def test_delayed_surrogate_pair_joins_across_idle_polls(self):
        console = FakeKernel32(events=[key_event("\ud83e")], wait_on_empty=True)
        backend = _hidden_console(console)

        first = backend.read_key(timeout=0.05)
        second = backend.read_key(timeout=0.05)
        console._events.append(key_event("\ude90"))
        third = backend.read_key(timeout=0.05)

        assert (first, second, third) == (None, None, "🪐")

    def test_pending_high_surrogate_is_discarded_on_restore(self):
        console = FakeKernel32(events=[key_event("\ud83e")], wait_on_empty=True)
        backend = _hidden_console(console)

        pending = backend.read_key(timeout=0.05)
        backend.restore_input()
        console._events.append(key_event("x"))
        after = backend.read_key(timeout=0.05)

        assert pending is None
        assert after == "x"

    def test_wait_failed_raises_without_consuming_input(self):
        console = FakeKernel32(typed="secret", wait_fails=True)
        backend = _hidden_console(console)

        with pytest.raises(OSError):
            backend.read_key(timeout=0.05)

        assert console.unread == "secret"
        assert console.units_read == 0

    def test_wait_failed_reports_unexpected_failure_and_restores_console(self, capsys):
        console = FakeKernel32(typed="secret", wait_fails=True)

        status = main(["interpret"], terminal=lambda: WindowsTerminalBackend(console))

        captured = capsys.readouterr()
        assert status == 1
        assert captured.out == ""
        assert captured.err == "Unexpected failure. The observatory stopped.\n"
        assert console.shows_original_buffer
        assert console.input_mode == DEFAULT_INPUT_MODE
        assert console.unread == ""

    @pytest.mark.parametrize("console_type", [FakeKernel32, _OlderConsole], ids=["without-waiting", "older"])
    def test_failed_read_reports_unexpected_failure_and_restores_console(self, capsys, console_type):
        console = console_type(typed="secret", reads_input=False)

        status = main(["interpret"], terminal=lambda: WindowsTerminalBackend(console))

        captured = capsys.readouterr()
        assert status == 1
        assert captured.out == ""
        assert captured.err == "Unexpected failure. The observatory stopped.\n"
        assert console.shows_original_buffer
        assert console.input_mode == DEFAULT_INPUT_MODE
        assert console.unread == ""

    def test_read_key_timeout_skips_non_key_events_and_returns_none(self):
        events = [ConsoleEvent(event_type=FOCUS_EVENT), key_event(virtual_key=0x28, key_down=False)]
        backend = _hidden_console(FakeKernel32(events=events, wait_on_empty=True))

        assert backend.read_key(timeout=0.05) is None

    @pytest.mark.parametrize(
        ("lose", "message"),
        [
            pytest.param(FakeKernel32.turn_echo_on, HIDDEN_INPUT_LOST_MESSAGE, id="echo-on"),
            pytest.param(FakeKernel32.show_original_buffer, ALTERNATE_SCREEN_LOST_MESSAGE, id="original-buffer"),
        ],
    )
    def test_idle_loss_stops_without_waiting_for_a_key(self, lose, message):
        console = FakeKernel32()
        console.while_waiting[0] = lambda: lose(console)

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(WindowsTerminalBackend(console)) as term:
            term.read_hidden_line("Gravitational constant: ")

        assert str(raised.value) == message
        assert console.units_read == 0
        assert console.shows_original_buffer
        assert console.input_mode == DEFAULT_INPUT_MODE

    def test_input_taken_by_another_program_before_the_read_never_delays_noticing_the_loss(self):
        class _InputTakenOnceReady(FakeKernel32):
            def WaitForSingleObject(self, handle: int, milliseconds: int) -> int:
                ready = super().WaitForSingleObject(handle, milliseconds)
                if self._events:
                    self._events.clear()
                    self.turn_echo_on()
                return ready

        console = _InputTakenOnceReady(typed="x", wait_on_empty=True)

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(WindowsTerminalBackend(console)) as term:
            term.read_hidden_line("Gravitational constant: ")

        assert str(raised.value) == HIDDEN_INPUT_LOST_MESSAGE
        assert console.units_read == 0
        assert console.input_mode == DEFAULT_INPUT_MODE

    def test_reading_without_a_timeout_waits_instead_of_polling(self):
        class _KeyArrivesDuringTheRead(FakeKernel32):
            def ReadConsoleInputExW(self, handle: int, buffer, length: int, events_read, flags: int) -> int:
                raise AssertionError("The read returned at once, so an idle console would be polled without a pause.")

        console = _KeyArrivesDuringTheRead(wait_on_empty=True)
        console.while_waiting[0] = lambda: console._events.append(key_event("a"))
        backend = _hidden_console(console)

        assert backend.read_key() == "a"

    def test_older_console_that_cannot_read_without_waiting_still_reads_keys(self):
        backend = _hidden_console(_OlderConsole(typed="a"))

        assert backend.read_key(timeout=0.05) == "a"

    def test_input_mode_the_console_first_refuses_to_restore_is_restored_on_leaving(self):
        class _RefusesFirstRestoration(FakeKernel32):
            def SetConsoleMode(self, handle: int, mode: int) -> int:
                self.restores_input_mode = self.set_mode_calls.count(DEFAULT_INPUT_MODE) > 0
                return super().SetConsoleMode(handle, mode)

        console = _RefusesFirstRestoration(disables_echo=False)

        with pytest.raises(HiddenInputRequiredError), ProtectedTerminal(WindowsTerminalBackend(console)):
            pass

        assert console.set_mode_calls.count(DEFAULT_INPUT_MODE) == 2
        assert console.input_mode == DEFAULT_INPUT_MODE
        assert console.shows_original_buffer

    def test_shell_input_survives_when_hiding_and_its_first_restoration_are_refused(self):
        console = FakeKernel32(typed="ls\r", sets_input_mode=False)
        backend = WindowsTerminalBackend(console)
        confirmed = backend.enable_hidden_input()
        console.sets_input_mode = True
        console.input_mode &= ~ENABLE_LINE_INPUT

        backend.restore_input()

        assert not confirmed
        assert console.input_mode == DEFAULT_INPUT_MODE
        assert console.unread == "ls\r"

    def test_failed_flush_still_restores_input_mode_and_raises(self):
        console = FakeKernel32(flushes_input=False)
        backend = _hidden_console(console)

        with pytest.raises(OSError):
            backend.restore_input()

        assert console.flush_attempts == 1
        assert console.input_mode == DEFAULT_INPUT_MODE

    def test_failed_set_mode_still_flushes_input_and_raises(self):
        console = FakeKernel32(typed="secret", restores_input_mode=False)
        backend = _hidden_console(console)

        with pytest.raises(OSError):
            backend.restore_input()

        assert console.flush_attempts == 1
        assert console.unread == ""

    def test_failed_close_handle_still_restores_active_buffer_and_raises(self):
        console = FakeKernel32()
        backend = _hidden_console(console)
        console.closes_handles = False
        alternate = console.active

        with pytest.raises(OSError):
            backend.leave_alternate_screen()

        assert console.shows_original_buffer
        assert alternate in console.close_attempts

    def test_alternate_buffer_the_console_first_refuses_to_close_is_closed_on_leaving(self):
        class _RefusesFirstClosing(FakeKernel32):
            def CloseHandle(self, handle: int) -> int:
                self.closes_handles = handle not in self.buffers or handle in self.close_attempts
                return super().CloseHandle(handle)

        console = _RefusesFirstClosing()

        with pytest.raises(OSError), ProtectedTerminal(WindowsTerminalBackend(console)):
            alternate = console.active

        assert console.close_attempts.count(alternate) == 2
        assert console.open_handles == set()
        assert console.shows_original_buffer

    def test_failed_restore_active_buffer_still_closes_handle_and_raises(self):
        console = FakeKernel32(restores_active_buffer=False)
        backend = _hidden_console(console)
        alternate = console.active

        with pytest.raises(OSError):
            backend.leave_alternate_screen()

        assert alternate in console.closed
        assert console.open_handles == set()


class TestWindowsConsoleDuringTheObservation:
    def test_shown_alternate_buffer_is_confirmed_again(self):
        console = FakeKernel32()
        backend = _hidden_console(console)

        confirmed = backend.confirm_alternate_screen()

        assert confirmed
        assert console.open_handles == {console.active}

    @pytest.mark.parametrize("original_cursor", [(0, 0), (1, 0), (4, 2)])
    def test_original_buffer_shown_again_is_not_confirmed(self, original_cursor):
        console = FakeKernel32(original_cursor=original_cursor)
        backend = _hidden_console(console)
        console.show_original_buffer()

        confirmed = backend.confirm_alternate_screen()

        assert not confirmed

    @pytest.mark.parametrize("original_cursor", [(0, 0), (1, 0), (4, 2)])
    def test_another_programs_buffer_is_not_confirmed(self, original_cursor):
        console = FakeKernel32(original_cursor=original_cursor)
        backend = _hidden_console(console)
        console.show_another_buffer()

        confirmed = backend.confirm_alternate_screen()

        assert not confirmed

    def test_console_that_no_longer_describes_the_buffer_is_not_confirmed(self):
        console = FakeKernel32()
        backend = _hidden_console(console)
        console.describes_buffers = False

        confirmed = backend.confirm_alternate_screen()

        assert not confirmed

    def test_cursor_stays_where_the_observation_left_it(self):
        console = FakeKernel32()
        backend = _hidden_console(console)
        console.buffers[console.active].cursor = (7, 3)

        backend.confirm_alternate_screen()

        assert console.shown_buffer.cursor == (7, 3)

    def test_cursor_that_cannot_return_is_not_confirmed(self):
        class _KeepsTheCursorFromReturning(FakeKernel32):
            def SetConsoleCursorPosition(self, handle: int, position) -> int:
                self.positions_cursor = (position.X, position.Y) != (7, 3)
                return super().SetConsoleCursorPosition(handle, position)

        console = _KeepsTheCursorFromReturning()
        backend = _hidden_console(console)
        console.buffers[console.active].cursor = (7, 3)

        confirmed = backend.confirm_alternate_screen()

        assert not confirmed

    def test_nothing_is_confirmed_without_a_switch(self):
        assert not WindowsTerminalBackend(FakeKernel32()).confirm_alternate_screen()

    def test_nothing_is_confirmed_after_leaving(self):
        console = FakeKernel32()
        backend = _hidden_console(console)
        backend.leave_alternate_screen()

        confirmed = backend.confirm_alternate_screen()

        assert not confirmed

    def test_hidden_input_is_confirmed_again(self):
        assert _hidden_console(FakeKernel32()).confirm_hidden_input()

    def test_echo_turned_back_on_is_not_confirmed(self):
        console = FakeKernel32()
        backend = _hidden_console(console)
        console.turn_echo_on()

        confirmed = backend.confirm_hidden_input()

        assert not confirmed

    def test_unreadable_input_mode_is_not_confirmed(self):
        console = FakeKernel32()
        backend = _hidden_console(console)
        console.reads_input_mode = False

        confirmed = backend.confirm_hidden_input()

        assert not confirmed

    def test_redirected_input_is_not_confirmed(self):
        backend = WindowsTerminalBackend(FakeKernel32(console_input=False))
        backend.enable_hidden_input()

        assert not backend.confirm_hidden_input()


class TestWindowsWrite:
    def test_text_appears_in_the_alternate_buffer_only(self):
        console = FakeKernel32()
        backend = _hidden_console(console)

        backend.write('Epoch 2026    "café 🪐"\n')

        assert console.shown_buffer.text == 'Epoch 2026    "café 🪐"\n'
        assert console.original_buffer.text == ""

    def test_text_written_in_pieces_arrives_whole(self):
        console = FakeKernel32(write_limit=3)
        backend = _hidden_console(console)

        backend.write("Observation results 🪐 café\n")

        assert console.shown_buffer.text == "Observation results 🪐 café\n"

    @pytest.mark.parametrize(
        ("lose", "message"),
        [
            pytest.param(FakeKernel32.show_original_buffer, ALTERNATE_SCREEN_LOST_MESSAGE, id="alternate-screen"),
            pytest.param(FakeKernel32.turn_echo_on, HIDDEN_INPUT_LOST_MESSAGE, id="hidden-input"),
        ],
    )
    def test_protection_lost_during_a_partial_write_stops_before_the_rest(self, lose, message):
        class _LosesProtectionOnWriting(FakeKernel32):
            def WriteConsoleW(self, handle: int, text: str, count: int, written, reserved) -> int:
                shown = super().WriteConsoleW(handle, text, count, written, reserved)
                lose(self)
                return shown

        heading = "Observation results\n\n"
        console = _LosesProtectionOnWriting(write_limit=len(heading))

        with (
            pytest.raises(ProtectionLostError) as raised,
            ProtectedTerminal(WindowsTerminalBackend(console)) as protected,
        ):
            protected.show_scrollable_results("Observation results", ['Epoch 2026    "cat"'])

        assert str(raised.value) == message
        assert [buffer.transcript for buffer in console.created_buffers] == [heading]
        assert console.original_buffer.transcript == ""

    @pytest.mark.parametrize("console", [FakeKernel32(writes_console=False), FakeKernel32(write_limit=0)])
    def test_refused_write_stops_the_observation(self, console):
        backend = _hidden_console(console)

        with pytest.raises(OSError):
            backend.write("Phase 24")

    def test_refused_clearing_stops_the_observation(self):
        backend = _hidden_console(FakeKernel32(writes_console=False))

        with pytest.raises(OSError):
            backend.clear_screen()

    def test_writing_without_the_alternate_buffer_is_refused(self):
        console = FakeKernel32()
        backend = WindowsTerminalBackend(console)

        with pytest.raises(RuntimeError):
            backend.write("Phase 24")

        assert console.original_buffer.text == ""

    def test_clearing_erases_the_alternate_buffer(self):
        console = FakeKernel32()
        backend = _hidden_console(console)
        backend.write("Gravitational constant: ")

        backend.clear_screen()
        cursor_after_clear = console.shown_buffer.cursor
        backend.write("Observation results")

        assert cursor_after_clear == (0, 0)
        assert console.shown_buffer.text == "Observation results"
        assert console.shown_buffer.cursor == (len("Observation results"), 0)

    def test_screen_buffer_transcript_preserves_text_written_before_clear(self):
        console = FakeKernel32()
        backend = _hidden_console(console)

        backend.write("before")
        backend.clear_screen()
        backend.write("after")

        assert console.shown_buffer.text == "after"
        assert console.shown_buffer.transcript == "beforeafter"

    def test_clearing_without_the_alternate_buffer_is_refused(self):
        console = FakeKernel32()

        with pytest.raises(RuntimeError):
            WindowsTerminalBackend(console).clear_screen()

    def test_terminal_size_is_the_visible_window(self):
        backend = _hidden_console(FakeKernel32(window=(100, 30)))

        size = backend.terminal_size()

        assert size == (100, 30)

    def test_terminal_size_without_a_console_is_conventional(self):
        size = WindowsTerminalBackend(FakeKernel32(console_output=False)).terminal_size()

        assert size == (80, 24)


@pytest.mark.skipif(sys.platform == "win32", reason="Linux and macOS terminals only")
def test_this_system_uses_the_posix_terminal():
    assert isinstance(system_terminal(), PosixTerminalBackend)
