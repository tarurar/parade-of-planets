"""Reading consecutive epochs in a single protected session (Issue #27).

The reference series and standalone parity tests run the real 2 GiB orbital
model 02 calculation against the recorded inputs, both in-process and in
real POSIX pseudo-terminals for ``parade read`` and ``python -m parade read``.
The boundary, spy, void-formatting and session-isolation tests replace
``derive_epoch_key`` with a fake so they stay fast while exercising the
public ``run_read`` seam.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from parade import observatory
from parade.catalog import CONSTELLATION_CATALOG
from parade.observatory import read_constellation_chart
from parade.session import run_read
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS, EPOCH_REMINDER
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026

if sys.platform != "win32":
    from tests.pty_harness import ENTER, LEAVE, QUERY, TerminalSession, VirtualTerminal

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

SHELL = "observer@fictional-observatory:~$ "
RESULTS_FOOTER = "\nPress Enter to exit"
SHORT_CONSTANT = "abc"


def _results(*rows: str) -> str:
    return "Observation results\n\n" + "".join(f"{row}\n" for row in rows) + RESULTS_FOOTER


def _result_lines(screen: str) -> list[str]:
    body = screen.split("Observation results\n\n", 1)[1].removesuffix(RESULTS_FOOTER)
    return body.splitlines()


def _quoted_bodies(line: str, epoch: int) -> str:
    prefix = f'Epoch {epoch:04d}    "'
    assert line.startswith(prefix) and line.endswith('"')
    bodies = line.removeprefix(prefix).removesuffix('"')
    assert all(body in CONSTELLATION_CATALOG for body in bodies)
    return bodies


def _run_read(capsys: pytest.CaptureFixture[str], keys: list[str]) -> tuple[str, str, FakeTerminalBackend]:
    backend = FakeTerminalBackend(keys=keys)

    with ProtectedTerminal(backend) as terminal:
        run_read(terminal)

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
    def test_reads_2026_and_2027_series_and_matches_standalone_2027(self, capsys: pytest.CaptureFixture[str]) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", "16,25,4", ""), "x", "SPACE", "ENTER"]

        screen, output, backend = _run_read(capsys, keys)
        standalone_2027 = read_constellation_chart([16, 25, 4], 2027, CAFE_UNDER_STARS, orbital_model="02")

        assert screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Phases for epoch 2026: 24,9,9\n"
            "Phases for epoch 2027: 16,25,4\n"
            "Phases for epoch 2028: \n" + _results('Epoch 2026    "cat"', 'Epoch 2027    "cat"')
        )
        assert standalone_2027 == "cat"
        assert 'Epoch 2027    "cat"' in screen
        assert "Epoch 2028" not in screen.split("Observation results", 1)[1]
        assert list(backend.keys) == []
        assert output == ""
        assert EPOCH_REMINDER not in screen
        assert CAFE_UNDER_STARS not in screen

    @posix_only
    def test_reference_series_at_the_terminal(self, tmp_path: Path, parade: list[str]) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Phases for epoch 2026: ", "24,9,9"),
            ("Phases for epoch 2027: ", "16,25,4"),
        ]

        with TerminalSession([*parade, "read"], terminal, cwd=workspace, env=_environment(workspace)) as session:
            shown = _type_entries(session, entries)
            session.wait_for(_shows_next("Phases for epoch 2028: ", shown))
            assert "Observation results" not in terminal.alternate_screen
            shown = len(terminal.alternate_screen)
            session.type("\r")
            session.wait_for(_shows_next(RESULTS_FOOTER, shown))
            session.type("x\r")
            status = session.wait()

        assert status == 0
        assert terminal.alternate_screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Phases for epoch 2026: 24,9,9\n"
            "Phases for epoch 2027: 16,25,4\n"
            "Phases for epoch 2028: \n" + _results('Epoch 2026    "cat"', 'Epoch 2027    "cat"')
        )
        assert terminal.erasures == [True]
        requests = terminal.alternate_screen_requests
        assert requests == [ENTER, QUERY, *[QUERY] * (len(requests) - 3), LEAVE]
        assert terminal.normal_screen == SHELL
        assert EPOCH_REMINDER not in terminal.alternate_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert list(workspace.rglob("*")) == []


class TestSeriesFlowAndBoundaries:
    def test_stopping_after_one_chart_shows_one_row(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", ""), "ENTER"]

        screen, output, _ = _run_read(capsys, keys)

        assert screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Phases for epoch 2026: 24,9,9\n"
            "Phases for epoch 2027: \n" + _results('Epoch 2026    "cat"')
        )
        assert output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_empty_line_on_first_epoch_exits_cleanly_without_argon2(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        screen, output, _ = _run_read(capsys, keystrokes("02", "2026", CAFE_UNDER_STARS, ""))

        assert screen == "Orbital model: 02\nEpoch: 2026\nGravitational constant: \nPhases for epoch 2026: \n"
        assert "Observation results" not in screen
        assert output == ""
        assert epoch_key_spy == []

    def test_single_setup_and_short_constant_cover_three_consecutive_epochs(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("2", "2026", SHORT_CONSTANT, "24", "16,25", "1,2,3", ""), "ENTER"]

        screen, output, _ = _run_read(capsys, keys)

        assert screen.count("Orbital model: ") == 1
        assert screen.count("Epoch: ") == 1
        assert screen.count("Gravitational constant: ") == 1
        assert "Confirm gravitational constant" not in screen
        assert EPOCH_REMINDER not in screen
        assert SHORT_CONSTANT not in screen
        assert SHORT_CONSTANT not in output
        lines = _result_lines(screen)
        assert len(lines) == 3
        assert [len(_quoted_bodies(line, epoch)) for line, epoch in zip(lines, (2026, 2027, 2028), strict=True)] == [
            1,
            2,
            3,
        ]
        assert "Epoch 2029" not in screen.split("Observation results", 1)[1]
        assert epoch_key_spy == [
            (SHORT_CONSTANT.encode(), 2026),
            (SHORT_CONSTANT.encode(), 2027),
            (SHORT_CONSTANT.encode(), 2028),
        ]

    def test_preserves_quoted_voids_in_series_results(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "1", "16", ""), "ENTER"]

        screen, output, _ = _run_read(capsys, keys)

        lines = _result_lines(screen)
        assert lines[0] == 'Epoch 2026    " "'
        assert len(_quoted_bodies(lines[1], 2027)) == 1
        assert output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026), (CAFE_UNDER_STARS.encode(), 2027)]

    def test_series_starting_at_9998_stops_automatically_after_9999(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "9998", CAFE_UNDER_STARS, "1", "2"), "x", "ENTER"]

        screen, output, backend = _run_read(capsys, keys)

        assert "10000" not in screen
        assert "0001" not in screen
        assert "Phases for epoch 9998: 1\nPhases for epoch 9999: 2\nObservation results\n\n" in screen
        lines = _result_lines(screen)
        assert len(lines) == 2
        assert [len(_quoted_bodies(line, epoch)) for line, epoch in zip(lines, (9998, 9999), strict=True)] == [1, 1]
        assert screen.endswith(RESULTS_FOOTER)
        assert list(backend.keys) == []
        assert output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 9998), (CAFE_UNDER_STARS.encode(), 9999)]

    def test_series_starting_at_9999_stops_automatically_after_9999(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "9999", CAFE_UNDER_STARS, "2"), "x", "ENTER"]

        screen, output, backend = _run_read(capsys, keys)

        assert "10000" not in screen
        assert "0001" not in screen
        assert "Phases for epoch 9999: 2\nObservation results\n\n" in screen
        lines = _result_lines(screen)
        assert len(lines) == 1
        assert len(_quoted_bodies(lines[0], 9999)) == 1
        assert screen.endswith(RESULTS_FOOTER)
        assert list(backend.keys) == []
        assert output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 9999)]


class TestNoRetainedHistory:
    def test_next_session_starts_empty_after_reading_a_series(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        first_keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", "16,25,4", ""), "ENTER"]
        second_keys = keystrokes("02", "2026", CAFE_UNDER_STARS, "")

        _run_read(capsys, first_keys)
        second_screen, second_output, _ = _run_read(capsys, second_keys)

        assert "Observation results" not in second_screen
        assert "cat" not in second_screen
        assert second_output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026), (CAFE_UNDER_STARS.encode(), 2027)]

    def test_next_session_shows_only_its_own_epochs(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        first_keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", "16,25,4", ""), "ENTER"]
        second_keys = [*keystrokes("02", "2030", CAFE_UNDER_STARS, "1", ""), "ENTER"]

        _run_read(capsys, first_keys)
        second_screen, second_output, _ = _run_read(capsys, second_keys)

        lines = _result_lines(second_screen)
        assert len(lines) == 1
        assert len(_quoted_bodies(lines[0], 2030)) == 1
        assert "2026" not in second_screen
        assert "2027" not in second_screen
        assert second_output == ""
        assert epoch_key_spy == [
            (CAFE_UNDER_STARS.encode(), 2026),
            (CAFE_UNDER_STARS.encode(), 2027),
            (CAFE_UNDER_STARS.encode(), 2030),
        ]
