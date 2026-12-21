"""Parade of Planets — the protected terminal.

An observation runs only on the terminal's alternate screen, so it stays
out of ordinary scrollback. Requesting the switch proves nothing: some
terminals ignore it. Each backend asks the terminal itself whether the
alternate screen is active, and the observatory stops when it cannot tell.

The alternate screen does not stop the terminal from echoing what the
observer types, so hidden input is a separate protection. Each backend
turns echo off and reads the input settings back to confirm it. With
line buffering off as well, the observatory receives each key as it is
typed and decides itself what, if anything, appears on the alternate
screen.
"""

from __future__ import annotations

import contextlib
import ctypes
import os
import re
import select
import sys
import time
import unicodedata
from collections.abc import Sequence
from ctypes import wintypes
from types import TracebackType
from typing import Any, Protocol, Self, cast

from parade.errors import (
    AlternateScreenRequiredError,
    HiddenInputRequiredError,
    ProtectionLostError,
    TerminalProtection,
)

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
_KEY_TIMEOUT = 0.1  # seconds; the bytes of a single key arrive together
_CLEAR_SCREEN = b"\x1b[2J\x1b[H"
_CONVENTIONAL_SIZE = (80, 24)

ENTER = "ENTER"
BACKSPACE = "BACKSPACE"
CLEAR_LINE = "CLEAR_LINE"
UP = "UP"
DOWN = "DOWN"
PAGE_UP = "PAGE_UP"
PAGE_DOWN = "PAGE_DOWN"
HOME = "HOME"
END = "END"
CTRL_C = "CTRL_C"
EOF = "EOF"
ESCAPE = "ESCAPE"
UNKNOWN = "UNKNOWN"

_CONTROL_KEYS = {
    "\r": ENTER,
    "\n": ENTER,
    "\x7f": BACKSPACE,
    "\x08": BACKSPACE,
    "\x15": CLEAR_LINE,
    "\x03": CTRL_C,
    "\x04": EOF,
    "\x1a": EOF,
}
_CONSOLE_KEYS = {**_CONTROL_KEYS, "\x1b": CLEAR_LINE}  # Esc clears the line in a Windows console
_ESCAPE_SEQUENCES = {
    b"[A": UP,
    b"[B": DOWN,
    b"[H": HOME,
    b"[F": END,
    b"[1~": HOME,
    b"[7~": HOME,
    b"[4~": END,
    b"[8~": END,
    b"[5~": PAGE_UP,
    b"[6~": PAGE_DOWN,
    b"OA": UP,
    b"OB": DOWN,
    b"OH": HOME,
    b"OF": END,
}
_UTF8_CONTINUATIONS = ((0xC2, 0xDF, 1), (0xE0, 0xEF, 2), (0xF0, 0xF4, 3))
_ERASE = "\b \b"
_HIGH_SURROGATES = ("\ud800", "\udbff")
_LOW_SURROGATES = ("\udc00", "\udfff")

_STD_INPUT_HANDLE = -10
_STD_OUTPUT_HANDLE = -11
_ENABLE_ECHO_INPUT = 0x0004
_ENABLE_LINE_INPUT = 0x0002
_GENERIC_READ_WRITE = 0x80000000 | 0x40000000
_FILE_SHARE_READ_WRITE = 0x1 | 0x2
_CONSOLE_TEXTMODE_BUFFER = 1
_OPEN_EXISTING = 3
_INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
_ACTIVE_SCREEN_BUFFER = "CONOUT$"
_CURSOR_MARKERS = ((1, 0), (0, 0))
_KEY_EVENT = 0x0001
_WINDOWS_VIRTUAL_KEYS = {
    0x21: PAGE_UP,  # VK_PRIOR
    0x22: PAGE_DOWN,  # VK_NEXT
    0x23: END,  # VK_END
    0x24: HOME,  # VK_HOME
    0x26: UP,  # VK_UP
    0x28: DOWN,  # VK_DOWN
}


