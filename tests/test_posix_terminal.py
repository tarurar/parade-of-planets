"""Confirming the alternate screen and hidden input on Linux and macOS terminals."""

from __future__ import annotations

import os
import select
import threading
import time

import pytest

from parade.terminal import PosixTerminalBackend
from tests.faulty_termios import FaultyTermios
from tests.pty_harness import ENTER, LEAVE, QUERY, TerminalDevice, VirtualTerminal, pty, termios

QUICK_REPLY = 0.2
PROMPT = "fictional prompt$ "
ENTRY = "fictional-sentinel-phrase-42"
FAULTS = ["refused", "ignored", "unreadable", "unconfirmed"]


def _backend(device: TerminalDevice) -> PosixTerminalBackend:
    return PosixTerminalBackend(device.fd, device.fd, reply_timeout=QUICK_REPLY)


def _unread(fd: int) -> bytes:
    readable, _, _ = select.select([fd], [], [], 0.1)
    return os.read(fd, 4096) if readable else b""


class TestConfirmedSwitch:
    def test_confirmed_switch_shows_the_alternate_screen(self):
        terminal = VirtualTerminal("supported", normal_screen="fictional prompt$ ")

        with TerminalDevice(terminal) as device:
            confirmed = _backend(device).enter_alternate_screen()
            shown = terminal.on_alternate_screen

        assert confirmed
        assert shown
        assert terminal.alternate_screen_requests == [ENTER, QUERY]

    def test_leaving_restores_the_previous_screen(self):
        terminal = VirtualTerminal("supported", normal_screen="fictional prompt$ ")

        with TerminalDevice(terminal) as device:
            backend = _backend(device)
            backend.enter_alternate_screen()
            backend.leave_alternate_screen()

        assert not terminal.on_alternate_screen
        assert terminal.alternate_screen_requests == [ENTER, QUERY, LEAVE]
        assert terminal.normal_screen == "fictional prompt$ "

    def test_terminal_reply_is_not_echoed_onto_the_screen(self):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            _backend(device).enter_alternate_screen()

        assert terminal.alternate_screen == ""
        assert terminal.normal_screen == ""

    @pytest.mark.parametrize("mode", ["supported", "silent"])
    def test_input_settings_are_restored_after_the_query(self, mode):
        with TerminalDevice(VirtualTerminal(mode)) as device:
            before = termios.tcgetattr(device.fd)

            _backend(device).enter_alternate_screen()

            assert termios.tcgetattr(device.fd) == before

    def test_permanently_set_mode_counts_as_confirmed(self):
        terminal = VirtualTerminal("supported", report=b"\x1b[?1049;3$y")

        with TerminalDevice(terminal) as device:
            confirmed = _backend(device).enter_alternate_screen()

        assert confirmed

    def test_reply_split_across_reads_is_assembled(self):
        controller, device = pty.openpty()
        responder = threading.Thread(target=_answer_in_pieces, args=(controller, [b"\x1b[?10", b"49;1$y"]))
        responder.start()

        confirmed = PosixTerminalBackend(device, device, reply_timeout=1.0).enter_alternate_screen()

        responder.join()
        os.close(device)
        os.close(controller)
        assert confirmed


def _answer_in_pieces(controller: int, pieces: list[bytes]) -> None:
    received = b""
    while b"$p" not in received:
        received += os.read(controller, 1024)
    for piece in pieces:
        os.write(controller, piece)
        time.sleep(0.05)


class TestUnconfirmedSwitch:
    @pytest.mark.parametrize("mode", ["ignored", "unrecognized", "silent"])
    def test_switch_is_not_confirmed(self, mode):
        terminal = VirtualTerminal(mode)

        with TerminalDevice(terminal) as device:
            confirmed = _backend(device).enter_alternate_screen()

        assert not confirmed
        assert terminal.alternate_screen_requests == [ENTER, QUERY]

    @pytest.mark.parametrize(
        "report",
        [
            pytest.param(b"\x1b[?1049;4$y", id="permanently-reset"),
            pytest.param(b"\x1b[?1049;x$y", id="malformed"),
            pytest.param(b"\x1b[?1047;1$y", id="another-mode"),
        ],
    )
    def test_report_without_an_active_alternate_screen_is_refused(self, report):
        terminal = VirtualTerminal("supported", report=report)

        with TerminalDevice(terminal) as device:
            confirmed = _backend(device).enter_alternate_screen()

        assert not confirmed

    def test_silent_terminal_gives_up_after_the_reply_timeout(self):
        with TerminalDevice(VirtualTerminal("silent")) as device:
            started = time.monotonic()

            _backend(device).enter_alternate_screen()

            elapsed = time.monotonic() - started
        assert QUICK_REPLY <= elapsed < QUICK_REPLY + 5

    def test_leaving_after_an_unanswered_switch_restores_the_previous_screen(self):
        terminal = VirtualTerminal("silent", normal_screen="fictional prompt$ ")

        with TerminalDevice(terminal) as device:
            backend = _backend(device)
            backend.enter_alternate_screen()
            backend.leave_alternate_screen()

        assert not terminal.on_alternate_screen
        assert terminal.alternate_screen_requests == [ENTER, QUERY, LEAVE]


