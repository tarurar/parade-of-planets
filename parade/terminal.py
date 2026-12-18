"""Parade of Planets — the protected terminal.

An observation runs only on the terminal's alternate screen, so it stays
out of ordinary scrollback. Requesting the switch proves nothing: some
terminals ignore it. Each backend asks the terminal itself whether the
alternate screen is active, and the observatory stops when it cannot tell.

The alternate screen does not stop the terminal from echoing what the
observer types, so hidden input is a separate protection. Each backend
turns echo off and reads the input settings back to confirm it.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import re
import select
import sys
import time
from ctypes import wintypes
from types import TracebackType
from typing import Any, Protocol, Self, cast

from parade.errors import AlternateScreenRequiredError, HiddenInputRequiredError

if sys.platform != "win32":
    import termios
else:  # pragma: no cover - Windows has no termios; its console backend never needs it
    termios: Any = None

_ENTER_ALTERNATE_SCREEN = b"\x1b[?1049h"
_LEAVE_ALTERNATE_SCREEN = b"\x1b[?1049l"
_QUERY_ALTERNATE_SCREEN = b"\x1b[?1049$p"
_ALTERNATE_SCREEN_REPORT = re.compile(rb"\x1b\[\?1049;(\d+)\$y")
_ALTERNATE_SCREEN_ACTIVE = frozenset({1, 3})  # DECRPM: set, permanently set
_REPLY_TIMEOUT = 1.0  # seconds; leaves room for a remote session's round trip
_READ_SIZE = 256

_STD_INPUT_HANDLE = -10
_STD_OUTPUT_HANDLE = -11
_ENABLE_ECHO_INPUT = 0x0004
_GENERIC_READ_WRITE = 0x80000000 | 0x40000000
_FILE_SHARE_READ_WRITE = 0x1 | 0x2
_CONSOLE_TEXTMODE_BUFFER = 1
_OPEN_EXISTING = 3
_INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
_ACTIVE_SCREEN_BUFFER = "CONOUT$"


class TerminalBackend(Protocol):
    """The observer's terminal, as the operating system exposes it."""

    def enter_alternate_screen(self) -> bool:
        """Switch to the alternate screen and report whether the terminal confirms it is active."""
        ...

    def leave_alternate_screen(self) -> None:
        """Return to the previous screen, even after a failed or unconfirmed switch."""
        ...

    def enable_hidden_input(self) -> bool:
        """Turn off echo and report whether the terminal confirms that typing stays hidden."""
        ...

    def restore_input(self) -> None:
        """Restore the input settings in place before hidden input, if it changed them."""
        ...


class ProtectedTerminal:
    """Holds an observation on a confirmed alternate screen with confirmed hidden input.

    The two protections are confirmed separately, alternate screen first.
    Leaving restores the input settings and the previous screen, even when
    either protection was refused.
    """

    def __init__(self, backend: TerminalBackend) -> None:
        self._backend = backend

    def __enter__(self) -> Self:
        try:
            self._protect()
        except BaseException:
            self._release()
            raise
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._release()

    def _protect(self) -> None:
        if not self._backend.enter_alternate_screen():
            raise AlternateScreenRequiredError
        if not self._backend.enable_hidden_input():
            raise HiddenInputRequiredError

    def _release(self) -> None:
        try:
            self._backend.restore_input()
        finally:
            self._backend.leave_alternate_screen()


class PosixTerminalBackend:
    """A Linux or macOS terminal on the standard input and output descriptors.

    The terminal confirms the alternate screen by answering a DECRQM query for
    mode 1049. Only a report of "set" or "permanently set" within the reply
    timeout counts; silence, "reset" and "not recognized" do not.

    Hidden input counts only when the input settings, read back after turning
    echo off, show neither echo nor newline echo. Redirected input never counts.
    """

    def __init__(self, input_fd: int = 0, output_fd: int = 1, *, reply_timeout: float = _REPLY_TIMEOUT) -> None:
        self._input_fd = input_fd
        self._output_fd = output_fd
        self._reply_timeout = reply_timeout
        self._switched = False
        self._original_input: list[Any] | None = None

    def enter_alternate_screen(self) -> bool:
        if not (os.isatty(self._input_fd) and os.isatty(self._output_fd)):
            return False
        self._switched = True
        _write_all(self._output_fd, _ENTER_ALTERNATE_SCREEN)
        return self._alternate_screen_active()

    def leave_alternate_screen(self) -> None:
        if self._switched:
            self._switched = False
            _write_all(self._output_fd, _LEAVE_ALTERNATE_SCREEN)

    def enable_hidden_input(self) -> bool:
        if not os.isatty(self._input_fd):
            return False
        try:
            self._original_input = termios.tcgetattr(self._input_fd)
        except termios.error:
            return False
        hidden = self._hide_input(self._original_input)
        if not hidden:
            with contextlib.suppress(termios.error):
                self.restore_input()
        return hidden

    def restore_input(self) -> None:
        if self._original_input is not None:
            original, self._original_input = self._original_input, None
            termios.tcsetattr(self._input_fd, termios.TCSANOW, original)

    def _hide_input(self, settings: list[Any]) -> bool:
        try:
            termios.tcsetattr(self._input_fd, termios.TCSANOW, _hidden_settings(settings))
            return _echo_off(termios.tcgetattr(self._input_fd))
        except termios.error:
            return False

    def _alternate_screen_active(self) -> bool:
        settings = termios.tcgetattr(self._input_fd)
        termios.tcsetattr(self._input_fd, termios.TCSAFLUSH, _reply_settings(settings))
        try:
            _write_all(self._output_fd, _QUERY_ALTERNATE_SCREEN)
            report = self._read_report()
        finally:
            termios.tcsetattr(self._input_fd, termios.TCSADRAIN, settings)
        return report in _ALTERNATE_SCREEN_ACTIVE

    def _read_report(self) -> int | None:
        deadline = time.monotonic() + self._reply_timeout
        received = b""
        while (remaining := deadline - time.monotonic()) > 0:
            readable, _, _ = select.select([self._input_fd], [], [], remaining)
            if readable:
                received += os.read(self._input_fd, _READ_SIZE)
            if report := _ALTERNATE_SCREEN_REPORT.search(received):
                return int(report.group(1))
        return None


