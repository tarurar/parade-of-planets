"""Leaving the observer's terminal as it was, however an observation ends.

Every ending restores the input settings and then the previous screen: a
completed observation, cancellation with Ctrl-C or Ctrl-D, a termination
request from the system and an unexpected failure. No diagnostic repeats an
entry, a reading or the text of an exception, and nothing typed ahead reaches
the next program. A later session, in the same process or a new one, knows
nothing of an earlier one, so it can neither show nor detect a reused epoch.

Real terminal sessions use the module entry point, which behaves like the
installed command (see test_cli). Each runs the full orbital model 02
calculation at most once.
"""

from __future__ import annotations

import contextlib
import errno
import importlib.util
import os
import select
import signal
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import FrameType, ModuleType
from typing import Any

import pytest

from parade import cli, observatory
from parade.cli import _TerminationGuard, main
from parade.terminal import PosixTerminalBackend, ProtectedTerminal, WindowsTerminalBackend
from tests.fake_kernel32 import DEFAULT_INPUT_MODE, FakeKernel32, key_event
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import EPOCH_REMINDER
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026

if sys.platform != "win32":
    from tests.pty_harness import (
        ENTER,
        LEAVE,
        QUERY,
        TerminalDevice,
        TerminalSession,
        VirtualTerminal,
        assert_protected_requests,
        fcntl,
        pty,
        termios,
    )
    from tests.test_posix_terminal import _turn_on
    from tests.test_protected_sessions import SHELL, _environment, _files, _shows, _workspace

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

CONSTANT = CAFE_UNDER_STARS
SENTINEL = "secret sentinel boom"
TYPEAHEAD = "fictional-typeahead-42"
FLOOD = b"\rstarling\r" * 736  # 7360 bytes; Linux passes on at most 4095 at a time
PASSED_ON = 4095  # bytes
OBSERVATION_CANCELLED = "Observation cancelled.\n"
UNEXPECTED_FAILURE = "Unexpected failure. The observatory stopped.\n"
HIDDEN_INPUT_REQUIRED = "Hidden input required. Run this command in a terminal that can hide input.\n"
HIDDEN_INPUT_LOST = "Hidden input lost during observation. Session stopped.\n"
COPY_CHECK_PROMPT = "Copy check (enter copied phases, or press Enter to skip): "
RESULTS_FOOTER = "\nPress Enter to exit"
RESTORED = ["enter", "hide", "restore", "leave"]

TERMINATE = "TERMINATE"
BREAK = "BREAK"

ENTRIES = {
    "observe": ["02", "2026", "1", CONSTANT, CONSTANT, "c"],
    "interpret": ["02", "2026", "3", CONSTANT, "9"],
    "chart": ["02", "2026", CONSTANT, CONSTANT, "cat", "", ""],
    "read": ["02", "2026", CONSTANT, "24,9,9", ""],
}
COMMANDS = list(ENTRIES)

# "uat" at the epoch and constant of the reference chart "cat": u is January 31 in the reference observations.
LATER_CHART = ["02", "2026", CONSTANT, CONSTANT, "uat", "", ""]
LATER_CHART_SCREEN = (
    EPOCH_REMINDER + "Orbital model: 02\n"
    "Epoch: 2026\n"
    "Gravitational constant: \n"
    "Confirm gravitational constant: \n"
    "Constellation for epoch 2026: \n"
    "Epoch 2026    Orbital model 02\n"
    "January     31\n"
    "February     9\n"
    "March        9\n"
    f"{COPY_CHECK_PROMPT}\n"
    "Constellation for epoch 2027: \n"
)

MODULE_PARADE = [sys.executable, "-m", "parade"]
# The module entry point, with an epoch calculation that fails carrying the constant in its message.
FAILING_PARADE = [
    sys.executable,
    "-c",
    "import sys\n"
    "from parade import observatory\n"
    "from parade.cli import main\n"
    "def fail(normalized_constant_bytes, epoch, **kwargs):\n"
    f"    raise RuntimeError('{SENTINEL}: ' + normalized_constant_bytes.decode())\n"
    "observatory.derive_epoch_key = fail\n"
    "sys.exit(main())\n",
]


class _InterruptibleBackend(FakeTerminalBackend):
    """A fake terminal whose session can also end by a termination request or an unexpected fault.

    The key ``TERMINATE`` stands for the system asking the observatory to stop.
    The key ``BREAK`` stands for a fault whose message carries private text.
    """

    def read_key(self, timeout: float | None = None) -> str | None:
        key = super().read_key(timeout)
        if key == TERMINATE:
            signal.raise_signal(signal.SIGTERM)
            return super().read_key(timeout)
        if key == BREAK:
            raise RuntimeError(f"{SENTINEL}: {CONSTANT}")
        return key


class _FailsOnceBackend(FakeTerminalBackend):
    """A terminal that refuses each request in ``failures`` once and accepts it afterwards."""

    def _fail(self, request: str) -> None:
        if (error := self.failures.pop(request, None)) is not None:
            raise error


class _RepeatedTerminationBackend(_InterruptibleBackend):
    """A terminal whose observer asks again to stop while the screen is being restored."""

    def leave_alternate_screen(self) -> None:
        signal.raise_signal(signal.SIGTERM)
        super().leave_alternate_screen()


@pytest.fixture
def epoch_calculations(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Serve the recorded 2026 epoch result for the reference constant and list each epoch calculated."""
    calculations: list[int] = []

    def calculate(normalized_constant_bytes: bytes, epoch: int, **kwargs: object) -> bytes:
        assert (normalized_constant_bytes, epoch) == (CONSTANT.encode(), 2026)
        calculations.append(epoch)
        return CAFE_UNDER_STARS_2026

    monkeypatch.setattr(observatory, "derive_epoch_key", calculate)
    return calculations


@pytest.fixture
def termination_requests() -> Iterator[list[int]]:
    """Record termination requests reaching the handler in place before the observatory, instead of ending pytest."""
    requests: list[int] = []
    signals = [
        sig for name in ("SIGTERM", "SIGHUP", "SIGQUIT", "SIGINT") if (sig := getattr(signal, name, None)) is not None
    ]
    previous = {sig: signal.signal(sig, lambda signum, frame: requests.append(signum)) for sig in signals}
    yield requests
    for sig, handler in previous.items():
        signal.signal(sig, handler)


@pytest.fixture
def cli_with_ctrl_break(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The command line as loaded where Ctrl-Break sends a signal. Elsewhere than on Windows, SIGUSR1 stands in."""
    if not hasattr(signal, "SIGBREAK"):
        monkeypatch.setattr(signal, "SIGBREAK", signal.SIGUSR1, raising=False)
    spec = importlib.util.spec_from_file_location("cli_with_ctrl_break", cli.__file__)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)  # its dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def _fail(normalized_constant_bytes: bytes, epoch: int, **kwargs: object) -> bytes:
    raise RuntimeError(f"{SENTINEL}: {normalized_constant_bytes.decode()}")


def _request_termination(normalized_constant_bytes: bytes, epoch: int, **kwargs: object) -> bytes:
    signal.raise_signal(signal.SIGTERM)
    raise AssertionError("The observatory kept calculating after a termination request.")


def _typing_the_constant(entries: list[str]) -> list[str]:
    """Keys up to the middle of the hidden gravitational constant."""
    return keystrokes(*entries[: entries.index(CONSTANT)]) + list(CONSTANT[:8])


def _reading_shown(entries: list[str]) -> list[str]:
    """Keys up to the requested reading on the alternate screen."""
    return keystrokes(*(entries[:-1] if entries[-1] == "" and "cat" in entries else entries))


MOMENTS = {"typing the constant": _typing_the_constant, "reading shown": _reading_shown}
INTERRUPTIONS = {
    "ctrl-c": ("CTRL_C", 130, OBSERVATION_CANCELLED),
    "ctrl-d": ("EOF", 130, OBSERVATION_CANCELLED),
    "termination request": (TERMINATE, 143, OBSERVATION_CANCELLED),
    "unexpected failure": (BREAK, 1, UNEXPECTED_FAILURE),
}


