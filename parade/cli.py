"""Parade of Planets — command-line observatory.

Observation commands take no arguments: the observer types every entry
into a protected terminal session, which starts only once the terminal
confirms its alternate screen and, separately, hidden input. A mistyped
launch can still carry a private entry, so no diagnostic ever repeats the
command line.

However a session ends, leaving it restores the terminal: on completion,
on cancellation with Ctrl-C or Ctrl-D, on a termination request from the
system and on an unexpected failure.
"""

from __future__ import annotations

import contextlib
import os
import signal
import sys
import textwrap
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from types import FrameType, TracebackType
from typing import Any, NoReturn, Self

from parade.errors import ParadeError
from parade.terminal import ProtectedTerminal, TerminalBackend, system_terminal

_LAUNCH_FAILED = 2
_OBSERVATION_FAILED = 1
_OBSERVATION_CANCELLED = 130
_TERMINATION_SIGNALS: tuple[int, ...] = tuple(
    sig for name in ("SIGTERM", "SIGHUP", "SIGQUIT", "SIGBREAK") if (sig := getattr(signal, name, None)) is not None
)
_GUARDED_SIGNALS: tuple[int, ...] = (*_TERMINATION_SIGNALS, signal.SIGINT)

_NO_COMMAND = "Choose an observation command. Run 'parade --help' to see them."
_UNKNOWN_COMMAND = "Unknown command or option. Run 'parade --help' to see the observation commands."
_UNEXPECTED_ARGUMENTS = (
    "Observation commands take no arguments. The observatory asks for each entry in a protected terminal session."
)
_UNEXPECTED_FAILURE = "Unexpected failure. The observatory stopped."
_CANCELLED = "Observation cancelled."

_HELP_WIDTH = 72
_HELP_OPTIONS = "options:\n  -h, --help  Show this help and exit."
_INTRODUCTION = "Chart a constellation on a paper ephemeris and read it back later with your gravitational constant."
_PRIVACY = (
    "Commands take no other arguments. Each command asks for the orbital model printed on the ephemeris, "
    "the epoch, the gravitational constant and your observations in a protected terminal session, "
    "so none of them appears on the command line. Print blank ephemerides with parade-print."
)


class _TerminationRequested(BaseException):
    """The system asked the observatory to stop. Like Ctrl-C, no handler for ordinary failures catches it."""

    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


@dataclass(frozen=True)
class _Command:
    summary: str
    entries: str


_COMMANDS = {
    "observe": _Command(
        summary="Find the phase of one celestial body in a chosen cycle.",
        entries="In a protected terminal session, enter the orbital model printed on the ephemeris, the epoch, "
        "the cycle, the gravitational constant and one celestial body: a lowercase letter from a to z, "
        "or a space for a void. The observatory shows the phase to circle in that cycle.",
    ),
    "interpret": _Command(
        summary="Find the celestial body at one phase in a chosen cycle.",
        entries="In a protected terminal session, enter the orbital model printed on the ephemeris, the epoch, "
        "the cycle, the gravitational constant and one marked phase. The observatory shows the celestial "
        "body for that day, which may be a void. Use it to read March alone when the January and February "
        "marks are missing.",
    ),
    "chart": _Command(
        summary="List one phase per cycle for each constellation in a series.",
        entries="In a protected terminal session, enter the orbital model printed on the ephemeris, the first "
        "epoch and the gravitational constant, then one constellation of one to twelve celestial bodies "
        'per epoch. Each body, including a void, takes one cycle starting in January: "cat" takes one '
        "phase each in January, February and March. An empty line ends the series.",
    ),
    "read": _Command(
        summary="Recover the constellation from each chart in a series.",
        entries="In a protected terminal session, enter the orbital model printed on the ephemeris, the first "
        "epoch and the gravitational constant, then the marked phases of one chart per epoch, starting in "
        "January and separated by commas, such as 24,9,9. Enter ? for an unreadable mark and - for a "
        "missing chart. An empty line shows the observation results.",
    ),
}


