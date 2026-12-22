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
import math
import os
import re
import select
import sys
import time
import unicodedata
from collections import deque
from collections.abc import Callable, Sequence
from ctypes import wintypes
from dataclasses import dataclass
from types import TracebackType
from typing import Any, Literal, Protocol, Self, cast

from parade.errors import (
    AlternateScreenRequiredError,
    HiddenInputRequiredError,
    InvalidTerminalInputError,
    ProtectionLostError,
    TerminalProtection,
)

if sys.platform != "win32":
    import fcntl
    import termios
else:  # pragma: no cover - Windows has neither module; its console backend never needs them
    fcntl: Any = None
    termios: Any = None

_CLEANUP_ERRORS: tuple[type[BaseException], ...] = (OSError,) if termios is None else (OSError, termios.error)

_ENTER_ALTERNATE_SCREEN = b"\x1b[?1049h"
_LEAVE_ALTERNATE_SCREEN = b"\x1b[?1049l"
_QUERY_ALTERNATE_SCREEN = b"\x1b[?1049$p"
_ALTERNATE_SCREEN_REPORT = re.compile(rb"\x1b\[\?1049;([0-4])\$y")
_ALTERNATE_SCREEN_REPORT_LEN = 11  # bytes; every report is this long
_ALTERNATE_SCREEN_ACTIVE = frozenset({1, 3})  # DECRPM: set, permanently set
_REPLY_TIMEOUT = 1.0  # seconds; leaves room for a remote session's round trip
_READ_SIZE = 256
_DRAIN_READ_SIZE = 4096
_DRAIN_QUIET = 0.01  # seconds; a full terminal passes on what it still holds well within this
_DRAIN_TIMEOUT = 0.2  # seconds; input that never pauses must not delay leaving
_HIDE_ATTEMPTS = 2  # a terminal that refuses once may still hide input on the next attempt
_KEY_TIMEOUT = 0.1  # seconds; the bytes of a single key arrive together
_MAX_ESCAPE_LENGTH = 32
_INPUT_POLL_INTERVAL = 0.05  # seconds; detects hidden-input loss promptly while idle
_SCREEN_CHECK_INTERVAL = 0.15  # seconds; detects alternate-screen loss promptly while idle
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
INVALID_INPUT = "INVALID_INPUT"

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
_VK_MENU = 0x12  # the Alt key
_CONSOLE_READ_NOWAIT = 0x0002
_WAIT_OBJECT_0 = 0x00000000
_WAIT_TIMEOUT = 0x00000102
_TIMED_OUT = object()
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

    def read_key(self, timeout: float | None = None) -> str | None:
        """Wait up to ``timeout`` seconds for the next key, or return ``None`` if the wait expires.

        Returns one character or a key name such as ``ENTER``, ``BACKSPACE``,
        ``EOF`` or ``INVALID_INPUT``. When ``timeout`` is ``None``, waits
        until a key or end of input arrives.
        """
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

    def __init__(
        self,
        backend: TerminalBackend,
        *,
        poll_interval: float = _INPUT_POLL_INTERVAL,
        screen_check_interval: float = _SCREEN_CHECK_INTERVAL,
        cleanup_guard: Callable[[], contextlib.AbstractContextManager[None]] = contextlib.nullcontext,
    ) -> None:
        self._backend = backend
        self._active = False
        self._input_held = False
        self._screen_held = False
        self._poll_interval = poll_interval
        self._screen_check_every = max(1, math.ceil(screen_check_interval / max(poll_interval, 1e-9)))
        self._cleanup_guard = cleanup_guard

    def __enter__(self) -> Self:
        self._input_held = True
        self._screen_held = True
        try:
            self._protect()
            self._active = True
            return self
        except BaseException:
            self._release(suppress_errors=True)
            raise

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self._release(suppress_errors=exc_type is not None)

    def close(self) -> None:
        """Restore the terminal if a signal kept ``__exit__`` from starting. Otherwise change nothing."""
        self._release(suppress_errors=True)

    def write(self, text: str) -> None:
        """Show text on the alternate screen, confirming both protections again if only part of it goes out."""
        self.verify_protections()
        if isinstance(self._backend, PosixTerminalBackend | WindowsTerminalBackend):
            self._backend.write(text, before_retry=self.verify_protections)
        else:
            self._backend.write(text)

    def write_line(self, text: str = "") -> None:
        """Show text on the alternate screen and end the line."""
        self.write(f"{text}\n")

    def clear_screen(self) -> None:
        """Erase the alternate screen."""
        self.verify_protections()
        if isinstance(self._backend, PosixTerminalBackend):
            self._backend.clear_screen(before_retry=self.verify_protections)
        else:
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
        viewport = _ResultsViewport(title, footer, *self.terminal_size())
        state = _ResultsState.build(rows, viewport)
        self._render_results(rows, viewport, state)
        while (key := self._read_results_event((viewport.cols, viewport.rows))) != ENTER:
            next_size = self.terminal_size()
            resized = next_size != (viewport.cols, viewport.rows)
            if resized:
                viewport = _ResultsViewport(title, footer, *next_size)
                state = _ResultsState.build(rows, viewport, offset=state.offset)
            next_state = state if key is None else state.handle_key(key, viewport)
            if resized or next_state.offset != state.offset:
                state = next_state
                self._render_results(rows, viewport, state)

    def _render_results(self, rows: Sequence[str], viewport: _ResultsViewport, state: _ResultsState) -> None:
        self.clear_screen()
        if state.mode == "too_small":
            self.write(_resize_message(viewport))
            return
        if state.mode == "single":
            body = "".join(f"{row}\n" for row in rows)
            self.write(f"{viewport.title}\n\n{body}\n{viewport.footer}")
            return
        page = rows[state.offset : state.offset + state.page_rows]
        self.write(_format_page(viewport, page, state.offset, len(rows), state.chrome))

    def verify_protections(self) -> None:
        """Stop the session for good unless the alternate screen and hidden input both still hold."""
        self._require_active()
        lost = self._lost_protection()
        if lost is not None:
            self._active = False
            raise ProtectionLostError(lost)

    def _verify_hidden_input(self) -> None:
        self._require_active()
        if not self._backend.confirm_hidden_input():
            self._active = False
            raise ProtectionLostError("hidden_input")

    def _lost_protection(self) -> TerminalProtection | None:
        """Hidden input is confirmed before and after the query, so it neither echoes nor stays lost afterward."""
        if not self._backend.confirm_hidden_input():
            return "hidden_input"
        if not self._backend.confirm_alternate_screen():
            return "alternate_screen"
        if not self._backend.confirm_hidden_input():
            return "hidden_input"
        return None

    def _read_line(self, *, echo: bool) -> str:
        characters: list[str] = []
        while (key := self._read_key()) != ENTER:
            if key == INVALID_INPUT:
                raise InvalidTerminalInputError
            shown = _edit(characters, key)
            if echo and shown:
                self.write(shown)
        self.write("\n")
        return "".join(characters)

    def _read_key(self) -> str:
        idle_polls = 0
        while True:
            key, idle_polls = self._poll_key(idle_polls)
            if key is not None:
                return key

    def _read_results_event(self, current_size: tuple[int, int]) -> str | None:
        """Return the next key, or ``None`` if the terminal size changes while idle."""
        idle_polls = 0
        while True:
            key, idle_polls = self._poll_key(idle_polls)
            if key is not None:
                return key
            if self.terminal_size() != current_size:
                return None

    def _poll_key(self, idle_polls: int) -> tuple[str | None, int]:
        self._require_active()
        key = self._backend.read_key(timeout=self._poll_interval)
        if key is not None:
            if key == CTRL_C:
                raise KeyboardInterrupt
            if key == EOF:
                raise EOFError
            self.verify_protections()  # either protection may have gone while waiting for the key
            return key, 0
        idle_polls += 1
        if idle_polls % self._screen_check_every == 0:
            self.verify_protections()
        else:
            self._verify_hidden_input()
        return None, idle_polls

    def _require_active(self) -> None:
        if not self._active:
            raise RuntimeError("The protected terminal session is not active.")

    def _protect(self) -> None:
        if not self._backend.enter_alternate_screen():
            raise AlternateScreenRequiredError
        if not self._backend.enable_hidden_input():
            raise HiddenInputRequiredError

    def _release(self, *, suppress_errors: bool) -> None:
        """Restore the terminal, trying once more whatever a failure or a signal left undone.

        A signal can still arrive before the cleanup guard defers it. Such a signal is the last one: the guard's
        owner ignores any other, so the second attempt, or ``close`` if the signal came just before it, completes.
        """
        try:
            self._active = False
            with self._cleanup_guard():
                self._release_backend(suppress_errors=suppress_errors)
        finally:
            with self._cleanup_guard():
                self._release_backend(suppress_errors=True)
                self._input_held = self._screen_held = False  # A lasting failure gets no third attempt.

    def _release_backend(self, *, suppress_errors: bool) -> None:
        with contextlib.suppress(*(_CLEANUP_ERRORS if suppress_errors else ())):
            try:
                if self._input_held:
                    self._backend.restore_input()
                    self._input_held = False
            finally:
                if self._screen_held:
                    self._backend.leave_alternate_screen()
                    self._screen_held = False


