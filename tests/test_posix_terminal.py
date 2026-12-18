"""Confirming the alternate screen and hidden input on Linux and macOS terminals."""

from __future__ import annotations

import os
import select
import threading
import time

import pytest

from parade.terminal import PosixTerminalBackend, ProtectedTerminal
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


def _hidden_backend(device: TerminalDevice) -> PosixTerminalBackend:
    backend = _backend(device)
    assert backend.enable_hidden_input()
    return backend


def _read_keys(backend: PosixTerminalBackend, count: int) -> list[str]:
    return [backend.read_key() for _ in range(count)]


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

        assert read == "UNKNOWN"
        assert rest == "x"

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


class TestWrite:
    def test_text_appears_on_the_alternate_screen(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device:
            backend = _backend(device)
            backend.enter_alternate_screen()
            backend.write('Observation results\n\nEpoch 2026    "café"\n')

        assert terminal.alternate_screen == 'Observation results\n\nEpoch 2026    "café"\n'
        assert terminal.normal_screen == PROMPT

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


class TestProtectedEntry:
    def test_hidden_entry_arrives_whole_and_never_appears(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:
            device.type("dog\x15  café under starx\x7fs \r")
            entry = protected.read_hidden_line("Gravitational constant: ")

        assert entry == "  café under stars "
        assert terminal.alternate_screen == "Gravitational constant: \n"
        assert terminal.normal_screen == PROMPT

    def test_visible_entry_is_echoed_on_the_alternate_screen_only(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:
            device.type("2026\x1b[A\r")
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
