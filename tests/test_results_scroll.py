"""Reviewing short and long observation result series within the alternate screen (Issue #30)."""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from parade import observatory
from parade.errors import ProtectionLostError
from parade.session import run_read, show_observation_results
from parade.terminal import ProtectedTerminal, WindowsTerminalBackend
from tests.fake_kernel32 import DEFAULT_INPUT_MODE, FOCUS_EVENT, ConsoleEvent, FakeKernel32, key_event
from tests.fake_terminal import ALTERNATE_SCREEN_LOST, HIDDEN_INPUT_LOST, IDLE_POLL, FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS
from tests.test_observatory import CAFE_UNDER_STARS

if sys.platform != "win32":
    from tests.pty_harness import ENTER, LEAVE, QUERY, TerminalSession, VirtualTerminal, termios

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

SHELL = "observer@fictional-observatory:~$ "

SCROLL_HINT = "(Up/Down/PgUp/PgDn/j/k to scroll)"
LOST_MESSAGES = {
    ALTERNATE_SCREEN_LOST: "Alternate screen lost during observation. Session stopped.",
    HIDDEN_INPUT_LOST: "Hidden input lost during observation. Session stopped.",
}


def _sample_rows(count: int = 25) -> list[str]:
    patterns = ['"cat"', "[missing]", '"a b"', '" abcdefghij "', '" "', '"c?t"']
    return [f"Epoch {2026 + index:04d}    {patterns[index % len(patterns)]}" for index in range(count)]


class TestShortResults:
    def test_short_list_renders_exact_single_screen_layout(self) -> None:
        rows = ['Epoch 2026    "cat"', "Epoch 2027    [missing]", 'Epoch 2028    "a b"']
        backend = FakeTerminalBackend(keys=["x", "ENTER"], size=(80, 7))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        assert backend.visible_screen == (
            "Observation results\n"
            "\n"
            'Epoch 2026    "cat"\n'
            "Epoch 2027    [missing]\n"
            'Epoch 2028    "a b"\n'
            "\n"
            "Press Enter to exit"
        )
        assert backend.normal_screen == ""
        assert backend.erasures == 1
        assert list(backend.keys) == []

    def test_scrollable_results_uses_custom_title_and_footer(self) -> None:
        backend = FakeTerminalBackend(keys=["ENTER"], size=(80, 10))

        with ProtectedTerminal(backend) as terminal:
            terminal.show_scrollable_results("Custom title", ['Epoch 2026    " "'], "Done")

        assert backend.visible_screen == 'Custom title\n\nEpoch 2026    " "\n\nDone'
        assert backend.erasures == 1


class TestLongResultsViewport:
    def test_long_list_fits_within_ten_row_viewport(self) -> None:
        rows = _sample_rows(25)
        backend = FakeTerminalBackend(keys=["ENTER"], size=(80, 10))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        assert backend.visible_screen == (
            "Observation results\n"
            "\n"
            'Epoch 2026    "cat"\n'
            "Epoch 2027    [missing]\n"
            'Epoch 2028    "a b"\n'
            'Epoch 2029    " abcdefghij "\n'
            'Epoch 2030    " "\n'
            "\n"
            f"Showing 1-5 of 25 {SCROLL_HINT}\n"
            "Press Enter to exit"
        )
        assert len(backend.visible_screen.split("\n")) == 10
        assert "Epoch 2031" not in backend.screen
        assert backend.normal_screen == ""
        assert backend.erasures == 1

    def test_twenty_one_rows_on_twenty_four_row_screen_uses_scrollable_viewport(self) -> None:
        rows = _sample_rows(21)
        backend = FakeTerminalBackend(keys=["ENTER"], size=(80, 24))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        lines = backend.visible_screen.split("\n")
        assert len(lines) == 24
        assert lines[0] == "Observation results"
        assert lines[1] == ""
        assert lines[2:21] == rows[:19]
        assert lines[21] == ""
        assert lines[22] == f"Showing 1-19 of 21 {SCROLL_HINT}"
        assert lines[23] == "Press Enter to exit"
        assert "Epoch 2045" not in backend.screen

    def test_twenty_rows_on_twenty_four_row_screen_uses_single_screen_layout(self) -> None:
        rows = _sample_rows(20)
        backend = FakeTerminalBackend(keys=["ENTER"], size=(80, 24))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        assert SCROLL_HINT not in backend.visible_screen
        assert backend.visible_screen.split("\n") == ["Observation results", "", *rows, "", "Press Enter to exit"]

    def test_six_row_terminal_shows_one_row_within_six_lines(self) -> None:
        rows = _sample_rows(4)
        backend = FakeTerminalBackend(keys=["ENTER"], size=(80, 6))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        assert backend.visible_screen == (
            f'Observation results\n\nEpoch 2026    "cat"\n\nShowing 1-1 of 4 {SCROLL_HINT}\nPress Enter to exit'
        )

    def test_five_row_terminal_shows_one_row_within_five_lines(self) -> None:
        rows = _sample_rows(3)
        backend = FakeTerminalBackend(keys=["ENTER"], size=(80, 5))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        assert backend.visible_screen == (
            f'Observation results\n\nEpoch 2026    "cat"\nShowing 1-1 of 3 {SCROLL_HINT}\nPress Enter to exit'
        )

    def test_four_row_terminal_with_one_row_does_not_crash(self) -> None:
        backend = FakeTerminalBackend(keys=["ENTER"], size=(80, 4))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, ['Epoch 2026    "cat"'])

        assert 'Epoch 2026    "cat"' in backend.visible_screen
        assert f"Showing 1-1 of 1 {SCROLL_HINT}" in backend.visible_screen