def _reply_settings(settings: list[Any]) -> list[Any]:
    """Let the reply through byte by byte without echoing it onto the screen."""
    iflag, oflag, cflag, lflag, ispeed, ospeed, cc = settings
    cc = list(cc)
    cc[termios.VMIN] = 0
    cc[termios.VTIME] = 0
    return [iflag, oflag, cflag, lflag & ~(termios.ICANON | termios.ECHO), ispeed, ospeed, cc]


def _hidden_settings(settings: list[Any]) -> list[Any]:
    """Keep typing, newlines included, off the screen. Line editing and Ctrl-C keep working."""
    iflag, oflag, cflag, lflag, ispeed, ospeed, cc = settings
    return [iflag, oflag, cflag, lflag & ~_echo_flags(), ispeed, ospeed, cc]


def _echo_off(settings: list[Any]) -> bool:
    _, _, _, lflag, *_ = settings
    return not lflag & _echo_flags()


def _echo_flags() -> int:
    return int(termios.ECHO | termios.ECHONL)


def _write_all(fd: int, data: bytes) -> None:
    while data:
        data = data[os.write(fd, data) :]


class Coord(ctypes.Structure):
    """A character cell position in a Windows console screen buffer."""

    _fields_ = (("X", wintypes.SHORT), ("Y", wintypes.SHORT))


class SmallRect(ctypes.Structure):
    _fields_ = (
        ("Left", wintypes.SHORT),
        ("Top", wintypes.SHORT),
        ("Right", wintypes.SHORT),
        ("Bottom", wintypes.SHORT),
    )


class ConsoleScreenBufferInfo(ctypes.Structure):
    _fields_ = (
        ("dwSize", Coord),
        ("dwCursorPosition", Coord),
        ("wAttributes", wintypes.WORD),
        ("srWindow", SmallRect),
        ("dwMaximumWindowSize", Coord),
    )


Handle = int | None


class Kernel32(Protocol):
    """The kernel32 console functions the Windows backend calls, in ctypes calling style."""

    def GetStdHandle(self, std_handle: int, /) -> Handle: ...

    def GetConsoleScreenBufferInfo(self, handle: Handle, info: ctypes._Pointer[ConsoleScreenBufferInfo], /) -> int: ...

    def CreateConsoleScreenBuffer(
        self, access: int, share: int, security: None, flags: int, data: None, /
    ) -> Handle: ...

    def SetConsoleActiveScreenBuffer(self, handle: Handle, /) -> int: ...

    def SetConsoleCursorPosition(self, handle: Handle, position: Coord, /) -> int: ...

    def CreateFileW(
        self, name: str, access: int, share: int, security: None, disposition: int, flags: int, template: None, /
    ) -> Handle: ...

    def CloseHandle(self, handle: Handle, /) -> int: ...

    def GetConsoleMode(self, handle: Handle, mode: ctypes._Pointer[wintypes.DWORD], /) -> int: ...

    def SetConsoleMode(self, handle: Handle, mode: int, /) -> int: ...