class TestNonInteractiveStreams:
    def test_redirected_streams_are_refused_without_output(self):
        input_read, input_write = os.pipe()
        output_read, output_write = os.pipe()
        backend = PosixTerminalBackend(input_read, output_write, reply_timeout=QUICK_REPLY)

        confirmed = backend.enter_alternate_screen()
        backend.leave_alternate_screen()

        written = _unread(output_read)
        for fd in (input_read, input_write, output_read, output_write):
            os.close(fd)
        assert not confirmed
        assert written == b""

    def test_redirected_output_is_refused_without_touching_the_terminal(self):
        terminal = VirtualTerminal("supported")
        output_read, output_write = os.pipe()

        with TerminalDevice(terminal) as device:
            backend = PosixTerminalBackend(device.fd, output_write, reply_timeout=QUICK_REPLY)
            confirmed = backend.enter_alternate_screen()
            backend.leave_alternate_screen()

        written = _unread(output_read)
        os.close(output_read)
        os.close(output_write)
        assert not confirmed
        assert written == b""
        assert terminal.alternate_screen_requests == []

    def test_redirected_input_is_refused_without_touching_the_terminal(self):
        terminal = VirtualTerminal("supported")
        input_read, input_write = os.pipe()

        with TerminalDevice(terminal) as device:
            backend = PosixTerminalBackend(input_read, device.fd, reply_timeout=QUICK_REPLY)
            confirmed = backend.enter_alternate_screen()
            backend.leave_alternate_screen()

        os.close(input_read)
        os.close(input_write)
        assert not confirmed
        assert terminal.alternate_screen_requests == []


def _echo_flags(fd: int) -> int:
    return termios.tcgetattr(fd)[3] & (termios.ECHO | termios.ECHONL)


def _echo_newlines(fd: int) -> None:
    settings = termios.tcgetattr(fd)
    settings[3] |= termios.ECHONL
    termios.tcsetattr(fd, termios.TCSANOW, settings)


class TestConfirmedHiddenInput:
    def test_confirmed_hidden_input_turns_echo_off(self):
        with TerminalDevice(VirtualTerminal()) as device:
            confirmed = _backend(device).enable_hidden_input()
            echo = _echo_flags(device.fd)

        assert confirmed
        assert echo == 0

    def test_typing_stays_off_the_screen(self):
        terminal = VirtualTerminal(normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            _backend(device).enable_hidden_input()
            device.type(f"{ENTRY}\r")
            typed = device.read_input()

        assert typed == f"{ENTRY}\n".encode()
        assert terminal.normal_screen == PROMPT

    def test_newlines_stay_off_the_screen_when_the_terminal_echoes_them(self):
        terminal = VirtualTerminal(normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            _echo_newlines(device.fd)
            _backend(device).enable_hidden_input()
            device.type(f"{ENTRY}\r")
            device.read_input()

        assert terminal.normal_screen == PROMPT

    def test_hidden_input_holds_after_confirming_the_alternate_screen(self):
        with TerminalDevice(VirtualTerminal("supported")) as device:
            backend = _backend(device)
            backend.enter_alternate_screen()
            confirmed = backend.enable_hidden_input()
            echo = _echo_flags(device.fd)

        assert confirmed
        assert echo == 0

    def test_hidden_input_does_not_depend_on_the_alternate_screen(self):
        with TerminalDevice(VirtualTerminal("ignored")) as device:
            backend = _backend(device)
            backend.enter_alternate_screen()
            confirmed = backend.enable_hidden_input()

        assert confirmed

    def test_restoring_brings_back_the_original_settings(self):
        with TerminalDevice(VirtualTerminal()) as device:
            before = termios.tcgetattr(device.fd)
            backend = _backend(device)
            backend.enable_hidden_input()
            backend.restore_input()
            after = termios.tcgetattr(device.fd)

        assert after == before

    def test_restoring_without_hiding_changes_nothing(self):
        with TerminalDevice(VirtualTerminal()) as device:
            before = termios.tcgetattr(device.fd)
            _backend(device).restore_input()
            after = termios.tcgetattr(device.fd)

        assert after == before


class TestUnavailableHiddenInput:
    @pytest.mark.parametrize("fault", FAULTS)
    def test_terminal_that_cannot_hide_input_is_refused_and_left_as_it_was(self, fault):
        with TerminalDevice(VirtualTerminal()) as device:
            before = termios.tcgetattr(device.fd)
            with FaultyTermios(fault):
                confirmed = _backend(device).enable_hidden_input()
            after = termios.tcgetattr(device.fd)

        assert not confirmed
        assert after == before

    def test_terminal_that_keeps_echoing_newlines_is_refused(self):
        with TerminalDevice(VirtualTerminal()) as device:
            _echo_newlines(device.fd)
            before = termios.tcgetattr(device.fd)
            with FaultyTermios("ignored", flag=termios.ECHONL):
                confirmed = _backend(device).enable_hidden_input()
            after = termios.tcgetattr(device.fd)

        assert not confirmed
        assert after == before

    def test_redirected_input_is_refused_without_reading_it(self):
        terminal = VirtualTerminal(normal_screen=PROMPT)
        input_read, input_write = os.pipe()
        os.write(input_write, f"{ENTRY}\n".encode())

        with TerminalDevice(terminal) as device:
            confirmed = PosixTerminalBackend(input_read, device.fd, reply_timeout=QUICK_REPLY).enable_hidden_input()

        unread = _unread(input_read)
        os.close(input_read)
        os.close(input_write)
        assert not confirmed
        assert unread == f"{ENTRY}\n".encode()
        assert terminal.normal_screen == PROMPT

    def test_input_from_a_file_is_refused_without_reading_it(self, tmp_path):
        terminal = VirtualTerminal(normal_screen=PROMPT)
        entries = tmp_path / "entries.txt"
        entries.write_text(f"{ENTRY}\n")

        with entries.open("rb") as stdin, TerminalDevice(terminal) as device:
            backend = PosixTerminalBackend(stdin.fileno(), device.fd, reply_timeout=QUICK_REPLY)
            confirmed = backend.enable_hidden_input()
            offset = os.lseek(stdin.fileno(), 0, os.SEEK_CUR)

        assert not confirmed
        assert offset == 0
        assert terminal.normal_screen == PROMPT