def _expected_viewport(rows: list[str], offset: int, viewport_rows: int) -> str:
    page = rows[offset : offset + viewport_rows]
    start = offset + 1
    end = offset + len(page)
    body = "".join(f"{row}\n" for row in page)
    return f"Observation results\n\n{body}\nShowing {start}-{end} of {len(rows)} {SCROLL_HINT}\nPress Enter to exit"


def _physical_lines(text: str, cols: int) -> list[str]:
    lines: list[str] = []
    for logical in text.split("\n"):
        chunks = [logical[start : start + cols] for start in range(0, len(logical), cols)]
        lines.extend(chunks or [""])
    return lines


class _SnapshotBackend(FakeTerminalBackend):
    def __init__(self, *, keys: list[str], size: tuple[int, int]) -> None:
        super().__init__(keys=keys, size=size)
        self.pages: list[str] = []

    def clear_screen(self) -> None:
        if self.visible_screen:
            self.pages.append(self.visible_screen)
        super().clear_screen()


class _RecordingKernel32(FakeKernel32):
    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.pages: list[str] = []

    def FillConsoleOutputCharacterW(self, handle: int, character: str, length: int, origin, written) -> int:
        if (buffer := self._buffer(handle)) is not None and buffer.text:
            self.pages.append(buffer.text)
        return super().FillConsoleOutputCharacterW(handle, character, length, origin, written)


class _ResizingBackend(FakeTerminalBackend):
    def __init__(self, *, keys: list[str], sizes: list[tuple[int, int]]) -> None:
        super().__init__(keys=keys, size=sizes[0])
        self._sizes = list(sizes)
        self._step = 0
        self.pages: list[str] = []

    def read_key(self, timeout: float | None = None) -> str | None:
        key = super().read_key(timeout)
        if self._step + 1 < len(self._sizes):
            self._step += 1
            self.size = self._sizes[self._step]
        return key

    def clear_screen(self) -> None:
        if self.visible_screen:
            self.pages.append(self.visible_screen)
        super().clear_screen()


