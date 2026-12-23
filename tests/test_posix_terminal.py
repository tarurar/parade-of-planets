"""Confirming the alternate screen and hidden input on Linux and macOS terminals."""

from __future__ import annotations

import contextlib
import os
import select
import signal
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from parade import terminal as terminal_module
from parade.errors import HiddenInputRequiredError, InvalidTerminalInputError, ProtectionLostError
from parade.terminal import PosixTerminalBackend, ProtectedTerminal
from tests.faulty_termios import FaultyTermios
from tests.pty_harness import (
    ENTER,
    LEAVE,
    QUERY,
    TerminalDevice,
    TerminalSession,
    VirtualTerminal,
    fcntl,
    input_settings,
    pty,
    termios,
)

QUICK_REPLY = 0.2
PROMPT = "fictional prompt$ "
ENTRY = "fictional-sentinel-phrase-42"
FAULTS = ["refused", "ignored", "unreadable", "unconfirmed"]
ACTIVE_REPORT = b"\x1b[?1049;1$y"
FLOOD_SIZE = 250_000
FULL_TERMINAL = 20_480  # bytes; a Linux pseudo-terminal then has no room for a reply
TYPED_AHEAD_SIZE = 3_000_000  # bytes; searching them all again after each read takes several seconds
ALTERNATE_SCREEN_LOST = "Alternate screen lost during observation. Session stopped."
HIDDEN_INPUT_LOST = "Hidden input lost during observation. Session stopped."
refuses_paused_output = pytest.mark.skipif(
    sys.platform != "linux", reason="needs a pseudo-terminal that refuses output while it is paused; macOS keeps it"
)
INVALID_INPUT_MESSAGE = "Terminal input is not valid UTF-8. Check your terminal encoding and try again."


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
            before = device.input_settings()

            _backend(device).enter_alternate_screen()

            assert device.input_settings() == before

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


def _screen_to_leave(output_fd: int) -> PosixTerminalBackend:
    """A backend that switched screens on a pseudo-terminal that nobody answers or reads."""
    backend = PosixTerminalBackend(output_fd, output_fd, reply_timeout=QUICK_REPLY)
    backend.enter_alternate_screen()
    return backend


def _shown(controller: int) -> bytes:
    """All output waiting to be displayed. One read may return only part of it."""
    shown = b""
    while chunk := _unread(controller):
        shown += chunk
    return shown


def _pause_output(controller: int, device: int) -> None:
    """Press Ctrl-S where it pauses output. Linux applies it a moment later, but macOS at once and out of sight."""
    _turn_on_iflag(device, termios.IXON)
    os.write(controller, b"\x13")
    deadline = time.monotonic() + 2.0
    while sys.platform == "linux" and select.select([], [device], [], 0)[1]:
        assert time.monotonic() < deadline
        time.sleep(0.005)


def _fill(fd: int) -> None:
    """Write until the pseudo-terminal has no more room, and still has none a moment later."""
    os.set_blocking(fd, False)
    while select.select([], [fd], [], 0.05)[1]:
        with contextlib.suppress(BlockingIOError):
            os.write(fd, b"x" * 1024)
    os.set_blocking(fd, True)


class TestLeavingWhileOutputIsPaused:
    @pytest.fixture
    def pseudo_terminal(self) -> Iterator[tuple[int, int]]:
        controller, device = pty.openpty()
        yield controller, device
        os.close(device)
        os.close(controller)

    def test_ctrl_s_never_delays_leaving(self, pseudo_terminal):
        controller, device = pseudo_terminal
        backend = _screen_to_leave(device)
        _pause_output(controller, device)
        before = input_settings(device)
        rescue = threading.Timer(5.0, termios.tcflow, args=(device, termios.TCOON))
        rescue.start()

        started = time.monotonic()
        backend.leave_alternate_screen()
        elapsed = time.monotonic() - started

        rescue.cancel()
        assert elapsed < 0.5
        assert _shown(controller).endswith(b"\x1b[?1049l")
        assert input_settings(device) == before
        assert os.get_blocking(device)

    def test_output_is_resumed_even_if_the_terminal_reports_room_while_it_is_paused(self, monkeypatch, pseudo_terminal):
        controller, device = pseudo_terminal
        backend = _screen_to_leave(device)
        _stop_output(controller, device)
        before = input_settings(device)
        monkeypatch.setattr(terminal_module, "_accepts_output", lambda fd, timeout: True)  # as macOS does

        backend.leave_alternate_screen()

        assert _shown(controller).endswith(b"\x1b[?1049l")
        assert input_settings(device) == before

    def test_terminal_that_stops_reading_is_given_up_in_time(self, pseudo_terminal):
        controller, device = pseudo_terminal
        backend = _screen_to_leave(device)
        _fill(device)
        _turn_on_iflag(device, termios.IXON)
        before = input_settings(device)
        rescue = threading.Timer(5.0, termios.tcflush, args=(controller, termios.TCIFLUSH))
        rescue.start()

        started = time.monotonic()
        with pytest.raises(OSError, match="stopped accepting output"):
            backend.leave_alternate_screen()
        elapsed = time.monotonic() - started

        rescue.cancel()
        assert elapsed < 3.0
        assert input_settings(device) == before
        assert os.get_blocking(device)

    @pytest.mark.parametrize("refused", ["set_blocking", pytest.param("tcsetattr", marks=refuses_paused_output)])
    def test_output_settings_not_restored_at_first_are_restored_on_the_next_attempt(
        self, monkeypatch, pseudo_terminal, refused
    ):
        controller, device = pseudo_terminal
        backend = _screen_to_leave(device)
        _pause_output(controller, device)
        before = input_settings(device)
        owner = {"set_blocking": os, "tcsetattr": termios}[refused]
        real_change = getattr(owner, refused)
        calls = 0

        def refuse_the_second(*args: Any) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:  # the first clears the way for leaving
                raise OSError(5, "Input/output error")
            real_change(*args)

        monkeypatch.setattr(owner, refused, refuse_the_second)

        with pytest.raises(OSError, match="Input/output error"):
            backend.leave_alternate_screen()
        backend.leave_alternate_screen()

        assert calls == 3
        assert _shown(controller).count(b"\x1b[?1049l") == 1
        assert input_settings(device) == before
        assert os.get_blocking(device)


def _stop_output(_controller: int, device: int) -> None:
    """Pause output as a program would, whatever Ctrl-S does."""
    termios.tcflow(device, termios.TCOOFF)


@contextlib.contextmanager
def _rescued_output(device: int, *, controller: int | None = None) -> Iterator[None]:
    """Let output flow again after a while, so code that waits for it fails its test instead of hanging."""

    def resume() -> None:
        termios.tcflow(device, termios.TCOON)
        if controller is not None:
            os.write(controller, b"\x11")  # Ctrl-Q undoes Ctrl-S

    rescue = threading.Timer(3.0, resume)
    rescue.start()
    try:
        yield
    finally:
        rescue.cancel()
        rescue.join()


class TestStartingWhileOutputIsPaused:
    @pytest.mark.parametrize("pause", [_pause_output, _stop_output], ids=["ctrl-s", "stopped-by-a-program"])
    def test_paused_output_refuses_the_switch_in_time(self, pause):
        controller, device = pty.openpty()
        pause(controller, device)
        before = input_settings(device)
        backend = PosixTerminalBackend(device, device, reply_timeout=QUICK_REPLY)

        with _rescued_output(device, controller=controller):
            started = time.monotonic()
            confirmed = backend.enter_alternate_screen()
            elapsed = time.monotonic() - started
        after = input_settings(device)
        blocking = os.get_blocking(device)
        backend.leave_alternate_screen()
        shown = _shown(controller)

        os.close(device)
        os.close(controller)
        assert not confirmed
        assert elapsed < 1.0
        assert after == before
        assert blocking
        assert shown == b"\x1b[?1049l"

    @pytest.mark.parametrize(("mode", "discards"), [("silent", 1), ("supported", 0)])
    def test_only_an_unanswered_query_discards_output_not_yet_taken(self, monkeypatch, mode, discards):
        real_tcflush = termios.tcflush
        flushed: list[int] = []

        def record_flush(fd: int, queue: int) -> None:
            flushed.append(queue)
            real_tcflush(fd, queue)

        with TerminalDevice(VirtualTerminal(mode)) as device:
            monkeypatch.setattr(termios, "tcflush", record_flush)
            _backend(device).enter_alternate_screen()

        assert flushed.count(termios.TCOFLUSH) == discards

    def test_output_pausing_after_the_switch_refuses_it_in_time(self, monkeypatch):
        controller, device = pty.openpty()
        real_tcsetattr = termios.tcsetattr
        waits: list[int] = []

        def pause_and_record_waiting(fd: int, when: int, settings: list[Any]) -> None:
            # A Linux pseudo-terminal never waits for its output here, but other terminals do.
            _stop_output(controller, device)
            if when != termios.TCSANOW:
                waits.append(when)
            real_tcsetattr(fd, when, settings)

        before = input_settings(device)
        backend = PosixTerminalBackend(device, device, reply_timeout=QUICK_REPLY)
        with _rescued_output(device, controller=controller), monkeypatch.context() as patch:
            patch.setattr(termios, "tcsetattr", pause_and_record_waiting)
            started = time.monotonic()
            confirmed = backend.enter_alternate_screen()
            elapsed = time.monotonic() - started
        after = input_settings(device)
        blocking = os.get_blocking(device)

        os.close(device)
        os.close(controller)
        assert not confirmed
        assert elapsed < 1.0
        assert waits == []
        assert after == before
        assert blocking

    def test_report_left_over_from_before_never_confirms_the_switch(self):
        with TerminalDevice(VirtualTerminal("silent")) as device:
            device.type(ACTIVE_REPORT + b"\r")
            waiting = select.select([device.fd], [], [], 2.0)[0]
            confirmed = _backend(device).enter_alternate_screen()

        assert waiting
        assert not confirmed