class TerminalBackend(Protocol):
    """The observer's terminal, as the operating system exposes it."""

    def enter_alternate_screen(self) -> bool:
        """Switch to the alternate screen and report whether the terminal confirms it is active."""
        ...

    def confirm_alternate_screen(self) -> bool:
        """Report whether the terminal confirms the alternate screen is still active, keeping any typed keys."""
        ...

    def leave_alternate_screen(self) -> None:
        """Return to the previous screen, even after a failed or unconfirmed switch."""
        ...

    def enable_hidden_input(self) -> bool:
        """Turn off echo and report whether the terminal confirms that typing stays hidden."""
        ...

    def confirm_hidden_input(self) -> bool:
        """Report whether the terminal confirms that typing still stays hidden."""
        ...

    def restore_input(self) -> None:
        """Restore the input settings in place before hidden input, if it changed them.

        Once hidden input was confirmed, typing not yet read belongs to the
        observation and is discarded, so it never reaches the next program.
        """
        ...

    def read_key(self) -> str:
        """Wait for the next key: one character, or a key name such as ``ENTER``, ``BACKSPACE`` or ``EOF``."""
        ...

    def write(self, text: str) -> None:
        """Show text on the alternate screen."""
        ...

    def clear_screen(self) -> None:
        """Erase the alternate screen and move the cursor to its top left corner."""
        ...

    def terminal_size(self) -> tuple[int, int]:
        """The visible screen as ``(columns, rows)``."""
        ...


class ProtectedTerminal:
    """Holds an observation on a confirmed alternate screen with confirmed hidden input.

    The two protections are confirmed separately, alternate screen first.
    Leaving restores the input settings and the previous screen, even when
    either protection was refused.

    Entries and results pass only through a confirmed session: nothing is
    read or shown before both protections hold or after leaving. A hidden
    entry shows nothing of what is typed. A visible entry shows the typed
    characters, never a control or navigation key.

    A protection can stop working during the session, so both are confirmed
    again before anything is shown and after each key arrives, before the
    key is used. Once either is lost the session stops for good: nothing
    more is read or shown, not even on the normal screen.
    """

    def __init__(self, backend: TerminalBackend) -> None:
        self._backend = backend
        self._active = False

    def __enter__(self) -> Self:
        try:
            self._protect()
        except BaseException:
            self._release()
            raise
        self._active = True
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._active = False
        self._release()

    def write(self, text: str) -> None:
        """Show text on the alternate screen."""
        self.verify_protections()
        self._backend.write(text)

    def write_line(self, text: str = "") -> None:
        """Show text on the alternate screen and end the line."""
        self.write(f"{text}\n")

    def clear_screen(self) -> None:
        """Erase the alternate screen."""
        self.verify_protections()
        self._backend.clear_screen()

    def terminal_size(self) -> tuple[int, int]:
        """The visible screen as ``(columns, rows)``."""
        return self._backend.terminal_size()

    def read_hidden_line(self, prompt: str) -> str:
        """Read an entry that never appears on screen. Every space counts, leading and trailing ones too."""
        self.write(prompt)
        return self._read_line(echo=False)

    def read_visible_line(self, prompt: str) -> str:
        """Read an entry, showing its characters on the alternate screen as they are typed."""
        self.write(prompt)
        return self._read_line(echo=True)

    def wait_for_enter(self, prompt: str = "Press Enter to exit") -> None:
        """Keep the alternate screen as it is until the observer presses Enter."""
        self.write(prompt)
        while self._read_key() != ENTER:
            pass

    def show_scrollable_results(self, title: str, rows: Sequence[str], footer: str = "Press Enter to exit") -> None:
        """Show results within the active alternate screen until the observer presses Enter."""
        self.verify_protections()
        _, screen_rows = self.terminal_size()
        if len(rows) + 4 <= screen_rows:
            self.clear_screen()
            body = "".join(f"{row}\n" for row in rows)
            self.write(f"{title}\n\n{body}\n")
            self.wait_for_enter(footer)
            return
        viewport_rows = max(1, screen_rows - 5)
        max_offset = max(0, len(rows) - viewport_rows)
        separator = "\n" if screen_rows >= 6 else ""
        offset = 0
        self._render_results_page(title, rows, offset, viewport_rows, separator, footer)
        while (key := self._read_key()) != ENTER:
            next_offset = _scroll_offset(key, offset, viewport_rows, max_offset)
            if next_offset != offset:
                offset = next_offset
                self._render_results_page(title, rows, offset, viewport_rows, separator, footer)

    def _render_results_page(
        self,
        title: str,
        rows: Sequence[str],
        offset: int,
        viewport_rows: int,
        separator: str,
        footer: str,
    ) -> None:
        page = rows[offset : offset + viewport_rows]
        start = offset + 1
        end = offset + len(page)
        status = f"Showing {start}-{end} of {len(rows)} (Up/Down/PgUp/PgDn/j/k to scroll)"
        body = "".join(f"{row}\n" for row in page)
        self.clear_screen()
        self.write(f"{title}\n\n{body}{separator}{status}\n{footer}")

    def verify_protections(self) -> None:
        """Stop the session for good unless the alternate screen and hidden input both still hold."""
        self._require_active()
        lost = self._lost_protection()
        if lost is not None:
            self._active = False
            raise ProtectionLostError(lost)

    def _lost_protection(self) -> TerminalProtection | None:
        """Hidden input is confirmed first: a terminal answers the alternate screen query as if typing."""
        if not self._backend.confirm_hidden_input():
            return "hidden_input"
        if not self._backend.confirm_alternate_screen():
            return "alternate_screen"
        return None

    def _read_line(self, *, echo: bool) -> str:
        characters: list[str] = []
        while (key := self._read_key()) != ENTER:
            shown = _edit(characters, key)
            if echo and shown:
                self.write(shown)
        self.write("\n")
        return "".join(characters)

    def _read_key(self) -> str:
        self._require_active()
        key = self._backend.read_key()
        if key == CTRL_C:
            raise KeyboardInterrupt
        if key == EOF:
            raise EOFError
        self.verify_protections()  # either protection may have gone while waiting for the key
        return key

    def _require_active(self) -> None:
        if not self._active:
            raise RuntimeError("The protected terminal session is not active.")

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


