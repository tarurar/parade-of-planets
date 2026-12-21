"""Charting one constellation as an ordered list of dates (Issue #21).

The reference checks and pseudo-terminal tests execute the full 2 GiB
orbital model 02 calculation against the fixed observations from
``docs/orbital-model-02.md`` and cross-check every charted position
against an individual observation. The validation and session tests
replace ``derive_epoch_key`` with a spy to prove that invalid bodies,
empty constellations and a thirteenth position are rejected with zero
Argon2id calls and that valid multi-cycle constellations derive the
epoch key exactly once.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

import parade
from parade import observatory
from parade.cli import main
from parade.errors import (
    InvalidConstellationError,
    InvalidEpochError,
    InvalidOrbitalModelError,
    ParadeError,
    UnsupportedUnicodeError,
)
from parade.model02 import derive_epoch_key, pair_cycle
from parade.observatory import chart_constellation, observe_phase
from parade.session import run_chart
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS, EPOCH_REMINDER
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026, CAFE_UNDER_STARS_DECOMPOSED

if sys.platform != "win32":
    from tests.pty_harness import TerminalSession, VirtualTerminal, assert_protected_requests

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")

SHELL = "observer@fictional-observatory:~$ "
CONSTELLATION_CORRECTION = "Enter one to twelve celestial bodies: lowercase letters from a to z, or spaces for voids.\n"
COPY_CHECK_PROMPT = "Copy check (enter copied phases, or press Enter to skip): "
SENTINEL = "sentinel!99"

REFERENCE_2026_PHASES = [(1, 24), (2, 9), (3, 9)]
REFERENCE_2027_PHASES = [(1, 16), (2, 25), (3, 4)]
REFERENCE_2029_FULL_YEAR = " abcdefghij "
REFERENCE_2029_PHASES = [
    (1, 4),
    (2, 24),
    (3, 18),
    (4, 27),
    (5, 8),
    (6, 7),
    (7, 24),
    (8, 31),
    (9, 12),
    (10, 16),
    (11, 10),
    (12, 21),
]


@pytest.fixture
def epoch_key_spy(monkeypatch: pytest.MonkeyPatch) -> list[tuple[bytes, int]]:
    """Record every Argon2id derivation and serve the recorded 2026 key for the reference constant."""
    calls: list[tuple[bytes, int]] = []

    def derive(normalized_constant_bytes: bytes, epoch: int, **kwargs: object) -> bytes:
        calls.append((normalized_constant_bytes, epoch))
        if (normalized_constant_bytes, epoch) == (CAFE_UNDER_STARS.encode(), 2026):
            return CAFE_UNDER_STARS_2026
        return bytes(32)

    monkeypatch.setattr(observatory, "derive_epoch_key", derive)
    return calls


@pytest.fixture(scope="module")
def reference_keys() -> dict[int, bytes]:
    return {
        2026: CAFE_UNDER_STARS_2026,
        2027: derive_epoch_key(CAFE_UNDER_STARS.encode("utf-8"), 2027),
    }


@dataclass(frozen=True)
class SessionOutcome:
    status: int
    screen: str
    output: str
    backend: FakeTerminalBackend


def _run_chart_cli(capsys: pytest.CaptureFixture[str], keys: list[str]) -> SessionOutcome:
    backend = FakeTerminalBackend(keys=keys)

    status = main(["chart"], terminal=lambda: backend)

    captured = capsys.readouterr()
    return SessionOutcome(status, backend.screen, captured.out + captured.err + backend.normal_screen, backend)


def _run_chart_session(
    capsys: pytest.CaptureFixture[str], keys: list[str], *, ending: type[BaseException] | None = None
) -> tuple[str, str]:
    backend = FakeTerminalBackend(keys=keys)

    with ProtectedTerminal(backend) as terminal:
        if ending is None:
            run_chart(terminal)
        else:
            with pytest.raises(ending):
                run_chart(terminal)

    captured = capsys.readouterr()
    return backend.screen, captured.out + captured.err + backend.normal_screen


class TestPublicExports:
    def test_reexports_chart_constellation_without_terminal_calendar_grid(self) -> None:
        assert parade.chart_constellation is chart_constellation
        assert not hasattr(parade, "render_cycle_grid")
        assert not hasattr(parade, "render_ephemeris")
        assert importlib.util.find_spec("parade.ephemeris") is None


class TestChartConstellationReference:
    @pytest.mark.parametrize(
        ("constant", "model"),
        [
            (CAFE_UNDER_STARS, "02"),
            (CAFE_UNDER_STARS_DECOMPOSED, "02"),
            (CAFE_UNDER_STARS, "2"),
            (CAFE_UNDER_STARS, 2),
        ],
    )
    def test_charts_2026_cat_reference(self, constant: str, model: str | int) -> None:
        chart = chart_constellation("cat", 2026, constant, orbital_model=model)

        assert chart == REFERENCE_2026_PHASES

    @pytest.mark.parametrize(
        ("constant", "model"),
        [
            (CAFE_UNDER_STARS, "02"),
            (CAFE_UNDER_STARS_DECOMPOSED, "02"),
            (CAFE_UNDER_STARS, "2"),
            (CAFE_UNDER_STARS, 2),
        ],
    )
    def test_charts_2027_cat_reference(self, constant: str, model: str | int) -> None:
        chart = chart_constellation("cat", 2027, constant, orbital_model=model)

        assert chart == REFERENCE_2027_PHASES

    @pytest.mark.parametrize(
        ("epoch", "constellation", "expected"),
        [
            (2026, "cat", REFERENCE_2026_PHASES),
            (2027, "cat", REFERENCE_2027_PHASES),
        ],
    )
    def test_every_charted_position_matches_individual_observation(
        self, reference_keys: dict[int, bytes], epoch: int, constellation: str, expected: list[tuple[int, int]]
    ) -> None:
        chart = chart_constellation(constellation, epoch, CAFE_UNDER_STARS)
        from_pair_cycle = [
            (cycle, pair_cycle(reference_keys[epoch], epoch, cycle)[0][body])
            for cycle, body in enumerate(constellation, start=1)
        ]
        from_observe = [
            (cycle, observe_phase(body, epoch, cycle, CAFE_UNDER_STARS))
            for cycle, body in enumerate(constellation, start=1)
        ]

        assert chart == expected
        assert from_pair_cycle == expected
        assert from_observe == expected

    @pytest.mark.parametrize(("body", "expected_phase"), [("c", 24), (" ", 1)])
    def test_single_body_constellation_charts_only_january(self, body: str, expected_phase: int) -> None:
        chart = chart_constellation(body, 2026, CAFE_UNDER_STARS)

        assert chart == [(1, expected_phase)]

    def test_full_year_twelve_body_constellation_charts_all_months_in_order(self) -> None:
        chart = chart_constellation(REFERENCE_2029_FULL_YEAR, 2029, CAFE_UNDER_STARS)

        assert chart == REFERENCE_2029_PHASES


class TestChartValidationBeforeArgon2:
    @pytest.mark.parametrize(
        "constellation",
        [
            "c",
            "cat",
            "abcdefghijkl",
        ],
    )
    def test_derives_epoch_key_exactly_once_for_any_valid_length(
        self, epoch_key_spy: list[tuple[bytes, int]], constellation: str
    ) -> None:
        chart = chart_constellation(constellation, 2026, CAFE_UNDER_STARS)

        assert len(chart) == len(constellation)
        assert [cycle for cycle, _ in chart] == list(range(1, len(constellation) + 1))
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_rejects_empty_constellation_without_argon2(self, epoch_key_spy: list[tuple[bytes, int]]) -> None:
        with pytest.raises(InvalidConstellationError, match="one to twelve") as caught:
            chart_constellation("", 2026, CAFE_UNDER_STARS)

        assert isinstance(caught.value, ParadeError)
        assert isinstance(caught.value, ValueError)
        assert caught.value.reason == "empty"
        assert epoch_key_spy == []

    @pytest.mark.parametrize("constellation", ["abcdefghijklm", "a" * 13, "a" * 20])
    def test_rejects_more_than_twelve_positions_without_argon2(
        self, epoch_key_spy: list[tuple[bytes, int]], constellation: str
    ) -> None:
        with pytest.raises(InvalidConstellationError, match="one to twelve") as caught:
            chart_constellation(constellation, 2026, CAFE_UNDER_STARS)

        assert isinstance(caught.value, ParadeError)
        assert isinstance(caught.value, ValueError)
        assert caught.value.reason == "count"
        assert caught.value.position == 13
        assert constellation not in str(caught.value)
        assert epoch_key_spy == []

    @pytest.mark.parametrize(
        "constellation", ["A", "1", "?", "-", "cat!", "caQ", "é", "ca\t", SENTINEL, "abcdefghijk?"]
    )
    def test_rejects_invalid_body_without_argon2_or_quoting(
        self, epoch_key_spy: list[tuple[bytes, int]], constellation: str
    ) -> None:
        with pytest.raises(InvalidConstellationError) as caught:
            chart_constellation(constellation, 2026, CAFE_UNDER_STARS)

        assert caught.value.reason == "invalid_body"
        assert constellation not in str(caught.value)
        assert SENTINEL not in str(caught.value)
        assert epoch_key_spy == []

    @pytest.mark.parametrize(
        ("error", "epoch", "model", "constant"),
        [
            (InvalidOrbitalModelError, 2026, "03", CAFE_UNDER_STARS),
            (InvalidEpochError, 10000, "02", CAFE_UNDER_STARS),
            (UnsupportedUnicodeError, 2026, "02", CAFE_UNDER_STARS + "\u0378"),
        ],
    )
    def test_checks_model_epoch_and_unicode_before_argon2(
        self, epoch_key_spy: list[tuple[bytes, int]], error: type[Exception], epoch: int, model: str, constant: str
    ) -> None:
        with pytest.raises(error):
            chart_constellation("cat", epoch, constant, orbital_model=model)

        assert epoch_key_spy == []


class TestRunChartSession:
    @pytest.mark.parametrize(("body", "expected_row"), [("c", "January     24"), (" ", "January      1")])
    def test_single_body_lists_only_january_without_calendar_grid(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]], body: str, expected_row: str
    ) -> None:
        keys = keystrokes("2", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, body, "", "")

        outcome = _run_chart_cli(capsys, keys)

        assert outcome.status == 0
        assert outcome.screen == (
            EPOCH_REMINDER + "Orbital model: 2\nEpoch: 2026\n"
            "Gravitational constant: \nConfirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
            f"Epoch 2026    Orbital model 02\n{expected_row}\n"
            f"{COPY_CHECK_PROMPT}\n"
            "Constellation for epoch 2027: \n"
        )
        for month in (
            "February",
            "March",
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
            assert month not in outcome.screen
        assert "Mo Tu We" not in outcome.screen
        assert CAFE_UNDER_STARS not in outcome.screen + outcome.output
        assert outcome.output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    def test_twelve_body_constellation_lists_all_twelve_months_in_order(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        constellation = "abcdefghijkl"
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, constellation, "", "")

        outcome = _run_chart_cli(capsys, keys)

        assert outcome.status == 0
        results_body = outcome.screen.split("Constellation for epoch 2026: \n", 1)[1].split(
            f"\n{COPY_CHECK_PROMPT}\nConstellation for epoch 2027: \n", 1
        )[0]
        lines = results_body.splitlines()
        assert lines[0] == "Epoch 2026    Orbital model 02"
        assert len(lines[1:]) == 12
        assert [line.split()[0] for line in lines[1:]] == [
            "January",
            "February",
            "March",
            "April",
            "May",
            "June",
            "July",
            "August",
            "September",
            "October",
            "November",
            "December",
        ]
        assert "Mo Tu We" not in outcome.screen
        assert constellation not in outcome.screen + outcome.output
        assert CAFE_UNDER_STARS not in outcome.screen + outcome.output
        assert outcome.output == ""
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026)]

    @pytest.mark.parametrize("rejected", ["A", "1", "?", "-", "cat!", SENTINEL, "abcdefghijklm"])
    def test_rejects_invalid_or_excess_constellation_without_argon2_or_quoting(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]], rejected: str
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, rejected)

        screen, output = _run_chart_session(capsys, keys, ending=EOFError)

        assert screen == (
            EPOCH_REMINDER + "Orbital model: 02\nEpoch: 2026\n"
            "Gravitational constant: \nConfirm gravitational constant: \n"
            f"Constellation for epoch 2026: \n{CONSTELLATION_CORRECTION}"
            "Constellation for epoch 2026: "
        )
        assert rejected not in screen + output
        assert SENTINEL not in screen + output
        assert output == ""
        assert epoch_key_spy == []

    def test_empty_line_ends_input_without_chart_or_argon2(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "")

        outcome = _run_chart_cli(capsys, keys)

        assert outcome.status == 0
        assert "Observation results" not in outcome.screen
        assert outcome.output == ""
        assert epoch_key_spy == []


@pytest.fixture(params=list(ENTRY_POINTS))
def parade_command(request: pytest.FixtureRequest) -> list[str]:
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


@posix_only
class TestChartAtTheTerminal:
    @pytest.mark.parametrize(
        ("model", "epoch", "expected_rows"),
        [
            pytest.param("02", "2026", ["January     24", "February     9", "March        9"], id="2026-model-02"),
            pytest.param("2", "2027", ["January     16", "February    25", "March        4"], id="2027-model-2"),
        ],
    )
    def test_charts_reference_cat_without_calendar_grid_or_leaks(
        self, tmp_path: Path, parade_command: list[str], model: str, epoch: str, expected_rows: list[str]
    ) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", model),
            ("Epoch: ", epoch),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Confirm gravitational constant: ", CAFE_UNDER_STARS),
            (f"Constellation for epoch {epoch}: ", "cat"),
            (COPY_CHECK_PROMPT, ""),
        ]

        next_prompt = f"Constellation for epoch {int(epoch) + 1:04d}: "
        with TerminalSession([*parade_command, "chart"], terminal, cwd=workspace, env=_environment(workspace)) as sess:
            shown = _type_entries(sess, entries)
            sess.wait_for(_shows_next(next_prompt, shown))
            sess.type("\r")
            status = sess.wait()

        assert status == 0
        chart_rows = "".join(f"{row}\n" for row in expected_rows)
        assert terminal.alternate_screen == (
            EPOCH_REMINDER + f"Orbital model: {model}\nEpoch: {epoch}\n"
            "Gravitational constant: \nConfirm gravitational constant: \n"
            f"Constellation for epoch {epoch}: \n"
            f"Epoch {epoch}    Orbital model 02\n{chart_rows}{COPY_CHECK_PROMPT}\n{next_prompt}\n"
        )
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
        assert "cat" not in terminal.alternate_screen + terminal.normal_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert terminal.erasures == []
        assert_protected_requests(terminal.alternate_screen_requests, min_rechecks=8)
        assert terminal.normal_screen == SHELL
        assert list(workspace.rglob("*")) == []

    def test_retries_invalid_and_excess_constellations_then_charts_safely(
        self, tmp_path: Path, parade_command: list[str]
    ) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        rejected = ["A", "1", "?", "-", SENTINEL, "abcdefghijklm"]
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Confirm gravitational constant: ", CAFE_UNDER_STARS),
            *[("Constellation for epoch 2026: ", bad) for bad in rejected],
            ("Constellation for epoch 2026: ", "cat"),
            (COPY_CHECK_PROMPT, ""),
        ]

        with TerminalSession([*parade_command, "chart"], terminal, cwd=workspace, env=_environment(workspace)) as sess:
            shown = _type_entries(sess, entries)
            sess.wait_for(_shows_next("Constellation for epoch 2027: ", shown))
            sess.type("\r")
            status = sess.wait()

        assert status == 0
        expected_retries = ("Constellation for epoch 2026: \n" + CONSTELLATION_CORRECTION) * len(rejected)
        assert terminal.alternate_screen == (
            EPOCH_REMINDER + "Orbital model: 02\nEpoch: 2026\n"
            "Gravitational constant: \nConfirm gravitational constant: \n"
            + expected_retries
            + "Constellation for epoch 2026: \n"
            + "Epoch 2026    Orbital model 02\nJanuary     24\nFebruary     9\nMarch        9\n"
            + f"{COPY_CHECK_PROMPT}\n"
            + "Constellation for epoch 2027: \n"
        )
        for bad in rejected:
            assert bad not in terminal.alternate_screen
        assert "cat" not in terminal.alternate_screen + terminal.normal_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert terminal.normal_screen == SHELL
        assert list(workspace.rglob("*")) == []

    def test_empty_line_ends_input_without_creating_a_chart(self, tmp_path: Path, parade_command: list[str]) -> None:
        workspace = tmp_path / "observer"
        workspace.mkdir()
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Confirm gravitational constant: ", CAFE_UNDER_STARS),
            ("Constellation for epoch 2026: ", ""),
        ]

        with TerminalSession([*parade_command, "chart"], terminal, cwd=workspace, env=_environment(workspace)) as sess:
            _type_entries(sess, entries)
            status = sess.wait()

        assert status == 0
        assert terminal.alternate_screen == (
            EPOCH_REMINDER + "Orbital model: 02\nEpoch: 2026\n"
            "Gravitational constant: \nConfirm gravitational constant: \n"
            "Constellation for epoch 2026: \n"
        )
        assert "Observation results" not in terminal.alternate_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert terminal.normal_screen == SHELL
        assert list(workspace.rglob("*")) == []