def _answer_queries(controller: int, replies: list[bytes | None]) -> None:
    """Answer each alternate screen query in turn; None hangs up instead of answering."""
    received = b""
    for reply in replies:
        while b"$p" not in received:
            received += os.read(controller, 1024)
        received = received[received.index(b"$p") + 2 :]
        if reply is None:
            os.close(controller)
            return
        while reply:
            reply = reply[os.write(controller, reply) :]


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
            before = device.input_settings()
            backend = _backend(device)
            backend.enable_hidden_input()
            backend.restore_input()
            after = device.input_settings()

        assert after == before

    def test_restoring_without_hiding_changes_nothing(self):
        with TerminalDevice(VirtualTerminal()) as device:
            before = device.input_settings()
            _backend(device).restore_input()
            after = device.input_settings()

        assert after == before


class TestUnavailableHiddenInput:
    @pytest.mark.parametrize("fault", FAULTS)
    def test_terminal_that_cannot_hide_input_is_refused_and_left_as_it_was(self, fault):
        with TerminalDevice(VirtualTerminal()) as device:
            before = device.input_settings()
            with FaultyTermios(fault):
                confirmed = _backend(device).enable_hidden_input()
            after = device.input_settings()

        assert not confirmed
        assert after == before

    def test_terminal_that_keeps_echoing_newlines_is_refused(self):
        with TerminalDevice(VirtualTerminal()) as device:
            _echo_newlines(device.fd)
            before = device.input_settings()
            with FaultyTermios("ignored", flag=termios.ECHONL):
                confirmed = _backend(device).enable_hidden_input()
            after = device.input_settings()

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


def _hidden_backend(device: TerminalDevice) -> PosixTerminalBackend:
    backend = _backend(device)
    assert backend.enable_hidden_input()
    return backend


def _read_keys(backend: PosixTerminalBackend, count: int) -> list[str]:
    return [backend.read_key() for _ in range(count)]


class TestShellInputAfterARefusal:
    def test_shell_input_survives_when_hiding_and_its_first_restoration_fail(self, monkeypatch):
        real_tcsetattr = termios.tcsetattr
        refusals = 0

        def keep_echo_and_refuse_first_restoration(fd: int, when: int, settings: list[Any]) -> None:
            nonlocal refusals
            if not settings[3] & termios.ECHO:
                settings = [*settings[:3], settings[3] | termios.ECHO, *settings[4:]]
            elif not refusals:
                refusals += 1
                raise termios.error(5, "Input/output error")
            real_tcsetattr(fd, when, settings)

        with TerminalDevice(VirtualTerminal()) as device:
            before = device.input_settings()
            backend = _backend(device)
            device.type("ls\r")
            waiting = select.select([device.fd], [], [], 2.0)[0]
            monkeypatch.setattr(termios, "tcsetattr", keep_echo_and_refuse_first_restoration)
            confirmed = backend.enable_hidden_input()
            unrestored = device.input_settings()
            backend.restore_input()
            after = device.input_settings()
            unread = device.read_input(0.2)

        assert waiting
        assert not confirmed
        assert refusals == 1
        assert unrestored != before
        assert after == before
        assert unread == b"ls\n"

    @pytest.mark.parametrize("fault", FAULTS)
    def test_shell_input_survives_unconfirmed_hiding(self, fault):
        with TerminalDevice(VirtualTerminal()) as device:
            device.type("ls\r")
            waiting = select.select([device.fd], [], [], 2.0)[0]
            with FaultyTermios(fault):
                confirmed = _backend(device).enable_hidden_input()
            unread = device.read_input(0.2)

        assert waiting
        assert not confirmed
        assert unread == b"ls\n"

    def test_shell_input_survives_a_refused_flush(self, monkeypatch):
        with TerminalDevice(VirtualTerminal()) as device:
            before = device.input_settings()
            device.type("ls\r")
            waiting = select.select([device.fd], [], [], 2.0)[0]
            with monkeypatch.context() as patch:
                patch.setattr(termios, "tcflush", _refuse)
                confirmed = _backend(device).enable_hidden_input()
            after = device.input_settings()
            unread = device.read_input(0.2)

        assert waiting
        assert not confirmed
        assert after == before
        assert unread == b"ls\n"

    def test_echo_returning_right_after_hiding_never_refuses_once_input_is_flushed(self, monkeypatch):
        real_tcflush = termios.tcflush
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        def echo_returns_after_flush(fd: int, queue: int) -> None:
            real_tcflush(fd, queue)
            if QUERY in terminal.alternate_screen_requests:  # an earlier flush belongs to the startup query
                _turn_on(fd, termios.ECHO)

        with TerminalDevice(terminal) as device:
            monkeypatch.setattr(termios, "tcflush", echo_returns_after_flush)
            _end_input_once_shown(device, "Gravitational constant: ")
            with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(_backend(device)) as protected:
                protected.read_hidden_line("Gravitational constant: ")

        assert str(raised.value) == HIDDEN_INPUT_LOST
        assert terminal.alternate_screen == ""
        assert terminal.normal_screen == PROMPT


def _refuse(*args: object) -> None:
    raise termios.error(5, "Input/output error")


