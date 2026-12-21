"""Reserving a missing chart with a single dash when reading (Issue #29).

The reference 2026/2027/2028 series runs the real 2 GiB orbital model 02
calculation against the recorded inputs, both in-process and in real POSIX
pseudo-terminals for ``parade read`` and ``python -m parade read``. Boundary,
error, and matrix tests replace ``derive_epoch_key`` with a fake so they stay
fast while exercising the public ``run_read``, ``prompt_phases``,
``run_observe``, ``run_chart``, and ``parade.observatory`` seams.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from parade import observatory
from parade.catalog import CONSTELLATION_CATALOG
from parade.errors import InsufficientMemoryError, InvalidConstellationError, InvalidPhaseError
from parade.observatory import chart_constellation, observe_phase, read_constellation_chart
from parade.session import MISSING_CHART, prompt_phases, run_chart, run_observe, run_read
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS, EPOCH_REMINDER
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026

if sys.platform != "win32":
    from tests.pty_harness import ENTER, LEAVE, QUERY, TerminalSession, VirtualTerminal

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

SHELL = "observer@fictional-observatory:~$ "
RESULTS_FOOTER = "\nPress Enter to exit"
BODY_CORRECTION = "Enter one celestial body: a lowercase letter from a to z, or a space for a void.\n"
CONSTELLATION_CORRECTION = "Enter one to twelve celestial bodies: lowercase letters from a to z, or spaces for voids.\n"


def _impossible(cycle: int, month: str) -> str:
    return f"Cycle {cycle} ({month}) has no such day. Check the date on the ephemeris.\n"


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


def _run_session(
    capsys: pytest.CaptureFixture[str],
    runner: Callable[[ProtectedTerminal], None],
    keys: list[str],
    *,
    ending: type[BaseException] | None = None,
) -> tuple[str, str, FakeTerminalBackend]:
    backend = FakeTerminalBackend(keys=keys)

    with ProtectedTerminal(backend) as terminal:
        if ending is None:
            runner(terminal)
        else:
            with pytest.raises(ending):
                runner(terminal)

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


class TestMissingChartReferenceSeries:
    def test_missing_chart_between_2026_and_2028_skips_2027_derivation(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[tuple[bytes, int]] = []
        real_derive = observatory.derive_epoch_key

        def spy_derive(normalized_constant_bytes: bytes, epoch: int, *, orbital_model: str | int = "02") -> bytes:
            calls.append((normalized_constant_bytes, epoch))
            return real_derive(normalized_constant_bytes, epoch, orbital_model=orbital_model)

        monkeypatch.setattr(observatory, "derive_epoch_key", spy_derive)
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", "-", "30,20,20", ""), "ENTER"]

        screen, output, backend = _run_session(capsys, run_read, keys)

        assert screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Phases for epoch 2026: 24,9,9\n"
            "Phases for epoch 2027: -\n"
            "Phases for epoch 2028: 30,20,20\n"
            "Phases for epoch 2029: \n"
            + _results('Epoch 2026    "cat"', "Epoch 2027    [missing]", 'Epoch 2028    "a b"')
        )
        assert calls == [(CAFE_UNDER_STARS.encode(), 2026), (CAFE_UNDER_STARS.encode(), 2028)]
        assert list(backend.keys) == []
        assert output == ""
        assert EPOCH_REMINDER not in screen
        assert CAFE_UNDER_STARS not in screen

    @posix_only
    def test_missing_chart_reference_series_at_the_terminal(self, tmp_path: Path, parade: list[str]) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Phases for epoch 2026: ", "24,9,9"),
            ("Phases for epoch 2027: ", "-"),
            ("Phases for epoch 2028: ", "30,20,20"),
        ]

        with TerminalSession([*parade, "read"], terminal, cwd=workspace, env=_environment(workspace)) as session:
            shown = _type_entries(session, entries)
            session.wait_for(_shows_next("Phases for epoch 2029: ", shown))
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
            "Phases for epoch 2027: -\n"
            "Phases for epoch 2028: 30,20,20\n"
            "Phases for epoch 2029: \n"
            + _results('Epoch 2026    "cat"', "Epoch 2027    [missing]", 'Epoch 2028    "a b"')
        )
        assert terminal.erasures == [True]
        requests = terminal.alternate_screen_requests
        assert requests == [ENTER, QUERY, *[QUERY] * (len(requests) - 3), LEAVE]
        assert terminal.normal_screen == SHELL
        assert EPOCH_REMINDER not in terminal.alternate_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert list(workspace.rglob("*")) == []


class TestMissingChartPositionsAndBoundaries:
    def test_prompt_phases_returns_missing_chart_sentinel_for_lone_dash(self) -> None:
        backend = FakeTerminalBackend(keys=keystrokes("-"))

        with ProtectedTerminal(backend) as terminal:
            parsed = prompt_phases(terminal, 2027, "02")

        assert parsed == MISSING_CHART
        assert parsed == "-"

    def test_consecutive_missing_years_advance_one_epoch_each_without_deriving(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "-", "-", "30,20,20", ""), "ENTER"]

        screen, output, backend = _run_session(capsys, run_read, keys)

        lines = _result_lines(screen)
        assert lines[:2] == ["Epoch 2026    [missing]", "Epoch 2027    [missing]"]
        assert len(_quoted_bodies(lines[2], 2028)) == 3
        assert len(lines) == 3
        assert "Phases for epoch 2026: -\nPhases for epoch 2027: -\nPhases for epoch 2028: 30,20,20\n" in screen
        assert "Phases for epoch 2029: \n" in screen
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2028)]
        assert list(backend.keys) == []
        assert output == ""

    def test_final_missing_year_is_recorded_without_deriving(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", "-", ""), "ENTER"]

        screen, output, backend = _run_session(capsys, run_read, keys)

        assert screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Phases for epoch 2026: 24,9,9\n"
            "Phases for epoch 2027: -\n"
            "Phases for epoch 2028: \n" + _results('Epoch 2026    "cat"', "Epoch 2027    [missing]")
        )
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]
        assert list(backend.keys) == []
        assert output == ""

    @pytest.mark.parametrize(
        ("dashes", "expected_rows"),
        [
            pytest.param(["-"], ["Epoch 2026    [missing]"], id="single-missing"),
            pytest.param(["-", "-"], ["Epoch 2026    [missing]", "Epoch 2027    [missing]"], id="two-missing"),
        ],
    )
    def test_all_missing_session_succeeds_even_without_sufficient_memory(
        self,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
        dashes: list[str],
        expected_rows: list[str],
    ) -> None:
        calls: list[int] = []

        def fail_memory(normalized_constant_bytes: bytes, epoch: int, **kwargs: object) -> bytes:
            calls.append(epoch)
            raise InsufficientMemoryError("Not enough memory.")

        monkeypatch.setattr(observatory, "derive_epoch_key", fail_memory)
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, *dashes, ""), "ENTER"]

        screen, output, backend = _run_session(capsys, run_read, keys)

        assert _result_lines(screen) == expected_rows
        assert screen.endswith(RESULTS_FOOTER)
        assert calls == []
        assert list(backend.keys) == []
        assert output == ""

    def test_missing_charts_at_9998_and_9999_stop_automatically_without_wrapping(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "9998", CAFE_UNDER_STARS, "-", "-"), "x", "ENTER"]

        screen, output, backend = _run_session(capsys, run_read, keys)

        assert "10000" not in screen
        assert "0001" not in screen
        assert screen == (
            "Orbital model: 02\n"
            "Epoch: 9998\n"
            "Gravitational constant: \n"
            "Phases for epoch 9998: -\n"
            "Phases for epoch 9999: -\n" + _results("Epoch 9998    [missing]", "Epoch 9999    [missing]")
        )
        assert epoch_key_spy == []
        assert list(backend.keys) == []
        assert output == ""

    def test_missing_chart_at_9999_stops_automatically_without_wrapping(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "9999", CAFE_UNDER_STARS, "-"), "x", "ENTER"]

        screen, output, backend = _run_session(capsys, run_read, keys)

        assert "10000" not in screen
        assert "0001" not in screen
        assert screen == (
            "Orbital model: 02\n"
            "Epoch: 9999\n"
            "Gravitational constant: \n"
            "Phases for epoch 9999: -\n" + _results("Epoch 9999    [missing]")
        )
        assert epoch_key_spy == []
        assert list(backend.keys) == []
        assert output == ""


class TestDashRejectedOutsideMissingLine:
    @pytest.mark.parametrize(
        ("rejected", "correction"),
        [
            pytest.param("24,-,9", _impossible(2, "February"), id="middle-of-list"),
            pytest.param("-,9,9", _impossible(1, "January"), id="start-of-three"),
            pytest.param("-,9", _impossible(1, "January"), id="start-of-two"),
            pytest.param("24,-", _impossible(2, "February"), id="end-of-two"),
            pytest.param("24,9,-", _impossible(3, "March"), id="end-of-three"),
            pytest.param("--", _impossible(1, "January"), id="double-dash"),
            pytest.param("-1", _impossible(1, "January"), id="negative-day"),
            pytest.param("- -", _impossible(1, "January"), id="separated-dashes"),
            pytest.param(" - ", _impossible(1, "January"), id="padded-dash"),
        ],
    )
    def test_dash_inside_phase_list_or_padded_is_rejected_before_derivation(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_key_spy: list[tuple[bytes, int]],
        rejected: str,
        correction: str,
    ) -> None:
        screen, output, _ = _run_session(
            capsys, run_read, keystrokes("02", "2026", CAFE_UNDER_STARS, rejected), ending=EOFError
        )

        assert screen == (
            "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
            f"Phases for epoch 2026: {rejected}\n{correction}Phases for epoch 2026: "
        )
        assert rejected not in correction
        assert "-" not in correction
        assert output == ""
        assert epoch_key_spy == []

    def test_retrying_with_missing_chart_after_rejected_dash_list_advances_once(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,-,9", "-", ""), "ENTER"]

        screen, output, _ = _run_session(capsys, run_read, keys)

        assert screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            f"Phases for epoch 2026: 24,-,9\n{_impossible(2, 'February')}"
            "Phases for epoch 2026: -\n"
            "Phases for epoch 2027: \n" + _results("Epoch 2026    [missing]")
        )
        assert epoch_key_spy == []
        assert output == ""

    @pytest.mark.parametrize(
        ("phases", "cycle"),
        [
            pytest.param(["-"], 1, id="sole-dash"),
            pytest.param([24, "-", 9], 2, id="dash-in-middle"),
        ],
    )
    def test_read_constellation_chart_rejects_dash_entry_before_derivation(
        self, epoch_key_spy: list[tuple[bytes, int]], phases: list[int | str], cycle: int
    ) -> None:
        with pytest.raises(InvalidPhaseError) as caught:
            read_constellation_chart(phases, 2026, CAFE_UNDER_STARS)

        assert caught.value.cycle == cycle
        assert caught.value.reason == "impossible"
        assert "-" not in str(caught.value)
        assert epoch_key_spy == []

    def test_observe_phase_rejects_dash_before_derivation(self, epoch_key_spy: list[tuple[bytes, int]]) -> None:
        with pytest.raises(InvalidConstellationError) as caught:
            observe_phase("-", 2026, 1, CAFE_UNDER_STARS)

        assert caught.value.reason == "invalid_body"
        assert "-" not in str(caught.value)
        assert epoch_key_spy == []

    @pytest.mark.parametrize("constellation", ["-", "a-b"])
    def test_chart_constellation_rejects_dash_before_derivation(
        self, epoch_key_spy: list[tuple[bytes, int]], constellation: str
    ) -> None:
        with pytest.raises(InvalidConstellationError) as caught:
            chart_constellation(constellation, 2026, CAFE_UNDER_STARS)

        assert caught.value.reason == "invalid_body"
        assert "-" not in str(caught.value)
        assert epoch_key_spy == []

    def test_run_observe_rejects_dash_without_quoting_or_deriving(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = keystrokes("02", "2026", "1", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "-")

        screen, output, _ = _run_session(capsys, run_observe, keys, ending=EOFError)

        assert screen == (
            f"{EPOCH_REMINDER}"
            "Orbital model: 02\nEpoch: 2026\nCycle: 1\n"
            "Gravitational constant: \nConfirm gravitational constant: \n"
            f"Celestial body: \n{BODY_CORRECTION}Celestial body: "
        )
        assert "-" not in BODY_CORRECTION
        assert output == ""
        assert epoch_key_spy == []

    @pytest.mark.parametrize("constellation", ["-", "a-b"])
    def test_run_chart_rejects_dash_without_quoting_or_deriving(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]], constellation: str
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, constellation)

        screen, output, _ = _run_session(capsys, run_chart, keys, ending=EOFError)

        assert screen == (
            f"{EPOCH_REMINDER}"
            "Orbital model: 02\nEpoch: 2026\n"
            "Gravitational constant: \nConfirm gravitational constant: \n"
            f"Constellation for epoch 2026: \n{CONSTELLATION_CORRECTION}Constellation for epoch 2026: "
        )
        assert "-" not in CONSTELLATION_CORRECTION
        assert output == ""
        assert epoch_key_spy == []
