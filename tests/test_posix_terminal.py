"""Confirming the alternate screen and hidden input on Linux and macOS terminals."""

from __future__ import annotations

import os
import select
import threading
import time

import pytest

from parade.errors import HiddenInputRequiredError, InvalidTerminalInputError, ProtectionLostError
from parade.terminal import PosixTerminalBackend, ProtectedTerminal
from tests.faulty_termios import FaultyTermios
from tests.pty_harness import ENTER, LEAVE, QUERY, TerminalDevice, VirtualTerminal, pty, termios

QUICK_REPLY = 0.2
PROMPT = "fictional prompt$ "
ENTRY = "fictional-sentinel-phrase-42"
FAULTS = ["refused", "ignored", "unreadable", "unconfirmed"]
ACTIVE_REPORT = b"\x1b[?1049;1$y"
ALTERNATE_SCREEN_LOST = "Alternate screen lost during observation. Session stopped."
HIDDEN_INPUT_LOST = "Hidden input lost during observation. Session stopped."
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
        os.write(controller, reply)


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

    def test_delayed_csi_sequence_respects_poll_timeout_and_preserves_arrow_and_text(self):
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
        assert first_elapsed < 0.09
        assert second_elapsed < 0.09
        assert rest == "café under stars"

    def test_expired_bare_escape_leaves_later_ss3_bytes_as_text(self):
        with TerminalDevice(VirtualTerminal()) as device:
            backend = _hidden_backend(device)
            device.type(b"\x1b")
            first = backend.read_key(timeout=0.05)
            time.sleep(0.14)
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


def _end_input_once_shown(device: TerminalDevice, screen: str) -> None:
    """End the input once the alternate screen ends with ``screen``, or after a while if it never does.

    Should a key typed in advance go missing, the entry then fails instead of waiting forever.
    """
    device.type_when_shown(screen, "\x04", timeout=5.0)


class TestProtectedEntry:
    def test_hidden_entry_arrives_whole_and_never_appears(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:
            device.type("dog\x15  café under starx\x7fs \r")
            _end_input_once_shown(device, "Gravitational constant: \n")
            entry = protected.read_hidden_line("Gravitational constant: ")

        assert entry == "  café under stars "
        assert terminal.alternate_screen == "Gravitational constant: \n"
        assert terminal.normal_screen == PROMPT

    def test_visible_entry_is_echoed_on_the_alternate_screen_only(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:
            device.type("2026\x1b[A\r")
            _end_input_once_shown(device, "Epoch: 2026\n")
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


def _keys_until_end(backend: PosixTerminalBackend) -> list[str]:
    keys: list[str] = []
    while (key := backend.read_key()) != "EOF":
        keys.append(key)
    return keys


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
            before = termios.tcgetattr(device.fd)
            backend.confirm_alternate_screen()
            after = termios.tcgetattr(device.fd)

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


class TestProtectedEntryDuringTheObservation:
    def test_keys_typed_ahead_across_prompts_all_arrive(self):
        terminal = VirtualTerminal("supported", normal_screen=PROMPT)

        with TerminalDevice(terminal) as device, ProtectedTerminal(_backend(device)) as protected:
            device.type("02\r2026\rcafé under stars\r")
            _end_input_once_shown(device, "Gravitational constant: \n")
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
    def test_iuclc_is_cleared_during_startup_type_ahead_and_restored_afterward(self):
        controller, device = pty.openpty()
        responder = threading.Thread(target=_answer_queries, args=(controller, [b"Cafe Under Stars\r" + ACTIVE_REPORT]))
        try:
            _turn_on_iflag(device, termios.IUCLC)
            responder.start()
            backend = PosixTerminalBackend(device, device, reply_timeout=1.0)
            assert backend.enter_alternate_screen()
            assert backend.enable_hidden_input()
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

    def test_restore_input_clears_python_buffers_even_without_hiding(self):
        with TerminalDevice(VirtualTerminal("supported")) as device:
            backend = _backend(device)
            backend._unread = b"x"
            backend._typed_ahead = b"secret"
            backend._utf8_pending = b"\xc3"
            backend._escape_pending = b"\x1b["
            backend._escape_started = time.monotonic()
            backend._escape_overflow = True

            backend.restore_input()

            assert backend._unread is None
            assert backend._typed_ahead == b""
            assert backend._utf8_pending == b""
            assert backend._escape_pending == b""
            assert backend._escape_started is None
            assert backend._escape_overflow is False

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

        monkeypatch.setattr(termios, "tcflush", spy_tcflush)
        monkeypatch.setattr(termios, "tcsetattr", fail_on_restore)

        with TerminalDevice(VirtualTerminal("supported")) as device:
            backend = _hidden_backend(device)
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
            backend._typed_ahead = b"leaked"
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
            device.type("x")
            started = time.monotonic()
            first = backend.read_key(timeout=0.05)
            elapsed = time.monotonic() - started
            device.type("y")
            second = backend.read_key(timeout=0.05)

        assert flushed
        assert first is None
        assert elapsed < 0.5
        assert second == "y"