class TestKeyByKeyInput:
    def test_hidden_input_turns_line_buffering_off(self):
        with TerminalDevice(VirtualTerminal()) as device:
            _hidden_backend(device)
            line_buffered = termios.tcgetattr(device.fd)[3] & termios.ICANON

        assert line_buffered == 0

    def test_keys_reach_the_observatory_before_enter(self):
        with TerminalDevice(VirtualTerminal()) as device:
            _hidden_backend(device)
            device.type("c")
            readable, _, _ = select.select([device.fd], [], [], 2.0)

        assert readable == [device.fd]

    def test_restoring_brings_back_line_buffering(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            backend.restore_input()
            line_buffered = termios.tcgetattr(device.fd)[3] & termios.ICANON

        assert line_buffered


class TestReadKey:
    @pytest.mark.parametrize(
        ("typed", "keys"),
        [
            pytest.param("cat", ["c", "a", "t"], id="ascii"),
            pytest.param("café", ["c", "a", "f", "é"], id="two-byte"),
            pytest.param("e\u0301", ["e", "\u0301"], id="combining-accent"),
            pytest.param("星", ["星"], id="three-byte"),
            pytest.param("🪐", ["🪐"], id="four-byte"),
            pytest.param(" a ", [" ", "a", " "], id="spaces"),
            pytest.param("\r", ["ENTER"], id="carriage-return"),
            pytest.param("\n", ["ENTER"], id="line-feed"),
            pytest.param("\x7f", ["BACKSPACE"], id="delete"),
            pytest.param("\x08", ["BACKSPACE"], id="ctrl-h"),
            pytest.param("\x04", ["EOF"], id="ctrl-d"),
            pytest.param("\x15", ["CLEAR_LINE"], id="ctrl-u"),
            pytest.param("\t", ["\t"], id="tab"),
        ],
    )
    def test_reads_one_character_or_key_at_a_time(self, typed, keys):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type(typed)
            read = _read_keys(backend, len(keys))

        assert read == keys

    @pytest.mark.parametrize(
        ("typed", "key"),
        [
            ("\x1b[A", "UP"),
            ("\x1b[B", "DOWN"),
            ("\x1bOA", "UP"),
            ("\x1bOB", "DOWN"),
            ("\x1b[5~", "PAGE_UP"),
            ("\x1b[6~", "PAGE_DOWN"),
            ("\x1b[H", "HOME"),
            ("\x1b[F", "END"),
            ("\x1bOH", "HOME"),
            ("\x1bOF", "END"),
            ("\x1b[1~", "HOME"),
            ("\x1b[4~", "END"),
            ("\x1b[7~", "HOME"),
            ("\x1b[8~", "END"),
        ],
    )
    def test_navigation_keys_arrive_as_one_key(self, typed, key):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type(f"{typed}x")
            read = _read_keys(backend, 2)

        assert read == [key, "x"]

    @pytest.mark.parametrize("typed", ["\x1b[C", "\x1b[1;5A", "\x1b[200~", "\x1bOP", "\x1b[?1049;1$y"])
    def test_other_sequences_are_consumed_whole(self, typed):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type(f"{typed}x")
            read = _read_keys(backend, 2)

        assert read == ["UNKNOWN", "x"]

    def test_lone_escape_keeps_the_next_key(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type("\x1bx")
            read = _read_keys(backend, 2)

        assert read == ["ESCAPE", "x"]

    def test_escape_alone_arrives_after_a_pause(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type("\x1b")
            read = backend.read_key()

        assert read == "ESCAPE"

    def test_escape_sequence_cut_short_is_not_a_key(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type("\x1b[5")
            read = backend.read_key()

        assert read == "UNKNOWN"

    def test_escape_sequence_interrupted_by_a_control_character_keeps_it(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type("\x1b[5\r")
            read = _read_keys(backend, 2)

        assert read == ["UNKNOWN", "ENTER"]

    @pytest.mark.parametrize(
        "typed",
        [
            pytest.param(b"\xffx", id="invalid-lead-byte"),
            pytest.param(b"\xc3x", id="missing-continuation"),
            pytest.param(b"\xed\xa0\x80x", id="encoded-surrogate"),
        ],
    )
    def test_malformed_utf8_is_not_a_character(self, typed):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type(typed)
            read = backend.read_key()
            rest = backend.read_key()

        assert read == "INVALID_INPUT"
        assert rest == "x"

    @pytest.mark.parametrize(
        "typed",
        [
            pytest.param(b"\xc0\xafx", id="overlong-two-byte"),
            pytest.param(b"\xe0\x80\xafx", id="overlong-three-byte"),
            pytest.param(b"\xf5x", id="lead-above-utf8-range"),
            pytest.param(b"\x80x", id="stray-continuation"),
        ],
    )
    def test_other_malformed_utf8_sequences_return_invalid_input(self, typed):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type(typed)
            read = backend.read_key()

        assert read == "INVALID_INPUT"

    def test_read_key_returns_none_when_idle_past_timeout(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)

            assert backend.read_key(timeout=0.05) is None

    def test_split_utf8_survives_timeout_polls_without_dropping_bytes(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type(b"\xc3")

            first = backend.read_key(timeout=0.05)
            device.type(b"\xa9")
            second = backend.read_key(timeout=0.05)

        assert first is None
        assert second == "é"

    def test_delayed_csi_sequence_respects_poll_timeout_and_preserves_arrow_and_text(self, monkeypatch):
        monkeypatch.setattr(terminal_module, "_KEY_TIMEOUT", 2.0)  # far beyond any delay on a busy computer

        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)

            device.type(b"\x1b")
            started = time.monotonic()
            first = backend.read_key(timeout=0.05)
            first_elapsed = time.monotonic() - started
            device.type(b"[")
            second_started = time.monotonic()
            second = backend.read_key(timeout=0.05)
            second_elapsed = time.monotonic() - second_started
            time.sleep(0.06)
            device.type(b"Acaf\xc3\xa9 under stars")
            third = backend.read_key(timeout=0.05)
            rest = "".join(_read_keys(backend, len("café under stars")))

        assert (first, second, third) == (None, None, "UP")
        assert first_elapsed < 1.0
        assert second_elapsed < 1.0
        assert rest == "café under stars"

    def test_expired_bare_escape_leaves_later_ss3_bytes_as_text(self, monkeypatch):
        monkeypatch.setattr(terminal_module, "_KEY_TIMEOUT", 1.0)  # far beyond any delay on a busy computer

        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type(b"\x1b")
            first = backend.read_key(timeout=0.05)
            time.sleep(1.1)
            device.type(b"OA")
            read = [backend.read_key(timeout=0.05) for _ in range(3)]

        assert first is None
        assert read == ["ESCAPE", "O", "A"]

    def test_escape_sequence_longer_than_32_bytes_consumes_final_byte_and_keeps_following_text(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type(b"\x1b[" + b"1" * 50 + b"xy")

            first = backend.read_key(timeout=0.05)
            second = backend.read_key(timeout=0.05)

        assert first == "UNKNOWN"
        assert second == "y"

    def test_eof_mid_utf8_returns_invalid_input(self):
        input_read, input_write = os.pipe()
        os.write(input_write, b"\xc3")
        os.close(input_write)

        read = PosixTerminalBackend(input_read, input_read).read_key(timeout=0.1)

        os.close(input_read)
        assert read == "INVALID_INPUT"

    def test_ctrl_c_arrives_as_a_key_when_the_terminal_sends_no_signal(self):
        with TerminalDevice(VirtualTerminal()) as device:
            settings = termios.tcgetattr(device.fd)
            settings[3] &= ~termios.ISIG
            termios.tcsetattr(device.fd, termios.TCSANOW, settings)
            backend = _hidden_backend(device)
            device.type("\x03")
            read = backend.read_key()

        assert read == "CTRL_C"

    def test_closed_input_reads_as_end_of_file(self):
        input_read, input_write = os.pipe()
        os.close(input_write)

        read = PosixTerminalBackend(input_read, input_read).read_key()

        os.close(input_read)
        assert read == "EOF"

    def test_terminal_that_hangs_up_reads_as_end_of_file(self):
        controller, device = pty.openpty()
        os.close(controller)

        read = PosixTerminalBackend(device, device).read_key(timeout=1.0)

        os.close(device)
        assert read == "EOF"

    def test_key_arriving_just_before_a_hangup_is_read_before_the_end_of_file(self, monkeypatch):
        real_read = os.read
        input_read, input_write = os.pipe()
        empty_reads: list[bytes] = []

        def read_nothing_at_first(fd: int, size: int) -> bytes:
            if fd == input_read and not empty_reads:
                empty_reads.append(b"")
                os.write(input_write, b"x")
                os.close(input_write)
                return b""
            return real_read(fd, size)

        os.write(input_write, b"-")
        monkeypatch.setattr(os, "read", read_nothing_at_first)
        monkeypatch.setattr(os, "isatty", lambda fd: True)  # a hung-up terminal may still count as one
        backend = PosixTerminalBackend(input_read, input_read)

        keys = [backend.read_key(timeout=1.0) for _ in range(3)]

        os.close(input_read)
        assert keys == ["-", "x", "EOF"]


class TestWrite:
    def test_text_appears_on_the_alternate_screen(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            backend = _backend(device)
            backend.enter_alternate_screen()
            backend.write('Observation results\n\nEpoch 2026    "café"\n')

        assert terminal.alternate_screen == 'Observation results\n\nEpoch 2026    "café"\n'
        assert terminal.normal_screen == PROMPT

    def test_screen_lost_during_a_partial_write_stops_before_the_rest(self, monkeypatch):
        real_write = os.write
        heading = b"Observation results\n\n"
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:

            def lose_screen_after_the_heading(fd: int, data: bytes) -> int:
                if fd != device.fd or not data.startswith(heading):
                    return real_write(fd, data)
                written = real_write(fd, heading)
                deadline = time.monotonic() + 5.0
                while not terminal.alternate_screen.endswith("results\n\n") and time.monotonic() < deadline:
                    time.sleep(0.005)
                terminal.lose_alternate_screen()
                return written

            monkeypatch.setattr(os, "write", lose_screen_after_the_heading)
            _end_input_once_shown(device, "Press Enter to exit")
            with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(_backend(device)) as protected:
                protected.show_scrollable_results("Observation results", ['Epoch 2026    "cat"'])

        assert str(raised.value) == ALTERNATE_SCREEN_LOST
        assert terminal.alternate_screen == "Observation results\n\n"
        assert terminal.normal_screen == PROMPT

    def test_text_written_in_pieces_arrives_whole(self, monkeypatch):
        real_write = os.write
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:
            monkeypatch.setattr(os, "write", lambda fd, data: real_write(fd, data[:10] if fd == device.fd else data))
            protected.write('Epoch 2026    "cat"')

        assert terminal.alternate_screen == 'Epoch 2026    "cat"'

    def test_whole_write_confirms_the_alternate_screen_only_once(self):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:
            protected.write('Epoch 2026    "cat"')

        assert terminal.alternate_screen_requests == [ENTER, QUERY, QUERY, LEAVE]

    @refuses_paused_output
    def test_paused_output_that_resumes_after_screen_loss_never_shows_the_reading(self, monkeypatch):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            backend = PosixTerminalBackend(device.fd, device.fd, reply_timeout=0.5)
            real_confirm = backend.confirm_alternate_screen
            resume_timer: threading.Timer | None = None

            def pause_and_lose_screen_after_confirm() -> bool:
                nonlocal resume_timer
                active = real_confirm()
                if resume_timer is None:
                    termios.tcflow(device.fd, termios.TCOOFF)
                    terminal.lose_alternate_screen()
                    resume_timer = threading.Timer(0.05, termios.tcflow, args=(device.fd, termios.TCOON))
                    resume_timer.start()
                return active

            with ProtectedTerminal(backend) as protected:
                monkeypatch.setattr(backend, "confirm_alternate_screen", pause_and_lose_screen_after_confirm)
                with pytest.raises(ProtectionLostError) as raised:
                    protected.write('Epoch 2026    "cat"')
            if resume_timer is not None:
                resume_timer.join(timeout=2.0)

        assert str(raised.value) == ALTERNATE_SCREEN_LOST
        assert "cat" not in terminal.alternate_screen
        assert terminal.normal_screen == PROMPT

    def test_reading_written_while_output_is_paused_never_appears_once_the_session_stops(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            backend = _backend(device)
            with pytest.raises((ProtectionLostError, OSError)), ProtectedTerminal(backend) as protected:
                _stop_output(device.fd, device.fd)
                backend.write('Epoch 2026    "cat"')  # Linux refuses it, but macOS keeps it to show later
                protected.verify_protections()
            termios.tcflow(device.fd, termios.TCOON)

        assert "cat" not in terminal.alternate_screen
        assert terminal.normal_screen == PROMPT

    @refuses_paused_output
    def test_paused_output_stops_a_write_within_reply_timeout(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            backend = PosixTerminalBackend(device.fd, device.fd, reply_timeout=0.1)
            with ProtectedTerminal(backend) as protected:
                termios.tcflow(device.fd, termios.TCOOFF)
                started = time.monotonic()
                with pytest.raises(OSError, match="stopped accepting output"):
                    backend.write('Epoch 2026    "cat"', before_retry=protected.verify_protections)
                elapsed = time.monotonic() - started
                blocking = os.get_blocking(device.fd)
                termios.tcflow(device.fd, termios.TCOON)

        assert elapsed < 1.0
        assert blocking
        assert "cat" not in terminal.alternate_screen
        assert terminal.normal_screen == PROMPT

    @refuses_paused_output
    def test_paused_output_that_resumes_after_screen_loss_never_clears_normal_screen(self, monkeypatch):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            backend = PosixTerminalBackend(device.fd, device.fd, reply_timeout=0.5)
            real_confirm = backend.confirm_alternate_screen
            resume_timer: threading.Timer | None = None

            def pause_and_lose_screen_after_confirm() -> bool:
                nonlocal resume_timer
                active = real_confirm()
                if resume_timer is None:
                    termios.tcflow(device.fd, termios.TCOOFF)
                    terminal.lose_alternate_screen()
                    resume_timer = threading.Timer(0.05, termios.tcflow, args=(device.fd, termios.TCOON))
                    resume_timer.start()
                return active

            with ProtectedTerminal(backend) as protected:
                monkeypatch.setattr(backend, "confirm_alternate_screen", pause_and_lose_screen_after_confirm)
                with pytest.raises(ProtectionLostError) as raised:
                    protected.clear_screen()
            if resume_timer is not None:
                resume_timer.join(timeout=2.0)

        assert str(raised.value) == ALTERNATE_SCREEN_LOST
        assert terminal.erasures == []
        assert terminal.normal_screen == PROMPT

    def test_terminal_that_accepts_nothing_stops_the_observation(self, monkeypatch):
        attempts: list[bytes] = []

        def accept_nothing(fd: int, data: bytes) -> int:
            attempts.append(data)
            assert len(attempts) < 5
            return 0

        monkeypatch.setattr(os, "write", accept_nothing)

        with pytest.raises(OSError):
            PosixTerminalBackend().write("Phase 24")

        assert attempts == [b"Phase 24"]

    def test_clearing_erases_the_alternate_screen(self):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            backend = _backend(device)
            backend.enter_alternate_screen()
            backend.clear_screen()

        assert terminal.erasures == [True]

    def test_terminal_size_is_columns_then_rows(self):
        with TerminalDevice(VirtualTerminal(), columns=100, rows=30) as device:
            size = _backend(device).terminal_size()

        assert size == (100, 30)

    def test_redirected_output_has_the_conventional_size(self):
        output_read, output_write = os.pipe()

        size = PosixTerminalBackend(output_read, output_write).terminal_size()

        os.close(output_read)
        os.close(output_write)
        assert size == (80, 24)


def _end_input_once_shown(device: TerminalDevice, screen: str) -> None:
    """End the input once the alternate screen ends with ``screen``, or after a while if it never does.

    Should the session wrongly get that far, it then ends instead of waiting forever.
    """
    device.type_when_shown(screen, "\x04", timeout=5.0)


def _end_input_if_stuck(device: TerminalDevice) -> None:
    """End the input after a while, so an entry whose Enter goes missing fails instead of waiting forever.

    Typing it as soon as the entry ends could reach the restored terminal, and macOS shows a Ctrl-D it echoes.
    """
    device.type_when_shown("never shown", "\x04", timeout=5.0)


class TestProtectedEntry:
    def test_hidden_entry_arrives_whole_and_never_appears(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:
            device.type("dog\x15  café under starx\x7fs \r")
            _end_input_if_stuck(device)
            entry = protected.read_hidden_line("Gravitational constant: ")

        assert entry == "  café under stars "
        assert terminal.alternate_screen == "Gravitational constant: \n"
        assert terminal.normal_screen == PROMPT

    def test_visible_entry_is_echoed_on_the_alternate_screen_only(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:
            device.type("2026\x1b[A\r")
            _end_input_if_stuck(device)
            entry = protected.read_visible_line("Epoch: ")

        assert entry == "2026"
        assert terminal.alternate_screen == "Epoch: 2026\n"
        assert terminal.normal_screen == PROMPT

    def test_session_knows_the_screen_size(self):
        with (
            TerminalDevice(VirtualTerminal("supported"), columns=100, rows=30) as device,
            ProtectedTerminal(_backend(device)) as protected,
        ):
            size = protected.terminal_size()

        assert size == (100, 30)


def _protected_backend(device: TerminalDevice) -> PosixTerminalBackend:
    backend = _backend(device)
    assert backend.enter_alternate_screen()
    assert backend.enable_hidden_input()
    return backend


def _turn_on(fd: int, flag: int) -> None:
    """Change a local mode flag from outside the observatory, as ``stty`` in another shell would."""
    settings = termios.tcgetattr(fd)
    settings[3] |= flag
    termios.tcsetattr(fd, termios.TCSANOW, settings)


def _turn_on_iflag(fd: int, flag: int) -> None:
    """Enable an input mode flag on the PTY before starting, as an observer's shell might."""
    settings = termios.tcgetattr(fd)
    settings[0] |= flag
    termios.tcsetattr(fd, termios.TCSANOW, settings)


def _keys_through(backend: PosixTerminalBackend, last: str, *, timeout: float) -> list[str | None]:
    """The keys up to ``last``, the end of input or None, giving up once ``timeout`` has passed overall."""
    deadline = time.monotonic() + timeout
    keys: list[str | None] = []
    while time.monotonic() < deadline:
        keys.append(backend.read_key(terminal_module._remaining(deadline)))
        if keys[-1] in (last, None, "EOF"):
            break
    return keys


def _keys_until_end(backend: PosixTerminalBackend) -> list[str]:
    keys: list[str] = []
    while (key := backend.read_key()) != "EOF":
        keys.append(key)
    return keys


class _RestlessTypist(PosixTerminalBackend):
    """A terminal whose observer types without a pause for a second, then ends the input."""

    def __init__(self) -> None:
        super().__init__()
        self._stops_at = time.monotonic() + 1.0

    def read_key(self, timeout: float | None = None) -> str | None:
        return "1" if time.monotonic() < self._stops_at else "EOF"


def _flush_until_typed(device: TerminalDevice, helper: threading.Thread) -> None:
    """Let typing that nobody reads finish, so a test whose device waits for it fails instead of hanging."""
    while helper.is_alive():
        termios.tcflush(device.fd, termios.TCIFLUSH)
        helper.join(0.01)


class TestTerminalHarness:
    def test_input_settings_leave_out_the_mark_for_typing_to_process_again(self):
        controller, device = pty.openpty()
        before = input_settings(device)

        _turn_on(device, termios.PENDIN)  # macOS sets it by itself once line buffering returns
        after = input_settings(device)

        os.close(device)
        os.close(controller)
        assert after == before

    def test_leaving_the_device_cancels_typing_that_still_waits_for_its_prompt(self):
        fired: list[str] = []
        started = time.monotonic()

        with TerminalDevice(VirtualTerminal()) as device:
            helper = device.type_when_shown("never shown", "x", timeout=30.0, first=lambda: fired.append("first"))

        elapsed = time.monotonic() - started
        assert not helper.is_alive()
        assert fired == []
        assert elapsed < 5.0

    def test_leaving_the_device_waits_for_typing_under_way_before_closing_it(self):
        begun = threading.Event()
        still_open: list[bool] = []

        def linger() -> None:
            begun.set()
            time.sleep(0.6)  # longer than the device takes to stop answering
            still_open.append(os.isatty(device.fd))

        with TerminalDevice(VirtualTerminal()) as device:
            helper = device.type_when_shown("", "x", first=linger)
            assert begun.wait(5.0)

        assert not helper.is_alive()
        assert still_open == [True]

    def test_leaving_the_device_stops_typing_that_nobody_reads(self, monkeypatch):
        submitted = 0

        with TerminalDevice(VirtualTerminal()) as device:
            real_type = device.type

            def count_typed(keys: str | bytes) -> None:
                nonlocal submitted
                real_type(keys)
                submitted += len(keys)

            monkeypatch.setattr(device, "type", count_typed)
            _hidden_backend(device)  # without line buffering, a full terminal makes further typing wait
            helper = device.type_when_shown("", "x" * 100_000)
            helper.join(0.3)
            waiting = helper.is_alive()
            rescue = threading.Timer(2.0, _flush_until_typed, args=(device, helper))
            rescue.start()
            started = time.monotonic()

        elapsed = time.monotonic() - started
        rescue.cancel()
        assert waiting
        assert not helper.is_alive()
        assert submitted < 50_000
        assert elapsed < 1.0

    def test_leaving_the_device_never_waits_for_a_reply_that_nobody_reads(self):
        terminal = VirtualTerminal()

        with TerminalDevice(terminal) as device:
            _hidden_backend(device)
            typing = device.type_when_shown("", "x" * FULL_TERMINAL)
            typing.join(0.5)
            os.write(device.fd, b"\x1b[?1049$p")
            deadline = time.monotonic() + 5.0
            while terminal.alternate_screen_requests != [QUERY] and time.monotonic() < deadline:
                time.sleep(0.005)
            asked = list(terminal.alternate_screen_requests)
            rescue = threading.Timer(2.0, _flush_until_typed, args=(device, device._thread))
            rescue.start()
            started = time.monotonic()

        elapsed = time.monotonic() - started
        rescue.cancel()
        assert asked == [QUERY]
        assert elapsed < 1.0

    @contextlib.contextmanager
    def _session_without_room_for_a_reply(self, tmp_path: Path, then: str) -> Iterator[TerminalSession]:
        """A command about to query the terminal, and ``then`` do more, on a terminal full of unread typing."""
        command = (
            "import os, signal, sys, termios, time\n"
            "settings = termios.tcgetattr(0)\n"
            "settings[3] &= ~(termios.ICANON | termios.ECHO)\n"
            "termios.tcsetattr(0, termios.TCSANOW, settings)\n"
            "signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGUSR1})\n"
            "os.write(1, b'ready')\n"
            "signal.sigwait({signal.SIGUSR1})\n"
            "os.write(1, b'\\x1b[?1049$p')\n"
            f"{then}\n"
        )
        with TerminalSession([sys.executable, "-c", command], VirtualTerminal(), cwd=tmp_path) as session:
            session.wait_for(lambda shown: shown.normal_screen == "ready")
            _fill(session._controller)
            rescue = threading.Timer(3.0, termios.tcflush, args=(session._device, termios.TCIFLUSH))
            rescue.start()
            try:
                yield session
            finally:
                rescue.cancel()
                rescue.join()

    def test_waiting_for_a_command_that_exits_never_waits_for_its_reply_to_be_read(self, tmp_path):
        with self._session_without_room_for_a_reply(tmp_path, then="os._exit(7)") as session:
            session.send_signal(signal.SIGUSR1)
            started = time.monotonic()
            status = session.wait(0.3)
            elapsed = time.monotonic() - started
            requests = session.terminal.alternate_screen_requests

        assert status == 7
        assert requests == [QUERY]
        assert elapsed < 0.3

    @pytest.mark.parametrize(
        "wait",
        [lambda session: session.wait(0.3), lambda session: session.wait_for(lambda shown: False, 0.3)],
        ids=["wait", "wait-for"],
    )
    def test_waiting_for_a_command_that_keeps_running_ends_at_the_timeout(self, tmp_path, wait):
        with self._session_without_room_for_a_reply(tmp_path, then="time.sleep(30)") as session:
            session.send_signal(signal.SIGUSR1)
            started = time.monotonic()
            with pytest.raises(AssertionError):
                wait(session)
            elapsed = time.monotonic() - started
            requests = session.terminal.alternate_screen_requests

        assert requests == [QUERY]
        assert elapsed < 1.0

    def test_collecting_keys_stops_at_the_end_of_input(self):
        input_read, input_write = os.pipe()
        os.write(input_write, b"a")
        os.close(input_write)

        keys = _keys_through(PosixTerminalBackend(input_read, input_read), "x", timeout=1.0)

        os.close(input_read)
        assert keys == ["a", "EOF"]

    def test_collecting_keys_gives_up_at_its_timeout_while_keys_keep_arriving(self):
        keys = _keys_through(_RestlessTypist(), "x", timeout=0.05)

        assert set(keys) == {"1"}


class TestAlternateScreenDuringTheObservation:
    def test_active_alternate_screen_is_confirmed_again(self):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            confirmed = _protected_backend(device).confirm_alternate_screen()

        assert confirmed
        assert terminal.alternate_screen_requests == [ENTER, QUERY, QUERY]

    def test_alternate_screen_dropped_by_the_terminal_is_not_confirmed(self):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            backend = _protected_backend(device)
            terminal.lose_alternate_screen()
            confirmed = backend.confirm_alternate_screen()

        assert not confirmed

    def test_terminal_that_stops_answering_is_not_confirmed(self):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            backend = _protected_backend(device)
            terminal.alt_screen_mode = "silent"
            confirmed = backend.confirm_alternate_screen()

        assert not confirmed

    def test_paused_output_is_not_confirmed_in_time(self):
        with TerminalDevice(VirtualTerminal("supported")) as device:
            backend = _protected_backend(device)
            before = device.input_settings()
            with _rescued_output(device.fd):
                _stop_output(device.fd, device.fd)
                started = time.monotonic()
                confirmed = backend.confirm_alternate_screen()
                elapsed = time.monotonic() - started
            after = device.input_settings()
            blocking = os.get_blocking(device.fd)
            termios.tcflow(device.fd, termios.TCOON)

        assert not confirmed
        assert elapsed < 1.0
        assert after == before
        assert blocking

    def test_paused_output_stops_the_session_and_restores_the_terminal(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            before = device.input_settings()
            with (
                _rescued_output(device.fd),
                pytest.raises(ProtectionLostError) as raised,
                ProtectedTerminal(_backend(device)) as protected,
            ):
                _stop_output(device.fd, device.fd)
                started = time.monotonic()
                protected.write(ENTRY)
            elapsed = time.monotonic() - started
            after = device.input_settings()
            blocking = os.get_blocking(device.fd)

        assert str(raised.value) == ALTERNATE_SCREEN_LOST
        assert elapsed < 1.5
        assert after == before
        assert blocking
        assert not terminal.on_alternate_screen
        assert terminal.alternate_screen == ""
        assert terminal.normal_screen == PROMPT

    def test_nothing_is_confirmed_without_a_switch(self):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            confirmed = _backend(device).confirm_alternate_screen()

        assert not confirmed
        assert terminal.alternate_screen_requests == []

    def test_nothing_is_confirmed_after_leaving(self):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            backend = _protected_backend(device)
            backend.leave_alternate_screen()
            confirmed = backend.confirm_alternate_screen()

        assert not confirmed
        assert terminal.alternate_screen_requests == [ENTER, QUERY, LEAVE]

    def test_keys_typed_before_the_query_are_kept_in_order(self):
        with TerminalDevice(VirtualTerminal("supported")) as device:
            backend = _protected_backend(device)
            device.type("2026\r")
            confirmed = backend.confirm_alternate_screen()
            device.type("\x04")
            keys = _keys_until_end(backend)

        assert confirmed
        assert keys == ["2", "0", "2", "6", "ENTER"]

    def test_input_settings_are_left_alone(self):
        with TerminalDevice(VirtualTerminal("supported")) as device:
            backend = _protected_backend(device)
            before = device.input_settings()
            backend.confirm_alternate_screen()
            after = device.input_settings()

        assert after == before

    def test_keys_arriving_with_the_reply_are_kept_in_order(self):
        controller, device = pty.openpty()
        replies: list[bytes | None] = [ACTIVE_REPORT, b"a" + ACTIVE_REPORT + b"b"]
        responder = threading.Thread(target=_answer_queries, args=(controller, replies))
        responder.start()
        backend = PosixTerminalBackend(device, device, reply_timeout=1.0)
        backend.enter_alternate_screen()
        backend.enable_hidden_input()

        confirmed = backend.confirm_alternate_screen()
        responder.join()
        os.write(controller, b"\x04")
        keys = _keys_until_end(backend)

        os.close(device)
        os.close(controller)
        assert confirmed
        assert keys == ["a", "b"]

    def test_terminal_that_hangs_up_is_not_confirmed_at_once(self):
        controller, device = pty.openpty()
        responder = threading.Thread(target=_answer_queries, args=(controller, [ACTIVE_REPORT, None]))
        responder.start()
        backend = PosixTerminalBackend(device, device, reply_timeout=5.0)
        backend.enter_alternate_screen()
        backend.enable_hidden_input()
        started = time.monotonic()

        confirmed = backend.confirm_alternate_screen()

        elapsed = time.monotonic() - started
        responder.join()
        os.close(device)
        assert not confirmed
        assert elapsed < 1.0

    def test_terminal_that_is_gone_is_not_confirmed(self):
        controller, device = pty.openpty()
        responder = threading.Thread(target=_answer_queries, args=(controller, [ACTIVE_REPORT]))
        responder.start()
        backend = PosixTerminalBackend(device, device, reply_timeout=1.0)
        backend.enter_alternate_screen()
        backend.enable_hidden_input()
        responder.join()
        os.close(controller)

        confirmed = backend.confirm_alternate_screen()

        os.close(device)
        assert not confirmed


class _RecordingBackend(PosixTerminalBackend):
    """Records what each ``read_key`` returns."""

    def __init__(self, input_fd: int, output_fd: int, *, reply_timeout: float) -> None:
        super().__init__(input_fd, output_fd, reply_timeout=reply_timeout)
        self.keys: list[str | None] = []

    def read_key(self, timeout: float | None = None) -> str | None:
        key = super().read_key(timeout)
        self.keys.append(key)
        return key


class _StartupTypist(VirtualTerminal):
    """A terminal whose observer types around the reply to the startup query."""

    def _answer_query(self) -> bytes:
        reply = super()._answer_query()
        starting = self.alternate_screen_requests.count(QUERY) == 1
        return b"99\r" + reply + b"98\r" if starting else reply


class TestTypingBeforeHiddenInput:
    @pytest.mark.parametrize("echo_stays_on", [False, True], ids=["echo-off", "echo-disable-ignored"])
    def test_startup_typing_never_answers_a_prompt(self, echo_stays_on):
        terminal = _StartupTypist("supported", normal_screen=PROMPT)

        with (
            TerminalDevice(terminal) as device,
            FaultyTermios("ignored", armed=lambda: echo_stays_on and QUERY not in terminal.alternate_screen_requests),
            ProtectedTerminal(_backend(device)) as protected,
        ):
            device.type_when_shown("Orbital model: ", "02\r")
            entry = protected.read_visible_line("Orbital model: ")

        assert entry == "02"

    def test_startup_query_keeps_no_typing(self):
        with TerminalDevice(_StartupTypist("supported")) as device:
            backend = _backend(device)
            confirmed = backend.enter_alternate_screen()
            termios.tcflush(device.fd, termios.TCIFLUSH)
            key = backend.read_key(timeout=0.1)

        assert confirmed
        assert key is None

    def test_typing_between_the_startup_query_and_hiding_is_discarded(self):
        with TerminalDevice(VirtualTerminal("supported")) as device:
            backend = _backend(device)
            assert backend.enter_alternate_screen()
            device.type(f"{ENTRY}\r")
            waiting = select.select([device.fd], [], [], 2.0)[0]
            assert backend.enable_hidden_input()
            key = backend.read_key(timeout=0.1)

        assert waiting
        assert key is None

    def test_typing_between_a_flush_and_echo_turning_off_is_discarded(self, monkeypatch):
        real_tcsetattr = termios.tcsetattr
        typed = False

        def type_before_echo_turns_off(fd: int, when: int, settings: list[object]) -> None:
            nonlocal typed
            if when == termios.TCSAFLUSH:  # the kernel flushes first and changes the settings afterwards
                termios.tcflush(fd, termios.TCIFLUSH)
            if not typed:
                typed = True
                device.type(f"{ENTRY}\r")
                select.select([fd], [], [], 2.0)
            real_tcsetattr(fd, termios.TCSANOW, settings)

        with TerminalDevice(VirtualTerminal()) as device:
            monkeypatch.setattr(termios, "tcsetattr", type_before_echo_turns_off)
            backend = _hidden_backend(device)
            key = backend.read_key(timeout=0.1)

        assert typed
        assert key is None


def _flush_before_reads(
    monkeypatch: pytest.MonkeyPatch, device: TerminalDevice, arrivals: Sequence[str | bytes]
) -> list[bytes]:
    """Flush the terminal just before each of its next reads and type the next of ``arrivals`` just after it.

    Returns a list collecting what those reads return: nothing, unless a read wrongly waits for input.
    A key typed later then ends it, so the test fails instead of waiting forever.
    """
    real_read = os.read
    remaining = deque(arrivals)
    reads: list[bytes] = []

    def read(source: int, size: int) -> bytes:
        if source != device.fd or not remaining:
            return real_read(source, size)
        termios.tcflush(device.fd, termios.TCIFLUSH)
        wake_up = threading.Timer(1.0, device.type, args=("z",))
        wake_up.start()
        try:
            reads.append(real_read(source, size))
        finally:
            wake_up.cancel()
        device.type(remaining.popleft())
        assert select.select([device.fd], [], [], 2.0)[0]
        return reads[-1]

    monkeypatch.setattr(os, "read", read)
    return reads


class TestInputArrivingAfterAnEmptyRead:
    @pytest.mark.parametrize("arrivals", [["j"], ["y"], ["j", "y"]], ids=["j", "y", "after-two-flushes"])
    def test_fresh_key_is_not_mistaken_for_the_end_of_input(self, monkeypatch, arrivals):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            reads = _flush_before_reads(monkeypatch, device, arrivals)
            device.type("x")
            key = backend.read_key(timeout=1.0)

        assert reads == [b""] * len(arrivals)
        assert key == arrivals[-1]

    def test_continuous_flushes_never_delay_the_read_past_its_timeout(self, monkeypatch):
        arrivals = ["j"] * 2000

        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            reads = _flush_before_reads(monkeypatch, device, arrivals)
            device.type("x")
            started = time.monotonic()
            key = backend.read_key(timeout=0.05)
            elapsed = time.monotonic() - started

        assert key is None
        assert 1 < len(reads) < len(arrivals)
        assert elapsed < 0.3

    @pytest.mark.parametrize(
        "arrivals", [[ACTIVE_REPORT], ["j", ACTIVE_REPORT]], ids=["after-one-flush", "after-two-flushes"]
    )
    def test_fresh_report_is_not_mistaken_for_a_hangup(self, monkeypatch, arrivals):
        with TerminalDevice(VirtualTerminal("supported")) as device:
            backend = _protected_backend(device)
            device.terminal.alt_screen_mode = "silent"
            reads = _flush_before_reads(monkeypatch, device, arrivals)
            device.type("x")
            confirmed = backend.confirm_alternate_screen()

        assert reads == [b""] * len(arrivals)
        assert confirmed


@contextlib.contextmanager
def _line_buffering_on_before_read(
    device: TerminalDevice, *, armed: Callable[[], bool] = lambda: True
) -> Iterator[list[int]]:
    """Once input is reported ready while ``armed``, turn echo and line buffering on with a partial line waiting.

    Yields a list that gains the input descriptor when that happens. A read that wrongly waits for the end of the
    line gets one a second later, so the test fails instead of waiting forever.
    """
    real_select = select.select
    changed: list[int] = []
    wake_up = threading.Timer(1.0, device.type, args=("\r",))

    def select_then_change(rlist: list[int], wlist: list[int], xlist: list[int], timeout: float | None = None) -> Any:
        ready = real_select(rlist, wlist, xlist, timeout)
        if changed or device.fd not in ready[0] or not armed():
            return ready
        changed.append(device.fd)
        _turn_on(device.fd, termios.ICANON | termios.ECHO)
        termios.tcflush(device.fd, termios.TCIFLUSH)
        device.type("cat")
        wake_up.start()
        return ready

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(select, "select", select_then_change)
        try:
            yield changed
        finally:
            wake_up.cancel()
            if changed:
                wake_up.join()


class TestLineBufferingTurnedOnBeforeARead:
    def test_read_key_returns_at_its_timeout(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            with _line_buffering_on_before_read(device) as changed:
                device.type("x")
                started = time.monotonic()
                key = backend.read_key(timeout=0.05)
                elapsed = time.monotonic() - started

        assert changed
        assert key is None
        assert elapsed < 0.5

    def test_session_stops_without_waiting_for_the_end_of_the_line(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with (
            TerminalDevice(terminal) as device,
            ProtectedTerminal(_backend(device)) as protected,
            _line_buffering_on_before_read(
                device, armed=lambda: terminal.alternate_screen.endswith("constant: ")
            ) as changed,
        ):
            device.type_when_shown("Gravitational constant: ", "x")
            started = time.monotonic()
            with pytest.raises(ProtectionLostError) as raised:
                protected.read_hidden_line("Gravitational constant: ")
            elapsed = time.monotonic() - started

        assert changed
        assert str(raised.value) == HIDDEN_INPUT_LOST
        assert elapsed < 0.5
        assert terminal.normal_screen == PROMPT

    @pytest.mark.parametrize("nonblocking", [0, os.O_NONBLOCK], ids=["blocking", "nonblocking"])
    @pytest.mark.parametrize(("would_wait", "read"), [(False, "x"), (True, None)], ids=["key", "partial-line"])
    def test_reading_leaves_the_terminal_blocking_or_not_as_it_was(self, nonblocking, would_wait, read):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            before = fcntl.fcntl(device.fd, fcntl.F_GETFL) | nonblocking
            fcntl.fcntl(device.fd, fcntl.F_SETFL, before)
            with _line_buffering_on_before_read(device, armed=lambda: would_wait):
                device.type("x")
                key = backend.read_key(timeout=0.05)
            after = fcntl.fcntl(device.fd, fcntl.F_GETFL)

        assert key == read
        assert after == before


class TestDrainingBeforeRestoring:
    def test_output_is_resumed_before_a_change_that_may_wait_for_it(self, monkeypatch):
        real_tcflow = termios.tcflow
        real_tcsetattr = termios.tcsetattr
        paused = False
        waited: list[bool] = []

        def record_pause(fd: int, action: int) -> None:
            nonlocal paused
            real_tcflow(fd, action)
            paused = action == termios.TCOOFF

        def record_wait(fd: int, when: int, settings: list[Any]) -> None:
            # macOS waits here, without a limit, for output that is paused. A Linux pseudo-terminal never does.
            if when != termios.TCSANOW:
                waited.append(paused)
            real_tcsetattr(fd, termios.TCSANOW, settings)

        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            monkeypatch.setattr(termios, "tcflow", record_pause)
            monkeypatch.setattr(termios, "tcsetattr", record_wait)
            _stop_output(device.fd, device.fd)
            backend.restore_input()

        assert waited == [False]

    def test_input_that_never_pauses_does_not_delay_restoring(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            stop = threading.Event()

            def type_without_a_pause() -> None:
                stops_at = time.monotonic() + 3.0  # so a drain without a limit fails instead of never ending
                while not stop.is_set() and time.monotonic() < stops_at:
                    device.type(b"x" * 100)

            typist = threading.Thread(target=type_without_a_pause, daemon=True)
            typist.start()
            assert select.select([device.fd], [], [], 2.0)[0]
            started = time.monotonic()
            backend.restore_input()
            elapsed = time.monotonic() - started
            stop.set()
            _flush_until_typed(device, typist)
            echo = _echo_flags(device.fd)

        assert elapsed < 1.0
        assert echo

    def test_leaving_an_idle_terminal_reads_nothing(self, monkeypatch):
        real_read = os.read
        reads: list[int] = []

        with TerminalDevice(VirtualTerminal()) as device:

            def record_read(fd: int, size: int) -> bytes:
                if fd == device.fd:
                    reads.append(size)
                return real_read(fd, size)

            backend = _hidden_backend(device)
            monkeypatch.setattr(os, "read", record_read)
            backend.restore_input()

        assert reads == []


class _Flood:
    """An unfinished escape sequence of ``FLOOD_SIZE`` bytes, typed in the background until stopped."""

    def __init__(self, device: TerminalDevice, *, first: Callable[[], None] = lambda: None) -> None:
        self._device = device
        self._first = first
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._type, daemon=True)
        self.typed = 0

    def __enter__(self) -> _Flood:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._stop.set()
        while self._thread.is_alive():  # a full terminal keeps the last write waiting
            termios.tcflush(self._device.fd, termios.TCIFLUSH)
            self._thread.join(0.01)

    def _type(self) -> None:
        self._first()
        self._device.type(b"\x1b[")
        while self.typed < FLOOD_SIZE and not self._stop.is_set():
            self._device.type(b"1" * 1000)
            self.typed += 1000


class TestOversizedEscapeSequence:
    def test_read_key_returns_at_its_timeout_while_the_sequence_keeps_arriving(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            with _Flood(device) as flood:
                started = time.monotonic()
                key = backend.read_key(timeout=0.05)
                elapsed = time.monotonic() - started
                typed = flood.typed

        assert key is None
        assert elapsed < 0.3
        assert typed < FLOOD_SIZE

    def test_sequence_stays_one_key_across_timeouts(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type(b"\x1b[" + b"1" * 50)
            polls = [backend.read_key(timeout=0) for _ in range(20)]
            device.type(b"~x")
            keys = _read_keys(backend, 2)

        assert polls == [None] * 20
        assert keys == ["UNKNOWN", "x"]

    def test_alternate_screen_loss_is_detected_before_the_sequence_ends(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            backend = PosixTerminalBackend(device.fd, device.fd, reply_timeout=1.0)

            def lose_screen_once_prompted() -> None:
                while not terminal.alternate_screen.endswith("Epoch: "):
                    time.sleep(0.005)
                terminal.lose_alternate_screen()

            with (
                ProtectedTerminal(backend, screen_check_interval=0.05) as protected,
                _Flood(device, first=lose_screen_once_prompted) as flood,
            ):
                started = time.monotonic()
                with pytest.raises(ProtectionLostError) as raised:
                    protected.read_visible_line("Epoch: ")
                elapsed = time.monotonic() - started
                typed = flood.typed

        assert str(raised.value) == ALTERNATE_SCREEN_LOST
        assert elapsed < 1.0
        assert typed < FLOOD_SIZE

    @pytest.mark.parametrize(
        ("prefix", "suffix", "expected_for"),
        [
            pytest.param(b"\x1b[", b"~x", lambda _size: ["UNKNOWN", "x"], id="early-escape"),
            pytest.param(b"", b"x", lambda size: ["1"] * size + ["x"], id="no-escape"),
        ],
    )
    def test_typing_ahead_of_a_report_is_read_in_linear_time(self, prefix, suffix, expected_for):
        small = TYPED_AHEAD_SIZE // 10
        small_typed = prefix + b"1" * small + suffix
        large_typed = prefix + b"1" * TYPED_AHEAD_SIZE + suffix
        controller, device = pty.openpty()
        responder = threading.Thread(
            target=_answer_queries,
            args=(controller, [ACTIVE_REPORT, small_typed + ACTIVE_REPORT, large_typed + ACTIVE_REPORT]),
            daemon=True,
        )
        try:
            responder.start()
            backend = PosixTerminalBackend(device, device, reply_timeout=15.0)
            assert backend.enter_alternate_screen()
            assert backend.enable_hidden_input()

            started = time.monotonic()
            small_confirmed = backend.confirm_alternate_screen()
            small_elapsed = time.monotonic() - started
            small_keys = _keys_through(backend, "x", timeout=30.0) if small_confirmed else []

            started = time.monotonic()
            large_confirmed = backend.confirm_alternate_screen()
            large_elapsed = time.monotonic() - started
            large_keys = _keys_through(backend, "x", timeout=60.0) if large_confirmed else []
        finally:
            termios.tcflush(device, termios.TCIFLUSH)
            os.close(device)  # ends a responder still waiting to read or write
            responder.join(timeout=2.0)
            os.close(controller)

        assert small_confirmed
        assert small_keys == expected_for(small)
        assert large_confirmed
        assert large_keys == expected_for(TYPED_AHEAD_SIZE)
        # Ten times as much typing takes ~10x as long in O(N), versus ~100x in O(N^2).
        assert large_elapsed < max(small_elapsed * 40, 2.0)


class TestHiddenInputDuringTheObservation:
    def test_hidden_input_is_confirmed_again(self):
        with TerminalDevice(VirtualTerminal()) as device:
            confirmed = _hidden_backend(device).confirm_hidden_input()

        assert confirmed

    @pytest.mark.parametrize("flag", ["ECHO", "ECHONL"])
    def test_echo_turned_back_on_is_not_confirmed(self, flag):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            _turn_on(device.fd, getattr(termios, flag))
            confirmed = backend.confirm_hidden_input()

        assert not confirmed

    def test_unreadable_settings_are_not_confirmed(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            with FaultyTermios("unreadable"):
                confirmed = backend.confirm_hidden_input()

        assert not confirmed

    def test_redirected_input_is_not_confirmed(self):
        input_read, input_write = os.pipe()

        confirmed = PosixTerminalBackend(input_read, input_write).confirm_hidden_input()

        os.close(input_read)
        os.close(input_write)
        assert not confirmed


class _RecordingTerminal(VirtualTerminal):
    """A terminal that keeps the program's output exactly as it arrived."""

    def __init__(self) -> None:
        super().__init__("supported")
        self.output = b""

    def feed(self, output: bytes) -> bytes:
        self.output += output
        return super().feed(output)


class TestLinesShownDuringTheObservation:
    @pytest.mark.parametrize("flag", ["ONLCR", "OPOST"])
    def test_each_line_starts_at_the_left_edge_whatever_the_shell_set(self, flag):
        terminal = _RecordingTerminal()

        with TerminalDevice(terminal) as device:
            settings = termios.tcgetattr(device.fd)
            settings[1] &= ~getattr(termios, flag)
            termios.tcsetattr(device.fd, termios.TCSANOW, settings)
            before = device.input_settings()
            with ProtectedTerminal(_backend(device)) as protected:
                protected.write("January 24\nFebruary 9\n")
            after = device.input_settings()

        assert b"January 24\r\nFebruary 9\r\n" in terminal.output
        assert after == before

    @pytest.mark.skipif(not hasattr(termios, "OLCUC"), reason="OLCUC is not defined on this platform")
    def test_upper_case_output_left_over_from_the_shell_never_garbles_the_query(self):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            settings = termios.tcgetattr(device.fd)
            settings[1] = settings[1] & ~termios.OPOST | termios.OLCUC  # without OPOST, OLCUC changes nothing yet
            termios.tcsetattr(device.fd, termios.TCSANOW, settings)
            with ProtectedTerminal(_backend(device)) as protected:
                protected.write("January 24\n")
            oflag = termios.tcgetattr(device.fd)[1]

        assert terminal.alternate_screen == "January 24\n"
        assert not oflag & termios.OPOST
        assert oflag & termios.OLCUC


BYTE_ALTERING_FLAGS = [
    "ISTRIP",
    pytest.param("IUCLC", marks=pytest.mark.skipif(not hasattr(termios, "IUCLC"), reason="not defined here")),
    "IGNCR",
    "IXON",
]


class TestProtectedEntryDuringTheObservation:
    @pytest.mark.parametrize("flag", BYTE_ALTERING_FLAGS)
    def test_input_altered_after_the_prompt_stops_the_entry(self, flag):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with (
            TerminalDevice(terminal) as device,
            pytest.raises(ProtectionLostError) as raised,
            ProtectedTerminal(_backend(device)) as protected,
        ):
            device.type_when_shown(
                "Gravitational constant: ",
                "café under stars\r\x04",  # Ctrl-D ends an entry whose Enter never arrives
                first=lambda: _turn_on_iflag(device.fd, getattr(termios, flag)),
            )
            protected.read_hidden_line("Gravitational constant: ")

        assert str(raised.value) == HIDDEN_INPUT_LOST
        assert terminal.alternate_screen == "Gravitational constant: "
        assert terminal.normal_screen == PROMPT

    @pytest.mark.parametrize("flag", BYTE_ALTERING_FLAGS)
    def test_terminal_that_keeps_altering_input_is_refused(self, monkeypatch, flag):
        real_tcsetattr = termios.tcsetattr
        hazard = getattr(termios, flag)

        def keep_altering(fd: int, when: int, settings: list[Any]) -> None:
            real_tcsetattr(fd, when, [settings[0] | hazard, *settings[1:]])

        with TerminalDevice(VirtualTerminal()) as device:
            monkeypatch.setattr(termios, "tcsetattr", keep_altering)
            confirmed = _backend(device).enable_hidden_input()

        assert not confirmed

    def test_keys_typed_ahead_across_prompts_all_arrive(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:
            device.type("02\r2026\rcafé under stars\r")
            _end_input_if_stuck(device)
            entries = [
                protected.read_visible_line("Orbital model: "),
                protected.read_visible_line("Epoch: "),
                protected.read_hidden_line("Gravitational constant: "),
            ]

        assert entries == ["02", "2026", "café under stars"]
        assert terminal.alternate_screen == "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
        assert terminal.normal_screen == PROMPT

    def test_echo_turned_on_while_waiting_stops_after_one_key(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:

            def echo_on() -> None:
                _turn_on(device.fd, termios.ECHO)

            device.type_when_shown("Gravitational constant: ", f"{ENTRY}\r", first=echo_on)
            with pytest.raises(ProtectionLostError) as raised:
                protected.read_hidden_line("Gravitational constant: ")
            unread = device.read_input()

        assert str(raised.value) == HIDDEN_INPUT_LOST
        assert unread == f"{ENTRY[1:]}\n".encode()
        assert terminal.alternate_screen == f"Gravitational constant: {ENTRY}\n"
        assert terminal.normal_screen == PROMPT

    def test_echo_turned_on_while_idle_stops_without_waiting_for_a_key(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:

            def drop_echo() -> None:
                time.sleep(0.05)
                _turn_on(device.fd, termios.ECHO)

            dropper = threading.Thread(target=drop_echo, daemon=True)
            dropper.start()
            started = time.monotonic()
            with pytest.raises(ProtectionLostError) as raised:
                protected.read_hidden_line("Gravitational constant: ")
            elapsed = time.monotonic() - started
            dropper.join()

        assert str(raised.value) == HIDDEN_INPUT_LOST
        assert elapsed < 1.0
        assert terminal.alternate_screen == "Gravitational constant: "
        assert terminal.normal_screen == PROMPT

    def test_alternate_screen_dropped_while_idle_stops_without_waiting_for_a_key(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:

            def drop_screen() -> None:
                time.sleep(0.05)
                terminal.lose_alternate_screen()

            dropper = threading.Thread(target=drop_screen, daemon=True)
            dropper.start()
            started = time.monotonic()
            with pytest.raises(ProtectionLostError) as raised:
                protected.read_visible_line("Epoch: ")
            elapsed = time.monotonic() - started
            dropper.join()

        assert str(raised.value) == ALTERNATE_SCREEN_LOST
        assert elapsed < 1.0
        assert terminal.alternate_screen == "Epoch: "
        assert terminal.normal_screen == PROMPT

    def test_echo_turned_on_during_the_idle_alternate_screen_query_stops_before_the_next_key(self):
        class _EchoReturnsDuringIdleQuery(VirtualTerminal):
            def _answer_query(self) -> bytes:
                if self.alternate_screen.endswith("Gravitational constant: "):
                    _turn_on(device.fd, termios.ECHO)
                    return super()._answer_query() + ENTRY.encode()
                return super()._answer_query()

        terminal = _EchoReturnsDuringIdleQuery("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            backend = _RecordingBackend(device.fd, device.fd, reply_timeout=1.0)
            with ProtectedTerminal(backend) as protected:
                with pytest.raises(ProtectionLostError) as raised:
                    protected.read_hidden_line("Gravitational constant: ")
                keys = list(backend.keys)

        assert str(raised.value) == HIDDEN_INPUT_LOST
        assert keys == [None, None, None]

    def test_split_utf8_across_350ms_arrives_intact_in_hidden_entry(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:

            def type_split_phrase() -> None:
                device.type(b"caf\xc3")
                time.sleep(0.35)
                device.type(b"\xa9 under stars\r")

            typer = threading.Thread(target=type_split_phrase, daemon=True)
            typer.start()
            entry = protected.read_hidden_line("Gravitational constant: ")
            typer.join()

        assert entry == "café under stars"
        assert terminal.alternate_screen == "Gravitational constant: \n"
        assert terminal.normal_screen == PROMPT

    @pytest.mark.parametrize(
        ("read_line", "prompt", "expected_screen"),
        [
            pytest.param(
                ProtectedTerminal.read_hidden_line,
                "Gravitational constant: ",
                "Gravitational constant: ",
                id="hidden",
            ),
            pytest.param(
                ProtectedTerminal.read_visible_line,
                "Epoch: ",
                "Epoch: ca",
                id="visible",
            ),
        ],
    )
    def test_malformed_utf8_stops_entry_without_echoing_and_flushes_trailing_bytes(
        self, read_line, prompt, expected_screen
    ):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            backend = _backend(device)
            with pytest.raises(InvalidTerminalInputError) as raised, ProtectedTerminal(backend) as protected:
                device.type(b"ca\xfft\r")
                read_line(protected, prompt)
            unread = device.read_input(0.2)

        assert str(raised.value) == INVALID_INPUT_MESSAGE
        assert unread == b""
        assert terminal.alternate_screen == expected_screen
        assert terminal.normal_screen == PROMPT

    def test_istrip_is_cleared_during_entry_and_restored_afterward(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            _turn_on_iflag(device.fd, termios.ISTRIP)
            with ProtectedTerminal(_backend(device)) as protected:
                device.type("café under stars\r")
                entry = protected.read_hidden_line("Gravitational constant: ")
            iflag = termios.tcgetattr(device.fd)[0]

        assert entry == "café under stars"
        assert iflag & termios.ISTRIP

    @pytest.mark.skipif(not hasattr(termios, "IUCLC"), reason="IUCLC is not defined on this platform")
    def test_iuclc_is_cleared_during_entry_and_restored_afterward(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            _turn_on_iflag(device.fd, termios.IUCLC)
            with ProtectedTerminal(_backend(device)) as protected:
                device.type("Cafe Under Stars\r")
                entry = protected.read_hidden_line("Gravitational constant: ")
            iflag = termios.tcgetattr(device.fd)[0]

        assert entry == "Cafe Under Stars"
        assert iflag & termios.IUCLC

    def test_igncr_is_cleared_during_entry_and_restored_afterward(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            _turn_on_iflag(device.fd, termios.IGNCR)
            with ProtectedTerminal(_backend(device)) as protected:
                device.type("02\rx\n")
                entry = protected.read_visible_line("Orbital model: ")
            iflag = termios.tcgetattr(device.fd)[0]

        assert entry == "02"
        assert iflag & termios.IGNCR

    def test_ixon_ctrl_s_does_not_freeze_protection_checks_and_is_restored_afterward(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            _turn_on_iflag(device.fd, termios.IXON)
            with ProtectedTerminal(_backend(device)) as protected:

                def drop_echo_later() -> None:
                    time.sleep(0.2)
                    _turn_on(device.fd, termios.ECHO)

                device.type_when_shown("Gravitational constant: ", "\x13")
                dropper = threading.Thread(target=drop_echo_later, daemon=True)
                dropper.start()
                started = time.monotonic()
                with pytest.raises(ProtectionLostError) as raised:
                    protected.read_hidden_line("Gravitational constant: ")
                elapsed = time.monotonic() - started
                dropper.join()
            iflag = termios.tcgetattr(device.fd)[0]

        assert str(raised.value) == HIDDEN_INPUT_LOST
        assert elapsed < 1.0
        assert iflag & termios.IXON

    @pytest.mark.skipif(not hasattr(termios, "IUCLC"), reason="IUCLC is not defined on this platform")
    def test_iuclc_is_cleared_during_mid_session_type_ahead_and_restored_afterward(self):
        controller, device = pty.openpty()
        replies: list[bytes | None] = [ACTIVE_REPORT, b"Cafe Under Stars\r" + ACTIVE_REPORT]
        responder = threading.Thread(target=_answer_queries, args=(controller, replies))
        try:
            _turn_on_iflag(device, termios.IUCLC)
            responder.start()
            backend = PosixTerminalBackend(device, device, reply_timeout=1.0)
            assert backend.enter_alternate_screen()
            assert backend.enable_hidden_input()
            assert backend.confirm_alternate_screen()
            keys: list[str] = []
            while (key := backend.read_key(timeout=0.2)) != "ENTER":
                assert key is not None
                keys.append(key)
            backend.restore_input()
            iflag = termios.tcgetattr(device)[0]
        finally:
            responder.join(timeout=2.0)
            os.close(device)
            os.close(controller)

        assert "".join(keys) == "Cafe Under Stars"
        assert iflag & termios.IUCLC

    def test_reply_settings_clear_iflag_hazards_during_decrqm_and_restore_them(self, monkeypatch):
        hazards = termios.ISTRIP | int(getattr(termios, "IUCLC", 0)) | termios.IGNCR | termios.IXON
        real_write = os.write
        observed: list[int] = []
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            _turn_on_iflag(device.fd, hazards)

            def capture_iflag(fd: int, data: bytes) -> int:
                if fd == device.fd and data == b"\x1b[?1049$p":
                    observed.append(termios.tcgetattr(device.fd)[0] & hazards)
                return real_write(fd, data)

            monkeypatch.setattr(os, "write", capture_iflag)
            confirmed = _backend(device).enter_alternate_screen()
            after = termios.tcgetattr(device.fd)[0] & hazards

        assert confirmed
        assert observed == [0]
        assert after == hazards

    @pytest.mark.parametrize(
        ("typed", "first", "typed_later", "later"),
        [
            pytest.param(b"\xc3", None, b"x", "x", id="unfinished-utf8"),
            pytest.param(b"\x1b", None, b"[A", "[", id="lone-escape"),
            pytest.param(b"\x1b[", None, b"A", "A", id="unfinished-escape-sequence"),
            pytest.param(b"\x1b[" + b"1" * 50, None, b"\x1b[A", "UP", id="oversized-escape-sequence"),
            pytest.param(b"\x1bx", "ESCAPE", b"y", "y", id="key-after-an-escape"),
        ],
    )
    def test_restore_input_clears_python_buffers_even_without_hiding(
        self, monkeypatch, typed, first, typed_later, later
    ):
        monkeypatch.setattr(terminal_module, "_KEY_TIMEOUT", 5.0)  # far beyond any delay on a busy computer
        input_read, input_write = os.pipe()  # restoring leaves its unread bytes alone, unlike a hidden terminal's
        backend = PosixTerminalBackend(input_read, input_write)

        os.write(input_write, typed)
        before = backend.read_key(timeout=0.02)
        backend.restore_input()
        os.write(input_write, typed_later)
        after = backend.read_key(timeout=1.0)

        os.close(input_read)
        os.close(input_write)
        assert before == first
        assert after == later

    def test_restore_input_clears_typing_held_back_by_a_check_even_without_hiding(self):
        with TerminalDevice(VirtualTerminal("silent")) as device:
            backend = _backend(device)
            backend.enter_alternate_screen()
            device.type("cat\r")
            backend.confirm_alternate_screen()  # waits in vain for a reply, holding back what was typed

            first = backend.read_key(timeout=0.02)
            backend.restore_input()
            second = backend.read_key(timeout=0.02)

        assert first == "c"
        assert second is None

    def test_failed_tcsetattr_on_restore_still_flushes_and_propagates(self, monkeypatch):
        flushed: list[int] = []
        real_tcsetattr = termios.tcsetattr
        real_tcflush = termios.tcflush

        def spy_tcflush(fd: int, queue: int) -> None:
            flushed.append(queue)
            real_tcflush(fd, queue)

        def fail_on_restore(fd: int, when: int, attrs: list[object]) -> None:
            if attrs[3] & termios.ECHO:
                raise termios.error(5, "Input/output error")
            real_tcsetattr(fd, when, attrs)

        with TerminalDevice(VirtualTerminal("supported")) as device:
            backend = _hidden_backend(device)
            monkeypatch.setattr(termios, "tcflush", spy_tcflush)
            monkeypatch.setattr(termios, "tcsetattr", fail_on_restore)
            device.type(f"{ENTRY}\r")
            with pytest.raises(termios.error):
                backend.restore_input()
            unread = device.read_input(0.2)

        assert flushed == [termios.TCIFLUSH]
        assert unread == b""

    def test_failed_startup_clears_typed_ahead_before_next_session(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            backend = _backend(device)
            backend._typed_ahead = deque(b"leaked")
            with (
                FaultyTermios("refused", armed=lambda: QUERY in terminal.alternate_screen_requests),
                pytest.raises(HiddenInputRequiredError),
                ProtectedTerminal(backend),
            ):
                pass
            with ProtectedTerminal(backend) as later:
                device.type("02\r")
                entry = later.read_visible_line("Orbital model: ")

        assert entry == "02"
        assert "leaked" not in terminal.alternate_screen + terminal.normal_screen

    def test_keys_held_back_by_a_check_are_discarded_with_the_session(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            backend = _backend(device)
            with pytest.raises(EOFError), ProtectedTerminal(backend) as protected:
                device.type(f"c\x04{ENTRY}\r")  # arrives before the checks' replies, which hold it back
                protected.read_hidden_line("Gravitational constant: ")
            with ProtectedTerminal(backend) as later:
                device.type("02\r")
                entry = later.read_visible_line("Orbital model: ")

        assert entry == "02"
        assert ENTRY not in terminal.alternate_screen + terminal.normal_screen

    def test_alternate_screen_dropped_while_waiting_stops_before_echoing(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:
            device.type_when_shown("Epoch: ", "2026\r", first=terminal.lose_alternate_screen)
            with pytest.raises(ProtectionLostError) as raised:
                protected.read_visible_line("Epoch: ")

        assert str(raised.value) == ALTERNATE_SCREEN_LOST
        assert terminal.alternate_screen == "Epoch: "
        assert terminal.normal_screen == PROMPT

    def test_echo_turned_on_during_alternate_screen_check_stops_before_prompt(self):
        class _EchoReturnsDuringCheck(PosixTerminalBackend):
            def confirm_alternate_screen(self) -> bool:
                confirmed = super().confirm_alternate_screen()
                if confirmed:
                    _turn_on(self._input_fd, termios.ECHO)
                return confirmed

        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with (
            TerminalDevice(terminal) as device,
            ProtectedTerminal(_EchoReturnsDuringCheck(device.fd, device.fd, reply_timeout=QUICK_REPLY)) as protected,
            pytest.raises(ProtectionLostError) as raised,
        ):
            protected.read_hidden_line("Gravitational constant: ")

        assert str(raised.value) == HIDDEN_INPUT_LOST
        assert terminal.alternate_screen == ""
        assert terminal.normal_screen == PROMPT

    def test_input_flushed_between_select_and_read_does_not_block_or_falsely_eof(self, monkeypatch):
        real_select = select.select
        flushed = False

        with TerminalDevice(VirtualTerminal("supported")) as device:
            backend = _hidden_backend(device)

            def flush_once(rlist, wlist, xlist, timeout=None):
                nonlocal flushed
                result = real_select(rlist, wlist, xlist, timeout)
                if not flushed and device.fd in result[0]:
                    flushed = True
                    termios.tcflush(device.fd, termios.TCIFLUSH)
                return result

            monkeypatch.setattr(select, "select", flush_once)
            wake_up = threading.Timer(0.25, device.type, args=("z",))  # ends a read that wrongly blocks
            device.type("x")
            started = time.monotonic()
            wake_up.start()
            try:
                first = backend.read_key(timeout=0.05)
            finally:
                wake_up.cancel()
            elapsed = time.monotonic() - started
            device.type("y")
            second = backend.read_key(timeout=0.05)

        assert flushed
        assert first is None
        assert elapsed < 0.25
        assert second == "y"