def _scroll_offset(key: str, offset: int, viewport_rows: int, max_offset: int) -> int:
    """Return the clamped row offset after handling a scrolling key."""
    if key in (DOWN, "j"):
        return min(max_offset, offset + 1)
    if key in (UP, "k"):
        return max(0, offset - 1)
    if key in (PAGE_DOWN, " "):
        return min(max_offset, offset + viewport_rows)
    if key == PAGE_UP:
        return max(0, offset - viewport_rows)
    if key == HOME:
        return 0
    if key == END:
        return max_offset
    return offset


def _edit(characters: list[str], key: str) -> str:
    """Apply a key to the entry and return what a visible entry shows for it."""
    if key == BACKSPACE and characters:
        characters.pop()
        return _ERASE
    if key == CLEAR_LINE:
        erased = _ERASE * len(characters)
        characters.clear()
        return erased
    if _is_character(key):
        characters.append(key)
        return key
    return ""


def _is_character(key: str) -> bool:
    """A single typed character, as opposed to a key name or a control character."""
    return len(key) == 1 and unicodedata.category(key) != "Cc"


class PosixTerminalBackend:
    """A Linux or macOS terminal on the standard input and output descriptors.

    The terminal confirms the alternate screen by answering a DECRQM query for
    mode 1049. Only a report of "set" or "permanently set" within the reply
    timeout counts; silence, "reset" and "not recognized" do not.

    Hidden input counts only when the input settings, read back after turning
    echo off, show neither echo nor newline echo. Redirected input never counts.
    Hidden input also turns line buffering off, so keys arrive one at a time.

    During the observation the same query confirms the alternate screen
    again. Hidden input must still hold, so the reply arrives at once and
    unechoed, and the input settings stay untouched. Keys the observer types
    before or after the reply stay queued, in order, for ``read_key``.
    Restoring the input settings after confirmed hidden input discards typing
    not yet read, whether the terminal or the backend still holds it.
    """

    def __init__(self, input_fd: int = 0, output_fd: int = 1, *, reply_timeout: float = _REPLY_TIMEOUT) -> None:
        self._input_fd = input_fd
        self._output_fd = output_fd
        self._reply_timeout = reply_timeout
        self._switched = False
        self._original_input: list[Any] | None = None
        self._unread: bytes | None = None
        self._typed_ahead = b""

    def enter_alternate_screen(self) -> bool:
        if not (os.isatty(self._input_fd) and os.isatty(self._output_fd)):
            return False
        self._switched = True
        _write_all(self._output_fd, _ENTER_ALTERNATE_SCREEN)
        return self._alternate_screen_active()

    def confirm_alternate_screen(self) -> bool:
        if not self._switched:
            return False
        try:
            _write_all(self._output_fd, _QUERY_ALTERNATE_SCREEN)
            return self._read_report() in _ALTERNATE_SCREEN_ACTIVE
        except OSError:
            return False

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
                self._restore_settings(self._original_input)
        return hidden

    def confirm_hidden_input(self) -> bool:
        try:
            return _echo_off(termios.tcgetattr(self._input_fd))
        except termios.error:  # also redirected input, which has no terminal settings
            return False

    def restore_input(self) -> None:
        if self._original_input is not None:
            self._restore_settings(self._original_input)
            termios.tcflush(self._input_fd, termios.TCIFLUSH)
            self._unread, self._typed_ahead = None, b""

    def read_key(self) -> str:
        byte = self._read_byte()
        if not byte:
            return EOF
        if byte == b"\x1b":
            return self._escape_key()
        if byte[0] >= 0x80:
            return self._utf8_character(byte)
        character = byte.decode("ascii")
        return _CONTROL_KEYS.get(character, character)

    def write(self, text: str) -> None:
        _write_all(self._output_fd, text.encode("utf-8", "replace"))

    def clear_screen(self) -> None:
        _write_all(self._output_fd, _CLEAR_SCREEN)

    def terminal_size(self) -> tuple[int, int]:
        try:
            size = os.get_terminal_size(self._output_fd)
        except OSError:
            return _CONVENTIONAL_SIZE
        return size.columns, size.lines

    def _escape_key(self) -> str:
        """Read a whole CSI or SS3 sequence, so no part of an unfamiliar key becomes text."""
        introducer = self._read_byte(_KEY_TIMEOUT)
        if introducer not in (b"[", b"O"):
            self._keep(introducer)
            return ESCAPE
        sequence = introducer
        while (byte := self._read_byte(_KEY_TIMEOUT)) and 0x20 <= byte[0] <= 0x7E:
            sequence += byte
            if byte[0] >= 0x40:
                return _ESCAPE_SEQUENCES.get(sequence, UNKNOWN)
        self._keep(byte)
        return UNKNOWN

    def _utf8_character(self, lead: bytes) -> str:
        encoded = lead
        for _ in range(_utf8_continuations(lead[0])):
            byte = self._read_byte(_KEY_TIMEOUT)
            if not byte or not 0x80 <= byte[0] <= 0xBF:
                self._keep(byte)
                return UNKNOWN
            encoded += byte
        try:
            return encoded.decode("utf-8")
        except UnicodeDecodeError:
            return UNKNOWN

    def _read_byte(self, timeout: float | None = None) -> bytes | None:
        """The next byte, ``b""`` at the end of input, or None if nothing arrives within ``timeout``."""
        if self._unread is not None:
            byte, self._unread = self._unread, None
            return byte
        if self._typed_ahead:
            byte, self._typed_ahead = self._typed_ahead[:1], self._typed_ahead[1:]
            return byte
        if timeout is not None and not select.select([self._input_fd], [], [], timeout)[0]:
            return None
        return os.read(self._input_fd, 1)

    def _restore_settings(self, original: list[Any]) -> None:
        self._original_input = None
        termios.tcsetattr(self._input_fd, termios.TCSANOW, original)

    def _keep(self, byte: bytes | None) -> None:
        """Hold back a byte that belongs to the next key."""
        self._unread = byte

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
        """The terminal's answer to the query, if it comes in time. Every other byte received is a typed key."""
        deadline = time.monotonic() + self._reply_timeout
        received = b""
        answer = None
        while answer is None and (remaining := deadline - time.monotonic()) > 0:
            if select.select([self._input_fd], [], [], remaining)[0]:
                chunk = os.read(self._input_fd, _READ_SIZE)
                if not chunk:
                    break  # the terminal hung up
                received += chunk
            if report := _ALTERNATE_SCREEN_REPORT.search(received):
                answer = int(report.group(1))
                received = received[: report.start()] + received[report.end() :]
        self._typed_ahead += received
        return answer


