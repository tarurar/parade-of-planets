"""A pseudo-terminal that behaves like the observer's terminal emulator.

``VirtualTerminal`` models just enough of an xterm-compatible terminal to
tell the normal screen from the alternate screen and to answer the DECRQM
query for mode 1049. Its ``alt_screen_mode`` reproduces terminals that
switch and confirm, ignore the switch (xterm ``titeInhibit``), do not
recognize the mode, or switch without answering the query. A terminal can
also drop the alternate screen partway through a session.

``TerminalSession`` runs a command on a pseudo-terminal wired to a
``VirtualTerminal``. ``TerminalDevice`` serves a ``VirtualTerminal`` on a
pseudo-terminal in this process, for code that takes file descriptors.
Tests can type into either one and inspect both screens afterwards.
"""

from __future__ import annotations

import codecs
import os
import re
import select
import struct
import subprocess
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import IO, Any, Literal

import pytest

pty = pytest.importorskip("pty")
fcntl = pytest.importorskip("fcntl")
termios = pytest.importorskip("termios")
resource = pytest.importorskip("resource")

AltScreenMode = Literal["supported", "ignored", "unrecognized", "silent"]

ENTER = "enter"
QUERY = "query"
LEAVE = "leave"

_SEQUENCE = re.compile(rb"\x1b(?:\[([0-?]*)([ -/]*)([@-~])|[^\[])", re.DOTALL)
_PARTIAL_SEQUENCE = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*)?\Z")
_SWITCHES = {"supported": True, "ignored": False, "unrecognized": False, "silent": True}
_REPORT = b"\x1b[?1049;%d$y"
_READ_SIZE = 4096
_QUIET = 0.1
_POLL_INTERVAL = 0.05
_TYPING_CHUNK = 256
_flush = termios.tcflush  # the system's own, whatever a test puts in its place


def assert_protected_requests(requests: Sequence[str], *, min_rechecks: int = 1) -> None:
    """Assert an alternate-screen sequence opened with enter+query, rechecked with queries only, and left."""
    assert len(requests) >= 3 + min_rechecks
    assert requests[0] == ENTER
    assert requests[1] == QUERY
    assert requests[-1] == LEAVE
    assert all(request == QUERY for request in requests[2:-1])


class VirtualTerminal:
    """The screens an observer sees, and the replies their terminal sends back."""

    def __init__(
        self,
        alt_screen_mode: AltScreenMode = "supported",
        *,
        normal_screen: str = "",
        report: bytes | None = None,
    ) -> None:
        """Start on the normal screen showing ``normal_screen``.

        ``report`` replaces the mode's own answer to every mode 1049 query.
        """
        self.alt_screen_mode = alt_screen_mode
        self.on_alternate_screen = False
        self.alternate_screen_requests: list[str] = []
        self.erasures: list[bool] = []
        self._report = report
        self._screens = {False: normal_screen, True: ""}
        self._viewport = ""
        self._pending = b""
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    @property
    def normal_screen(self) -> str:
        """Everything written while the normal screen was active."""
        return self._screens[False].replace("\r\n", "\n")

    @property
    def alternate_screen(self) -> str:
        """Everything written since the alternate screen was last entered, erased or not."""
        return self._screens[True].replace("\r\n", "\n")

    @property
    def visible_alternate_screen(self) -> str:
        """What is currently shown on the alternate screen since it was last entered or erased."""
        return self._viewport.replace("\r\n", "\n")

    def lose_alternate_screen(self) -> None:
        """Show the normal screen again on the terminal's own initiative, as after a reset."""
        self.on_alternate_screen = False

    def feed(self, output: bytes) -> bytes:
        """Display the program's output and return the terminal's replies."""
        self._pending += output
        replies = b""
        while self._pending:
            if not self._pending.startswith(b"\x1b"):
                text, escape, rest = self._pending.partition(b"\x1b")
                self._show(text)
                self._pending = escape + rest
                continue
            sequence = _SEQUENCE.match(self._pending)
            if sequence is None:
                if _PARTIAL_SEQUENCE.match(self._pending):
                    break
                self._pending = self._pending[1:]
                continue
            self._pending = self._pending[sequence.end() :]
            replies += self._control(*sequence.groups())
        return replies

    def _show(self, text: bytes) -> None:
        decoded = self._decoder.decode(text)
        self._screens[self.on_alternate_screen] += decoded
        if self.on_alternate_screen:
            self._viewport += decoded

    def _control(self, parameters: bytes | None, intermediates: bytes | None, final: bytes | None) -> bytes:
        if (parameters, intermediates, final) == (b"2", b"", b"J"):
            self.erasures.append(self.on_alternate_screen)
            if self.on_alternate_screen:
                self._viewport = ""
        if parameters != b"?1049":
            return b""
        match intermediates, final:
            case b"", b"h":
                self._enter()
            case b"", b"l":
                self._leave()
            case b"$", b"p":
                return self._answer_query()
        return b""

    def _enter(self) -> None:
        self.alternate_screen_requests.append(ENTER)
        if _SWITCHES[self.alt_screen_mode]:
            self.on_alternate_screen = True
            self._screens[True] = ""
            self._viewport = ""

    def _leave(self) -> None:
        self.alternate_screen_requests.append(LEAVE)
        self.on_alternate_screen = False

    def _answer_query(self) -> bytes:
        self.alternate_screen_requests.append(QUERY)
        if self._report is not None:
            return self._report
        match self.alt_screen_mode:
            case "supported":
                return _REPORT % (1 if self.on_alternate_screen else 2)
            case "ignored":
                return _REPORT % 2
            case "unrecognized":
                return _REPORT % 0
        return b""


