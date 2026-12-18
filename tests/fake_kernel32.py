"""A Windows console emulated behind the kernel32 functions the observatory calls.

Handles are plain integers. Each one names a screen buffer; the console
shows exactly one buffer at a time. Constructor flags reproduce consoles
whose standard output is redirected, that cannot create a buffer, that
refuse the switch or a cursor move, or that report success without
showing the new buffer.
"""

from __future__ import annotations

from dataclasses import dataclass, field

STD_OUTPUT_HANDLE = -11
INVALID_HANDLE_VALUE = 2**64 - 1
_REDIRECTED_OUTPUT = 7
_ORIGINAL = 11


@dataclass
class ScreenBuffer:
    cursor: tuple[int, int] = (0, 0)
    size: tuple[int, int] = (80, 25)


@dataclass
class FakeKernel32:
    """A console whose screen buffers the observatory can switch between."""

    console_output: bool = True
    creates_buffers: bool = True
    activates_buffers: bool = True
    shows_activated_buffer: bool = True
    positions_cursor: bool = True
    opens_active_buffer: bool = True
    original_cursor: tuple[int, int] = (4, 2)
    buffers: dict[int, ScreenBuffer] = field(default_factory=dict)
    aliases: dict[int, int] = field(default_factory=dict)
    closed: list[int] = field(default_factory=list)
    active: int = _ORIGINAL
    _next_handle: int = 100

    def __post_init__(self) -> None:
        self.buffers[_ORIGINAL] = ScreenBuffer(cursor=self.original_cursor)

    @property
    def shows_original_buffer(self) -> bool:
        return self.active == _ORIGINAL

    @property
    def open_handles(self) -> set[int]:
        return {handle for handle in [*self.buffers, *self.aliases] if handle != _ORIGINAL} - set(self.closed)

    def GetStdHandle(self, std_handle: int) -> int:
        assert std_handle == STD_OUTPUT_HANDLE
        return _ORIGINAL if self.console_output else _REDIRECTED_OUTPUT

    def GetConsoleScreenBufferInfo(self, handle: int, info) -> int:
        buffer = self._buffer(handle)
        if buffer is None:
            return 0
        info.contents.dwSize.X, info.contents.dwSize.Y = buffer.size
        info.contents.dwCursorPosition.X, info.contents.dwCursorPosition.Y = buffer.cursor
        return 1

    def CreateConsoleScreenBuffer(self, access, share, security, flags, data) -> int:
        if not self.creates_buffers:
            return INVALID_HANDLE_VALUE
        handle = self._new_handle()
        self.buffers[handle] = ScreenBuffer()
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