@dataclass(frozen=True)
class Ended:
    status: int
    stdout: str
    stderr: str
    backend: FakeTerminalBackend


def _end(capsys: pytest.CaptureFixture[str], command: str, backend: FakeTerminalBackend) -> Ended:
    status = main([command], terminal=lambda: backend)

    captured = capsys.readouterr()
    return Ended(status, captured.out, captured.err, backend)


@pytest.mark.usefixtures("epoch_calculations", "termination_requests")
class TestEveryEndingRestoresTheTerminal:
    @pytest.mark.parametrize("command", COMMANDS)
    def test_completed_observation_restores_input_then_the_screen(self, capsys, command):
        dismiss = [] if command == "chart" else ["ENTER"]
        backend = _InterruptibleBackend(keys=[*keystrokes(*ENTRIES[command]), *dismiss])

        ended = _end(capsys, command, backend)

        assert ended.status == 0
        assert (ended.stdout, ended.stderr) == ("", "")
        assert backend.requests == RESTORED
        assert backend.normal_screen == ""
        assert not backend.on_alternate_screen
        assert not backend.input_hidden

    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.parametrize("moment", list(MOMENTS))
    @pytest.mark.parametrize("interruption", list(INTERRUPTIONS))
    def test_interrupted_observation_restores_input_then_the_screen(self, capsys, command, moment, interruption):
        key, status, diagnostic = INTERRUPTIONS[interruption]
        backend = _InterruptibleBackend(keys=[*MOMENTS[moment](ENTRIES[command]), key])

        ended = _end(capsys, command, backend)

        assert ended.status == status
        assert ended.stdout == ""
        assert ended.stderr == diagnostic
        assert backend.requests == RESTORED
        assert backend.normal_screen == ""
        assert not backend.on_alternate_screen
        assert not backend.input_hidden


@pytest.mark.usefixtures("epoch_calculations")
class TestTerminationRequest:
    @pytest.mark.parametrize("ending", [["ENTER"], [TERMINATE]], ids=["completed", "terminated"])
    def test_earlier_handler_is_back_after_the_observation(self, capsys, termination_requests, ending):
        backend = _InterruptibleBackend(keys=keystrokes(*ENTRIES["interpret"]) + ending)
        _end(capsys, "interpret", backend)

        signal.raise_signal(signal.SIGTERM)
        signal.raise_signal(signal.SIGINT)

        assert termination_requests == [signal.SIGTERM, signal.SIGINT]

    def test_repeated_request_does_not_interrupt_the_restoration(self, capsys, termination_requests):
        backend = _RepeatedTerminationBackend(keys=[*keystrokes(*ENTRIES["interpret"]), TERMINATE])

        ended = _end(capsys, "interpret", backend)

        assert ended.status == 143
        assert ended.stderr == OBSERVATION_CANCELLED
        assert backend.requests == RESTORED
        assert not backend.on_alternate_screen
        assert termination_requests == []

    def test_help_leaves_the_handler_alone(self, capsys, termination_requests):
        main(["--help"])

        signal.raise_signal(signal.SIGTERM)
        signal.raise_signal(signal.SIGINT)

        assert termination_requests == [signal.SIGTERM, signal.SIGINT]

    @posix_only
    def test_sighup_restores_the_terminal_and_returns_129(self, capsys, termination_requests):
        class _HangupBackend(FakeTerminalBackend):
            def read_key(self, timeout: float | None = None) -> str | None:
                signal.raise_signal(signal.SIGHUP)
                return super().read_key(timeout)

            def leave_alternate_screen(self) -> None:
                signal.raise_signal(signal.SIGTERM)
                super().leave_alternate_screen()

        backend = _HangupBackend(keys=keystrokes(*ENTRIES["interpret"]))

        ended = _end(capsys, "interpret", backend)

        assert ended.status == 128 + signal.SIGHUP
        assert ended.stderr == OBSERVATION_CANCELLED
        assert backend.requests == RESTORED
        assert not backend.on_alternate_screen
        assert not backend.input_hidden
        assert termination_requests == []
        signal.raise_signal(signal.SIGHUP)
        assert termination_requests == [signal.SIGHUP]

    def test_ctrl_break_restores_the_terminal_and_its_earlier_handler(self, capsys, cli_with_ctrl_break):
        class _CtrlBreakBackend(FakeTerminalBackend):
            def read_key(self, timeout: float | None = None) -> str | None:
                signal.raise_signal(signal.SIGBREAK)
                return super().read_key(timeout)

        backend = _CtrlBreakBackend(keys=keystrokes(*ENTRIES["interpret"]))
        requests: list[int] = []
        previous = signal.signal(signal.SIGBREAK, lambda signum, frame: requests.append(signum))
        try:
            status = cli_with_ctrl_break.main(["interpret"], terminal=lambda: backend)
            during = list(requests)
            signal.raise_signal(signal.SIGBREAK)
        finally:
            signal.signal(signal.SIGBREAK, previous)

        assert status == 128 + signal.SIGBREAK
        assert capsys.readouterr().err == OBSERVATION_CANCELLED
        assert backend.requests == RESTORED
        assert during == []
        assert requests == [signal.SIGBREAK]