def main(argv: Sequence[str] | None = None, *, terminal: Callable[[], TerminalBackend] = system_terminal) -> int:
    """Run the observatory on the observer's ``terminal`` and return the process exit status."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    try:
        return _launch(arguments, terminal)
    except _TerminationRequested as error:
        return _report(_CANCELLED, 128 + error.signum)
    except ParadeError as error:
        return _report(str(error) or _UNEXPECTED_FAILURE, _OBSERVATION_FAILED)
    except (KeyboardInterrupt, EOFError):
        return _report(_CANCELLED, _OBSERVATION_CANCELLED)
    except Exception:
        return _report(_UNEXPECTED_FAILURE, _OBSERVATION_FAILED)


def _launch(arguments: list[str], terminal: Callable[[], TerminalBackend]) -> int:
    match arguments:
        case []:
            return _report(_NO_COMMAND, _LAUNCH_FAILED)
        case ["-h" | "--help"]:
            return _show(_overview())
        case [name] if name in _COMMANDS:
            _run_session(name, terminal)
            return 0
        case [name, "-h" | "--help"] if name in _COMMANDS:
            return _show(_command_help(name, _COMMANDS[name]))
        case [name, *_] if name in _COMMANDS:
            return _report(_UNEXPECTED_ARGUMENTS, _LAUNCH_FAILED)
        case _:
            return _report(_UNKNOWN_COMMAND, _LAUNCH_FAILED)


def _run_session(name: str, terminal: Callable[[], TerminalBackend]) -> None:
    run = _session(name)
    with (
        # A signal can arrive before __exit__ runs its first line; closing then still restores the handlers
        # and the terminal.
        contextlib.closing(_TerminationGuard()) as guard,
        guard as termination,
        contextlib.closing(ProtectedTerminal(terminal(), cleanup_guard=termination.defer)) as protected,
        protected,
    ):
        run(protected)


def _session(name: str) -> Callable[[ProtectedTerminal], None]:
    """Load the sessions only here, so a broken dependency affects no help and is reported without a traceback."""
    from parade.session import run_chart, run_interpret, run_observe, run_read

    return {"observe": run_observe, "interpret": run_interpret, "chart": run_chart, "read": run_read}[name]


class _TerminationGuard:
    """Turn a termination request or Ctrl-C into an exception, deferring it while the terminal is restored.

    The handler in place before stays out of the session and returns afterwards.
    """

    def __init__(self) -> None:
        self._previous: dict[int, Any] = {}
        self._deferred = False
        self._pending_signum: int | None = None

    def __enter__(self) -> Self:
        try:
            # A signal arriving partway makes _handle ignore every guarded signal, so save them all first.
            self._previous = {sig: signal.getsignal(sig) for sig in _GUARDED_SIGNALS}
            for sig in _GUARDED_SIGNALS:
                signal.signal(sig, self._handle)
            return self
        except BaseException:
            self._restore_handlers()
            raise

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            self._restore_handlers()
        except BaseException:
            self._restore_handlers()  # _handle interrupted the first attempt and left every guarded signal ignored.
            raise

    def close(self) -> None:
        """Put the earlier handlers back if a signal kept ``__exit__`` from starting. Otherwise change nothing."""
        self._restore_handlers()

    def _restore_handlers(self) -> None:
        for sig, handler in self._previous.items():
            signal.signal(sig, signal.SIG_DFL if handler is None else handler)

    @contextlib.contextmanager
    def defer(self) -> Iterator[None]:
        self._deferred = True
        try:
            yield
        finally:
            self._deferred = False
            pending, self._pending_signum = self._pending_signum, None
        if pending is not None:
            _raise_signal(pending)

    def _handle(self, signum: int, frame: FrameType | None) -> None:
        for sig in _GUARDED_SIGNALS:
            signal.signal(sig, signal.SIG_IGN)  # A repeated request must not interrupt the restoration.
        if self._deferred:
            self._pending_signum = signum
            return
        _raise_signal(signum)


def _raise_signal(signum: int) -> NoReturn:
    if signum == signal.SIGINT:
        raise KeyboardInterrupt
    raise _TerminationRequested(signum)


def _overview() -> str:
    commands = "\n".join(f"  {name:<10} {command.summary}" for name, command in _COMMANDS.items())
    return (
        "usage: parade <command>\n"
        "       parade [<command>] --help\n\n"
        f"{_fill(_INTRODUCTION)}\n\n"
        f"commands:\n{commands}\n\n"
        f"{_HELP_OPTIONS}\n\n"
        f"{_fill(_PRIVACY)}\n"
    )


def _command_help(name: str, command: _Command) -> str:
    return (
        f"usage: parade {name}\n"
        f"       parade {name} --help\n\n"
        f"{_fill(command.summary)}\n\n"
        f"{_fill(command.entries)}\n\n"
        f"{_HELP_OPTIONS}\n"
    )


def _fill(paragraph: str) -> str:
    return textwrap.fill(paragraph, width=_HELP_WIDTH)


def _show(text: str) -> int:
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except OSError:  # A closed pipe is a BrokenPipeError, but on Windows it can be another OSError.
        discard_unwritten_output()
        raise
    return 0


def discard_unwritten_output() -> None:
    """Send what standard output refused to the null device, or Python would fail on it again while exiting."""
    if sys.stdout is None:
        return
    try:
        target = sys.stdout.fileno()
        devnull = os.open(os.devnull, os.O_WRONLY)
    except (AttributeError, OSError, ValueError):
        return
    if devnull == target:
        return
    try:
        with contextlib.suppress(OSError):
            os.dup2(devnull, target)
    finally:
        os.close(devnull)


def _report(message: str, status: int) -> int:
    if sys.stderr is not None:
        with contextlib.suppress(OSError, ValueError, KeyboardInterrupt):
            print(message, file=sys.stderr)
    return status