@dataclass(frozen=True)
class _ResultsViewport:
    title: str
    footer: str
    cols: int
    rows: int


@dataclass(frozen=True)
class _PageChrome:
    show_title: bool
    title_gap: str
    body_gap: str
    status_kind: Literal["full", "compact", "none"]


_CHROME_OPTIONS = (
    _PageChrome(show_title=True, title_gap="\n", body_gap="\n", status_kind="full"),
    _PageChrome(show_title=True, title_gap="\n", body_gap="", status_kind="full"),
    _PageChrome(show_title=True, title_gap="", body_gap="", status_kind="full"),
    _PageChrome(show_title=True, title_gap="\n", body_gap="", status_kind="compact"),
    _PageChrome(show_title=True, title_gap="", body_gap="", status_kind="compact"),
    _PageChrome(show_title=False, title_gap="", body_gap="", status_kind="compact"),
    _PageChrome(show_title=False, title_gap="", body_gap="", status_kind="none"),
)


@dataclass(frozen=True)
class _ResultsState:
    mode: Literal["single", "paged", "too_small"]
    heights: tuple[int, ...]
    offset: int
    page_rows: int
    max_offset: int
    chrome: _PageChrome

    @classmethod
    def build(cls, rows: Sequence[str], viewport: _ResultsViewport, *, offset: int = 0) -> Self:
        if _single_screen_lines(viewport, rows) <= viewport.rows:
            return cls("single", (), 0, len(rows), 0, _CHROME_OPTIONS[0])
        heights = tuple(_wrapped_lines(row, viewport.cols) for row in rows)
        max_offset = _earliest_page_start(heights, len(heights), viewport)
        return cls._at_offset(heights, min(max(0, offset), max_offset), max_offset, viewport)

    @classmethod
    def _at_offset(cls, heights: tuple[int, ...], offset: int, max_offset: int, viewport: _ResultsViewport) -> Self:
        if _needs_resize(heights, offset, viewport):
            return cls("too_small", heights, offset, 0, max_offset, _CHROME_OPTIONS[-1])
        page_rows, chrome = _visible_page(heights, offset, viewport)
        return cls("paged", heights, offset, page_rows, max_offset, chrome)

    def handle_key(self, key: str, viewport: _ResultsViewport) -> Self:
        if self.mode == "single":
            return self
        next_offset = self._next_offset(key, viewport)
        if next_offset == self.offset:
            return self
        return self._at_offset(self.heights, next_offset, self.max_offset, viewport)

    def _next_offset(self, key: str, viewport: _ResultsViewport) -> int:
        """The clamped row offset after a scrolling key."""
        if key in (DOWN, "j"):
            return min(self.max_offset, self.offset + 1)
        if key in (UP, "k"):
            return max(0, self.offset - 1)
        if key in (PAGE_DOWN, " "):
            return min(self.max_offset, self.offset + max(1, self.page_rows))
        if key == PAGE_UP:
            return _earliest_page_start(self.heights, self.offset, viewport)
        if key == HOME:
            return 0
        if key == END:
            return self.max_offset
        return self.offset