@pytest.mark.usefixtures("epoch_calculations")
class TestFailedRestoration:
    def test_failed_input_restoration_still_leaves_the_alternate_screen(self, capsys):
        backend = FakeTerminalBackend(
            failures={"restore": OSError(SENTINEL)}, keys=[*keystrokes(*ENTRIES["read"]), "ENTER"]
        )

        ended = _end(capsys, "read", backend)

        assert ended.status == 1
        assert ended.stdout == ""
        assert ended.stderr == UNEXPECTED_FAILURE
        assert backend.requests == [*RESTORED, "restore"]
        assert not backend.on_alternate_screen

    def test_failed_screen_restoration_is_reported_without_details(self, capsys):
        backend = FakeTerminalBackend(
            failures={"leave": OSError(SENTINEL)}, keys=[*keystrokes(*ENTRIES["read"]), "ENTER"]
        )

        ended = _end(capsys, "read", backend)

        assert ended.status == 1
        assert ended.stdout == ""
        assert ended.stderr == UNEXPECTED_FAILURE
        assert backend.requests == [*RESTORED, "leave"]
        assert not backend.input_hidden

    @pytest.mark.parametrize("request_name", ["restore", "leave"])
    @pytest.mark.parametrize(
        ("ending", "status", "diagnostic"),
        [("ENTER", 1, UNEXPECTED_FAILURE), ("CTRL_C", 130, OBSERVATION_CANCELLED)],
        ids=["completed", "cancelled"],
    )
    def test_step_that_fails_once_is_the_only_one_repeated(self, capsys, request_name, ending, status, diagnostic):
        backend = _FailsOnceBackend(
            failures={request_name: OSError(SENTINEL)}, keys=[*keystrokes(*ENTRIES["read"]), ending]
        )

        ended = _end(capsys, "read", backend)

        assert (ended.status, ended.stderr) == (status, diagnostic)
        assert backend.requests == [*RESTORED, request_name]
        assert not backend.on_alternate_screen
        assert not backend.input_hidden

    @pytest.mark.parametrize(
        ("ending", "status", "diagnostic"),
        [("\r", 1, UNEXPECTED_FAILURE), ("\x04", 130, OBSERVATION_CANCELLED)],
        ids=["completed", "cancelled"],
    )
    def test_windows_console_that_fails_once_is_restored(self, capsys, ending, status, diagnostic):
        class _FailsOnce(FakeKernel32):
            def SetConsoleMode(self, handle: int, mode: int) -> int:
                self.restores_input_mode = DEFAULT_INPUT_MODE in self.set_mode_calls
                return super().SetConsoleMode(handle, mode)

            def SetConsoleActiveScreenBuffer(self, handle: int) -> int:
                self.restores_active_buffer = handle in self.set_active_calls
                return super().SetConsoleActiveScreenBuffer(handle)

        console = _FailsOnce(typed=f"{INTERPRET_TYPED}{ending}{TYPEAHEAD}\r")

        ended = main(["interpret"], terminal=lambda: WindowsTerminalBackend(console))

        assert ended == status
        assert capsys.readouterr().err == diagnostic
        assert console.set_mode_calls.count(DEFAULT_INPUT_MODE) == 2
        assert console.input_mode == DEFAULT_INPUT_MODE
        assert console.unread == ""
        assert console.shows_original_buffer
        assert console.open_handles == set()

    @posix_only
    @pytest.mark.parametrize("failures", [1, 2], ids=["one-refusal", "whole-first-attempt"])
    @pytest.mark.parametrize(
        ("ending", "status", "diagnostic"),
        [("\r", 1, UNEXPECTED_FAILURE), ("\x04", 130, OBSERVATION_CANCELLED)],
        ids=["completed", "cancelled"],
    )
    def test_posix_settings_refused_at_first_are_restored(
        self, capsys, monkeypatch, ending, status, diagnostic, failures
    ):
        refused = 0

        def refuse_at_first() -> None:
            nonlocal refused
            if refused < failures:
                refused += 1
                raise termios.error(5, "Input/output error")

        _before_restoring_echo(monkeypatch, refuse_at_first)
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            before = device.input_settings()
            device.type_when_shown("Orbital model: ", f"{INTERPRET_TYPED}{ending}{TYPEAHEAD}\r")
            ended = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            after = device.input_settings()
            unread = device.read_input(0.2)

        assert refused == failures
        assert ended == status
        assert capsys.readouterr().err == diagnostic
        assert after == before
        assert after[3] & termios.ECHO
        assert after[3] & termios.ICANON
        assert unread == b""
        assert_protected_requests(terminal.alternate_screen_requests)

    @pytest.mark.parametrize(
        ("ending", "echo_returns_at", "status", "diagnostic"),
        [
            pytest.param("\r", None, 1, UNEXPECTED_FAILURE, id="completed"),
            pytest.param("\x04", None, 130, OBSERVATION_CANCELLED, id="cancelled"),
            pytest.param("\r", len("02\r2026\r3\r"), 1, HIDDEN_INPUT_LOST, id="hidden-input-lost"),
        ],
    )
    def test_typing_a_windows_console_first_refuses_to_flush_is_flushed(
        self, capsys, ending, echo_returns_at, status, diagnostic
    ):
        class _RefusesFirstFlush(FakeKernel32):
            def FlushConsoleInputBuffer(self, handle: int) -> int:
                self.flushes_input = self.flush_attempts > 0
                return super().FlushConsoleInputBuffer(handle)

        console = _RefusesFirstFlush(typed=f"{INTERPRET_TYPED}{ending}{TYPEAHEAD}\r")
        if echo_returns_at is not None:
            console.while_waiting[echo_returns_at] = console.turn_echo_on

        ended = main(["interpret"], terminal=lambda: WindowsTerminalBackend(console))

        assert ended == status
        assert capsys.readouterr().err == diagnostic
        assert console.flush_attempts == 2
        assert console.set_mode_calls.count(DEFAULT_INPUT_MODE) == 1
        assert console.unread == ""
        assert console.input_mode == DEFAULT_INPUT_MODE

    @posix_only
    @pytest.mark.parametrize(
        ("ending", "echo_returns", "status", "diagnostic"),
        [
            pytest.param("\r", False, 1, UNEXPECTED_FAILURE, id="completed"),
            pytest.param("\x04", False, 130, OBSERVATION_CANCELLED, id="cancelled"),
            pytest.param("\r", True, 1, HIDDEN_INPUT_LOST, id="hidden-input-lost"),
        ],
    )
    def test_typing_a_posix_terminal_first_refuses_to_flush_is_flushed(
        self, capsys, monkeypatch, ending, echo_returns, status, diagnostic
    ):
        real_tcsetattr = termios.tcsetattr
        real_tcflush = termios.tcflush
        refused: list[str] = []
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:

            def type_ahead_and_refuse_flushing_restoration(fd: int, when: int, settings: list[Any]) -> None:
                if when == termios.TCSAFLUSH and settings[3] & termios.ECHO:
                    device.type(f"{TYPEAHEAD}\r")
                    assert select.select([device.fd], [], [], 2.0)[0]
                    refused.append("restoration")
                    _input_error()
                real_tcsetattr(fd, when, settings)

            def refuse_first_flush_after_it(fd: int, queue: int) -> None:
                if refused == ["restoration"]:
                    refused.append("flush")
                    _input_error()
                real_tcflush(fd, queue)

            monkeypatch.setattr(termios, "tcsetattr", type_ahead_and_refuse_flushing_restoration)
            monkeypatch.setattr(termios, "tcflush", refuse_first_flush_after_it)
            device.type_when_shown("Orbital model: ", "02\r2026\r3\r")
            device.type_when_shown(
                "Gravitational constant: ",
                f"{CONSTANT}\r9\r{ending}",
                first=(lambda: _turn_on(device.fd, termios.ECHO)) if echo_returns else None,
            )
            ended = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            after = device.input_settings()
            unread = device.read_input(0.2)

        assert ended == status
        assert capsys.readouterr().err == diagnostic
        assert refused == ["restoration", "flush"]
        assert unread == b""
        assert after[3] & termios.ECHO
        assert after[3] & termios.ICANON

    @posix_only
    def test_posix_screen_that_cannot_be_left_at_first_is_left(self, capsys, monkeypatch):
        real_write = os.write
        refused: list[bytes] = []

        def refuse_first_leaving(fd: int, data: bytes) -> int:
            if data == b"\x1b[?1049l" and not refused:
                refused.append(data)
                raise OSError(5, "Input/output error")
            return real_write(fd, data)

        monkeypatch.setattr(os, "write", refuse_first_leaving)
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            device.type_when_shown("Orbital model: ", f"{INTERPRET_TYPED}\x04")
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))

        assert len(refused) == 1
        assert status == 130
        assert not terminal.on_alternate_screen
        assert_protected_requests(terminal.alternate_screen_requests)

    @pytest.mark.parametrize(
        ("flag", "flushes", "observe", "expected"),
        [
            pytest.param(
                "flushes_input",
                2,
                lambda console: (console.input_mode, console.shows_original_buffer),
                (DEFAULT_INPUT_MODE, True),
                id="flushes-input",
            ),
            pytest.param(
                "restores_input_mode",
                2,
                lambda console: (console.unread, console.shows_original_buffer),
                ("", True),
                id="restores-input-mode",
            ),
            pytest.param(
                "restores_active_buffer",
                1,
                lambda console: (console.open_handles, console.input_mode),
                (set(), DEFAULT_INPUT_MODE),
                id="restores-active-buffer",
            ),
        ],
    )
    def test_windows_cleanup_failure_reports_safe_diagnostic_and_finishes_other_steps(
        self, capsys, flag, flushes, observe, expected
    ):
        console = FakeKernel32(
            typed="".join(f"{entry}\r" for entry in ENTRIES["read"]) + "\r",
            **{flag: False},
        )

        status = main(["read"], terminal=lambda: WindowsTerminalBackend(console))

        captured = capsys.readouterr()
        assert status == 1
        assert captured.out == ""
        assert captured.err == UNEXPECTED_FAILURE
        assert console.flush_attempts == flushes
        assert observe(console) == expected

    def test_windows_buffer_that_never_closes_reports_safe_diagnostic_and_finishes_other_steps(self, capsys):
        class _KeepsBuffersOpen(FakeKernel32):
            def CloseHandle(self, handle: int) -> int:
                self.closes_handles = handle not in self.buffers
                return super().CloseHandle(handle)

        console = _KeepsBuffersOpen(typed="".join(f"{entry}\r" for entry in ENTRIES["read"]) + "\r")

        status = main(["read"], terminal=lambda: WindowsTerminalBackend(console))

        captured = capsys.readouterr()
        assert status == 1
        assert captured.out == ""
        assert captured.err == UNEXPECTED_FAILURE
        assert console.close_attempts[-2:] == [*console.open_handles] * 2
        assert console.flush_attempts == 1
        assert console.shows_original_buffer
        assert console.input_mode == DEFAULT_INPUT_MODE

    @posix_only
    def test_sighup_during_posix_flush_finishes_restoration_and_returns_129(
        self, capsys, monkeypatch, termination_requests
    ):
        restorations = _before_restoring_echo(monkeypatch, lambda: signal.raise_signal(signal.SIGHUP))
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            device.type_when_shown("Orbital model: ", f"{INTERPRET_TYPED}\r{TYPEAHEAD}\r")
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            unread = device.read_input(0.2)
            lflag = termios.tcgetattr(device.fd)[3]

        captured = capsys.readouterr()
        assert status == 128 + signal.SIGHUP
        assert (captured.out, captured.err) == ("", OBSERVATION_CANCELLED)
        assert restorations == [termios.TCSAFLUSH]
        assert unread == b""
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON
        assert_protected_requests(terminal.alternate_screen_requests)
        assert terminal.normal_screen == ""
        assert termination_requests == []

    def test_sigterm_during_windows_flush_finishes_restoration_and_returns_143(self, capsys, termination_requests):
        class _SignallingKernel32(FakeKernel32):
            def FlushConsoleInputBuffer(self, handle: int) -> int:
                signal.raise_signal(signal.SIGTERM)
                return super().FlushConsoleInputBuffer(handle)

        console = _SignallingKernel32(typed=f"{INTERPRET_TYPED}\r{TYPEAHEAD}\r")

        status = main(["interpret"], terminal=lambda: WindowsTerminalBackend(console))

        captured = capsys.readouterr()
        assert status == 128 + signal.SIGTERM
        assert (captured.out, captured.err) == ("", OBSERVATION_CANCELLED)
        assert console.flush_attempts == 1
        assert console.unread == ""
        assert console.input_mode == DEFAULT_INPUT_MODE
        assert console.shows_original_buffer
        assert console.open_handles == set()
        assert termination_requests == []

    @posix_only
    def test_sigint_during_posix_flush_finishes_restoration_and_returns_130(
        self, capsys, monkeypatch, termination_requests
    ):
        restorations = _before_restoring_echo(monkeypatch, lambda: signal.raise_signal(signal.SIGINT))
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            device.type_when_shown("Orbital model: ", f"{INTERPRET_TYPED}\r{TYPEAHEAD}\r")
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            unread = device.read_input(0.2)
            lflag = termios.tcgetattr(device.fd)[3]

        captured = capsys.readouterr()
        assert status == 130
        assert (captured.out, captured.err) == ("", OBSERVATION_CANCELLED)
        assert restorations == [termios.TCSAFLUSH]
        assert unread == b""
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON
        assert_protected_requests(terminal.alternate_screen_requests)
        assert terminal.normal_screen == ""
        assert termination_requests == []

    def test_sigint_during_windows_flush_finishes_restoration_and_returns_130(self, capsys, termination_requests):
        class _SignallingKernel32(FakeKernel32):
            def FlushConsoleInputBuffer(self, handle: int) -> int:
                signal.raise_signal(signal.SIGINT)
                return super().FlushConsoleInputBuffer(handle)

        console = _SignallingKernel32(typed=f"{INTERPRET_TYPED}\r{TYPEAHEAD}\r")

        status = main(["interpret"], terminal=lambda: WindowsTerminalBackend(console))

        captured = capsys.readouterr()
        assert status == 130
        assert (captured.out, captured.err) == ("", OBSERVATION_CANCELLED)
        assert console.flush_attempts == 1
        assert console.unread == ""
        assert console.input_mode == DEFAULT_INPUT_MODE
        assert console.shows_original_buffer
        assert console.open_handles == set()
        assert termination_requests == []

    @posix_only
    def test_sigterm_after_reply_settings_restores_startup_tty_and_returns_143(
        self, capsys, monkeypatch, termination_requests
    ):
        real_tcsetattr = termios.tcsetattr

        def interrupt_after_reply_settings(fd: int, when: int, attrs: list[Any]) -> None:
            real_tcsetattr(fd, when, attrs)
            if not attrs[3] & termios.ECHO:
                signal.raise_signal(signal.SIGTERM)

        monkeypatch.setattr(termios, "tcsetattr", interrupt_after_reply_settings)
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            lflag = termios.tcgetattr(device.fd)[3]

        captured = capsys.readouterr()
        assert status == 143
        assert (captured.out, captured.err) == ("", OBSERVATION_CANCELLED)
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON
        assert not terminal.on_alternate_screen
        assert terminal.alternate_screen_requests[0] == ENTER
        assert terminal.alternate_screen_requests[-1] == LEAVE
        assert terminal.normal_screen == ""
        assert termination_requests == []

    @posix_only
    def test_sigterm_before_startup_finally_restores_startup_tty_and_returns_143(
        self, capsys, monkeypatch, termination_requests
    ):
        real_tcsetattr = termios.tcsetattr
        interrupted = False

        def interrupt_before_restore(fd: int, when: int, attrs: list[Any]) -> None:
            nonlocal interrupted
            if attrs[3] & termios.ECHO and not interrupted:
                interrupted = True
                signal.raise_signal(signal.SIGTERM)
            real_tcsetattr(fd, when, attrs)

        monkeypatch.setattr(termios, "tcsetattr", interrupt_before_restore)
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            lflag = termios.tcgetattr(device.fd)[3]

        captured = capsys.readouterr()
        assert status == 143
        assert (captured.out, captured.err) == ("", OBSERVATION_CANCELLED)
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON
        assert terminal.alternate_screen_requests == [ENTER, QUERY, LEAVE]
        assert terminal.normal_screen == ""
        assert termination_requests == []