class TestScrollNavigation:
    @pytest.mark.parametrize(
        ("keys", "expected_offset", "expected_erasures"),
        [
            pytest.param(["DOWN", "ENTER"], 1, 2, id="down-arrow"),
            pytest.param(["j", "j", "ENTER"], 2, 3, id="j-down"),
            pytest.param(["DOWN", "DOWN", "UP", "ENTER"], 1, 4, id="up-arrow"),
            pytest.param(["j", "j", "k", "ENTER"], 1, 4, id="k-up"),
            pytest.param(["PAGE_DOWN", "ENTER"], 5, 2, id="page-down"),
            pytest.param([" ", "ENTER"], 5, 2, id="space-page-down"),
            pytest.param(["PAGE_DOWN", "PAGE_DOWN", "PAGE_UP", "ENTER"], 5, 4, id="page-up"),
            pytest.param(["END", "ENTER"], 20, 2, id="end"),
            pytest.param(["END", "HOME", "ENTER"], 0, 3, id="home"),
            pytest.param(["UP", "k", "PAGE_UP", "HOME", "ENTER"], 0, 1, id="clamp-top"),
            pytest.param(["END", "DOWN", "j", "PAGE_DOWN", " ", "END", "ENTER"], 20, 2, id="clamp-bottom"),
            pytest.param(["x", "q", "ESCAPE", "UNKNOWN", "ENTER"], 0, 1, id="ignore-other-keys"),
        ],
    )
    def test_scroll_keys_move_and_clamp_within_viewport(
        self, keys: list[str], expected_offset: int, expected_erasures: int
    ) -> None:
        rows = _sample_rows(25)
        backend = FakeTerminalBackend(keys=keys, size=(80, 10))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        assert backend.visible_screen == _expected_viewport(rows, expected_offset, 5)
        assert backend.erasures == expected_erasures
        assert backend.normal_screen == ""
        assert list(backend.keys) == []

    def test_only_separate_enter_dismisses_and_leaves_following_keys_unread(self) -> None:
        rows = _sample_rows(12)
        backend = FakeTerminalBackend(keys=["DOWN", "x", "END", "HOME", "q", "ENTER", "y"], size=(80, 10))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        assert backend.visible_screen == _expected_viewport(rows, 0, 5)
        assert list(backend.keys) == ["y"]

    def test_six_row_terminal_scrolls_to_latest_and_back_to_earliest(self) -> None:
        rows = _sample_rows(4)
        backend = _SnapshotBackend(
            keys=["DOWN", "DOWN", "DOWN", "DOWN", "UP", "UP", "UP", "UP", "ENTER"],
            size=(80, 6),
        )

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        pages = [*backend.pages, backend.visible_screen]
        assert pages == [
            _expected_viewport(rows, 0, 1),
            _expected_viewport(rows, 1, 1),
            _expected_viewport(rows, 2, 1),
            _expected_viewport(rows, 3, 1),
            _expected_viewport(rows, 2, 1),
            _expected_viewport(rows, 1, 1),
            _expected_viewport(rows, 0, 1),
        ]
        assert backend.erasures == 7

    @pytest.mark.parametrize(
        ("cols", "statuses"),
        [
            pytest.param(24, [f"Showing {row}-{row} of 4 {SCROLL_HINT}\n" for row in (1, 2, 4, 3, 1)], id="24x8"),
            pytest.param(19, ["1-1/4\n", "2-2/4\n", "4-4/4\n", "3-3/4\n", "1-1/4\n"], id="19x8"),
        ],
    )
    def test_narrow_terminal_wraps_long_rows_and_scrolls_within_height(self, cols: int, statuses: list[str]) -> None:
        rows = [
            'Epoch 2026    " abcdefghij "',
            'Epoch 2027    "klmnopqrstuv"',
            'Epoch 2028    "wxyzabcdef  "',
            'Epoch 2029    "  abcdefgh  "',
        ]
        backend = _SnapshotBackend(
            keys=["DOWN", "END", "PAGE_UP", "HOME", "ENTER"],
            size=(cols, 8),
        )

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        pages = [*backend.pages, backend.visible_screen]
        assert len(pages) == 5
        for page, status in zip(pages, statuses, strict=True):
            assert len(_physical_lines(page, cols)) <= 8
            assert page.endswith(f"\n{status}Press Enter to exit")
        assert rows[0] in pages[0] and rows[1] not in pages[0]
        assert rows[1] in pages[1]
        assert rows[3] in pages[2]
        assert rows[2] in pages[3]
        assert rows[0] in pages[4]

    def test_resize_repacks_and_clamps_viewport(self) -> None:
        rows = [
            'Epoch 2026    " abcdefghij "',
            'Epoch 2027    "klmnopqrstuv"',
            'Epoch 2028    "wxyzabcdef  "',
            'Epoch 2029    "  abcdefgh  "',
        ]
        backend = _ResizingBackend(
            keys=["END", "x", "x", "ENTER"],
            sizes=[(24, 8), (24, 8), (80, 10), (24, 6)],
        )

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        pages = [*backend.pages, backend.visible_screen]
        assert len(pages) == 4
        assert len(_physical_lines(pages[0], 24)) <= 8
        assert "Showing 1-1 of 4" in pages[0]
        assert "Showing 4-4 of 4" in pages[1]
        assert len(_physical_lines(pages[2], 80)) <= 10
        assert all(row in pages[2] for row in rows)
        assert SCROLL_HINT not in pages[2]
        assert len(_physical_lines(pages[3], 24)) <= 6
        assert "Observation results" in pages[3]
        assert rows[0] in pages[3]
        assert "1-1/4" in pages[3]
        assert "Press Enter to exit" in pages[3]

    @pytest.mark.parametrize(
        ("initial_size", "shrunk_size"),
        [
            pytest.param((80, 24), (80, 6), id="80x24-to-80x6"),
            pytest.param((80, 10), (24, 8), id="80x10-to-24x8"),
        ],
    )
    def test_shrinking_from_single_screen_switches_to_scrollable_mode(
        self, initial_size: tuple[int, int], shrunk_size: tuple[int, int]
    ) -> None:
        rows = [
            'Epoch 2026    " abcdefghij "',
            'Epoch 2027    "klmnopqrstuv"',
            'Epoch 2028    "wxyzabcdef  "',
            'Epoch 2029    "  abcdefgh  "',
        ]
        backend = _ResizingBackend(
            keys=["END", "HOME", "ENTER"],
            sizes=[initial_size, shrunk_size],
        )

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        pages = [*backend.pages, backend.visible_screen]
        assert len(pages) == 3
        assert SCROLL_HINT not in pages[0]
        assert all(row in pages[0] for row in rows)
        assert len(_physical_lines(pages[1], shrunk_size[0])) <= shrunk_size[1]
        assert rows[3] in pages[1]
        assert "Showing 4-4 of 4" in pages[1]
        assert len(_physical_lines(pages[2], shrunk_size[0])) <= shrunk_size[1]
        assert rows[0] in pages[2]
        assert "Showing 1-1 of 4" in pages[2]

    def test_narrow_five_row_terminal_keeps_every_page_within_five_lines(self) -> None:
        rows = [
            'Epoch 2026    " abcdefghij "',
            'Epoch 2027    "klmnopqrstuv"',
            'Epoch 2028    "wxyzabcdef  "',
            'Epoch 2029    "  abcdefgh  "',
        ]
        backend = _SnapshotBackend(keys=["DOWN", "END", "PAGE_UP", "HOME", "ENTER"], size=(24, 5))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        pages = [*backend.pages, backend.visible_screen]
        expected_rows = [0, 1, 3, 2, 0]
        assert len(pages) == len(expected_rows)
        for page, row_index in zip(pages, expected_rows, strict=True):
            assert len(_physical_lines(page, 24)) <= 5
            assert rows[row_index] in page
            assert f"{row_index + 1}-{row_index + 1}/4" in page
            assert "Press Enter to exit" in page

    @pytest.mark.parametrize("height", [4, 3], ids=["24x4", "24x3"])
    def test_degenerate_narrow_short_terminal_keeps_row_and_footer_within_height(self, height: int) -> None:
        rows = [
            'Epoch 2026    " abcdefghij "',
            'Epoch 2027    "klmnopqrstuv"',
        ]
        backend = FakeTerminalBackend(keys=["ENTER"], size=(24, height))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        assert len(_physical_lines(backend.visible_screen, 24)) <= height
        assert rows[0] in backend.visible_screen
        assert "Press Enter to exit" in backend.visible_screen

    @pytest.mark.parametrize("tiny_size", [(18, 3), (24, 2)], ids=["18x3", "24x2"])
    def test_ultra_tiny_terminal_shows_resize_prompt_and_recovers_full_row(self, tiny_size: tuple[int, int]) -> None:
        rows = ['Epoch 2029    " abcdefghij "']
        backend = _ResizingBackend(keys=["x", "ENTER"], sizes=[tiny_size, (80, 10)])

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        pages = [*backend.pages, backend.visible_screen]
        assert len(pages) == 2
        assert len(_physical_lines(pages[0], tiny_size[0])) <= tiny_size[1]
        assert "Epoch 2029" not in pages[0]
        assert "Resize terminal." in pages[0]
        assert "Press Enter to exit" in pages[0]
        assert rows[0] in pages[1]
        assert "Press Enter to exit" in pages[1]
        assert "Resize" not in pages[1]

    @pytest.mark.parametrize("tiny_size", [(18, 3), (24, 2)], ids=["18x3", "24x2"])
    def test_ultra_tiny_terminal_recovers_on_idle_resize_without_keypress(self, tiny_size: tuple[int, int]) -> None:
        class _IdleResizingBackend(_SnapshotBackend):
            def read_key(self, timeout: float | None = None) -> str | None:
                key = super().read_key(timeout)
                if key is None:
                    self.size = (80, 10)
                return key

        rows = ['Epoch 2029    " abcdefghij "']
        backend = _IdleResizingBackend(keys=[IDLE_POLL, "ENTER"], size=tiny_size)

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        pages = [*backend.pages, backend.visible_screen]
        assert len(pages) == 2
        assert "Epoch 2029" not in pages[0]
        assert pages[0] == "Resize terminal.\nPress Enter to exit"
        assert rows[0] in pages[1]
        assert "Press Enter to exit" in pages[1]

    @pytest.mark.parametrize(("key", "row"), [("UP", 0), ("HOME", 0), ("END", 2)])
    def test_scrolling_leaves_a_row_that_does_not_fit(self, key: str, row: int) -> None:
        rows = ['Epoch 2026    "cat"', 'Epoch 2027    " abcdefghij "', 'Epoch 2028    "a b"']
        backend = _SnapshotBackend(keys=["DOWN", key, "ENTER"], size=(24, 2))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        assert [*backend.pages, backend.visible_screen] == [
            'Epoch 2026    "cat"\nPress Enter to exit',
            "Resize terminal.\nPress Enter to exit",
            f"{rows[row]}\nPress Enter to exit",
        ]

    def test_shrinking_while_idle_repacks_without_waiting_for_keypress(self) -> None:
        class _IdleShrinkingBackend(_SnapshotBackend):
            def read_key(self, timeout: float | None = None) -> str | None:
                key = super().read_key(timeout)
                if key is None:
                    self.size = (18, 3)
                return key

        rows = ['Epoch 2029    " abcdefghij "']
        backend = _IdleShrinkingBackend(keys=[IDLE_POLL, "ENTER"], size=(80, 10))

        with ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        pages = [*backend.pages, backend.visible_screen]
        assert len(pages) == 2
        assert rows[0] in pages[0]
        assert pages[1] == "Resize terminal.\nPress Enter to exit"

    @pytest.mark.parametrize(
        ("cols", "hint"), [(2, "R"), (4, "Res"), (5, "Resi"), (6, "Resiz"), (7, "Resize"), (8, "Resize")]
    )
    def test_smallest_resize_hint_stays_on_the_only_row(self, cols: int, hint: str) -> None:
        rows = ['Epoch 2029    " abcdefghij "']
        console = FakeKernel32(events=_windows_key_events("\r"), window=(cols, 1), buffer_size=(cols, 1))

        with ProtectedTerminal(WindowsTerminalBackend(console)) as terminal:
            show_observation_results(terminal, rows)

        buffer = console.created_buffers[0]
        assert buffer.text == hint
        assert buffer.cursor == (len(hint), 0)

    @pytest.mark.parametrize(("key", "error"), [("CTRL_C", KeyboardInterrupt), ("EOF", EOFError)])
    def test_cancelling_while_scrolling_stops_immediately(self, key: str, error: type[BaseException]) -> None:
        rows = _sample_rows(15)
        backend = FakeTerminalBackend(keys=["DOWN", key, "END", "ENTER"], size=(80, 10))

        with pytest.raises(error), ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        assert backend.visible_screen == _expected_viewport(rows, 1, 5)
        assert list(backend.keys) == ["END", "ENTER"]
        assert backend.normal_screen == ""