def _reply_settings(settings: list[Any]) -> list[Any]:
    """Let the reply through byte by byte without echoing it onto the screen."""
    iflag, oflag, cflag, lflag, ispeed, ospeed, cc = settings
    cc = list(cc)
    cc[termios.VMIN] = 0
    cc[termios.VTIME] = 0
    return [iflag, oflag, cflag, lflag & ~(termios.ICANON | termios.ECHO), ispeed, ospeed, cc]


def _hidden_settings(settings: list[Any]) -> list[Any]:
    """Keep typing, newlines included, off the screen and pass on each key as it is typed. Ctrl-C keeps working."""
    iflag, oflag, cflag, lflag, ispeed, ospeed, cc = settings
    cc = list(cc)
    cc[termios.VMIN] = 1
    cc[termios.VTIME] = 0
    return [iflag, oflag, cflag, lflag & ~(_echo_flags() | termios.ICANON), ispeed, ospeed, cc]


def _echo_off(settings: list[Any]) -> bool:
    _, _, _, lflag, *_ = settings
    return not lflag & _echo_flags()


def _echo_flags() -> int:
    return int(termios.ECHO | termios.ECHONL)


def _utf8_continuations(lead: int) -> int:
    """How many continuation bytes follow a UTF-8 lead byte; none for a byte that cannot lead."""
    return next((count for first, last, count in _UTF8_CONTINUATIONS if first <= lead <= last), 0)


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


