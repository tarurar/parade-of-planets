"""A Windows console emulated behind the kernel32 functions the observatory calls.

Handles are plain integers. Each one names a screen buffer or the console
input; the console shows exactly one buffer at a time. Constructor flags
reproduce consoles whose standard output is redirected, that cannot create
a buffer, that refuse the switch or a cursor move, that stop describing
their buffers, or that report success without showing the new buffer. Further flags reproduce redirected standard
input and consoles that cannot read or change the input mode, keep echoing
after reporting success, or cannot report the mode once echo is off.

``typed`` holds what the observer types, delivered one UTF-16 code unit
per read. Each buffer keeps the text written to it until it is erased.
``while_waiting`` maps a position in ``typed`` to something that happens
while the observatory waits for that code unit, such as another program
on the same console showing a different buffer or turning echo back on.
"""

from __future__ import annotations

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


def key_event(char: str = "", *, virtual_key: int = 0, key_down: bool = True) -> ConsoleEvent:
    """Build a console ``KEY_EVENT`` record for a character code unit or virtual key."""
    return ConsoleEvent(
        event_type=KEY_EVENT,
        key_down=key_down,
        virtual_key=virtual_key,
        char_code=ord(char) if char else 0,
    )


@dataclass
class ScreenBuffer:
    cursor: tuple[int, int] = (0, 0)
    size: tuple[int, int] = (80, 25)
    window: tuple[int, int] = (80, 25)
    written: bytearray = field(default_factory=bytearray)

    @property
    def text(self) -> str:
        return self.written.decode("utf-16-le", "surrogatepass")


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
    input_mode: int = DEFAULT_INPUT_MODE
    typed: str = ""
    events: list[ConsoleEvent] = field(default_factory=list)
    while_waiting: dict[int, Callable[[], None]] = field(default_factory=dict)
    writes_console: bool = True
    write_limit: int = 2**31
    window: tuple[int, int] = (80, 25)
    buffers: dict[int, ScreenBuffer] = field(default_factory=dict)
    aliases: dict[int, int] = field(default_factory=dict)
    closed: list[int] = field(default_factory=list)
    active: int = _ORIGINAL
    _next_handle: int = 100
    _units_read: int = 0

    def __post_init__(self) -> None:
        self.buffers[_ORIGINAL] = ScreenBuffer(cursor=self.original_cursor, window=self.window)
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
        return "".join(
            chr(event.char_code)
            for event in self._events
            if event.event_type == KEY_EVENT and event.key_down and event.char_code
        )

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
        self.buffers[self.active] = ScreenBuffer(window=self.window)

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
        if handle != _CONSOLE_INPUT or not self.sets_input_mode:
            return 0
        kept_echo = 0 if self.disables_echo else self.input_mode & ENABLE_ECHO_INPUT
        self.input_mode = mode | kept_echo
        return 1

    def FlushConsoleInputBuffer(self, handle: int) -> int:
        if handle != _CONSOLE_INPUT:
            return 0
        self._events.clear()
        return 1

    def ReadConsoleInputW(self, handle: int, buffer, length: int, events_read) -> int:
        if handle != _CONSOLE_INPUT:
            return 0
        if (event := self.while_waiting.pop(self._units_read, None)) is not None:
            event()
        if not self._events or length < 1:
            return 0
        next_event = self._events.popleft()
        record = buffer.contents
        record.EventType = next_event.event_type
        record.Event.KeyEvent.bKeyDown = int(next_event.key_down)
        record.Event.KeyEvent.wRepeatCount = 1
        record.Event.KeyEvent.wVirtualKeyCode = next_event.virtual_key
        record.Event.KeyEvent.wVirtualScanCode = 0
        record.Event.KeyEvent.uChar.UnicodeChar = next_event.char_code
        record.Event.KeyEvent.dwControlKeyState = 0
        if next_event.event_type == KEY_EVENT and next_event.key_down:
            self._units_read += 1
        events_read.contents.value = 1
        return 1

    def WriteConsoleW(self, handle: int, text: str, count: int, written, reserved) -> int:
        buffer = self._buffer(handle)
        if buffer is None or not self.writes_console:
            return 0
        units = min(count, self.write_limit)
        buffer.written += text.encode("utf-16-le", "surrogatepass")[: 2 * units]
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
        self.buffers[handle] = ScreenBuffer(window=self.window)
        return handle

    def SetConsoleActiveScreenBuffer(self, handle: int) -> int:
        if handle == _ORIGINAL:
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
        self.closed.append(handle)
        return 1

    def _buffer(self, handle: int) -> ScreenBuffer | None:
        if handle in self.closed:
            return None
        return self.buffers.get(self.aliases.get(handle, handle))

    def _new_handle(self) -> int:
        self._next_handle += 1
        return self._next_handle