def _before_restoring_echo(monkeypatch: pytest.MonkeyPatch, act: Callable[[], None]) -> list[int]:
    """Run ``act`` before each change that turns echo back on after the observation, listing how each applies."""
    real_tcsetattr = termios.tcsetattr
    changes: list[int] = []
    started = False

    def tcsetattr(fd: int, when: int, settings: list[Any]) -> None:
        nonlocal started
        if settings[3] & termios.ECHO and started:
            changes.append(when)
            act()
        started = started or bool(settings[3] & termios.ECHO)  # the startup query is the first to restore echo
        real_tcsetattr(fd, when, settings)

    monkeypatch.setattr(termios, "tcsetattr", tcsetattr)
    return changes


INTERPRET_TYPED = f"02\r2026\r3\r{CONSTANT}\r9\r"


class _CtrlCTrace:
    """Trace callbacks that deliver Ctrl-C once, as ``_sigint_at`` describes."""

    def __init__(self, function: Callable[..., Any], line: int, after: Callable[..., Any] | None) -> None:
        self._function = function.__code__
        self._line = line
        self._after = None if after is None else after.__code__
        self._armed = after is None
        self._lines_reached = 0

    def on_call(self, frame: FrameType, event: str, arg: object) -> Any:
        if frame.f_code is self._after:
            return self._on_return
        if frame.f_code is not self._function:
            return None
        self._interrupt_if_reached()
        return self._on_line

    def _on_return(self, frame: FrameType, event: str, arg: object) -> Any:
        self._armed = self._armed or event == "return"
        return self._on_return

    def _on_line(self, frame: FrameType, event: str, arg: object) -> Any:
        if self._armed and event == "line":
            self._lines_reached += 1
            self._interrupt_if_reached()
        return self._on_line

    def _interrupt_if_reached(self) -> None:
        if self._armed and self._lines_reached == self._line:
            sys.settrace(None)
            signal.raise_signal(signal.SIGINT)


@contextlib.contextmanager
def _sigint_at(function: Callable[..., Any], line: int, *, after: Callable[..., Any] | None = None) -> Iterator[None]:
    """Deliver Ctrl-C as ``function`` is about to run its ``line``-th line, or as it is entered if ``line`` is 0.

    With ``after``, count only the lines that run once that function has returned.
    """
    earlier = sys.gettrace()
    sys.settrace(_CtrlCTrace(function, line, after).on_call)
    try:
        yield
    finally:
        interrupted = sys.gettrace() is None
        sys.settrace(earlier)
    assert interrupted


