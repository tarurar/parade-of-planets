"""Charting consecutive epochs in a single protected session (Issue #26).

The reference series tests execute the real 2 GiB orbital model 02
calculation against the recorded observations from
``docs/orbital-model-02.md``, both in-process and in real POSIX
pseudo-terminals for ``parade chart`` and ``python -m parade chart``.
The early-completion, correction, boundary, spy and session-isolation
tests replace ``derive_epoch_key`` with a fake so they stay fast while
exercising the public ``run_chart`` seam.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from parade import observatory
from parade.observatory import chart_constellation
from parade.session import run_chart
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS, EPOCH_REMINDER
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026

if sys.platform != "win32":
    from tests.pty_harness import TerminalSession, VirtualTerminal, assert_protected_requests

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

SHELL = "observer@fictional-observatory:~$ "
RESULTS_FOOTER = "\nPress Enter to exit"
CONSTELLATION_CORRECTION = "Enter one to twelve celestial bodies: lowercase letters from a to z, or spaces for voids.\n"
COPY_CHECK_PROMPT = "Copy check (enter copied phases, or press Enter to skip): "


def _run_chart(capsys: pytest.CaptureFixture[str], keys: list[str]) -> tuple[str, str, FakeTerminalBackend]:
    backend = FakeTerminalBackend(keys=keys)

    with ProtectedTerminal(backend) as terminal:
        run_chart(terminal)

    captured = capsys.readouterr()
    return backend.screen, captured.out + captured.err + backend.normal_screen, backend


@pytest.fixture
def epoch_key_spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bytes, int]]:
    """Record every epoch-key derivation and serve the recorded 2026 key for the reference constant."""
    calls: list[tuple[bytes, int]] = []

    def derive(normalized_constant_bytes: bytes, epoch: int, **kwargs: object) -> bytes:
        calls.append((normalized_constant_bytes, epoch))
        if (normalized_constant_bytes, epoch) == (CAFE_UNDER_STARS.encode(), 2026):
            return CAFE_UNDER_STARS_2026
        return bytes(32)

    monkeypatch.setattr(observatory, "derive_epoch_key", derive)
    return calls


@pytest.fixture(params=list(ENTRY_POINTS))
def parade(request: pytest.FixtureRequest) -> list[str]:
    return ENTRY_POINTS[request.param]()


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


def _shows_next(prompt: str, after: int) -> Callable[[VirtualTerminal], bool]:
    return lambda shown: len(shown.alternate_screen) > after and shown.alternate_screen.endswith(prompt)


def _type_entries(session: TerminalSession, entries: list[tuple[str, str]]) -> int:
    shown = -1
    for prompt, entry in entries:
        session.wait_for(_shows_next(prompt, shown))
        shown = len(session.terminal.alternate_screen)
        session.type(f"{entry}\r")
    return shown


class TestReferenceSeries:
    def test_charts_2026_and_2027_cat_then_ends_on_empty_line(self, capsys: pytest.CaptureFixture[str]) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", "cat", "", "")

        screen, output, backend = _run_chart(capsys, keys)
        standalone_2027 = chart_constellation("cat", 2027, CAFE_UNDER_STARS, orbital_model="02")

        assert standalone_2027 == [(1, 16), (2, 25), (3, 4)]
        assert screen == (
            EPOCH_REMINDER + "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
            "Epoch 2026    Orbital model 02\n"
            "January     24\n"
            "February     9\n"
            "March        9\n"
            f"{COPY_CHECK_PROMPT}\n"
            "Constellation for epoch 2027: \n"
            "Epoch 2027    Orbital model 02\n"
            "January     16\n"
            "February    25\n"
            "March        4\n"
            f"{COPY_CHECK_PROMPT}\n"
            "Constellation for epoch 2028: \n"
        )
        assert screen.count(EPOCH_REMINDER) == 1
        assert screen.count("Orbital model: ") == 1
        assert screen.count("Epoch: ") == 1
        assert screen.count("Gravitational constant: ") == 1
        assert screen.count("Confirm gravitational constant: ") == 1
        for unused_month in (
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ):
            assert unused_month not in screen
        assert "Mo Tu We" not in screen
        assert "Epoch 2028    Orbital model" not in screen
        assert "cat" not in screen + output
        assert CAFE_UNDER_STARS not in screen + output
        assert output == ""
        assert list(backend.keys) == []

    @posix_only
    def test_reference_series_at_the_terminal(self, tmp_path: Path, parade: list[str]) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Confirm gravitational constant: ", CAFE_UNDER_STARS),
            ("Constellation for epoch 2026: ", "cat"),
            (COPY_CHECK_PROMPT, ""),
            ("Constellation for epoch 2027: ", "cat"),
            (COPY_CHECK_PROMPT, ""),
        ]

        with TerminalSession([*parade, "chart"], terminal, cwd=workspace, env=_environment(workspace)) as session:
            shown = _type_entries(session, entries)
            session.wait_for(_shows_next("Constellation for epoch 2028: ", shown))
            session.type("\r")
            status = session.wait()

        assert status == 0
        assert terminal.alternate_screen == (
            EPOCH_REMINDER + "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
            "Epoch 2026    Orbital model 02\n"
            "January     24\n"
            "February     9\n"
            "March        9\n"
            f"{COPY_CHECK_PROMPT}\n"
            "Constellation for epoch 2027: \n"
            "Epoch 2027    Orbital model 02\n"
            "January     16\n"
            "February    25\n"
            "March        4\n"
            f"{COPY_CHECK_PROMPT}\n"
            "Constellation for epoch 2028: \n"
        )
        assert terminal.alternate_screen.count(EPOCH_REMINDER) == 1
        assert terminal.alternate_screen.count("Orbital model: ") == 1
        assert terminal.alternate_screen.count("Gravitational constant: ") == 1
        assert terminal.alternate_screen.count("Confirm gravitational constant: ") == 1
        for unused_month in (
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ):
            assert unused_month not in terminal.alternate_screen
        assert "Mo Tu We" not in terminal.alternate_screen
        assert "Epoch 2028    Orbital model" not in terminal.alternate_screen
        assert "cat" not in terminal.alternate_screen + terminal.normal_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert terminal.erasures == []
        assert_protected_requests(terminal.alternate_screen_requests, min_rechecks=10)
        assert terminal.normal_screen == SHELL
        assert list(workspace.rglob("*")) == []


class TestSeriesFlowAndBoundaries:
    def test_empty_line_on_first_epoch_exits_without_chart_or_argon2(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        screen, output, _ = _run_chart(capsys, keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, ""))

        assert screen == (
            EPOCH_REMINDER + "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
        )
        assert "Epoch 2026    Orbital model" not in screen
        assert "Press Enter to exit" not in screen
        assert output == ""
        assert epoch_key_spy == []

    def test_stopping_after_one_chart_leaves_list_visible_above_next_epoch(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = keystrokes("2", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", "")

        screen, output, _ = _run_chart(capsys, keys)

        assert screen == (
            EPOCH_REMINDER + "Orbital model: 2\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
            "Epoch 2026    Orbital model 02\n"
            "January     24\n"
            "February     9\n"
            "March        9\n"
            f"{COPY_CHECK_PROMPT}\n"
            "Constellation for epoch 2027: \n"
        )
        assert "Press Enter to exit" not in screen
        assert output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_derives_each_accepted_epoch_independently(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", "dog", "", "")

        screen, output, _ = _run_chart(capsys, keys)

        assert screen.count(EPOCH_REMINDER) == 1
        assert screen.count("Orbital model: ") == 1
        assert screen.count("Gravitational constant: ") == 1
        assert screen.count("Confirm gravitational constant: ") == 1
        assert "Epoch 2026    Orbital model 02\n" in screen
        assert "Epoch 2027    Orbital model 02\n" in screen
        assert "Constellation for epoch 2028: \n" in screen
        assert "Epoch 2028    Orbital model" not in screen
        assert "cat" not in screen + output
        assert "dog" not in screen + output
        assert output == ""
        assert epoch_key_spy == [
            (CAFE_UNDER_STARS.encode(), 2026),
            (CAFE_UNDER_STARS.encode(), 2027),
        ]

    @pytest.mark.parametrize("bad_entry", ["?", "123", "abcdefghijklm"])
    def test_invalid_constellation_mid_series_retries_same_epoch_without_losing_prior_chart(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]], bad_entry: str
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", bad_entry, "dog", "", "")

        screen, output, _ = _run_chart(capsys, keys)

        assert screen.startswith(
            EPOCH_REMINDER + "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
            "Epoch 2026    Orbital model 02\n"
            "January     24\n"
            "February     9\n"
            "March        9\n"
            f"{COPY_CHECK_PROMPT}\n"
            f"Constellation for epoch 2027: \n{CONSTELLATION_CORRECTION}"
            "Constellation for epoch 2027: \n"
            "Epoch 2027    Orbital model 02\n"
        )
        assert screen.endswith("Constellation for epoch 2028: \n")
        assert screen.count(EPOCH_REMINDER) == 1
        assert bad_entry not in screen + output
        assert "cat" not in screen + output
        assert "dog" not in screen + output
        assert output == ""
        assert epoch_key_spy == [
            (CAFE_UNDER_STARS.encode(), 2026),
            (CAFE_UNDER_STARS.encode(), 2027),
        ]

    def test_series_starting_at_9998_waits_for_enter_after_9999_without_wrapping(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "9998", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "a", "", "b", ""), "x", "SPACE", "ENTER"]

        screen, output, backend = _run_chart(capsys, keys)

        assert "10000" not in screen
        assert "0001" not in screen
        assert "Epoch 9998    Orbital model 02\nJanuary     " in screen
        assert "Constellation for epoch 9999: \nEpoch 9999    Orbital model 02\nJanuary     " in screen
        assert screen.endswith(RESULTS_FOOTER)
        assert screen.count(EPOCH_REMINDER) == 1
        assert list(backend.keys) == []
        assert output == ""
        assert epoch_key_spy == [
            (CAFE_UNDER_STARS.encode(), 9998),
            (CAFE_UNDER_STARS.encode(), 9999),
        ]

    def test_series_starting_at_9999_waits_for_enter_without_requesting_10000(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "9999", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "c", ""), "x", "ENTER"]

        screen, output, backend = _run_chart(capsys, keys)

        assert "10000" not in screen
        assert "0001" not in screen
        assert "Constellation for epoch 9999: \nEpoch 9999    Orbital model 02\nJanuary     " in screen
        assert screen.endswith(RESULTS_FOOTER)
        assert screen.count(EPOCH_REMINDER) == 1
        assert list(backend.keys) == []
        assert output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 9999)]

    def test_empty_line_at_9999_exits_without_waiting_or_argon2(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        screen, output, _ = _run_chart(capsys, keystrokes("02", "9999", CAFE_UNDER_STARS, CAFE_UNDER_STARS, ""))

        assert screen.endswith("Constellation for epoch 9999: \n")
        assert "Press Enter to exit" not in screen
        assert output == ""
        assert epoch_key_spy == []


class TestNoRetainedHistory:
    def test_next_session_starts_empty_after_charting_a_series(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        first_keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", "dog", "", "")
        second_keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "")

        _run_chart(capsys, first_keys)
        second_screen, second_output, _ = _run_chart(capsys, second_keys)

        assert second_screen == (
            EPOCH_REMINDER + "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Confirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
        )
        assert "Epoch 2026    Orbital model" not in second_screen
        assert "2027" not in second_screen
        assert second_output == ""
        assert epoch_key_spy == [
            (CAFE_UNDER_STARS.encode(), 2026),
            (CAFE_UNDER_STARS.encode(), 2027),
        ]

    def test_next_session_shows_only_its_own_epochs(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        first_keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "cat", "", "dog", "", "")
        second_keys = keystrokes("02", "2030", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "a", "", "")

        _run_chart(capsys, first_keys)
        second_screen, second_output, _ = _run_chart(capsys, second_keys)

        assert "Epoch 2030    Orbital model 02\n" in second_screen
        assert "Constellation for epoch 2031: \n" in second_screen
        assert "2026" not in second_screen
        assert "2027" not in second_screen
        assert second_output == ""
        assert epoch_key_spy == [
            (CAFE_UNDER_STARS.encode(), 2026),
            (CAFE_UNDER_STARS.encode(), 2027),
            (CAFE_UNDER_STARS.encode(), 2030),
        ]