def _open_pty(columns: int, rows: int) -> tuple[int, int]:
    controller, device = pty.openpty()
    fcntl.ioctl(device, termios.TIOCSWINSZ, struct.pack("HHHH", rows, columns, 0, 0))
    return controller, device


def input_settings(fd: int) -> list[Any]:
    """The terminal's input settings, without the mark macOS sets while it has typing to process again.

    macOS sets PENDIN itself whenever line buffering returns and clears it on the next read, so it is not a setting.
    """
    settings = termios.tcgetattr(fd)
    settings[3] &= ~termios.PENDIN
    return settings


def _never() -> bool:
    return False


def _relay(
    controller: int, terminal: VirtualTerminal, timeout: float, *, cancelled: Callable[[], bool] = _never
) -> bool:
    """Pass one read of program output to the terminal. Return False once the program side is closed.

    A reply waits for room among typing that the program has not read, unless ``cancelled``.
    """
    readable, _, _ = select.select([controller], [], [], max(timeout, 0))
    if not readable:
        return True
    try:
        output = os.read(controller, _READ_SIZE)
    except OSError:
        return False
    if not output:
        return False
    replies = terminal.feed(output)
    while replies:
        if select.select([], [controller], [], _POLL_INTERVAL)[1]:
            try:
                replies = replies[os.write(controller, replies) :]
            except OSError:
                return False
        elif cancelled():
            break
    return True


def _control_from_terminal() -> None:
    """Make the pseudo-terminal on standard error the new session's controlling terminal.

    Typing Ctrl-C then interrupts the command, as it would for an observer.
    """
    fcntl.ioctl(2, termios.TIOCSCTTY, 0)


def _start_session(address_space: int | None) -> Callable[[], None]:
    """Prepare the command's process: cap its address space at ``address_space`` bytes if given, then
    take the pseudo-terminal as its controlling terminal.
    """

    def start() -> None:
        if address_space is not None:
            resource.setrlimit(resource.RLIMIT_AS, (address_space, address_space))
        _control_from_terminal()

    return start


def _input_source(stdin: bytes | IO[bytes] | None, device: int) -> int | IO[bytes]:
    if stdin is None:
        return device
    return subprocess.PIPE if isinstance(stdin, bytes) else stdin


class TerminalSession:
    """A command running on a pseudo-terminal displayed by a ``VirtualTerminal``.

    The pseudo-terminal controls the command's session, and standard error
    always goes to it, as it would for an observer. Pass ``stdin`` bytes or
    an open file, or a ``stdout`` path, to redirect that stream instead.
    Pass ``address_space`` to cap the command's virtual memory in bytes, as
    on a computer short of memory.
    """

    def __init__(
        self,
        argv: Sequence[str],
        terminal: VirtualTerminal,
        *,
        cwd: Path,
        env: Mapping[str, str] | None = None,
        stdin: bytes | IO[bytes] | None = None,
        stdout: Path | None = None,
        columns: int = 80,
        rows: int = 24,
        address_space: int | None = None,
    ) -> None:
        self.terminal = terminal
        self._controller, self._device = _open_pty(columns, rows)
        self._closed = False
        output: IO[bytes] | None = None
        try:
            output = None if stdout is None else stdout.open("wb")
            self._process = subprocess.Popen(
                list(argv),
                stdin=_input_source(stdin, self._device),
                stdout=self._device if output is None else output,
                stderr=self._device,
                cwd=cwd,
                env=None if env is None else dict(env),
                start_new_session=True,
                preexec_fn=_start_session(address_space),
            )
        except BaseException:
            os.close(self._device)
            os.close(self._controller)
            self._closed = True
            raise
        finally:
            if output is not None:
                output.close()
        if self._process.stdin is not None and isinstance(stdin, bytes):
            self._process.stdin.write(stdin)
            self._process.stdin.close()
        self._open = True

    def __enter__(self) -> TerminalSession:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def type(self, text: str) -> None:
        """Send keystrokes as the observer would type them."""
        os.write(self._controller, text.encode())

    def send_signal(self, signum: int) -> None:
        """Send the command a signal, as the system does when asked to stop it."""
        self._process.send_signal(signum)

    def input_settings(self) -> list[Any]:
        """The pseudo-terminal's current input settings, as the command would read them.

        They are read from the controlling end, since macOS revokes the device once the command exits.
        """
        return input_settings(self._controller)

    def change_input_settings(self, settings: list[Any]) -> None:
        """Replace the pseudo-terminal's input settings from outside the command, as ``stty`` would."""
        termios.tcsetattr(self._device, termios.TCSANOW, settings)

    def wait_for(self, condition: Callable[[VirtualTerminal], bool], timeout: float = 10.0) -> None:
        """Keep displaying output until ``condition`` holds for the terminal."""
        deadline = time.monotonic() + timeout
        while not condition(self.terminal):
            if self._process.poll() is not None:
                self._drain_output(deadline)
                if condition(self.terminal):
                    return
                raise AssertionError("The terminal never reached the expected state.")
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not self._open:
                raise AssertionError("The terminal never reached the expected state.")
            self._relay_output(remaining, deadline)

    def wait(self, timeout: float = 30.0) -> int:
        """Display output until the command exits and return its exit status."""
        deadline = time.monotonic() + timeout
        while self._process.poll() is None and self._open:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AssertionError("The command did not finish in time.")
            self._relay_output(remaining, deadline)
        self._drain_output(deadline)
        return self._process.wait(max(deadline - time.monotonic(), 0))

    def close(self) -> None:
        """Stop the command if it is still running and release the pseudo-terminal."""
        if self._closed:
            return
        self._closed = True
        if self._process.poll() is None:
            self._process.kill()
            self._process.wait()
        os.close(self._device)
        os.close(self._controller)

    def _drain_output(self, deadline: float) -> None:
        while self._open and select.select([self._controller], [], [], 0)[0]:
            self._relay_output(0, deadline)

    def _relay_output(self, timeout: float, deadline: float) -> None:
        """Pass on one read of output, giving up on a reply without room at ``deadline`` or once the command exits."""
        self._open = _relay(
            self._controller,
            self.terminal,
            min(timeout, _POLL_INTERVAL),
            cancelled=lambda: self._process.poll() is not None or time.monotonic() >= deadline,
        )