class TestScrollProtection:
    def test_calling_outside_active_session_writes_nothing(self) -> None:
        backend = FakeTerminalBackend(keys=["DOWN", "ENTER"], size=(80, 10))

        with pytest.raises(RuntimeError):
            ProtectedTerminal(backend).show_scrollable_results("Observation results", _sample_rows(15))

        assert backend.requests == []
        assert backend.screen + backend.normal_screen == ""
        assert backend.erasures == 0
        assert list(backend.keys) == ["DOWN", "ENTER"]

    @pytest.mark.parametrize("loss", [ALTERNATE_SCREEN_LOST, HIDDEN_INPUT_LOST])
    def test_protection_loss_before_rendering_shows_nothing(self, loss: str) -> None:
        backend = FakeTerminalBackend(keys=["DOWN", "ENTER"], size=(80, 10))

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(backend) as terminal:
            backend.lose(loss)
            show_observation_results(terminal, _sample_rows(15))

        assert str(raised.value) == LOST_MESSAGES[loss]
        assert backend.screen + backend.normal_screen == ""
        assert backend.erasures == 0
        assert list(backend.keys) == ["DOWN", "ENTER"]

    @pytest.mark.parametrize("loss", [ALTERNATE_SCREEN_LOST, HIDDEN_INPUT_LOST])
    def test_protection_loss_during_scrolling_stops_without_redrawing(self, loss: str) -> None:
        rows = _sample_rows(15)
        backend = FakeTerminalBackend(keys=["DOWN", loss, "END", "ENTER"], size=(80, 10))

        with pytest.raises(ProtectionLostError) as raised, ProtectedTerminal(backend) as terminal:
            show_observation_results(terminal, rows)

        assert str(raised.value) == LOST_MESSAGES[loss]
        assert backend.visible_screen == _expected_viewport(rows, 1, 5)
        assert backend.erasures == 2
        assert backend.normal_screen == ""
        assert list(backend.keys) == ["ENTER"]
        assert not backend.on_alternate_screen
        assert not backend.input_hidden
        assert backend.requests == ["enter", "hide", "restore", "leave"]