@pytest.fixture
def interrupting_ctrl_c() -> Iterator[None]:
    """Make Ctrl-C raise ``KeyboardInterrupt`` even if pytest was started with it ignored, as in the background."""
    previous = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, previous)


@pytest.mark.usefixtures("interrupting_ctrl_c")
class TestCtrlCOutsideTheCleanupGuard:
    @pytest.mark.parametrize(
        ("function", "line", "after"),
        [
            pytest.param(ProtectedTerminal.__enter__, 1, ProtectedTerminal._protect, id="protected"),
            pytest.param(ProtectedTerminal.__enter__, 2, ProtectedTerminal._protect, id="active"),
            pytest.param(ProtectedTerminal._release, 2, None, id="leaving"),
            pytest.param(ProtectedTerminal._release, 3, None, id="before-the-guard"),
        ],
    )
    def test_session_restores_the_terminal_once(self, function, line, after):
        backend = FakeTerminalBackend()

        with (
            pytest.raises(KeyboardInterrupt),
            _sigint_at(function, line, after=after),
            ProtectedTerminal(backend) as protected,
        ):
            protected.write("Phase 24")

        assert backend.requests == RESTORED
        assert not backend.on_alternate_screen
        assert not backend.input_hidden

    def test_closing_finishes_a_restoration_interrupted_before_its_second_attempt(self):
        backend = _FailsOnceBackend(failures={"restore": OSError(SENTINEL)})

        with (
            pytest.raises(KeyboardInterrupt),
            _sigint_at(ProtectedTerminal._release, 6),
            contextlib.closing(ProtectedTerminal(backend)) as closing,
            closing,
        ):
            pass

        assert backend.requests == [*RESTORED, "restore"]
        assert not backend.input_hidden


@posix_only
@pytest.mark.usefixtures("epoch_calculations")
class TestCtrlCBetweenProtectionAndCleanup:
    @pytest.mark.parametrize("line", [1, 2])
    def test_just_after_the_protections_hold_restores_the_terminal(self, capsys, termination_requests, line):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            before = device.input_settings()
            with _sigint_at(ProtectedTerminal.__enter__, line, after=ProtectedTerminal._protect):
                status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            after = device.input_settings()

        assert status == 130
        assert capsys.readouterr().err == OBSERVATION_CANCELLED
        assert after == before
        assert terminal.alternate_screen_requests == [ENTER, QUERY, LEAVE]
        assert termination_requests == []

    @pytest.mark.parametrize(
        ("function", "line"),
        [
            *((ProtectedTerminal.__exit__, line) for line in range(2)),
            *((ProtectedTerminal._release, line) for line in range(10)),
        ],
        ids=lambda value: getattr(value, "__name__", str(value)),
    )
    def test_while_leaving_a_completed_observation_restores_the_terminal_once(
        self, capsys, termination_requests, function, line
    ):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            before = device.input_settings()
            device.type_when_shown("Orbital model: ", f"{INTERPRET_TYPED}\r")
            with _sigint_at(function, line):
                status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            after = device.input_settings()

        assert status == 130
        assert capsys.readouterr().err == OBSERVATION_CANCELLED
        assert after == before
        assert_protected_requests(terminal.alternate_screen_requests)
        signal.raise_signal(signal.SIGINT)
        assert termination_requests == [signal.SIGINT]


@posix_only
@pytest.mark.usefixtures("epoch_calculations")
class TestCtrlCWhileTheGuardIsLeft:
    @pytest.mark.parametrize("line", [0, 1])
    def test_every_earlier_handler_and_the_terminal_are_back(self, capsys, termination_requests, line):
        guarded = [signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGINT]
        earlier = [signal.getsignal(sig) for sig in guarded]
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            before = device.input_settings()
            device.type_when_shown("Orbital model: ", f"{INTERPRET_TYPED}\r")
            with _sigint_at(_TerminationGuard.__exit__, line):
                status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            after = device.input_settings()

        assert status == 130
        assert capsys.readouterr().err == OBSERVATION_CANCELLED
        assert [signal.getsignal(sig) for sig in guarded] == earlier
        assert after == before
        assert_protected_requests(terminal.alternate_screen_requests)
        assert termination_requests == []


def _refuse_flags() -> None:
    raise OSError(5, "Input/output error")


@posix_only
@pytest.mark.usefixtures("termination_requests")
class TestReadThatCannotMakeTheTerminalBlockAgain:
    @pytest.mark.parametrize(
        ("disturb", "disturbances", "status", "diagnostic"),
        [
            pytest.param(lambda: signal.raise_signal(signal.SIGINT), 1, 130, OBSERVATION_CANCELLED, id="ctrl-c"),
            pytest.param(_refuse_flags, 1, 1, UNEXPECTED_FAILURE, id="refused-once"),
            pytest.param(_refuse_flags, 2, 1, UNEXPECTED_FAILURE, id="refused-during-cleanup-too"),
        ],
    )
    def test_terminal_blocks_again_after_the_session(
        self, capsys, monkeypatch, disturb, disturbances, status, diagnostic
    ):
        real_fcntl = fcntl.fcntl
        disturbed = 0
        terminal = VirtualTerminal("supported")

        def disturb_before_blocking_again(fd: int, command: int, flags: int = 0) -> int:
            nonlocal disturbed
            restoring = command == fcntl.F_SETFL and not flags & os.O_NONBLOCK
            if restoring and disturbed < disturbances and terminal.alternate_screen.endswith("Orbital model: "):
                disturbed += 1
                disturb()
            return real_fcntl(fd, command, flags)

        with TerminalDevice(terminal) as device:
            duplicate = os.dup(device.fd)
            before = real_fcntl(device.fd, fcntl.F_GETFL)
            monkeypatch.setattr(fcntl, "fcntl", disturb_before_blocking_again)
            # Ctrl-D ends the input if the read is never disturbed, so the test then fails instead of waiting forever.
            device.type_when_shown("Orbital model: ", "0\x04")
            ended = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            after = [real_fcntl(fd, fcntl.F_GETFL) for fd in (device.fd, duplicate)]
            os.close(duplicate)

        assert disturbed == disturbances
        assert ended == status
        assert capsys.readouterr().err == diagnostic
        assert not before & os.O_NONBLOCK
        # macOS sets the kernel-only FWASWRITTEN bit (0x10000) in F_GETFL after the first write.
        user_flags = os.O_ACCMODE | os.O_NONBLOCK | os.O_APPEND
        assert [flags & user_flags for flags in after] == [before & user_flags, before & user_flags]
        assert not terminal.on_alternate_screen


def _input_error() -> None:
    raise termios.error(5, "Input/output error")


@posix_only
class TestInterruptedRefusalOfHiddenInput:
    @pytest.mark.parametrize(
        ("disturb", "status", "diagnostic"),
        [
            pytest.param(_input_error, 1, HIDDEN_INPUT_REQUIRED, id="input-error"),
            pytest.param(lambda: signal.raise_signal(signal.SIGINT), 130, OBSERVATION_CANCELLED, id="ctrl-c"),
        ],
    )
    def test_settings_not_restored_at_first_are_restored_on_leaving(
        self, capsys, monkeypatch, termination_requests, disturb, status, diagnostic
    ):
        real_tcsetattr = termios.tcsetattr
        echo_off_requests = 0
        disturbances = 0

        def keep_echo_and_disturb_restoration(fd: int, when: int, settings: list[Any]) -> None:
            nonlocal echo_off_requests, disturbances
            if not settings[3] & termios.ECHO:
                echo_off_requests += 1
                if echo_off_requests > 1:  # the first belongs to the alternate screen query
                    settings = [*settings[:3], settings[3] | termios.ECHO, *settings[4:]]
            elif echo_off_requests > 1 and not disturbances:
                disturbances += 1
                disturb()
            real_tcsetattr(fd, when, settings)

        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            before = device.input_settings()
            monkeypatch.setattr(termios, "tcsetattr", keep_echo_and_disturb_restoration)
            ended = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            after = device.input_settings()

        assert disturbances == 1
        assert ended == status
        assert capsys.readouterr().err == diagnostic
        assert after == before
        assert terminal.alternate_screen_requests == [ENTER, QUERY, LEAVE]
        assert termination_requests == []


