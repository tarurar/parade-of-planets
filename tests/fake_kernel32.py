"""A Windows console emulated behind the kernel32 functions the observatory calls.

Handles are plain integers. Each one names a screen buffer or the console
input; the console shows exactly one buffer at a time. Constructor flags
reproduce consoles whose standard output is redirected, that cannot create
a buffer, that refuse the switch or a cursor move, that stop describing
their buffers, or that report success without showing the new buffer. Further flags reproduce redirected standard
input and consoles that cannot read or change the input mode, keep echoing
after reporting success, cannot report the mode once echo is off, or fail to
read input.

``typed`` holds what the observer types, delivered one UTF-16 code unit
per read. Once all of it is read, a console that neither idles nor waits
delivers Ctrl-D, so a scripted session ends. Each buffer keeps the text
written to it until it is erased.
``while_waiting`` maps a position in ``typed`` to something that happens
while the observatory waits for that code unit, such as another program
on the same console showing a different buffer or turning echo back on.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

STD_INPUT_HANDLE = -10
STD_OUTPUT_HANDLE = -11
INVALID_HANDLE_VALUE = 2**64 - 1
ENABLE_ECHO_INPUT = 0x0004
ENABLE_LINE_INPUT = 0x0002
DEFAULT_INPUT_MODE = 0x01F7  # processed, line and echo input, mouse, insert, quick edit, extended flags, auto position
KEY_EVENT = 0x0001
FOCUS_EVENT = 0x0010
VK_MENU = 0x12
CONSOLE_READ_NOWAIT = 0x0002
WAIT_OBJECT_0 = 0x00000000
WAIT_TIMEOUT = 0x00000102
WAIT_FAILED = 0xFFFFFFFF
_REDIRECTED_OUTPUT = 7
_REDIRECTED_INPUT = 8
_ORIGINAL = 11
_CONSOLE_INPUT = 12


@dataclass(frozen=True)
class ConsoleEvent:
    """One Windows console ``INPUT_RECORD`` queued in ``FakeKernel32``."""

    event_type: int = KEY_EVENT
    key_down: bool = True
    virtual_key: int = 0
    char_code: int = 0
    repeat_count: int = 1

    @property
    def is_typing(self) -> bool:
        """A key press, or the release of Alt that delivers a character composed on the numeric keypad."""
        composed = self.virtual_key == VK_MENU and self.char_code != 0
        return self.event_type == KEY_EVENT and (self.key_down or composed)


def key_event(char: str = "", *, virtual_key: int = 0, key_down: bool = True, repeat_count: int = 1) -> ConsoleEvent:
    """Build a console ``KEY_EVENT`` record for a character code unit or virtual key."""
    return ConsoleEvent(
        event_type=KEY_EVENT,
        key_down=key_down,
        virtual_key=virtual_key,
        char_code=ord(char) if char else 0,
        repeat_count=repeat_count,
    )


@dataclass
class ScreenBuffer:
    cursor: tuple[int, int] = (0, 0)
    size: tuple[int, int] = (80, 25)
    window: tuple[int, int] = (80, 25)
    written: bytearray = field(default_factory=bytearray)
    history: bytearray = field(default_factory=bytearray)

    @property
    def text(self) -> str:
        return self.written.decode("utf-16-le", "surrogatepass")

    @property
    def transcript(self) -> str:
        return self.history.decode("utf-16-le", "surrogatepass")


@dataclass
class FakeKernel32:
    """A console whose screen buffers the observatory can switch between."""

    console_output: bool = True
    creates_buffers: bool = True
    activates_buffers: bool = True
    shows_activated_buffer: bool = True
    positions_cursor: bool = True
    describes_buffers: bool = True
    opens_active_buffer: bool = True
    original_cursor: tuple[int, int] = (4, 2)
    console_input: bool = True
    reads_input_mode: bool = True
    sets_input_mode: bool = True
    disables_echo: bool = True
    reports_hidden_input: bool = True
    reads_input: bool = True
    input_mode: int = DEFAULT_INPUT_MODE
    typed: str = ""
    events: list[ConsoleEvent] = field(default_factory=list)
    while_waiting: dict[int, Callable[[], None]] = field(default_factory=dict)
    writes_console: bool = True
    write_limit: int = 2**31
    flushes_input: bool = True
    closes_handles: bool = True
    restores_input_mode: bool = True
    restores_active_buffer: bool = True
    wait_on_empty: bool = False
    wait_fails: bool = False
    window: tuple[int, int] = (80, 25)
    buffer_size: tuple[int, int] | None = None
    buffers: dict[int, ScreenBuffer] = field(default_factory=dict)
    aliases: dict[int, int] = field(default_factory=dict)
    closed: list[int] = field(default_factory=list)
    close_attempts: list[int] = field(default_factory=list)
    flush_attempts: int = 0
    set_mode_calls: list[int] = field(default_factory=list)
    set_active_calls: list[int] = field(default_factory=list)
    active: int = _ORIGINAL
    _next_handle: int = 100
    _units_read: int = 0
    _idle_callback_ran: bool = False

    def __post_init__(self) -> None:
        self.buffers[_ORIGINAL] = self._new_buffer(cursor=self.original_cursor)
        encoded = self.typed.encode("utf-16-le", "surrogatepass")
        typed_units = (encoded[i : i + 2].decode("utf-16-le", "surrogatepass") for i in range(0, len(encoded), 2))
        self._events: deque[ConsoleEvent] = deque(
            [*self.events] if self.events else (key_event(unit) for unit in typed_units)
        )

    @property
    def shows_original_buffer(self) -> bool:
        return self.active == _ORIGINAL

    @property
    def original_buffer(self) -> ScreenBuffer:
        return self.buffers[_ORIGINAL]

    @property
    def created_buffers(self) -> list[ScreenBuffer]:
        return [buffer for handle, buffer in self.buffers.items() if handle != _ORIGINAL]

    @property
    def shown_buffer(self) -> ScreenBuffer:
        return self.buffers[self.active]

    @property
    def unread(self) -> str:
        return "".join(chr(event.char_code) for event in self._events if event.is_typing and event.char_code)

    @property
    def units_read(self) -> int:
        """How many typed code units the observatory has read, whatever became of the rest."""
        return self._units_read

    @property
    def open_handles(self) -> set[int]:
        return {handle for handle in [*self.buffers, *self.aliases] if handle != _ORIGINAL} - set(self.closed)

    def show_original_buffer(self) -> None:
        """Another program on the console shows the original buffer again."""
        self.active = _ORIGINAL

    def show_another_buffer(self) -> None:
        """Another program on the console shows a buffer of its own, with the cursor at the top left."""
        self.active = self._new_handle()
        self.buffers[self.active] = self._new_buffer()

    def turn_echo_on(self) -> None:
        """Another program on the console turns input echo back on."""
        self.input_mode |= ENABLE_ECHO_INPUT

    def GetStdHandle(self, std_handle: int) -> int:
        if std_handle == STD_INPUT_HANDLE:
            return _CONSOLE_INPUT if self.console_input else _REDIRECTED_INPUT
        assert std_handle == STD_OUTPUT_HANDLE
        return _ORIGINAL if self.console_output else _REDIRECTED_OUTPUT

    def GetConsoleMode(self, handle: int, mode) -> int:
        echo_off = not self.input_mode & ENABLE_ECHO_INPUT
        if handle != _CONSOLE_INPUT or not self.reads_input_mode or (echo_off and not self.reports_hidden_input):
            return 0
        mode.contents.value = self.input_mode
        return 1

    def SetConsoleMode(self, handle: int, mode: int) -> int:
        self.set_mode_calls.append(mode)
        if handle != _CONSOLE_INPUT or not self.sets_input_mode:
            return 0
        if mode & ENABLE_ECHO_INPUT and not self.restores_input_mode:
            return 0
        kept_echo = 0 if self.disables_echo else self.input_mode & ENABLE_ECHO_INPUT
        self.input_mode = mode | kept_echo
        return 1

    def FlushConsoleInputBuffer(self, handle: int) -> int:
        self.flush_attempts += 1
        if handle != _CONSOLE_INPUT or not self.flushes_input:
            return 0
        self._events.clear()
        return 1

    def WaitForSingleObject(self, handle: int, milliseconds: int) -> int:
        if handle != _CONSOLE_INPUT or self.wait_fails:
            return WAIT_FAILED
        if self._events:
            return WAIT_OBJECT_0
        if (event := self.while_waiting.pop(self._units_read, None)) is not None:
            self._idle_callback_ran = True
            event()
            return WAIT_OBJECT_0 if self._events else WAIT_TIMEOUT
        if self._idles:
            if milliseconds > 0:
                time.sleep(min(milliseconds / 1000.0, 0.02))
            return WAIT_OBJECT_0 if self._events else WAIT_TIMEOUT
        # Finite scripted consoles without wait_on_empty or an idle callback deliver Ctrl-D via ReadConsoleInputW.
        return WAIT_OBJECT_0

    def ReadConsoleInputW(self, handle: int, buffer, length: int, events_read) -> int:
        if handle != _CONSOLE_INPUT or not self.reads_input or length < 1:
            return 0
        if (event := self.while_waiting.pop(self._units_read, None)) is not None:
            event()
        ended = not self._events
        if ended and self._idles:
            raise AssertionError("The read would wait forever on an idle console.")
        next_event = key_event("\x04") if ended else self._events.popleft()
        record = buffer.contents
        record.EventType = next_event.event_type
        record.Event.KeyEvent.bKeyDown = int(next_event.key_down)
        record.Event.KeyEvent.wRepeatCount = next_event.repeat_count
        record.Event.KeyEvent.wVirtualKeyCode = next_event.virtual_key
        record.Event.KeyEvent.wVirtualScanCode = 0
        record.Event.KeyEvent.uChar.UnicodeChar = next_event.char_code
        record.Event.KeyEvent.dwControlKeyState = 0
        if next_event.is_typing and not ended:
            self._units_read += 1
        events_read.contents.value = 1
        return 1

    def ReadConsoleInputExW(self, handle: int, buffer, length: int, events_read, flags: int) -> int:
        if handle != _CONSOLE_INPUT or not self.reads_input:
            return 0
        if flags & CONSOLE_READ_NOWAIT and not self._events and self._idles:
            events_read.contents.value = 0
            return 1
        return self.ReadConsoleInputW(handle, buffer, length, events_read)

    def WriteConsoleW(self, handle: int, text: str, count: int, written, reserved) -> int:
        buffer = self._buffer(handle)
        if buffer is None or not self.writes_console:
            return 0
        units = min(count, self.write_limit)
        chunk = text.encode("utf-16-le", "surrogatepass")[: 2 * units]
        buffer.written += chunk
        buffer.history += chunk
        _advance_cursor(buffer, chunk.decode("utf-16-le", "replace"))
        written.contents.value = units
        return 1

    def FillConsoleOutputCharacterW(self, handle: int, character: str, length: int, origin, written) -> int:
        buffer = self._buffer(handle)
        if buffer is None or not self.writes_console:
            return 0
        if character == " " and (origin.X, origin.Y) == (0, 0) and length >= buffer.size[0] * buffer.size[1]:
            buffer.written.clear()
        written.contents.value = length
        return 1

    def GetConsoleScreenBufferInfo(self, handle: int, info) -> int:
        buffer = self._buffer(handle)
        if buffer is None or not self.describes_buffers:
            return 0
        info.contents.dwSize.X, info.contents.dwSize.Y = buffer.size
        info.contents.dwCursorPosition.X, info.contents.dwCursorPosition.Y = buffer.cursor
        window = info.contents.srWindow
        window.Left, window.Top = 0, 0
        window.Right, window.Bottom = buffer.window[0] - 1, buffer.window[1] - 1
        return 1

    def CreateConsoleScreenBuffer(self, access, share, security, flags, data) -> int:
        if not self.creates_buffers:
            return INVALID_HANDLE_VALUE
        handle = self._new_handle()
        self.buffers[handle] = self._new_buffer()
        return handle

    def SetConsoleActiveScreenBuffer(self, handle: int) -> int:
        self.set_active_calls.append(handle)
        if handle == _ORIGINAL:
            if not self.restores_active_buffer:
                return 0
            self.active = _ORIGINAL
            return 1
        if not self.activates_buffers or handle not in self.buffers:
            return 0
        if self.shows_activated_buffer:
            self.active = handle
        return 1

    def SetConsoleCursorPosition(self, handle: int, position) -> int:
        buffer = self._buffer(handle)
        if buffer is None or not self.positions_cursor:
            return 0
        buffer.cursor = (position.X, position.Y)
        return 1

    def CreateFileW(self, name, access, share, security, disposition, flags, template) -> int:
        if name != "CONOUT$" or not self.opens_active_buffer:
            return INVALID_HANDLE_VALUE
        handle = self._new_handle()
        self.aliases[handle] = self.active
        return handle

    def CloseHandle(self, handle: int) -> int:
        self.close_attempts.append(handle)
        if not self.closes_handles:
            return 0
        self.closed.append(handle)
        return 1

    @property
    def _idles(self) -> bool:
        """Whether an empty console keeps waiting for the observer instead of ending the input."""
        return self.wait_on_empty or self._idle_callback_ran

    def _buffer(self, handle: int) -> ScreenBuffer | None:
        if handle in self.closed:
            return None
        return self.buffers.get(self.aliases.get(handle, handle))

    def _new_buffer(self, *, cursor: tuple[int, int] = (0, 0)) -> ScreenBuffer:
        size = (80, 25) if self.buffer_size is None else self.buffer_size
        return ScreenBuffer(cursor=cursor, size=size, window=self.window)

    def _new_handle(self) -> int:
        self._next_handle += 1
        return self._next_handle


def _advance_cursor(buffer: ScreenBuffer, text: str) -> None:
    width = max(1, buffer.size[0])
    col, row = buffer.cursor
    for char in text:
        if char == "\n":
            col, row = 0, row + 1
        elif char == "\r":
            col = 0
        elif char == "\b":
            col = max(0, col - 1)
        else:
            col += 1
            if col >= width:
                col, row = 0, row + 1
    buffer.cursor = (col, row)
