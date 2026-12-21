"""Observation commands start only once the terminal confirms hidden input, separately from the alternate screen."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable

import pytest

from parade.cli import main
from parade.terminal import PosixTerminalBackend, ProtectedTerminal, TerminalBackend, WindowsTerminalBackend
from tests.fake_kernel32 import DEFAULT_INPUT_MODE, ENABLE_ECHO_INPUT, FakeKernel32
from tests.test_cli import (
    ALTERNATE_SCREEN_REQUIRED,
    COMMANDS,
    FIRST_PROMPT,
    HELP_INVOCATIONS,
    HIDDEN_INPUT_REQUIRED,
    OBSERVATION_CANCELLED,
    OPENING,
)

if sys.platform != "win32":
    from tests.faulty_termios import FaultyTermios
    from tests.pty_harness import (
        ENTER,
        LEAVE,
        QUERY,
        TerminalDevice,
        TerminalSession,
        VirtualTerminal,
        assert_protected_requests,
        run_in_terminal,
        termios,
    )
    from tests.test_alternate_screen import _installed_parade_print, _parade

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

SHELL = "observer@fictional-observatory:~$ "
ENTRY = "fictional-sentinel-phrase-42"
QUICK_REPLY = 0.2
FAULTS = ["refused", "ignored", "unreadable", "unconfirmed"]
CONSOLE_LIMITATIONS = ["console_input", "reads_input_mode", "sets_input_mode", "disables_echo", "reports_hidden_input"]


def _posix_terminal(device: TerminalDevice) -> PosixTerminalBackend:
    return PosixTerminalBackend(device.fd, device.fd, reply_timeout=QUICK_REPLY)


def _observe_on(backend: TerminalBackend) -> Callable[[], TerminalBackend]:
    return lambda: backend


def _once_confirmed(terminal: VirtualTerminal) -> Callable[[], bool]:
    """Report True once the terminal has answered the alternate screen query."""
    return lambda: QUERY in terminal.alternate_screen_requests


def _observer_types_once_confirmed(terminal: VirtualTerminal, device: TerminalDevice) -> Callable[[], bool]:
    """Like ``_once_confirmed``, with the observer typing an entry as soon as the alternate screen is up."""
    typed = False

    def confirmed() -> bool:
        nonlocal typed
        if QUERY not in terminal.alternate_screen_requests:
            return False
        if not typed:
            typed = True
            device.type(f"{ENTRY}\r")
        return True

    return confirmed


@posix_only
class TestPosixTerminal:
    @pytest.mark.parametrize("fault", FAULTS)
    @pytest.mark.parametrize("command", COMMANDS)
    def test_alternate_screen_without_hidden_input_stops_before_any_prompt(self, capsys, command, fault):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        with TerminalDevice(terminal) as device:
            before = termios.tcgetattr(device.fd)
            with FaultyTermios(fault, armed=_once_confirmed(terminal)):
                status = main([command], terminal=_observe_on(_posix_terminal(device)))
            after = termios.tcgetattr(device.fd)

        assert status != 0
        assert capsys.readouterr().err == HIDDEN_INPUT_REQUIRED
        assert terminal.alternate_screen_requests == [ENTER, QUERY, LEAVE]
        assert not terminal.on_alternate_screen
        assert terminal.alternate_screen == ""
        assert terminal.normal_screen == SHELL
        assert after == before

    @pytest.mark.parametrize("fault", FAULTS)
    @pytest.mark.parametrize("command", COMMANDS)
    def test_refused_session_leaves_typed_entries_unread(self, command, fault):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        with TerminalDevice(terminal) as device:
            with FaultyTermios(fault, armed=_observer_types_once_confirmed(terminal, device)):
                main([command], terminal=_observe_on(_posix_terminal(device)))
            unread = device.read_input()

        assert unread == f"{ENTRY}\n".encode()

    @pytest.mark.parametrize("command", COMMANDS)
    def test_missing_protections_report_the_alternate_screen(self, capsys, command):
        terminal = VirtualTerminal("ignored", normal_screen=SHELL)

        with TerminalDevice(terminal) as device:
            before = termios.tcgetattr(device.fd)
            with FaultyTermios("refused", armed=_once_confirmed(terminal)):
                status = main([command], terminal=_observe_on(_posix_terminal(device)))
            after = termios.tcgetattr(device.fd)

        assert status != 0
        assert capsys.readouterr().err == ALTERNATE_SCREEN_REQUIRED
        assert terminal.alternate_screen_requests == [ENTER, QUERY, LEAVE]
        assert after == before

    @pytest.mark.parametrize("command", COMMANDS)
    def test_confirmed_protections_start_the_session_and_restore_the_terminal(self, capsys, command):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        with TerminalDevice(terminal) as device:
            before = termios.tcgetattr(device.fd)
            device.type_when_shown(FIRST_PROMPT, "\x04")
            status = main([command], terminal=_observe_on(_posix_terminal(device)))
            after = termios.tcgetattr(device.fd)

        assert status == 130
        assert capsys.readouterr().err == OBSERVATION_CANCELLED
        # Each text shown confirms the alternate screen again: the reminder, if any, and the first prompt.
        rechecks = [QUERY for shown in (OPENING[command], FIRST_PROMPT) if shown]
        assert_protected_requests(terminal.alternate_screen_requests, min_rechecks=len(rechecks))
        assert terminal.alternate_screen == OPENING[command] + FIRST_PROMPT
        assert terminal.normal_screen == SHELL
        assert not terminal.on_alternate_screen
        assert after == before

    def test_observation_runs_with_echo_off(self):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_posix_terminal(device)):
            echo = termios.tcgetattr(device.fd)[3] & termios.ECHO
            device.type(f"{ENTRY}\r")
            typed = device.read_input()

        assert echo == 0
        assert typed == f"{ENTRY}\n".encode()
        assert ENTRY not in terminal.alternate_screen + terminal.normal_screen

    def test_leaving_the_observation_turns_echo_back_on(self):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        with TerminalDevice(terminal) as device:
            before = termios.tcgetattr(device.fd)
            with ProtectedTerminal(_posix_terminal(device)):
                pass
            after = termios.tcgetattr(device.fd)

        assert after == before
        assert after[3] & termios.ECHO


class TestWindowsConsole:
    @pytest.mark.parametrize("limitation", CONSOLE_LIMITATIONS)
    @pytest.mark.parametrize("command", COMMANDS)
    def test_alternate_screen_without_hidden_input_stops_before_any_prompt(self, capsys, command, limitation):
        console = FakeKernel32(**{limitation: False})

        status = main([command], terminal=_observe_on(WindowsTerminalBackend(console)))

        assert status != 0
        assert capsys.readouterr().err == HIDDEN_INPUT_REQUIRED
        assert console.shows_original_buffer
        assert console.open_handles == set()
        assert console.input_mode == DEFAULT_INPUT_MODE

    @pytest.mark.parametrize("command", COMMANDS)
    def test_missing_protections_report_the_alternate_screen(self, capsys, command):
        console = FakeKernel32(shows_activated_buffer=False, disables_echo=False)

        status = main([command], terminal=_observe_on(WindowsTerminalBackend(console)))

        assert status != 0
        assert capsys.readouterr().err == ALTERNATE_SCREEN_REQUIRED
        assert console.shows_original_buffer
        assert console.input_mode == DEFAULT_INPUT_MODE

    @pytest.mark.parametrize("command", COMMANDS)
    def test_confirmed_protections_start_the_session_and_restore_the_console(self, capsys, command):
        console = FakeKernel32()

        status = main([command], terminal=_observe_on(WindowsTerminalBackend(console)))

        assert status == 130
        assert capsys.readouterr().err == OBSERVATION_CANCELLED
        assert [buffer.text for buffer in console.created_buffers] == [OPENING[command] + FIRST_PROMPT]
        assert console.original_buffer.text == ""
        assert console.shows_original_buffer
        assert console.open_handles == set()
        assert console.input_mode == DEFAULT_INPUT_MODE

    def test_observation_runs_with_echo_off(self):
        console = FakeKernel32()

        with ProtectedTerminal(WindowsTerminalBackend(console)):
            echo = console.input_mode & ENABLE_ECHO_INPUT

        assert echo == 0


@posix_only
class TestEntryPoint:
    @pytest.mark.parametrize("command", COMMANDS)
    def test_session_turns_echo_and_line_buffering_back_on_before_exiting(self, tmp_path, command):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        with TerminalSession(_parade(command), terminal, cwd=tmp_path) as session:
            session.wait_for(lambda shown: shown.alternate_screen.endswith(FIRST_PROMPT))
            during = session.input_settings()
            session.type("\x03")
            session.wait()
            after = session.input_settings()

        assert not during[3] & (termios.ECHO | termios.ICANON)
        assert after[3] & termios.ECHO
        assert after[3] & termios.ICANON

    @pytest.mark.parametrize("command", COMMANDS)
    def test_entries_in_a_redirected_file_stay_unread(self, tmp_path, command):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = tmp_path / "entries.txt"
        entries.write_text(f"{ENTRY}\n")

        with entries.open("rb") as stdin:
            status = run_in_terminal(_parade(command), terminal, cwd=tmp_path, stdin=stdin)
            offset = os.lseek(stdin.fileno(), 0, os.SEEK_CUR)

        assert status != 0
        assert offset == 0
        assert ENTRY not in terminal.normal_screen


@posix_only
class TestExemptions:
    @pytest.mark.parametrize("arguments", HELP_INVOCATIONS)
    def test_help_needs_no_hidden_input(self, tmp_path, arguments):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        status = run_in_terminal(_parade(*arguments), terminal, cwd=tmp_path, stdin=f"{ENTRY}\n".encode())

        assert status == 0
        assert terminal.alternate_screen_requests == []
        assert terminal.normal_screen.startswith(SHELL + "usage: parade")

    def test_blank_printing_needs_no_hidden_input(self, tmp_path):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        output = tmp_path / "ephemeris.pdf"
        arguments = ["--start", "2026", "--years", "1", "--output", str(output)]

        status = run_in_terminal(
            [_installed_parade_print(), *arguments], terminal, cwd=tmp_path, stdin=f"{ENTRY}\n".encode()
        )

        assert status == 0
        assert terminal.alternate_screen_requests == []
        assert output.read_bytes().startswith(b"%PDF")