@posix_only
class TestSignalWhileTheGuardChangesHandlers:
    @pytest.mark.parametrize("changed", range(1, 9))
    def test_every_earlier_handler_is_back(self, capsys, monkeypatch, termination_requests, changed):
        guarded = [signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGINT]
        earlier = [signal.getsignal(sig) for sig in guarded]
        real_signal = signal.signal
        changes = 0

        def interrupt_after_change(signum: int, handler: Any) -> Any:
            nonlocal changes
            previous = real_signal(signum, handler)
            changes += 1
            if changes == changed:  # four handlers are installed, then four are put back
                signal.raise_signal(signal.SIGTERM if changed <= 4 else signal.SIGINT)
            return previous

        monkeypatch.setattr(signal, "signal", interrupt_after_change)

        main(["interpret"], terminal=FakeTerminalBackend)

        assert changes >= changed
        assert [signal.getsignal(sig) for sig in guarded] == earlier

    def test_ctrl_c_just_after_registration_cancels_before_touching_the_terminal(
        self, capsys, monkeypatch, termination_requests
    ):
        real_signal = signal.signal
        interrupted = False

        def interrupt_after_registration(signum: int, handler: Any) -> Any:
            nonlocal interrupted
            previous = real_signal(signum, handler)
            if signum == signal.SIGINT and not interrupted:
                interrupted = True
                signal.raise_signal(signal.SIGINT)
            return previous

        monkeypatch.setattr(signal, "signal", interrupt_after_registration)
        backend = FakeTerminalBackend()

        ended = _end(capsys, "interpret", backend)

        assert (ended.status, ended.stderr) == (130, OBSERVATION_CANCELLED)
        assert backend.requests == []
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGINT):
            signal.raise_signal(sig)
        assert termination_requests == [signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGINT]


def _type_flood(device: TerminalDevice) -> None:
    """Type ``FLOOD`` and wait until Linux holds back the rest, so turning echo on next echoes none of it."""
    device.type(FLOOD)
    deadline = time.monotonic() + 2.0
    while int.from_bytes(fcntl.ioctl(device.fd, termios.FIONREAD, bytes(4)), sys.byteorder) < PASSED_ON:
        assert time.monotonic() < deadline
        time.sleep(0.001)


@posix_only
@pytest.mark.usefixtures("termination_requests")
class TestTypingLeftUnreadAtAPosixTerminal:
    def _interpret(self, typed: str) -> tuple[int, bytes, int, VirtualTerminal]:
        terminal = VirtualTerminal("supported")
        with TerminalDevice(terminal) as device:
            device.type_when_shown("Orbital model: ", typed)
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            unread = device.read_input(0.2)
            lflag = termios.tcgetattr(device.fd)[3]
        return status, unread, lflag, terminal

    @pytest.mark.usefixtures("epoch_calculations")
    @pytest.mark.parametrize(("ending", "status"), [("\r", 0), ("\x04", 130)], ids=["completed", "cancelled"])
    def test_typing_while_the_settings_are_restored_never_reaches_the_next_program(self, monkeypatch, ending, status):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:

            def type_ahead() -> None:
                device.type(f"{TYPEAHEAD}\r")
                assert select.select([device.fd], [], [], 2.0)[0]

            restorations = _before_restoring_echo(monkeypatch, type_ahead)
            device.type_when_shown("Orbital model: ", f"{INTERPRET_TYPED}{ending}")
            ended = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            unread = device.read_input(0.2)
            lflag = termios.tcgetattr(device.fd)[3]

        assert ended == status
        assert len(restorations) == 1
        assert unread == b""
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON

    @pytest.mark.usefixtures("epoch_calculations")
    @pytest.mark.parametrize(("ending", "status"), [("\r", 1), ("\x04", 130)], ids=["completed", "cancelled"])
    def test_typing_between_separate_restoration_steps_never_reaches_the_next_program(
        self, monkeypatch, ending, status
    ):
        real_tcsetattr = termios.tcsetattr
        refused = False
        typed_after: list[int] = []
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:

            def refuse_flushing_restoration_and_type_after_the_other(fd: int, when: int, settings: list[Any]) -> None:
                nonlocal refused
                if when == termios.TCSAFLUSH and settings[3] & termios.ECHO:
                    refused = True
                    _input_error()
                real_tcsetattr(fd, when, settings)
                if refused and settings[3] & termios.ECHO:
                    typed_after.append(when)
                    device.type(f"{TYPEAHEAD}\r")
                    assert select.select([device.fd], [], [], 2.0)[0]

            monkeypatch.setattr(termios, "tcsetattr", refuse_flushing_restoration_and_type_after_the_other)
            device.type_when_shown("Orbital model: ", f"{INTERPRET_TYPED}{ending}")
            ended = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            unread = device.read_input(0.2)
            lflag = termios.tcgetattr(device.fd)[3]

        assert ended == status
        assert typed_after == [termios.TCSANOW]
        assert unread == b""
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON

    def test_typing_after_ctrl_d_never_reaches_the_next_program(self, capsys):
        typed = f"02\r2026\r3\r{CONSTANT[:8]}\x04{CONSTANT[8:]}\r9\r{TYPEAHEAD}\r"

        status, unread, lflag, terminal = self._interpret(typed)

        assert status == 130
        assert capsys.readouterr().err == OBSERVATION_CANCELLED
        assert unread == b""
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON
        assert_protected_requests(terminal.alternate_screen_requests)
        assert terminal.normal_screen == ""

    @pytest.mark.parametrize(
        ("calculation", "status", "diagnostic"),
        [(_request_termination, 143, OBSERVATION_CANCELLED), (_fail, 1, UNEXPECTED_FAILURE)],
        ids=["termination request", "unexpected failure"],
    )
    def test_typing_ahead_of_a_stopped_calculation_never_reaches_the_next_program(
        self, capsys, monkeypatch, calculation, status, diagnostic
    ):
        monkeypatch.setattr(observatory, "derive_epoch_key", calculation)

        ended, unread, lflag, terminal = self._interpret(f"{INTERPRET_TYPED}{TYPEAHEAD}\r")

        captured = capsys.readouterr()
        assert ended == status
        assert (captured.out, captured.err) == ("", diagnostic)
        assert unread == b""
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON
        assert_protected_requests(terminal.alternate_screen_requests)
        assert terminal.normal_screen == ""

    @pytest.mark.skipif(
        sys.platform != "linux", reason="needs a pseudo-terminal that holds back what it cannot pass on"
    )
    @pytest.mark.parametrize(
        ("failures", "error"),
        [(0, None), (1, errno.EIO), (1, errno.EAGAIN)],
        ids=["readable", "one-failed-read", "one-read-that-would-wait"],
    )
    def test_typing_beyond_what_the_terminal_passes_on_never_reaches_the_next_program(
        self, capsys, monkeypatch, failures, error
    ):
        real_read = os.read
        failed = 0
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        with TerminalDevice(terminal) as device:

            def fail_at_first(fd: int, size: int) -> bytes:
                nonlocal failed
                if fd == device.fd and failed < failures:
                    failed += 1
                    raise OSError(error, os.strerror(error))
                return real_read(fd, size)

            def flood_and_request_termination(*args: object, **kwargs: object) -> bytes:
                device.type(FLOOD)
                monkeypatch.setattr(os, "read", fail_at_first)
                assert select.select([device.fd], [], [], 2.0)[0]
                return _request_termination(b"", 2026)

            monkeypatch.setattr(observatory, "derive_epoch_key", flood_and_request_termination)
            device.type_when_shown("Orbital model: ", INTERPRET_TYPED)
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            unread = device.read_input(0.2)
            lflag = termios.tcgetattr(device.fd)[3]

        assert status == 143
        assert failed == failures
        assert capsys.readouterr().err == OBSERVATION_CANCELLED
        assert unread == b""
        assert lflag & termios.ECHO
        assert "starling" not in terminal.alternate_screen
        assert terminal.normal_screen == SHELL

    @pytest.mark.skipif(
        sys.platform != "linux", reason="needs a pseudo-terminal that holds back what it cannot pass on"
    )
    @pytest.mark.parametrize("screen_lost", [False, True], ids=["screen-held", "screen-lost-too"])
    def test_typing_held_back_when_echo_returns_never_appears(self, capsys, monkeypatch, screen_lost):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        with TerminalDevice(terminal) as device:

            def flood_and_lose_protection(*args: object, **kwargs: object) -> bytes:
                _type_flood(device)
                if screen_lost:
                    deadline = time.monotonic() + 2.0
                    while not terminal.alternate_screen.endswith("\n"):
                        assert time.monotonic() < deadline
                        time.sleep(0.005)
                    terminal.lose_alternate_screen()
                _turn_on(device.fd, termios.ECHO)
                return CAFE_UNDER_STARS_2026

            monkeypatch.setattr(observatory, "derive_epoch_key", flood_and_lose_protection)
            device.type_when_shown("Orbital model: ", INTERPRET_TYPED)
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            unread = device.read_input(0.2)
            lflag = termios.tcgetattr(device.fd)[3]

        assert status == 1
        assert capsys.readouterr().err == HIDDEN_INPUT_LOST
        assert unread == b""
        assert "starling" not in terminal.alternate_screen
        assert terminal.normal_screen == SHELL
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON

    @pytest.mark.skipif(
        sys.platform != "linux", reason="needs a pseudo-terminal that holds back what it cannot pass on"
    )
    @pytest.mark.parametrize("fault", ["refused", "ignored"])
    @pytest.mark.parametrize("failures", [1, None], ids=["once", "always"])
    def test_typing_held_back_never_appears_when_hiding_again_fails(self, capsys, monkeypatch, fault, failures):
        real_tcsetattr = termios.tcsetattr
        failed = 0
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        with TerminalDevice(terminal) as device:

            def fail_to_hide(fd: int, when: int, settings: list[Any]) -> None:
                nonlocal failed
                if settings[3] & termios.ECHO or failed == failures:
                    real_tcsetattr(fd, when, settings)
                    return
                failed += 1
                if fault == "refused":
                    _input_error()

            def flood_and_lose_protection(*args: object, **kwargs: object) -> bytes:
                _type_flood(device)
                _turn_on(device.fd, termios.ECHO)
                monkeypatch.setattr(termios, "tcsetattr", fail_to_hide)
                return CAFE_UNDER_STARS_2026

            monkeypatch.setattr(observatory, "derive_epoch_key", flood_and_lose_protection)
            device.type_when_shown("Orbital model: ", INTERPRET_TYPED)
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            unread = device.read_input(0.2)
            lflag = termios.tcgetattr(device.fd)[3]

        assert failed == (failures or 2)
        assert status == 1
        assert capsys.readouterr().err == HIDDEN_INPUT_LOST
        assert unread == b""
        assert "starling" not in terminal.alternate_screen
        assert terminal.normal_screen == SHELL
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON

    def test_typing_after_hidden_input_is_lost_never_reaches_the_next_program(self, capsys):
        terminal = VirtualTerminal("supported")
        with TerminalDevice(terminal) as device:
            device.type_when_shown("Orbital model: ", "02\r2026\r3\r")
            # Echo comes back on, as after stty echo in another shell, while the constant is typed: the
            # session stops after its first key, and the rest of the constant waits unread in the terminal.
            device.type_when_shown(
                "Gravitational constant: ",
                f"{CONSTANT}\r9\r{TYPEAHEAD}\r",
                first=lambda: _turn_on(device.fd, termios.ECHO),
            )
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            unread = device.read_input(0.2)
            lflag = termios.tcgetattr(device.fd)[3]

        assert status == 1
        assert capsys.readouterr().err == HIDDEN_INPUT_LOST
        assert unread == b""
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON
        assert terminal.normal_screen == ""