def _needs_resize(heights: Sequence[int], offset: int, viewport: _ResultsViewport) -> bool:
    if offset >= len(heights):
        return False
    return heights[offset] + _wrapped_lines(viewport.footer, viewport.cols) > viewport.rows


def _resize_message(viewport: _ResultsViewport) -> str:
    for message in (
        f"Resize terminal to view results.\n{viewport.footer}",
        f"Resize terminal.\n{viewport.footer}",
        "Resize terminal.",
    ):
        if _wrapped_lines(message, viewport.cols) <= viewport.rows:
            return message
    return "Resize"[: max(1, viewport.cols - 1)]  # A full line would wrap and scroll the hint away.


def _wrapped_lines(text: str, screen_cols: int) -> int:
    width = max(1, screen_cols)
    return sum((len(line) // width) + 1 for line in text.split("\n"))


def _status_text(start: int, end: int, total: int, kind: Literal["full", "compact", "none"]) -> str:
    if kind == "full":
        return f"Showing {start}-{end} of {total} (Up/Down/PgUp/PgDn/j/k to scroll)"
    if kind == "compact":
        return f"{start}-{end}/{total}"
    return ""


def _format_page(
    viewport: _ResultsViewport,
    page: Sequence[str],
    offset: int,
    total: int,
    chrome: _PageChrome,
) -> str:
    start = offset + 1 if page else 0
    end = offset + len(page)
    header = f"{viewport.title}\n{chrome.title_gap}" if chrome.show_title else ""
    body = "".join(f"{row}\n" for row in page)
    status = _status_text(start, end, total, chrome.status_kind)
    status_block = f"{chrome.body_gap}{status}\n" if status else ""
    return f"{header}{body}{status_block}{viewport.footer}"


def _single_screen_lines(viewport: _ResultsViewport, rows: Sequence[str]) -> int:
    body = sum(_wrapped_lines(row, viewport.cols) for row in rows)
    return _wrapped_lines(viewport.title, viewport.cols) + 2 + body + _wrapped_lines(viewport.footer, viewport.cols)


def _chrome_lines(chrome: _PageChrome, viewport: _ResultsViewport, start: int, end: int, total: int) -> int:
    title_lines = (
        _wrapped_lines(viewport.title, viewport.cols) + (1 if chrome.title_gap else 0) if chrome.show_title else 0
    )
    status = _status_text(start, end, total, chrome.status_kind)
    status_lines = (1 if chrome.body_gap else 0) + _wrapped_lines(status, viewport.cols) if status else 0
    return title_lines + status_lines + _wrapped_lines(viewport.footer, viewport.cols)


def _visible_page(heights: Sequence[int], offset: int, viewport: _ResultsViewport) -> tuple[int, _PageChrome]:
    total = len(heights)
    if offset >= total:
        return 0, _CHROME_OPTIONS[0]
    first_height = heights[offset]
    chrome = next(
        (
            option
            for option in _CHROME_OPTIONS
            if first_height + _chrome_lines(option, viewport, offset + 1, offset + 1, total) <= viewport.rows
        ),
        _CHROME_OPTIONS[-1],
    )
    used = first_height
    count = 1
    while offset + count < total:
        candidate = used + heights[offset + count]
        if candidate + _chrome_lines(chrome, viewport, offset + 1, offset + count + 1, total) > viewport.rows:
            break
        used = candidate
        count += 1
    return count, chrome


def _earliest_page_start(heights: Sequence[int], end: int, viewport: _ResultsViewport) -> int:
    """The first row of the longest run of rows before ``end`` that one page shows whole."""
    start = max(0, end - 1)
    for candidate in range(end - 1, -1, -1):
        count, _ = _visible_page(heights, candidate, viewport)
        if candidate + count < end:
            break
        start = candidate
    return start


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
    echo off, show neither echo nor newline echo, nor anything that alters or
    drops typed bytes or pauses output. Redirected input never counts.
    Hidden input also turns line buffering off, so keys arrive one at a time.

    During the observation the same query confirms the alternate screen
    again. Hidden input must still hold, so the reply arrives at once and
    unechoed, and the input settings stay untouched. Keys the observer types
    before or after the reply stay queued, in order, for ``read_key``.
    Typing that arrives before hidden input is turned on may have been echoed,
    so it is discarded and never becomes part of an entry. Restoring the input
    settings after confirmed hidden input discards typing not yet read, whether
    the terminal or the backend still holds it.
    """

    def __init__(self, input_fd: int = 0, output_fd: int = 1, *, reply_timeout: float = _REPLY_TIMEOUT) -> None:
        self._input_fd = input_fd
        self._output_fd = output_fd
        self._reply_timeout = reply_timeout
        self._switched = False
        self._startup_input: list[Any] | None = None
        self._original_input: list[Any] | None = None
        self._flush_pending = False
        self._original_fd_flags: int | None = None
        self._original_output: list[Any] | None = None
        self._output_was_blocking = False
        self._unread: bytes | None = None
        self._typed_ahead: deque[int] = deque()
        self._utf8_pending = b""
        self._escape_pending = b""
        self._escape_started: float | None = None
        self._escape_overflow = False

    def enter_alternate_screen(self) -> bool:
        if not (os.isatty(self._input_fd) and os.isatty(self._output_fd)):
            return False
        self._switched = True  # even if the write fails: part of it may have gone out, so leaving is still due
        try:
            self._write_bounded(_ENTER_ALTERNATE_SCREEN)
            return self._alternate_screen_active()
        except OSError:
            return False

    def confirm_alternate_screen(self) -> bool:
        if not self._switched:
            return False
        try:
            return self._ask_alternate_screen(keep_typed=True)
        except OSError:
            return False

    def leave_alternate_screen(self) -> None:
        """Return to the previous screen, or fail within a set time if the terminal accepts no output.

        Whatever could not be put back stays pending for another attempt.
        """
        try:
            if self._switched:
                self._resume_output()
                self._write_in_time(_LEAVE_ALTERNATE_SCREEN)
                self._switched = False
        finally:
            self._restore_output()

    def enable_hidden_input(self) -> bool:
        if not os.isatty(self._input_fd):
            return False
        self._discard_buffered_input()
        try:
            self._original_input = termios.tcgetattr(self._input_fd)
        except termios.error:
            return False
        self._flush_pending = self._hide_input(self._original_input)
        if not self._flush_pending:
            with contextlib.suppress(termios.error):
                self._restore_settings(self._original_input)
        return self._flush_pending

    def confirm_hidden_input(self) -> bool:
        try:
            return _hidden_input_intact(termios.tcgetattr(self._input_fd))
        except termios.error:  # also redirected input, which has no terminal settings
            return False

    def restore_input(self) -> None:
        self._discard_buffered_input()
        first_error: BaseException | None = None
        for restore in (self._finish_hidden_input, self._restore_startup_input, self._restore_fd_flags):
            try:
                restore()
            except _CLEANUP_ERRORS as error:
                first_error = first_error or error
        if first_error is not None:
            raise first_error

    def _restore_startup_input(self) -> None:
        if self._startup_input is not None:
            termios.tcsetattr(self._input_fd, termios.TCSANOW, self._startup_input)
            self._startup_input = None

    def _discard_buffered_input(self) -> None:
        self._unread = None
        self._typed_ahead.clear()
        self._utf8_pending = b""
        self._escape_pending = b""
        self._escape_started = None
        self._escape_overflow = False

    def _finish_hidden_input(self) -> None:
        """Discard unread typing and restore the settings, whichever of the two is still to be done."""
        if self._original_input is None:
            if self._flush_pending:
                self._flush_input()
        elif self._flush_pending:
            self._flush_and_restore(self._original_input)
        else:
            self._restore_settings(self._original_input)

    def _flush_and_restore(self, original: list[Any]) -> None:
        """Discard unread typing and restore the settings in one step, so nothing typed in between slips through.

        That step discards only what the terminal has ready, and a Linux pseudo-terminal holds back more than
        that. Drain the terminal first, or the rest would arrive, and be echoed, once the settings are back.
        If hidden input was lost, hide it again before that, or draining itself would echo the rest. If it cannot
        be hidden again, flush instead: unlike the restoration, that also discards what the terminal holds back.
        Then let output flow again if it was paused, because macOS waits for it before that step.

        If the terminal refuses, still try each step alone before reporting the refusal. The settings come first,
        so the flush also discards anything typed before they took effect. Flushing stays pending until both
        the settings restoration and the flush have succeeded.
        """
        if self.confirm_hidden_input() or self._hide_input_again(original):
            self._drain_input()
        else:
            with contextlib.suppress(termios.error):
                termios.tcflush(self._input_fd, termios.TCIFLUSH)
        with contextlib.suppress(termios.error):
            termios.tcflow(self._output_fd, termios.TCOON)
        try:
            self._restore_settings(original, termios.TCSAFLUSH)
            self._flush_pending = False
        except termios.error:
            with contextlib.suppress(termios.error):
                self._restore_settings(original)
            with contextlib.suppress(termios.error):
                termios.tcflush(self._input_fd, termios.TCIFLUSH)
                self._flush_pending = self._original_input is not None
            raise

    def _hide_input_again(self, original: list[Any]) -> bool:
        """Turn echo back off and report whether that is confirmed."""
        for _ in range(_HIDE_ATTEMPTS):
            with contextlib.suppress(termios.error):
                termios.tcsetattr(self._input_fd, termios.TCSANOW, _hidden_settings(original))
                if _echo_off(termios.tcgetattr(self._input_fd)):
                    return True
        return False

    def _drain_input(self) -> None:
        """Read and discard waiting input until it pauses, for a short time at most.

        A read that fails or finds nothing although input was reported ready is tried again.
        """
        deadline = time.monotonic() + _DRAIN_TIMEOUT
        wait = 0.0
        while (remaining := deadline - time.monotonic()) > 0:
            chunk = None
            with contextlib.suppress(*_CLEANUP_ERRORS):
                if not select.select([self._input_fd], [], [], min(wait, remaining))[0]:
                    return
                chunk = self._read_nonblocking(_DRAIN_READ_SIZE)
                if chunk == b"" and self._input_ended():
                    return
            if not chunk:
                time.sleep(min(_DRAIN_QUIET, max(0.0, deadline - time.monotonic())))
            wait = _DRAIN_QUIET

    def _input_ended(self) -> bool:
        """Whether an empty read means the end of input rather than a terminal that was just flushed."""
        return not os.isatty(self._input_fd) or _input_state(self._input_fd) == "hung up"

    def _flush_input(self) -> None:
        """Discard unread typing, which stays pending for another attempt until the terminal accepts it."""
        termios.tcflush(self._input_fd, termios.TCIFLUSH)
        self._flush_pending = False

    def read_key(self, timeout: float | None = None) -> str | None:
        deadline = None if timeout is None else time.monotonic() + timeout
        if self._utf8_pending:
            return self._continue_utf8(deadline)
        if self._escape_pending:
            return self._continue_escape(deadline)
        byte = self._read_byte(_remaining(deadline))
        if byte is None:
            return None
        if not byte:
            return EOF
        if byte == b"\x1b":
            self._escape_pending = byte
            self._escape_started = time.monotonic()
            return self._continue_escape(deadline)
        if byte[0] >= 0x80:
            self._utf8_pending = byte
            return self._continue_utf8(deadline)
        character = byte.decode("ascii")
        return _CONTROL_KEYS.get(character, character)

    def write(self, text: str, *, before_retry: Callable[[], None] | None = None) -> None:
        """Show text within the reply timeout, rechecking via ``before_retry`` after any pause or partial write."""
        self._write_bounded(text.encode("utf-8", "replace"), before_retry=before_retry)

    def clear_screen(self, *, before_retry: Callable[[], None] | None = None) -> None:
        self._write_bounded(_CLEAR_SCREEN, before_retry=before_retry)

    def terminal_size(self) -> tuple[int, int]:
        try:
            size = os.get_terminal_size(self._output_fd)
        except OSError:
            return _CONVENTIONAL_SIZE
        return size.columns, size.lines

    def _continue_escape(self, deadline: float | None) -> str | None:
        """Buffer an incomplete CSI or SS3 sequence across polls without losing bytes."""
        if len(self._escape_pending) == 1:
            assert self._escape_started is not None
            escape_deadline = self._escape_started + _KEY_TIMEOUT
            introducer = self._wait_escape_byte(deadline, escape_deadline)
            if introducer is None:
                return self._finish_escape() if time.monotonic() >= escape_deadline else None
            if introducer not in (b"[", b"O"):
                self._keep(introducer)
                return self._finish_escape()
            self._escape_pending += introducer
        return self._read_escape_body(deadline)

    def _wait_escape_byte(self, deadline: float | None, escape_deadline: float) -> bytes | None:
        while time.monotonic() < escape_deadline:
            wait_deadline = escape_deadline if deadline is None else min(deadline, escape_deadline)
            byte = self._read_byte(_remaining(wait_deadline))
            if byte is not None:
                return byte
            if deadline is not None and time.monotonic() >= deadline:
                return None
        return None

    def _read_escape_body(self, deadline: float | None) -> str | None:
        """Consume a confirmed CSI or SS3 body until its final byte or a non-sequence byte.

        When the caller provides a ``deadline``, stop at that deadline even while bytes keep
        arriving, so idle protection checks keep running. The sequence stays pending, so a
        delayed one never leaks its final byte.
        When ``deadline`` is ``None``, wait up to ``_KEY_TIMEOUT`` per byte so a truncated
        sequence cannot block ``read_key()`` forever.
        """
        while True:
            wait_deadline = time.monotonic() + _KEY_TIMEOUT if deadline is None else deadline
            byte = self._read_byte(_remaining(wait_deadline))
            if byte is None:
                return self._finish_escape() if deadline is None else None
            if not byte or not 0x20 <= byte[0] <= 0x7E:
                self._keep(byte)
                return self._finish_escape()
            if (final := self._record_escape_byte(byte)) is not None:
                return final
            if deadline is not None and time.monotonic() >= deadline:
                return None

    def _record_escape_byte(self, byte: bytes) -> str | None:
        if self._escape_overflow or len(self._escape_pending) >= _MAX_ESCAPE_LENGTH:
            self._escape_overflow = True
        else:
            self._escape_pending += byte
        return self._finish_escape() if byte[0] >= 0x40 else None

    def _finish_escape(self) -> str:
        sequence, self._escape_pending = self._escape_pending[1:], b""
        overflow, self._escape_overflow = self._escape_overflow, False
        self._escape_started = None
        if not sequence:
            return ESCAPE
        return UNKNOWN if overflow else _ESCAPE_SEQUENCES.get(sequence, UNKNOWN)

    def _continue_utf8(self, deadline: float | None) -> str | None:
        """Buffer valid UTF-8 prefixes across polls and reject malformed or truncated sequences."""
        expected = 1 + _utf8_continuations(self._utf8_pending[0])
        if expected == 1:
            self._utf8_pending = b""
            return INVALID_INPUT
        while len(self._utf8_pending) < expected:
            byte = self._read_byte(_remaining(deadline))
            if byte is None:
                return None
            if not byte or not 0x80 <= byte[0] <= 0xBF:
                self._keep(byte)
                self._utf8_pending = b""
                return INVALID_INPUT
            self._utf8_pending += byte
        encoded, self._utf8_pending = self._utf8_pending, b""
        try:
            return encoded.decode("utf-8")
        except UnicodeDecodeError:
            return INVALID_INPUT

    def _read_byte(self, timeout: float | None = None) -> bytes | None:
        """The next byte, ``b""`` at the end of input, or None if nothing arrives within ``timeout``."""
        if self._unread is not None:
            byte, self._unread = self._unread, None
            return byte
        if self._typed_ahead:
            return bytes((self._typed_ahead.popleft(),))
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if not select.select([self._input_fd], [], [], _remaining(deadline))[0]:
                return None
            if (chunk := self._read_ready_chunk(1)) is not None:
                return chunk
            if deadline is not None and time.monotonic() >= deadline:
                return None

    def _read_ready_chunk(self, size: int) -> bytes | None:
        """Up to ``size`` bytes of input reported ready, ``b""`` at its end, or None if it is no longer ready.

        A flush may have taken it, or line buffering turned back on may hold it until the line ends.
        An empty read from a terminal means either a flush or a hangup, and only a hangup shows when polling.
        Input may arrive just after the empty read, so read once more before reporting either.
        """
        chunk = self._read_nonblocking(size)
        if chunk is None or chunk:
            return chunk
        if not os.isatty(self._input_fd):
            return b""
        state = _input_state(self._input_fd)
        if state == "idle":
            return None
        return self._read_nonblocking(size) or (b"" if state == "hung up" else None)

    def _read_nonblocking(self, size: int) -> bytes | None:
        """Up to ``size`` bytes of input, or None if the read would wait, whatever the terminal's settings are now.

        The flag belongs to the open terminal, which other programs share, so it is set only for this read.
        The earlier flags are kept until they are back, so ``restore_input`` can finish what this read could not.
        """
        if sys.platform == "win32":  # pragma: no cover - Windows has no such flag
            raise OSError("This system cannot read a terminal without waiting.")
        flags = fcntl.fcntl(self._input_fd, fcntl.F_GETFL)
        try:
            if not flags & os.O_NONBLOCK:
                if self._original_fd_flags is None:
                    self._original_fd_flags = flags
                fcntl.fcntl(self._input_fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)
            return os.read(self._input_fd, size)
        except BlockingIOError:
            return None
        finally:
            self._restore_fd_flags()

    def _restore_fd_flags(self) -> None:
        """Make reads block again if they did, keeping the flags for another attempt until the system accepts them."""
        if self._original_fd_flags is None:
            return
        fcntl.fcntl(self._input_fd, fcntl.F_SETFL, self._original_fd_flags)
        self._original_fd_flags = None

    def _resume_output(self) -> None:
        """Let output that was paused flow again, if possible.

        Always ask for that, since macOS reports room for output even while it is paused. Linux reports none, and
        resumes what Ctrl-S paused only once Ctrl-S no longer pauses output, so that setting is then off until
        ``_restore_output``.
        """
        if not _accepts_output(self._output_fd, 0):
            with contextlib.suppress(termios.error):
                settings = termios.tcgetattr(self._output_fd)
                iflag, *rest = settings
                if iflag & termios.IXON:
                    self._original_output = settings
                    termios.tcsetattr(self._output_fd, termios.TCSANOW, [iflag & ~termios.IXON, *rest])
        with contextlib.suppress(termios.error):
            termios.tcflow(self._output_fd, termios.TCOON)

    def _write_bounded(self, data: bytes, *, before_retry: Callable[[], None] | None = None) -> None:
        """Write all of ``data`` within the reply timeout or fail, then let writes to the terminal wait again."""
        try:
            self._write_in_time(data, before_retry=before_retry)
        finally:
            self._restore_output()

    def _write_in_time(self, data: bytes, *, before_retry: Callable[[], None] | None = None) -> None:
        """Write all of ``data``, or fail once the terminal has not accepted it within the reply timeout.

        Output can pause again just before a write, so no write may wait. That also affects other programs that
        share the terminal, so ``_restore_output`` must follow.
        """
        deadline = time.monotonic() + self._reply_timeout
        self._make_output_nonblocking()
        while data:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise OSError("The terminal stopped accepting output.")
            if not _accepts_output(self._output_fd, 0):
                if not _accepts_output(self._output_fd, remaining):
                    raise OSError("The terminal stopped accepting output.")
                self._recheck_before_retry(before_retry)
                continue
            try:
                written = os.write(self._output_fd, data)
            except BlockingIOError:
                self._recheck_before_retry(before_retry)
                continue
            if written <= 0:
                raise OSError("The terminal refused to accept the observation.")
            data = data[written:]
            if data:
                self._recheck_before_retry(before_retry)

    def _make_output_nonblocking(self) -> None:
        if os.get_blocking(self._output_fd):
            self._output_was_blocking = True
            os.set_blocking(self._output_fd, False)

    def _recheck_before_retry(self, before_retry: Callable[[], None] | None) -> None:
        if before_retry is None:
            return
        self._restore_output()
        before_retry()
        self._make_output_nonblocking()

    def _restore_output(self) -> None:
        """Undo what writing or resuming output changed, keeping each step for another attempt until it succeeds."""
        first_error: BaseException | None = None
        if self._output_was_blocking:
            try:
                os.set_blocking(self._output_fd, True)
                self._output_was_blocking = False
            except OSError as error:
                first_error = error
        if self._original_output is not None:
            try:
                termios.tcsetattr(self._output_fd, termios.TCSANOW, self._original_output)
                self._original_output = None
            except termios.error as error:
                first_error = first_error or error
        if first_error is not None:
            raise first_error

    def _restore_settings(self, original: list[Any], when: int | None = None) -> None:
        """Restore the settings, keeping them for another attempt until the terminal accepts them."""
        termios.tcsetattr(self._input_fd, termios.TCSANOW if when is None else when, original)
        self._original_input = None

    def _keep(self, byte: bytes | None) -> None:
        """Hold back a byte that belongs to the next key."""
        self._unread = byte

    def _hide_input(self, settings: list[Any]) -> bool:
        hidden = _hidden_settings(settings)
        try:
            termios.tcsetattr(self._input_fd, termios.TCSANOW, hidden)
            if not _hidden_input_intact(termios.tcgetattr(self._input_fd)):
                return False
            # Flush only once hidden input is confirmed, so typing echoed before that is discarded but refused
            # hiding never discards shell input. Nothing after the flush may refuse.
            termios.tcflush(self._input_fd, termios.TCIFLUSH)
            return True
        except termios.error:
            return False

    def _alternate_screen_active(self) -> bool:
        settings = termios.tcgetattr(self._input_fd)
        self._startup_input = settings
        try:
            # Changing the settings must never wait for output, which may be paused. Flushing separately discards
            # typing and any stale report that could pass for the answer.
            termios.tcsetattr(self._input_fd, termios.TCSANOW, _reply_settings(settings))
            termios.tcflush(self._input_fd, termios.TCIFLUSH)
            return self._ask_alternate_screen(keep_typed=False)
        finally:
            termios.tcsetattr(self._input_fd, termios.TCSANOW, settings)
            self._startup_input = None

    def _ask_alternate_screen(self, *, keep_typed: bool) -> bool:
        """Query the terminal and discard whatever it has not taken if it never answers.

        macOS keeps output written while it is paused. Once resumed, it would show an entry or reading after the
        session, and the answer to the query would reach the next program.
        """
        self._write_bounded(_QUERY_ALTERNATE_SCREEN)
        report = self._read_report(keep_typed=keep_typed)
        if report is None:
            with contextlib.suppress(termios.error):
                termios.tcflush(self._output_fd, termios.TCOFLUSH)
        return report in _ALTERNATE_SCREEN_ACTIVE

    def _read_report(self, *, keep_typed: bool) -> int | None:
        """The terminal's answer to the query, if it comes in time.

        Every other byte received is a typed key, kept for ``read_key`` only if ``keep_typed``.
        """
        deadline = time.monotonic() + self._reply_timeout
        received = bytearray()
        answer = None
        while answer is None and (remaining := deadline - time.monotonic()) > 0:
            if not select.select([self._input_fd], [], [], remaining)[0]:
                break
            chunk = self._read_ready_chunk(_READ_SIZE)
            if chunk is None:
                continue
            if not chunk:
                break  # the terminal hung up
            # A report split across reads starts here at the earliest.
            start = max(0, len(received) - (_ALTERNATE_SCREEN_REPORT_LEN - 1))
            received += chunk
            if report := _ALTERNATE_SCREEN_REPORT.search(received, start):
                answer = int(report.group(1))
                del received[report.start() : report.end()]
        if keep_typed:
            self._typed_ahead.extend(received)
        return answer


def _iflag_hazards() -> int:
    """Input flags that strip bytes, alter case, drop CR, or pause output."""
    return int(termios.ISTRIP | int(getattr(termios, "IUCLC", 0)) | termios.IGNCR | termios.IXON)


def _clean_iflag(iflag: int) -> int:
    return iflag & ~_iflag_hazards()


def _raw_input_settings(settings: list[Any], clear_lflag: int) -> list[Any]:
    """Pass on each byte unchanged as it arrives, never waiting in a read, with ``clear_lflag`` turned off as well."""
    iflag, oflag, cflag, lflag, ispeed, ospeed, cc = settings
    cc = list(cc)
    cc[termios.VMIN] = 0
    cc[termios.VTIME] = 0
    return [_clean_iflag(iflag), oflag, cflag, lflag & ~(termios.ICANON | clear_lflag), ispeed, ospeed, cc]


def _reply_settings(settings: list[Any]) -> list[Any]:
    """Let the reply through byte by byte without echoing it onto the screen or pausing output."""
    return _raw_input_settings(settings, termios.ECHO)


def _hidden_settings(settings: list[Any]) -> list[Any]:
    """Keep typing, newlines included, off the screen and pass on each key unchanged. Ctrl-C keeps working.

    Each line shown starts at the left edge, even if the shell had turned that off. Turning that on must not
    also turn on a leftover setting that changes output to upper case, since it would garble the query.
    """
    iflag, oflag, *rest = _raw_input_settings(settings, _echo_flags())
    upper_case = int(getattr(termios, "OLCUC", 0))
    return [iflag, (oflag | termios.OPOST | termios.ONLCR) & ~upper_case, *rest]


def _hidden_input_intact(settings: list[Any]) -> bool:
    """Whether typing stays hidden and still reaches the observatory unchanged."""
    iflag, *_ = settings
    return _echo_off(settings) and not iflag & _iflag_hazards()


def _echo_off(settings: list[Any]) -> bool:
    _, _, _, lflag, *_ = settings
    return not lflag & _echo_flags()


def _echo_flags() -> int:
    return int(termios.ECHO | termios.ECHONL)


def _utf8_continuations(lead: int) -> int:
    """How many continuation bytes follow a UTF-8 lead byte; none for a byte that cannot lead."""
    return next((count for first, last, count in _UTF8_CONTINUATIONS if first <= lead <= last), 0)


def _remaining(deadline: float | None) -> float | None:
    return None if deadline is None else max(0.0, deadline - time.monotonic())


def _accepts_output(fd: int, timeout: float) -> bool:
    """Whether the terminal has room for output within ``timeout`` seconds. Paused output has none."""
    return bool(select.select([], [fd], [], timeout)[1])


def _input_state(fd: int) -> Literal["idle", "ready", "hung up"]:
    if sys.platform == "win32":  # pragma: no cover - Windows cannot poll its console
        raise OSError("This system cannot poll a terminal.")
    poll = select.poll()
    poll.register(fd, select.POLLIN)
    events = next((events for _, events in poll.poll(0)), 0)
    if events & (select.POLLHUP | select.POLLERR | select.POLLNVAL):
        return "hung up"
    return "ready" if events & select.POLLIN else "idle"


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

    def WaitForSingleObject(self, handle: Handle, milliseconds: int, /) -> int: ...

    def ReadConsoleInputW(
        self,
        handle: Handle,
        buffer: ctypes._Pointer[InputRecord],
        length: int,
        events_read: ctypes._Pointer[wintypes.DWORD],
        /,
    ) -> int: ...

    def ReadConsoleInputExW(
        self,
        handle: Handle,
        buffer: ctypes._Pointer[InputRecord],
        length: int,
        events_read: ctypes._Pointer[wintypes.DWORD],
        flags: int,
        /,
    ) -> int:
        """Older Windows versions lack this function."""
        ...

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
    which still names the original buffer. Keys arrive as console input
    records so navigation keys (arrows, Page Up, Page Down, Home and End)
    work alongside Unicode characters and control keys. A character typed as
    Alt and its numeric keypad code arrives when Alt is released.

    Another program can take the input reported ready, so a read with a
    timeout never waits for more, except on older Windows versions, whose
    reads always wait.
    """

    def __init__(self, kernel32: Kernel32) -> None:
        self._kernel32 = kernel32
        self._original: Handle = None
        self._alternate: Handle = None
        self._input: Handle = None
        self._original_input_mode: int | None = None
        self._flush_pending = False
        self._pending: deque[str] = deque()
        self._pending_high_surrogate: str | None = None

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
        activated = self._original is None or bool(self._kernel32.SetConsoleActiveScreenBuffer(self._original))
        if activated:
            self._original = None  # Until then another attempt can still show the previous screen.
        closed = self._alternate is None or bool(self._kernel32.CloseHandle(self._alternate))
        if closed:
            self._alternate = None  # Until then another attempt can still close the buffer.
        if not (activated and closed):
            raise OSError("The console could not restore the previous screen.")

    def enable_hidden_input(self) -> bool:
        self._input = self._kernel32.GetStdHandle(_STD_INPUT_HANDLE)
        self._original_input_mode = self._input_mode()
        if self._original_input_mode is None:
            return False
        hidden_mode = self._original_input_mode & ~(_ENABLE_ECHO_INPUT | _ENABLE_LINE_INPUT)
        self._flush_pending = bool(self._kernel32.SetConsoleMode(self._input, hidden_mode)) and self._echo_off()
        if not self._flush_pending:
            self._restore_mode(self._original_input_mode)
        return self._flush_pending

    def confirm_hidden_input(self) -> bool:
        return self._echo_off()

    def restore_input(self) -> None:
        self._pending.clear()
        self._pending_high_surrogate = None
        # The mode comes first, so the flush also discards anything typed before it took effect.
        # Keep flushing pending until both the mode restoration and the flush have succeeded.
        if self._original_input_mode is not None:
            self._restore_mode(self._original_input_mode)
        if self._flush_pending and self._kernel32.FlushConsoleInputBuffer(self._input):
            self._flush_pending = self._original_input_mode is not None
        if self._flush_pending or self._original_input_mode is not None:
            raise OSError("The console could not restore input settings.")

    def _restore_mode(self, mode: int) -> None:
        """Restore the mode, keeping it for another attempt until the console accepts it."""
        if self._kernel32.SetConsoleMode(self._input, mode):
            self._original_input_mode = None

    def read_key(self, timeout: float | None = None) -> str | None:
        deadline = None if timeout is None else time.monotonic() + timeout
        if self._pending_high_surrogate is not None:
            return self._finish_surrogate(deadline)
        event = self._read_event(deadline)
        if event is _TIMED_OUT:
            return None
        assert isinstance(event, str)
        if len(event) > 1:
            return event
        if _HIGH_SURROGATES[0] <= event <= _HIGH_SURROGATES[1]:
            self._pending_high_surrogate = event
            return self._finish_surrogate(deadline)
        return _CONSOLE_KEYS.get(event, event)

    def write(self, text: str, *, before_retry: Callable[[], None] | None = None) -> None:
        """Show text, calling ``before_retry`` each time the console took only part of it."""
        alternate = self._require_alternate()
        encoded = text.encode("utf-16-le", "surrogatepass")
        while encoded:
            written = wintypes.DWORD()
            chunk = encoded.decode("utf-16-le", "surrogatepass")
            shown = self._kernel32.WriteConsoleW(alternate, chunk, len(encoded) // 2, ctypes.pointer(written), None)
            if not (shown and written.value):
                raise OSError("The console refused to show the observation.")
            encoded = encoded[2 * written.value :]
            if encoded and before_retry is not None:
                before_retry()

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

    def _read_event(self, deadline: float | None = None) -> str | object:
        """The next key name or UTF-16 code unit, or ``_TIMED_OUT`` on timeout."""
        if self._pending:
            return self._pending.popleft()
        record = InputRecord()
        while True:
            if not self._wait_for_input(deadline):
                return _TIMED_OUT
            arrived = self._read_one_record(record, wait=deadline is None)
            if arrived and (event := self._decode_key_event(record)) is not None:
                return event
            if deadline is not None and time.monotonic() >= deadline:
                return _TIMED_OUT

    def _wait_for_input(self, deadline: float | None) -> bool:
        if deadline is None:
            return True
        timeout_ms = math.ceil(max(0.0, deadline - time.monotonic()) * 1000)
        result = self._kernel32.WaitForSingleObject(self._input, timeout_ms)
        if result == _WAIT_OBJECT_0:
            return True
        if result == _WAIT_TIMEOUT:
            return False
        raise OSError("The console could not wait for input.")

    def _read_one_record(self, record: InputRecord, *, wait: bool = False) -> bool:
        """Read the next record and report whether there was one.

        The read waits for a record only if ``wait`` or on older Windows versions.
        """
        count = wintypes.DWORD()
        arguments = self._input, ctypes.pointer(record), 1, ctypes.pointer(count)
        read_without_waiting = None if wait else getattr(self._kernel32, "ReadConsoleInputExW", None)
        if read_without_waiting is None:
            succeeded = self._kernel32.ReadConsoleInputW(*arguments)
        else:
            succeeded = read_without_waiting(*arguments, _CONSOLE_READ_NOWAIT)
        if not succeeded:  # Ctrl-D and Ctrl-Z arrive as keys, so this is never the end of input.
            raise OSError("The console could not read input.")
        return bool(count.value)

    def _decode_key_event(self, record: InputRecord) -> str | None:
        """The key pressed, or the character composed with Alt and the numeric keypad once Alt is released."""
        if record.EventType != _KEY_EVENT:
            return None
        key_event = record.Event.KeyEvent
        composed = key_event.wVirtualKeyCode == _VK_MENU and key_event.uChar.UnicodeChar
        if not key_event.bKeyDown and not composed:
            return None
        if key_event.uChar.UnicodeChar:
            event: str | None = chr(key_event.uChar.UnicodeChar)
        else:
            event = _WINDOWS_VIRTUAL_KEYS.get(key_event.wVirtualKeyCode)
        if event is None:
            return None
        repeats = max(1, key_event.wRepeatCount)
        if repeats > 1:
            self._pending.extend([event] * (repeats - 1))
        return event

    def _finish_surrogate(self, deadline: float | None) -> str | None:
        assert self._pending_high_surrogate is not None
        low = self._read_event(deadline)
        if low is _TIMED_OUT:
            return None
        high, self._pending_high_surrogate = self._pending_high_surrogate, None
        if isinstance(low, str) and len(low) == 1 and _LOW_SURROGATES[0] <= low <= _LOW_SURROGATES[1]:
            return (high + low).encode("utf-16-le", "surrogatepass").decode("utf-16-le")
        if isinstance(low, str):
            self._pending.appendleft(low)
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
            confirmed = all(self._shown_cursor_follows(*marker) for marker in _CURSOR_MARKERS)
        finally:
            restored = bool(self._kernel32.SetConsoleCursorPosition(self._alternate, Coord(*position)))
        return confirmed and restored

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
        closed = False
        try:
            cursor = self._cursor(shown)
            closed = bool(self._kernel32.CloseHandle(shown))
            return cursor if closed else None
        finally:
            if not closed:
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
            "WaitForSingleObject": (dword, [handle, dword]),
            "ReadConsoleInputW": (bool_, [handle, ctypes.POINTER(InputRecord), dword, ctypes.POINTER(dword)]),
            "ReadConsoleInputExW": (
                bool_,
                [handle, ctypes.POINTER(InputRecord), dword, ctypes.POINTER(dword), wintypes.USHORT],
            ),
            "WriteConsoleW": (bool_, [handle, wintypes.LPCWSTR, dword, ctypes.POINTER(dword), wintypes.LPVOID]),
            "FillConsoleOutputCharacterW": (bool_, [handle, wintypes.WCHAR, dword, coord, ctypes.POINTER(dword)]),
        }
        for name, (restype, argtypes) in signatures.items():
            if name == "ReadConsoleInputExW" and not hasattr(kernel32, name):
                continue  # older Windows versions lack it
            function = getattr(kernel32, name)
            function.restype = restype
            function.argtypes = argtypes
        return cast(Kernel32, kernel32)