class KeyEventChar(ctypes.Union):
    """The character payload of a Windows console ``KEY_EVENT_RECORD``."""

    _fields_ = (("UnicodeChar", wintypes.WORD), ("AsciiChar", ctypes.c_char))


class KeyEventRecord(ctypes.Structure):
    """A Windows console ``KEY_EVENT_RECORD`` (16 bytes on Win32)."""

    _fields_ = (
        # c_int32 / c_uint32 match Win32's 32-bit BOOL/DWORD across LP64 and LLP64.
        ("bKeyDown", ctypes.c_int32),
        ("wRepeatCount", wintypes.WORD),
        ("wVirtualKeyCode", wintypes.WORD),
        ("wVirtualScanCode", wintypes.WORD),
        ("uChar", KeyEventChar),
        ("dwControlKeyState", ctypes.c_uint32),
    )


class InputRecordEvent(ctypes.Union):
    """The event union of a Windows console ``INPUT_RECORD`` (16 bytes on Win32)."""

    _fields_ = (("KeyEvent", KeyEventRecord),)


class InputRecord(ctypes.Structure):
    """A Windows console ``INPUT_RECORD`` (20 bytes on Win32)."""

    _fields_ = (("EventType", wintypes.WORD), ("Event", InputRecordEvent))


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

    def FlushConsoleInputBuffer(self, handle: Handle, /) -> int: ...

    def ReadConsoleInputW(
        self,
        handle: Handle,
        buffer: ctypes._Pointer[InputRecord],
        length: int,
        events_read: ctypes._Pointer[wintypes.DWORD],
        /,
    ) -> int: ...

    def WriteConsoleW(
        self, handle: Handle, text: str, count: int, written: ctypes._Pointer[wintypes.DWORD], reserved: None, /
    ) -> int: ...

    def FillConsoleOutputCharacterW(
        self, handle: Handle, character: str, length: int, origin: Coord, written: ctypes._Pointer[wintypes.DWORD], /
    ) -> int: ...