class _TypesWhileRestored(FakeKernel32):
    """A console whose observer types just before and just after the original input mode returns."""

    def SetConsoleMode(self, handle: int, mode: int) -> int:
        if mode != DEFAULT_INPUT_MODE:
            return super().SetConsoleMode(handle, mode)
        self._type_ahead()
        changed = super().SetConsoleMode(handle, mode)
        self._type_ahead()
        return changed

    def _type_ahead(self) -> None:
        self._events.extend(key_event(character) for character in TYPEAHEAD)


class TestTypingLeftUnreadAtAWindowsConsole:
    @pytest.mark.usefixtures("epoch_calculations")
    @pytest.mark.parametrize(("ending", "status"), [("\r", 0), ("\x04", 130)], ids=["completed", "cancelled"])
    def test_typing_while_the_mode_is_restored_never_reaches_the_next_program(self, ending, status):
        console = _TypesWhileRestored(typed=f"{INTERPRET_TYPED}{ending}")

        ended = main(["interpret"], terminal=lambda: WindowsTerminalBackend(console))

        assert ended == status
        assert console.unread == ""
        assert console.input_mode == DEFAULT_INPUT_MODE

    def test_typing_ahead_of_a_failed_calculation_never_reaches_the_next_program(self, capsys, monkeypatch):
        monkeypatch.setattr(observatory, "derive_epoch_key", _fail)
        console = FakeKernel32(typed=f"{INTERPRET_TYPED}{TYPEAHEAD}\r")

        status = main(["interpret"], terminal=lambda: WindowsTerminalBackend(console))

        assert status == 1
        assert capsys.readouterr().err == UNEXPECTED_FAILURE
        assert console.unread == ""
        assert console.input_mode == DEFAULT_INPUT_MODE
        assert console.shows_original_buffer


@pytest.mark.usefixtures("termination_requests")
class TestLaterSessionInTheSameProcess:
    @pytest.mark.parametrize(
        "ending",
        ["ENTER", "CTRL_C", "EOF", TERMINATE, BREAK],
        ids=["completed", "ctrl-c", "ctrl-d", "termination request", "unexpected failure"],
    )
    def test_knows_nothing_of_the_earlier_observation(self, capsys, epoch_calculations, ending):
        keys = keystrokes(*ENTRIES["chart"]) if ending == "ENTER" else [*_reading_shown(ENTRIES["chart"]), ending]
        main(["chart"], terminal=lambda: _InterruptibleBackend(keys=keys))
        capsys.readouterr()
        earlier_calculations = list(epoch_calculations)
        later = _InterruptibleBackend(keys=keystrokes(*LATER_CHART))

        ended = _end(capsys, "chart", later)

        assert earlier_calculations == [2026]
        assert ended.status == 0
        assert (ended.stdout, ended.stderr) == ("", "")
        assert later.screen == LATER_CHART_SCREEN
        assert epoch_calculations == [2026, 2026]


# Real terminal sessions.

Entries = list[tuple[str, str]]
Ending = Callable[["TerminalSession"], None]

CHART_PROMPTS = [
    "Orbital model: ",
    "Epoch: ",
    "Gravitational constant: ",
    "Confirm gravitational constant: ",
    "Constellation for epoch 2026: ",
]
INTERPRET_PROMPTS = ["Orbital model: ", "Epoch: ", "Cycle: ", "Gravitational constant: ", "Phase: "]
READ_PROMPTS = [
    "Orbital model: ",
    "Epoch: ",
    "Gravitational constant: ",
    "Phases for epoch 2026: ",
    "Phases for epoch 2027: ",
]


def _submitted(prompts: list[str], entries: list[str]) -> Entries:
    return [(prompt, f"{entry}\r") for prompt, entry in zip(prompts, entries, strict=True)]


CHART_UNTIL_THE_CONSTANT = [*_submitted(CHART_PROMPTS[:2], ENTRIES["chart"][:2]), (CHART_PROMPTS[2], CONSTANT[:8])]
CHART_CAT = _submitted(CHART_PROMPTS, ENTRIES["chart"][:-2])
READ_CAT = _submitted(READ_PROMPTS, ENTRIES["read"])


def _end_chart(session: TerminalSession) -> None:
    session.wait_for(_shows(COPY_CHECK_PROMPT))
    session.type("\r")
    session.wait_for(_shows("Constellation for epoch 2027: "))
    session.type("\r")


