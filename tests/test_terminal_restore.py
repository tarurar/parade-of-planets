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

import signal
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from parade import observatory
from parade.cli import main
from parade.terminal import PosixTerminalBackend, WindowsTerminalBackend
from tests.fake_kernel32 import DEFAULT_INPUT_MODE, FakeKernel32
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
        termios,
    )
    from tests.test_posix_terminal import _turn_on
    from tests.test_protected_sessions import SHELL, _environment, _files, _shows, _workspace

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

CONSTANT = CAFE_UNDER_STARS
SENTINEL = "secret sentinel boom"
TYPEAHEAD = "fictional-typeahead-42"
OBSERVATION_CANCELLED = "Observation cancelled.\n"
UNEXPECTED_FAILURE = "Unexpected failure. The observatory stopped.\n"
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
        assert backend.requests == RESTORED
        assert not backend.on_alternate_screen

    def test_failed_screen_restoration_is_reported_without_details(self, capsys):
        backend = FakeTerminalBackend(
            failures={"leave": OSError(SENTINEL)}, keys=[*keystrokes(*ENTRIES["read"]), "ENTER"]
        )

        ended = _end(capsys, "read", backend)

        assert ended.status == 1
        assert ended.stdout == ""
        assert ended.stderr == UNEXPECTED_FAILURE
        assert backend.requests == RESTORED
        assert not backend.input_hidden

    @pytest.mark.parametrize(
        ("flag", "observe", "expected"),
        [
            pytest.param(
                "flushes_input",
                lambda console: (console.input_mode, console.shows_original_buffer),
                (DEFAULT_INPUT_MODE, True),
                id="flushes-input",
            ),
            pytest.param(
                "restores_input_mode",
                lambda console: (console.unread, console.shows_original_buffer),
                ("", True),
                id="restores-input-mode",
            ),
            pytest.param(
                "closes_handles",
                lambda console: (console.shows_original_buffer, console.input_mode),
                (True, DEFAULT_INPUT_MODE),
                id="closes-handles",
            ),
            pytest.param(
                "restores_active_buffer",
                lambda console: (console.open_handles, console.input_mode),
                (set(), DEFAULT_INPUT_MODE),
                id="restores-active-buffer",
            ),
        ],
    )
    def test_windows_cleanup_failure_reports_safe_diagnostic_and_finishes_other_steps(
        self, capsys, flag, observe, expected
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
        assert console.flush_attempts == 1
        assert observe(console) == expected

    @posix_only
    def test_sighup_during_posix_tcflush_finishes_restoration_and_returns_129(
        self, capsys, monkeypatch, termination_requests
    ):
        real_tcflush = termios.tcflush
        flushed: list[int] = []

        def interrupt_during_flush(fd: int, queue: int) -> None:
            flushed.append(queue)
            signal.raise_signal(signal.SIGHUP)
            real_tcflush(fd, queue)

        monkeypatch.setattr(termios, "tcflush", interrupt_during_flush)
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            device.type_when_shown("Orbital model: ", f"{INTERPRET_TYPED}\r{TYPEAHEAD}\r")
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            unread = device.read_input(0.2)
            lflag = termios.tcgetattr(device.fd)[3]

        captured = capsys.readouterr()
        assert status == 128 + signal.SIGHUP
        assert (captured.out, captured.err) == ("", OBSERVATION_CANCELLED)
        assert flushed == [termios.TCIFLUSH]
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
    def test_sigint_during_posix_tcflush_finishes_restoration_and_returns_130(
        self, capsys, monkeypatch, termination_requests
    ):
        real_tcflush = termios.tcflush
        flushed: list[int] = []

        def interrupt_during_flush(fd: int, queue: int) -> None:
            flushed.append(queue)
            signal.raise_signal(signal.SIGINT)
            real_tcflush(fd, queue)

        monkeypatch.setattr(termios, "tcflush", interrupt_during_flush)
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:
            device.type_when_shown("Orbital model: ", f"{INTERPRET_TYPED}\r{TYPEAHEAD}\r")
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            unread = device.read_input(0.2)
            lflag = termios.tcgetattr(device.fd)[3]

        captured = capsys.readouterr()
        assert status == 130
        assert (captured.out, captured.err) == ("", OBSERVATION_CANCELLED)
        assert flushed == [termios.TCIFLUSH]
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

        def interrupt_after_reply_settings(fd: int, when: int, attrs: list[object]) -> None:
            real_tcsetattr(fd, when, attrs)
            if when == termios.TCSAFLUSH:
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

        def interrupt_before_restore(fd: int, when: int, attrs: list[object]) -> None:
            if when == termios.TCSADRAIN:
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


INTERPRET_TYPED = f"02\r2026\r3\r{CONSTANT}\r9\r"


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


class TestTypingLeftUnreadAtAWindowsConsole:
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
