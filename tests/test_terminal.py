"""Keeping an observation on a confirmed alternate screen."""

from __future__ import annotations

import sys

import pytest

from parade.errors import AlternateScreenRequiredError, HiddenInputRequiredError
from parade.terminal import PosixTerminalBackend, ProtectedTerminal, WindowsTerminalBackend, system_terminal
from tests.fake_kernel32 import DEFAULT_INPUT_MODE, FakeKernel32
from tests.fake_terminal import FakeTerminalBackend

ALTERNATE_SCREEN_REQUIRED = "Alternate screen required. Run this command in a terminal that supports it."
HIDDEN_INPUT_REQUIRED = "Hidden input required. Run this command in a terminal that can hide input."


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
    def test_confirmed_hidden_input_turns_only_echo_off(self):
        console = FakeKernel32()

        confirmed = WindowsTerminalBackend(console).enable_hidden_input()

        assert confirmed
        assert console.input_mode == 0x01F3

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


@pytest.mark.skipif(sys.platform == "win32", reason="Linux and macOS terminals only")
def test_this_system_uses_the_posix_terminal():
    assert isinstance(system_terminal(), PosixTerminalBackend)