class TestReadLongSeries:
    def test_empty_line_ends_collection_without_consuming_epoch_and_scrolls_results(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(observatory, "derive_epoch_key", lambda *args, **kwargs: bytes(32))
        entries = ["02", "2026", "short-phrase"]
        entries.extend(["-"] * 12)
        entries.append("")
        backend = FakeTerminalBackend(keys=[*keystrokes(*entries), "END", "ENTER"], size=(80, 10))

        with ProtectedTerminal(backend) as terminal:
            run_read(terminal)

        expected_rows = [f"Epoch {2026 + offset:04d}    [missing]" for offset in range(12)]
        assert backend.visible_screen == _expected_viewport(expected_rows, 7, 5)
        assert "Epoch 2038" not in backend.screen.split("Observation results", 1)[1]
        assert "Phases for epoch 2038: " in backend.screen
        assert backend.normal_screen == ""
        assert list(backend.keys) == []


def _windows_key_events(*items: str | int) -> list[ConsoleEvent]:
    return [key_event(item) if isinstance(item, str) else key_event(virtual_key=item) for item in items]


class TestWindowsConsoleScrolling:
    def test_reads_virtual_navigation_keys_and_skips_non_key_and_key_up_events(self) -> None:
        events = [
            ConsoleEvent(event_type=FOCUS_EVENT),
            key_event(virtual_key=0x26, key_down=False),
            key_event(virtual_key=0x10),
            *_windows_key_events(0x26, 0x28, 0x21, 0x22, 0x24, 0x23, "j", "k", "\r"),
        ]
        backend = WindowsTerminalBackend(FakeKernel32(events=events))
        assert backend.enter_alternate_screen()
        assert backend.enable_hidden_input()

        keys = [backend.read_key() for _ in range(9)]

        assert keys == ["UP", "DOWN", "PAGE_UP", "PAGE_DOWN", "HOME", "END", "j", "k", "ENTER"]

    def test_scrolls_long_results_with_virtual_keys_and_j_k_on_alternate_buffer(self) -> None:
        rows = _sample_rows(20)
        events = _windows_key_events(0x28, "j", 0x22, 0x21, 0x26, "k", 0x23, 0x24, "x", "\r")
        console = _RecordingKernel32(events=events, window=(80, 10))

        with ProtectedTerminal(WindowsTerminalBackend(console)) as terminal:
            show_observation_results(terminal, rows)

        pages = [*console.pages, console.created_buffers[0].text]
        assert pages == [_expected_viewport(rows, offset, 5) for offset in (0, 1, 2, 7, 2, 1, 0, 15, 0)]
        assert console.original_buffer.text == ""
        assert console.shows_original_buffer
        assert console.open_handles == set()
        assert console.input_mode == DEFAULT_INPUT_MODE

    def test_scrolls_to_latest_row_with_end_key_on_alternate_buffer(self) -> None:
        rows = _sample_rows(20)
        console = FakeKernel32(events=_windows_key_events(0x23, "\r"), window=(80, 10))

        with ProtectedTerminal(WindowsTerminalBackend(console)) as terminal:
            show_observation_results(terminal, rows)

        assert console.created_buffers[0].text == _expected_viewport(rows, 15, 5)
        assert console.original_buffer.text == ""

    def test_exact_width_rows_with_matching_buffer_enter_scrollable_mode_without_scrolling_buffer(self) -> None:
        rows = [f'Epoch {2026 + index:04d}    "12345678"' for index in range(4)]
        assert all(len(row) == 24 for row in rows)
        console = FakeKernel32(events=_windows_key_events("\r"), window=(24, 8), buffer_size=(24, 8))

        with ProtectedTerminal(WindowsTerminalBackend(console)) as terminal:
            show_observation_results(terminal, rows)

        buffer = console.created_buffers[0]
        assert SCROLL_HINT in buffer.text
        assert rows[0] in buffer.text
        assert rows[1] not in buffer.text
        assert buffer.cursor[1] < 8
        assert console.original_buffer.text == ""

    @pytest.mark.parametrize(
        ("lose", "message"),
        [
            pytest.param(
                FakeKernel32.show_original_buffer,
                "Alternate screen lost during observation. Session stopped.",
                id="original-buffer-shown",
            ),
            pytest.param(
                FakeKernel32.turn_echo_on,
                "Hidden input lost during observation. Session stopped.",
                id="echo-turned-on",
            ),
        ],
    )
    def test_protection_loss_during_scrolling_stops_on_windows_console(self, lose, message: str) -> None:
        rows = _sample_rows(15)
        console = FakeKernel32(events=_windows_key_events(0x28, 0x23, "\r"), window=(80, 10))
        console.while_waiting[1] = lambda: lose(console)

        with (
            pytest.raises(ProtectionLostError) as raised,
            ProtectedTerminal(WindowsTerminalBackend(console)) as terminal,
        ):
            show_observation_results(terminal, rows)

        assert str(raised.value) == message
        assert console.created_buffers[0].text == _expected_viewport(rows, 1, 5)
        assert console.original_buffer.text == ""
        assert console.shows_original_buffer
        assert console.open_handles == set()
        assert console.input_mode == DEFAULT_INPUT_MODE
        assert console.units_read == 2
        assert console.unread == ""

    def test_lone_high_surrogate_followed_by_navigation_key_preserves_both(self) -> None:
        events = _windows_key_events("\ud83e", 0x28)
        backend = WindowsTerminalBackend(FakeKernel32(events=events))
        assert backend.enter_alternate_screen()
        assert backend.enable_hidden_input()

        assert [backend.read_key(), backend.read_key()] == ["\ud83e", "DOWN"]


def _environment(workspace: Path) -> dict[str, str]:
    return {
        **os.environ,
        "HOME": str(workspace),
        "USERPROFILE": str(workspace),
        "TMPDIR": str(workspace),
        "XDG_CACHE_HOME": str(workspace),
        "XDG_CONFIG_HOME": str(workspace),
        "XDG_STATE_HOME": str(workspace),
        "XDG_DATA_HOME": str(workspace),
    }


def _shows_viewport(expected: str, after_erasures: int) -> Callable[[VirtualTerminal], bool]:
    return lambda shown: len(shown.erasures) >= after_erasures and shown.visible_alternate_screen == expected


def _shows_prompt(prompt: str, after: int) -> Callable[[VirtualTerminal], bool]:
    return lambda shown: len(shown.alternate_screen) > after and shown.alternate_screen.endswith(prompt)


def _type_entries(session: TerminalSession, entries: list[tuple[str, str]]) -> int:
    shown = -1
    for prompt, entry in entries:
        session.wait_for(_shows_prompt(prompt, shown))
        shown = len(session.terminal.alternate_screen)
        session.type(f"{entry}\r")
    return shown


def _expected_pty_viewport(rows: list[str], offset: int, viewport_rows: int, cols: int = 80, height: int = 8) -> str:
    viewport = _expected_viewport(rows, offset, viewport_rows)
    lines = viewport.split("\n")
    assert len(lines) == height
    assert all(len(line) <= cols for line in lines)
    return viewport


def _send_and_expect(
    session: TerminalSession, keys: str, expected: str, erasures_before: int, *, redraws: bool = True
) -> int:
    session.type(keys)
    target = erasures_before + 1 if redraws else erasures_before
    session.wait_for(_shows_viewport(expected, target))
    return target


def _lose_alternate_screen(session: TerminalSession) -> None:
    session.terminal.lose_alternate_screen()


def _turn_echo_on(session: TerminalSession) -> None:
    settings = session.input_settings()
    settings[3] |= termios.ECHO
    session.change_input_settings(settings)


@pytest.fixture(params=list(ENTRY_POINTS))
def parade(request: pytest.FixtureRequest) -> list[str]:
    return ENTRY_POINTS[request.param]()


@posix_only
class TestPosixPtyScrolling:
    def test_scrolls_real_reference_series_within_sized_alternate_screen(
        self, tmp_path: Path, parade: list[str]
    ) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Phases for epoch 2026: ", "24,?,9"),
            ("Phases for epoch 2027: ", "16,25,4"),
            ("Phases for epoch 2028: ", "30,20,20"),
            ("Phases for epoch 2029: ", "4,24,18,27,8,7,24,31,12,16,10,21"),
            *((f"Phases for epoch {epoch:04d}: ", "-") for epoch in range(2030, 2041)),
        ]
        expected_rows = [
            'Epoch 2026    "c?t"',
            'Epoch 2027    "cat"',
            'Epoch 2028    "a b"',
            'Epoch 2029    " abcdefghij "',
            *(f"Epoch {epoch:04d}    [missing]" for epoch in range(2030, 2041)),
        ]

        with TerminalSession(
            [*parade, "read"], terminal, cwd=workspace, env=_environment(workspace), columns=80, rows=8
        ) as session:
            shown = _type_entries(session, entries)
            session.wait_for(_shows_prompt("Phases for epoch 2041: ", shown))
            assert "Observation results" not in terminal.alternate_screen
            session.type("\r")
            erasures = 1
            session.wait_for(_shows_viewport(_expected_pty_viewport(expected_rows, 0, 3), erasures))
            assert "Epoch 2029" not in terminal.alternate_screen
            assert "Epoch 2040" not in terminal.alternate_screen
            assert "Epoch 2041" not in terminal.visible_alternate_screen

            erasures = _send_and_expect(session, "\x1b[B", _expected_pty_viewport(expected_rows, 1, 3), erasures)
            erasures = _send_and_expect(session, "\x1b[F", _expected_pty_viewport(expected_rows, 12, 3), erasures)
            erasures = _send_and_expect(
                session, "\x1b[B", _expected_pty_viewport(expected_rows, 12, 3), erasures, redraws=False
            )
            erasures = _send_and_expect(session, "\x1b[A", _expected_pty_viewport(expected_rows, 11, 3), erasures)
            erasures = _send_and_expect(session, "\x1b[5~", _expected_pty_viewport(expected_rows, 8, 3), erasures)
            erasures = _send_and_expect(session, "\x1b[6~", _expected_pty_viewport(expected_rows, 11, 3), erasures)
            erasures = _send_and_expect(session, "\x1b[H", _expected_pty_viewport(expected_rows, 0, 3), erasures)
            erasures = _send_and_expect(session, "j", _expected_pty_viewport(expected_rows, 1, 3), erasures)
            erasures = _send_and_expect(session, "k", _expected_pty_viewport(expected_rows, 0, 3), erasures)
            session.type("x")
            _send_and_expect(session, "\x1b[B", _expected_pty_viewport(expected_rows, 1, 3), erasures)
            session.type("\r")
            status = session.wait()

        assert status == 0
        assert terminal.normal_screen == SHELL
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert "Observation results" not in terminal.normal_screen
        assert "abcde" not in terminal.normal_screen
        assert "c?t" not in terminal.normal_screen
        assert "[missing]" not in terminal.normal_screen
        requests = terminal.alternate_screen_requests
        assert requests[0] == ENTER
        assert requests[1] == QUERY
        assert requests[-1] == LEAVE
        assert list(workspace.rglob("*")) == []

    @pytest.mark.parametrize(
        ("drop_protection", "diagnostic"),
        [
            pytest.param(
                _lose_alternate_screen,
                "Alternate screen lost during observation. Session stopped.",
                id="screen",
            ),
            pytest.param(_turn_echo_on, "Hidden input lost during observation. Session stopped.", id="echo"),
        ],
    )
    def test_protection_loss_during_pty_scrolling_stops_without_leaking_results(
        self, tmp_path: Path, drop_protection: Callable[[TerminalSession], None], diagnostic: str
    ) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            *((f"Phases for epoch {epoch:04d}: ", "-") for epoch in range(2026, 2036)),
        ]
        expected_rows = [f"Epoch {epoch:04d}    [missing]" for epoch in range(2026, 2036)]

        with TerminalSession(
            [*ENTRY_POINTS["installed"](), "read"],
            terminal,
            cwd=workspace,
            env=_environment(workspace),
            columns=80,
            rows=8,
        ) as session:
            shown = _type_entries(session, entries)
            session.wait_for(_shows_prompt("Phases for epoch 2036: ", shown))
            session.type("\r")
            session.wait_for(_shows_viewport(_expected_pty_viewport(expected_rows, 0, 3), 1))
            drop_protection(session)
            session.type("\x1b[F\r")
            status = session.wait()

        assert status == 1
        assert diagnostic in terminal.normal_screen
        assert "Observation results" not in terminal.normal_screen
        assert "[missing]" not in terminal.normal_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert terminal.alternate_screen_requests[-1] == LEAVE