def _ctrl_c(session: TerminalSession) -> None:
    session.type("\x03")


def _ctrl_d(session: TerminalSession) -> None:
    session.type("\x04")


def _ctrl_backslash(session: TerminalSession) -> None:
    session.type("\x1c")


def _terminate(session: TerminalSession) -> None:
    session.send_signal(signal.SIGTERM)


def _hangup(session: TerminalSession) -> None:
    session.send_signal(signal.SIGHUP)


def _terminate_copy_check(session: TerminalSession) -> None:
    session.wait_for(_shows(COPY_CHECK_PROMPT))
    _terminate(session)


def _terminate_results(session: TerminalSession) -> None:
    session.wait_for(_shows(RESULTS_FOOTER))
    _terminate(session)


def _let_it_fail(session: TerminalSession) -> None:
    pass


@dataclass(frozen=True)
class Run:
    status: int
    terminal: VirtualTerminal
    lflag: int


def _run(argv: list[str], workspace: Path, entries: Entries, end: Ending) -> Run:
    """Type each entry once its prompt appears, end the session and wait for the command to exit."""
    terminal = VirtualTerminal("supported", normal_screen=SHELL)
    with TerminalSession(argv, terminal, cwd=workspace, env=_environment(workspace)) as session:
        for prompt, keys in entries:
            session.wait_for(_shows(prompt))
            session.type(keys)
        end(session)
        status = session.wait()
        lflag = session.input_settings()[3]
    return Run(status, terminal, lflag)


@posix_only
class TestRealTerminal:
    @pytest.mark.parametrize(
        ("end", "status"),
        [(_ctrl_c, 130), (_ctrl_d, 130), (_ctrl_backslash, 131), (_terminate, 143), (_hangup, 129)],
        ids=["ctrl-c", "ctrl-d", "ctrl-backslash", "termination request", "hangup"],
    )
    def test_cancelling_while_typing_the_constant_restores_the_terminal(self, tmp_path, end, status):
        workspace = _workspace(tmp_path)

        run = _run([*MODULE_PARADE, "chart"], workspace, CHART_UNTIL_THE_CONSTANT, end)

        assert run.status == status
        assert run.terminal.normal_screen == SHELL + OBSERVATION_CANCELLED
        assert_protected_requests(run.terminal.alternate_screen_requests)
        assert run.lflag & termios.ECHO
        assert run.lflag & termios.ICANON
        assert _files(workspace) == {}

    def test_termination_request_while_the_reading_is_shown_restores_the_terminal(self, tmp_path):
        workspace = _workspace(tmp_path)

        run = _run([*MODULE_PARADE, "read"], workspace, READ_CAT, _terminate_results)

        assert run.status == 143
        assert "Observation results" in run.terminal.alternate_screen
        assert run.terminal.normal_screen == SHELL + OBSERVATION_CANCELLED
        assert_protected_requests(run.terminal.alternate_screen_requests)
        assert run.lflag & termios.ECHO
        assert run.lflag & termios.ICANON
        assert _files(workspace) == {}

    def test_termination_request_while_chart_copy_check_is_shown_restores_the_terminal(self, tmp_path):
        workspace = _workspace(tmp_path)

        run = _run([*MODULE_PARADE, "chart"], workspace, CHART_CAT, _terminate_copy_check)

        assert run.status == 143
        assert run.terminal.normal_screen == SHELL + OBSERVATION_CANCELLED
        assert_protected_requests(run.terminal.alternate_screen_requests)
        assert run.lflag & termios.ECHO
        assert run.lflag & termios.ICANON
        assert _files(workspace) == {}

    @pytest.mark.parametrize(
        ("command", "entries", "shown"),
        [
            pytest.param("chart", CHART_UNTIL_THE_CONSTANT[:-1], "Gravitational constant: ", id="constant-prompt"),
            pytest.param("read", READ_CAT, RESULTS_FOOTER, id="reading-shown"),
        ],
    )
    def test_ctrl_s_after_flow_control_returns_never_keeps_the_session_waiting(self, tmp_path, command, entries, shown):
        workspace = _workspace(tmp_path)
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        with TerminalSession(
            [*MODULE_PARADE, command], terminal, cwd=workspace, env=_environment(workspace)
        ) as session:
            before = session.input_settings()
            for prompt, keys in entries:
                session.wait_for(_shows(prompt))
                session.type(keys)
            session.wait_for(_shows(shown))
            settings = session.input_settings()
            settings[0] |= termios.IXON
            settings[3] |= termios.ECHO
            session.change_input_settings(settings)
            session.type(f"\x13{TYPEAHEAD}\r")
            status = session.wait(5.0)
            after = session.input_settings()

        assert status == 1
        assert terminal.normal_screen == SHELL + HIDDEN_INPUT_LOST
        assert not terminal.on_alternate_screen
        assert_protected_requests(terminal.alternate_screen_requests)
        assert after == before
        assert before[0] & termios.IXON
        assert before[3] & termios.ECHO
        assert before[3] & termios.ICANON
        assert _files(workspace) == {}

    def test_unexpected_failure_restores_the_terminal_without_details(self, tmp_path):
        workspace = _workspace(tmp_path)
        entries = _submitted(INTERPRET_PROMPTS, ENTRIES["interpret"])

        run = _run([*FAILING_PARADE, "interpret"], workspace, entries, _let_it_fail)

        assert run.status == 1
        assert run.terminal.normal_screen == SHELL + UNEXPECTED_FAILURE
        assert_protected_requests(run.terminal.alternate_screen_requests)
        assert run.lflag & termios.ECHO
        assert run.lflag & termios.ICANON
        assert _files(workspace) == {}

    def test_session_that_cannot_open_its_output_file_closes_the_pseudo_terminal(self, tmp_path, monkeypatch):
        real_openpty = pty.openpty
        opened: list[int] = []

        def openpty() -> tuple[int, int]:
            opened.extend(real_openpty())
            return opened[0], opened[1]

        monkeypatch.setattr(pty, "openpty", openpty)

        with pytest.raises(IsADirectoryError):
            TerminalSession(MODULE_PARADE, VirtualTerminal(), cwd=tmp_path, stdout=tmp_path)

        assert len(opened) == 2
        for fd in opened:
            with pytest.raises(OSError, match="Bad file descriptor"):
                os.fstat(fd)

    def test_session_input_settings_detect_child_that_exits_without_restoring_echo(self, tmp_path):
        argv = [
            sys.executable,
            "-c",
            "import termios\n"
            "s = termios.tcgetattr(0)\n"
            "s[3] &= ~termios.ECHO\n"
            "termios.tcsetattr(0, termios.TCSANOW, s)\n",
        ]
        terminal = VirtualTerminal("supported")

        with TerminalSession(argv, terminal, cwd=tmp_path) as session:
            status = session.wait()
            lflag = session.input_settings()[3]

        assert status == 0
        assert not (lflag & termios.ECHO)


@posix_only
class TestLaterProcess:
    @pytest.mark.parametrize(
        ("argv", "entries", "end"),
        [
            (MODULE_PARADE, CHART_CAT, _end_chart),
            (MODULE_PARADE, CHART_UNTIL_THE_CONSTANT, _ctrl_c),
            (MODULE_PARADE, CHART_UNTIL_THE_CONSTANT, _terminate),
            (FAILING_PARADE, CHART_CAT, _let_it_fail),
        ],
        ids=["completed", "cancelled", "terminated", "failed"],
    )
    def test_charts_the_same_epoch_and_constant_knowing_nothing_of_the_earlier_session(
        self, tmp_path, argv, entries, end
    ):
        workspace = _workspace(tmp_path)
        _run([*argv, "chart"], workspace, entries, end)

        later = _run([*MODULE_PARADE, "chart"], workspace, _submitted(CHART_PROMPTS, LATER_CHART[:-2]), _end_chart)

        assert later.status == 0
        assert later.terminal.alternate_screen == LATER_CHART_SCREEN
        assert later.terminal.normal_screen == SHELL
        assert _files(workspace) == {}