def run_in_terminal(argv: Sequence[str], terminal: VirtualTerminal, **options: Any) -> int:
    """Run a command to completion on ``terminal`` and return its exit status."""
    with TerminalSession(argv, terminal, **options) as session:
        return session.wait()


class TerminalDevice:
    """A pseudo-terminal whose far end a ``VirtualTerminal`` answers from a background thread.

    ``fd`` is the device end, for code under test that reads and writes file
    descriptors. Leaving the context displays any remaining output.
    """

    def __init__(self, terminal: VirtualTerminal, *, columns: int = 80, rows: int = 24) -> None:
        self.terminal = terminal
        self._controller, self.fd = _open_pty(columns, rows)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._helpers: list[threading.Thread] = []

    def __enter__(self) -> TerminalDevice:
        self._thread.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._stop.set()
        for thread in (*self._helpers, self._thread):  # no thread may use a descriptor once it is closed
            thread.join(0.01)
            while thread.is_alive():
                _flush(self.fd, termios.TCIFLUSH)  # makes room for typing and replies that nobody reads
                thread.join(0.01)
        os.close(self.fd)
        os.close(self._controller)

    def input_settings(self) -> list[Any]:
        """The pseudo-terminal's current input settings."""
        return input_settings(self.fd)

    def type(self, keys: str | bytes) -> None:
        """Send keystrokes as the observer would type them, or raw bytes as a terminal might."""
        os.write(self._controller, keys.encode() if isinstance(keys, str) else keys)

    def type_when_shown(
        self, prompt: str, keys: str | bytes, timeout: float = 10.0, *, first: Callable[[], None] | None = None
    ) -> threading.Thread:
        """Type ``keys`` from a background thread once the alternate screen ends with ``prompt``.

        ``first`` runs just before typing, for whatever happens to the terminal while the prompt waits.
        The keys go out after ``timeout`` regardless, so the code under test never waits forever.
        Leaving the context cancels a wait without typing and stops typing already under way.
        """

        def observer() -> None:
            deadline = time.monotonic() + timeout
            while (
                not self._stop.is_set()
                and not self.terminal.alternate_screen.endswith(prompt)
                and time.monotonic() < deadline
            ):
                self._stop.wait(0.01)
            if self._stop.is_set():
                return
            if first is not None:
                first()
            typed = keys.encode() if isinstance(keys, str) else keys
            for start in range(0, len(typed), _TYPING_CHUNK):
                if self._stop.is_set():
                    return
                self.type(typed[start : start + _TYPING_CHUNK])

        thread = threading.Thread(target=observer, daemon=True)
        self._helpers.append(thread)
        thread.start()
        return thread

    def read_input(self, timeout: float = 2.0) -> bytes:
        """Read what is waiting on the device end, as the code under test would."""
        readable, _, _ = select.select([self.fd], [], [], timeout)
        return os.read(self.fd, _READ_SIZE) if readable else b""

    def _serve(self) -> None:
        while not self._stop.is_set():
            self._relay_output()
        while select.select([self._controller], [], [], _QUIET)[0] and self._relay_output():
            pass

    def _relay_output(self) -> bool:
        return _relay(self._controller, self.terminal, _QUIET, cancelled=self._stop.is_set)