class WindowsTerminalBackend:
    """A Windows console, whose alternate screen is a second console screen buffer.

    The console confirms the switch only if the buffer it actually shows,
    opened afresh as ``CONOUT$``, follows the new buffer's cursor to two
    different cells, which neither the original buffer nor any other can do.
    During the observation the same check confirms the alternate screen
    again, and the cursor then returns to where the observation left it.

    Hidden input counts only when the console input mode, read back after
    turning echo off, shows no echo. Redirected input has no console mode.
    Hidden input also turns line input off, so keys arrive one at a time.
    Restoring the input mode after confirmed hidden input discards typing
    not yet read.

    Text goes to the alternate buffer itself, never to standard output,
    which still names the original buffer. Keys arrive via ``ReadConsoleInputW``
    so navigation keys (arrows, Page Up, Page Down, Home and End) work
    alongside Unicode characters and control keys.
    """

    def __init__(self, kernel32: Kernel32) -> None:
        self._kernel32 = kernel32
        self._original: Handle = None
        self._alternate: Handle = None
        self._input: Handle = None
        self._original_input_mode: int | None = None
        self._unread: str | None = None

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

    def confirm_alternate_screen(self) -> bool:
        return self._alternate is not None and self._alternate_screen_active()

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
        hidden_mode = self._original_input_mode & ~(_ENABLE_ECHO_INPUT | _ENABLE_LINE_INPUT)
        hidden = bool(self._kernel32.SetConsoleMode(self._input, hidden_mode)) and self._echo_off()
        if not hidden:
            self._restore_mode(self._original_input_mode)
        return hidden

    def confirm_hidden_input(self) -> bool:
        return self._echo_off()

    def restore_input(self) -> None:
        if self._original_input_mode is not None:
            self._restore_mode(self._original_input_mode)
            self._kernel32.FlushConsoleInputBuffer(self._input)

    def _restore_mode(self, mode: int) -> None:
        self._kernel32.SetConsoleMode(self._input, mode)
        self._original_input_mode = None

    def read_key(self) -> str:
        event = self._read_event()
        if event is None:
            return EOF
        if len(event) > 1:
            return event
        if _HIGH_SURROGATES[0] <= event <= _HIGH_SURROGATES[1]:
            event = self._join_surrogates(event)
        return _CONSOLE_KEYS.get(event, event)

    def write(self, text: str) -> None:
        alternate = self._require_alternate()
        encoded = text.encode("utf-16-le", "surrogatepass")
        while encoded:
            written = wintypes.DWORD()
            chunk = encoded.decode("utf-16-le", "surrogatepass")
            shown = self._kernel32.WriteConsoleW(alternate, chunk, len(encoded) // 2, ctypes.pointer(written), None)
            if not (shown and written.value):
                raise OSError("The console refused to show the observation.")
            encoded = encoded[2 * written.value :]

    def clear_screen(self) -> None:
        alternate = self._require_alternate()
        info = self._screen_buffer_info(alternate)
        if info is None or not self._erase(alternate, info.dwSize.X * info.dwSize.Y):
            raise OSError("The console refused to clear the alternate screen.")

    def terminal_size(self) -> tuple[int, int]:
        info = self._screen_buffer_info(self._alternate)
        if info is None:
            return _CONVENTIONAL_SIZE
        window = info.srWindow
        return window.Right - window.Left + 1, window.Bottom - window.Top + 1

    def _erase(self, handle: Handle, cells: int) -> bool:
        written = wintypes.DWORD()
        home = Coord(0, 0)
        return bool(
            self._kernel32.FillConsoleOutputCharacterW(handle, " ", cells, home, ctypes.pointer(written))
            and self._kernel32.SetConsoleCursorPosition(handle, home)
        )

    def _require_alternate(self) -> Handle:
        if self._alternate is None:
            raise RuntimeError("The alternate screen buffer is not active.")
        return self._alternate

    def _read_event(self) -> str | None:
        """The next key name or UTF-16 code unit from the console, or None at the end of input."""
        if self._unread is not None:
            event, self._unread = self._unread, None
            return event
        record = InputRecord()
        count = wintypes.DWORD()
        while True:
            if (
                not self._kernel32.ReadConsoleInputW(self._input, ctypes.pointer(record), 1, ctypes.pointer(count))
                or not count.value
            ):
                return None
            if record.EventType != _KEY_EVENT:
                continue
            key_event = record.Event.KeyEvent
            if not key_event.bKeyDown:
                continue
            if key_event.uChar.UnicodeChar:
                return chr(key_event.uChar.UnicodeChar)
            if (special := _WINDOWS_VIRTUAL_KEYS.get(key_event.wVirtualKeyCode)) is not None:
                return special

    def _join_surrogates(self, high: str) -> str:
        low = self._read_event()
        if low is not None and len(low) == 1 and _LOW_SURROGATES[0] <= low <= _LOW_SURROGATES[1]:
            return (high + low).encode("utf-16-le", "surrogatepass").decode("utf-16-le")
        self._unread = low
        return high

    def _echo_off(self) -> bool:
        mode = self._input_mode()
        return mode is not None and not mode & _ENABLE_ECHO_INPUT

    def _input_mode(self) -> int | None:
        mode = wintypes.DWORD()
        if not self._kernel32.GetConsoleMode(self._input, ctypes.pointer(mode)):
            return None
        return mode.value

    def _alternate_screen_active(self) -> bool:
        position = self._cursor(self._alternate)
        if position is None:
            return False
        try:
            return all(self._shown_cursor_follows(*marker) for marker in _CURSOR_MARKERS)
        finally:
            self._kernel32.SetConsoleCursorPosition(self._alternate, Coord(*position))

    def _shown_cursor_follows(self, x: int, y: int) -> bool:
        """Move the alternate buffer's cursor and report whether the buffer the console shows moved with it."""
        if not self._kernel32.SetConsoleCursorPosition(self._alternate, Coord(x, y)):
            return False
        return self._shown_cursor() == (x, y)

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
        info = self._screen_buffer_info(handle)
        if info is None:
            return None
        return info.dwCursorPosition.X, info.dwCursorPosition.Y

    def _screen_buffer_info(self, handle: Handle) -> ConsoleScreenBufferInfo | None:
        info = ConsoleScreenBufferInfo()
        if not self._kernel32.GetConsoleScreenBufferInfo(handle, ctypes.pointer(info)):
            return None
        return info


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
            "FlushConsoleInputBuffer": (bool_, [handle]),
            "ReadConsoleInputW": (bool_, [handle, ctypes.POINTER(InputRecord), dword, ctypes.POINTER(dword)]),
            "WriteConsoleW": (bool_, [handle, wintypes.LPCWSTR, dword, ctypes.POINTER(dword), wintypes.LPVOID]),
            "FillConsoleOutputCharacterW": (bool_, [handle, wintypes.WCHAR, dword, coord, ctypes.POINTER(dword)]),
        }
        for name, (restype, argtypes) in signatures.items():
            function = getattr(kernel32, name)
            function.restype = restype
            function.argtypes = argtypes
        return cast(Kernel32, kernel32)
