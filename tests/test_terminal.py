"""Keeping an observation on a confirmed alternate screen."""

from __future__ import annotations

import sys

import pytest

from parade.errors import AlternateScreenRequiredError
from parade.terminal import PosixTerminalBackend, ProtectedTerminal, WindowsTerminalBackend, system_terminal
from tests.fake_kernel32 import FakeKernel32
from tests.fake_terminal import FakeTerminalBackend

ALTERNATE_SCREEN_REQUIRED = "Alternate screen required. Run this command in a terminal that supports it."


class _ObservationFailed(Exception):
    pass


class TestProtectedTerminal:
    def test_observation_runs_on_the_confirmed_alternate_screen(self):
        backend = FakeTerminalBackend(confirms=True)

        with ProtectedTerminal(backend):
            observed_on_alternate_screen = backend.on_alternate_screen

        assert observed_on_alternate_screen
        assert backend.requests == ["enter", "leave"]
        assert not backend.on_alternate_screen

    def test_unconfirmed_alternate_screen_stops_before_the_observation(self):
        backend = FakeTerminalBackend(confirms=False)
        observations: list[str] = []

        with pytest.raises(AlternateScreenRequiredError) as raised, ProtectedTerminal(backend):
            observations.append("prompt")

        assert observations == []
        assert str(raised.value) == ALTERNATE_SCREEN_REQUIRED
        assert backend.requests == ["enter", "leave"]

    def test_failed_switch_restores_the_screen_and_propagates(self):
        backend = FakeTerminalBackend(failure=KeyboardInterrupt())

        with pytest.raises(KeyboardInterrupt), ProtectedTerminal(backend):
            pass

        assert backend.requests == ["enter", "leave"]

    def test_failed_observation_leaves_the_alternate_screen(self):
        backend = FakeTerminalBackend(confirms=True)

        with pytest.raises(_ObservationFailed), ProtectedTerminal(backend):
            raise _ObservationFailed

        assert backend.requests == ["enter", "leave"]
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


@pytest.mark.skipif(sys.platform == "win32", reason="Linux and macOS terminals only")
def test_this_system_uses_the_posix_terminal():
    assert isinstance(system_terminal(), PosixTerminalBackend)