class WindowsTerminalBackend:
    """A Windows console, whose alternate screen is a second console screen buffer.

    The console confirms the switch only if the buffer it actually shows,
    opened afresh as ``CONOUT$``, carries a cursor mark set on the new buffer
    and absent from the original one.

    Hidden input counts only when the console input mode, read back after
    turning echo off, shows no echo. Redirected input has no console mode.
    """

    def __init__(self, kernel32: Kernel32) -> None:
        self._kernel32 = kernel32
        self._original: Handle = None
        self._alternate: Handle = None
        self._input: Handle = None
        self._original_input_mode: int | None = None

    def enter_alternate_screen(self) -> bool:
        original = self._kernel32.GetStdHandle(_STD_OUTPUT_HANDLE)
        if self._cursor(original) is None:
            return False
        alternate = self._kernel32.CreateConsoleScreenBuffer(
            _GENERIC_READ_WRITE, _FILE_SHARE_READ_WRITE, None, _CONSOLE_TEXTMODE_BUFFER, None
        )
        if alternate in (None, _INVALID_HANDLE_VALUE):
            return False
        self._original, self._alternate = original, alternate
        return bool(self._kernel32.SetConsoleActiveScreenBuffer(alternate)) and self._alternate_screen_active()

    def leave_alternate_screen(self) -> None:
        if self._alternate is None:
            return
        self._kernel32.SetConsoleActiveScreenBuffer(self._original)
        self._kernel32.CloseHandle(self._alternate)
        self._alternate = None

    def enable_hidden_input(self) -> bool:
        self._input = self._kernel32.GetStdHandle(_STD_INPUT_HANDLE)
        self._original_input_mode = self._input_mode()
        if self._original_input_mode is None:
            return False
        hidden_mode = self._original_input_mode & ~_ENABLE_ECHO_INPUT
        hidden = bool(self._kernel32.SetConsoleMode(self._input, hidden_mode)) and self._echo_off()
        if not hidden:
            self.restore_input()
        return hidden

    def restore_input(self) -> None:
        if self._original_input_mode is not None:
            self._kernel32.SetConsoleMode(self._input, self._original_input_mode)
            self._original_input_mode = None

    def _echo_off(self) -> bool:
        mode = self._input_mode()
        return mode is not None and not mode & _ENABLE_ECHO_INPUT

    def _input_mode(self) -> int | None:
        mode = wintypes.DWORD()
        if not self._kernel32.GetConsoleMode(self._input, ctypes.pointer(mode)):
            return None
        return mode.value

    def _alternate_screen_active(self) -> bool:
        marker = Coord(1, 0) if self._cursor(self._original) == (0, 0) else Coord(0, 0)
        if not self._kernel32.SetConsoleCursorPosition(self._alternate, marker):
            return False
        shown = self._shown_cursor()
        self._kernel32.SetConsoleCursorPosition(self._alternate, Coord(0, 0))
        return shown == (marker.X, marker.Y)

    def _shown_cursor(self) -> tuple[int, int] | None:
        shown = self._kernel32.CreateFileW(
            _ACTIVE_SCREEN_BUFFER, _GENERIC_READ_WRITE, _FILE_SHARE_READ_WRITE, None, _OPEN_EXISTING, 0, None
        )
        if shown in (None, _INVALID_HANDLE_VALUE):
            return None
        try:
            return self._cursor(shown)
        finally:
            self._kernel32.CloseHandle(shown)

    def _cursor(self, handle: Handle) -> tuple[int, int] | None:
        info = ConsoleScreenBufferInfo()
        if not self._kernel32.GetConsoleScreenBufferInfo(handle, ctypes.pointer(info)):
            return None
        return info.dwCursorPosition.X, info.dwCursorPosition.Y


def system_terminal() -> TerminalBackend:
    """The observer's terminal on this operating system."""
    if sys.platform == "win32":  # pragma: no cover - needs a Windows console
        return WindowsTerminalBackend(_load_kernel32())
    return PosixTerminalBackend()


if sys.platform == "win32":  # pragma: no cover - needs a Windows console

    def _load_kernel32() -> Kernel32:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle, bool_, dword, coord = wintypes.HANDLE, wintypes.BOOL, wintypes.DWORD, Coord
        signatures: dict[str, tuple[Any, list[Any]]] = {
            "GetStdHandle": (handle, [dword]),
            "GetConsoleScreenBufferInfo": (bool_, [handle, ctypes.POINTER(ConsoleScreenBufferInfo)]),
            "CreateConsoleScreenBuffer": (handle, [dword, dword, wintypes.LPVOID, dword, wintypes.LPVOID]),
            "SetConsoleActiveScreenBuffer": (bool_, [handle]),
            "SetConsoleCursorPosition": (bool_, [handle, coord]),
            "CreateFileW": (
                handle,
                [wintypes.LPCWSTR, dword, dword, wintypes.LPVOID, dword, dword, handle],
            ),
            "CloseHandle": (bool_, [handle]),
            "GetConsoleMode": (bool_, [handle, ctypes.POINTER(dword)]),
            "SetConsoleMode": (bool_, [handle, dword]),
        }
        for name, (restype, argtypes) in signatures.items():
            function = getattr(kernel32, name)
            function.restype = restype
            function.argtypes = argtypes
        return cast(Kernel32, kernel32)
