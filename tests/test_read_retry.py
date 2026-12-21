"""Retrying a bad year in a reading series without losing earlier readings (Issue #28).

The reference retry tests execute the real 2 GiB orbital model 02 calculation
both in-process and in real POSIX pseudo-terminals for ``parade read`` and
``python -m parade read``. Late-series, rejection-category, and fake-shortage
tests replace Argon2id with a recording fake so they stay fast while testing
the public ``run_read`` and ``parade.cli:main`` seams. On Linux, the
constrained-memory terminal test caps address space at 1 GiB so the real
Argon2id allocation fails.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
from argon2.exceptions import HashingError

from parade import model02, observatory
from parade.catalog import CONSTELLATION_CATALOG
from parade.cli import main
from parade.errors import MONTHS
from parade.session import run_read
from parade.terminal import ProtectedTerminal
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS, EPOCH_REMINDER
from tests.test_observatory import CAFE_UNDER_STARS, CAFE_UNDER_STARS_2026

if sys.platform != "win32":
    from tests.pty_harness import ENTER, LEAVE, QUERY, TerminalSession, VirtualTerminal, termios
    from tests.test_read_series import SHELL, _environment, _shows_next, _type_entries
    from tests.test_terminal_restore import _rechecked

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="needs an enforced address-space limit")

RESULTS_FOOTER = "\nPress Enter to exit"
INSUFFICIENT_MEMORY = "Insufficient memory for orbital model 02 (requires 2 GiB).\n"
EXCESS_POSITIONS = (
    "A chart holds at most 12 positions. Enter one to twelve marked days separated by commas, such as 24,9,9.\n"
)
SENTINEL_TOKEN = "sentinel-bad-line-99"
ONE_GIB = 1 << 30


def _empty(cycle: int) -> str:
    return f"Cycle {cycle} ({MONTHS[cycle - 1]}) is empty. Enter a day or ?.\n"


def _impossible(cycle: int) -> str:
    return f"Cycle {cycle} ({MONTHS[cycle - 1]}) has no such day. Check the date on the ephemeris.\n"


def _silent(cycle: int) -> str:
    return f"Cycle {cycle} ({MONTHS[cycle - 1]}) has a silent phase that represents no celestial body.\n"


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


@dataclass(frozen=True)
class CliOutcome:
    status: int
    screen: str
    stdout: str
    stderr: str
    backend: FakeTerminalBackend


def _run_read(
    capsys: pytest.CaptureFixture[str], keys: list[str], *, ending: type[BaseException] | None = None
) -> tuple[str, str, FakeTerminalBackend]:
    backend = FakeTerminalBackend(keys=keys)

    with ProtectedTerminal(backend) as terminal:
        if ending is None:
            run_read(terminal)
        else:
            with pytest.raises(ending):
                run_read(terminal)

    captured = capsys.readouterr()
    return backend.screen, captured.out + captured.err + backend.normal_screen, backend


def _run_read_cli(capsys: pytest.CaptureFixture[str], keys: list[str]) -> CliOutcome:
    backend = FakeTerminalBackend(keys=keys)

    status = main(["read"], terminal=lambda: backend)

    captured = capsys.readouterr()
    return CliOutcome(status, backend.screen, captured.out, captured.err, backend)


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


@pytest.fixture
def memory_fails_after_2026(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """Serve the recorded 2026 key and fail subsequent Argon2id calls as out of memory."""
    salts: list[bytes] = []

    def hash_or_refuse(**kwargs: object) -> bytes:
        salt = kwargs["salt"]
        assert isinstance(salt, bytes)
        salts.append(salt)
        if salt == b"parade/02/y/2026":
            return CAFE_UNDER_STARS_2026
        raise HashingError("Memory allocation error")

    monkeypatch.setattr(model02, "hash_secret_raw", hash_or_refuse)
    return salts


@pytest.fixture(params=list(ENTRY_POINTS))
def parade(request: pytest.FixtureRequest) -> list[str]:
    return ENTRY_POINTS[request.param]()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    home = tmp_path / "observer"
    home.mkdir()
    return home


class TestReferenceRetryWithRealArgon2:
    def test_bad_2027_rejects_without_deriving_2027_or_quoting_input(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[tuple[bytes, int]] = []
        real_derive = observatory.derive_epoch_key

        def spy_derive(normalized_constant_bytes: bytes, epoch: int, *, orbital_model: str | int = "02") -> bytes:
            calls.append((normalized_constant_bytes, epoch))
            return real_derive(normalized_constant_bytes, epoch, orbital_model=orbital_model)

        monkeypatch.setattr(observatory, "derive_epoch_key", spy_derive)
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", "16,31")

        screen, output, _ = _run_read(capsys, keys, ending=EOFError)

        assert screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Phases for epoch 2026: 24,9,9\n"
            f"Phases for epoch 2027: 16,31\n{_impossible(2)}"
            "Phases for epoch 2027: "
        )
        assert "16,31" not in _impossible(2)
        assert calls == [(CAFE_UNDER_STARS.encode(), 2026)]
        assert output == ""

    def test_2026_then_bad_2027_retries_and_advances_once(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[tuple[bytes, int]] = []
        real_derive = observatory.derive_epoch_key

        def spy_derive(normalized_constant_bytes: bytes, epoch: int, *, orbital_model: str | int = "02") -> bytes:
            calls.append((normalized_constant_bytes, epoch))
            return real_derive(normalized_constant_bytes, epoch, orbital_model=orbital_model)

        monkeypatch.setattr(observatory, "derive_epoch_key", spy_derive)
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", "16,31", "16,25,4", ""), "ENTER"]

        screen, output, backend = _run_read(capsys, keys)

        assert screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Phases for epoch 2026: 24,9,9\n"
            f"Phases for epoch 2027: 16,31\n{_impossible(2)}"
            "Phases for epoch 2027: 16,25,4\n"
            "Phases for epoch 2028: \n" + _results('Epoch 2026    "cat"', 'Epoch 2027    "cat"')
        )
        assert screen.count("Orbital model: ") == 1
        assert screen.count("Epoch: ") == 1
        assert screen.count("Gravitational constant: ") == 1
        assert _result_lines(screen) == ['Epoch 2026    "cat"', 'Epoch 2027    "cat"']
        assert calls == [(CAFE_UNDER_STARS.encode(), 2026), (CAFE_UNDER_STARS.encode(), 2027)]
        assert list(backend.keys) == []
        assert output == ""
        assert EPOCH_REMINDER not in screen
        assert CAFE_UNDER_STARS not in screen

    @pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")
    def test_reference_retry_at_the_terminal(self, workspace: Path, parade: list[str]) -> None:
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
            ("Phases for epoch 2026: ", "24,9,9"),
            ("Phases for epoch 2027: ", "16,31"),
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
            f"Phases for epoch 2027: 16,31\n{_impossible(2)}"
            "Phases for epoch 2027: 16,25,4\n"
            "Phases for epoch 2028: \n" + _results('Epoch 2026    "cat"', 'Epoch 2027    "cat"')
        )
        assert _result_lines(terminal.alternate_screen) == ['Epoch 2026    "cat"', 'Epoch 2027    "cat"']
        assert terminal.erasures == [True]
        requests = terminal.alternate_screen_requests
        assert requests == [ENTER, QUERY, *[QUERY] * (len(requests) - 3), LEAVE]
        assert terminal.normal_screen == SHELL
        assert EPOCH_REMINDER not in terminal.alternate_screen
        assert CAFE_UNDER_STARS not in terminal.alternate_screen + terminal.normal_screen
        assert list(workspace.rglob("*")) == []


class TestLateFailureInLongSeries:
    def test_bad_fifteenth_line_at_2040_preserves_fourteen_earlier_readings(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        # January 16, 2040 is silent; use 9,31 so Cycle 2 (February) is flagged on line 15.
        earlier_entries = ["24,9,9", *(["9"] * 13)]
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, *earlier_entries, "9,31", "9,10", ""), "ENTER"]

        screen, output, backend = _run_read(capsys, keys)

        lines = _result_lines(screen)
        assert len(lines) == 15
        assert lines[0] == 'Epoch 2026    "cat"'
        assert [len(_quoted_bodies(line, epoch)) for line, epoch in zip(lines, range(2026, 2041), strict=True)] == [
            3,
            *([1] * 13),
            2,
        ]
        assert f"Phases for epoch 2040: 9,31\n{_impossible(2)}Phases for epoch 2040: 9,10\n" in screen
        assert "9,31" not in _impossible(2)
        assert "Phases for epoch 2041: \n" in screen
        assert "Epoch 2041" not in screen.split("Observation results", 1)[1]
        assert screen.count("Orbital model: ") == 1
        assert screen.count("Epoch: ") == 1
        assert screen.count("Gravitational constant: ") == 1
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), epoch) for epoch in range(2026, 2041)]
        assert list(backend.keys) == []
        assert output == ""

    def test_retry_at_epoch_9999_preserves_9998_and_stops_without_wrapping(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        keys = [*keystrokes("02", "9998", CAFE_UNDER_STARS, "2", "2,31", "2"), "ENTER"]

        screen, output, backend = _run_read(capsys, keys)

        lines = _result_lines(screen)
        assert len(lines) == 2
        assert [len(_quoted_bodies(line, epoch)) for line, epoch in zip(lines, (9998, 9999), strict=True)] == [1, 1]
        assert f"Phases for epoch 9999: 2,31\n{_impossible(2)}Phases for epoch 9999: 2\n" in screen
        assert "10000" not in screen
        assert "0001" not in screen
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 9998), (CAFE_UNDER_STARS.encode(), 9999)]
        assert list(backend.keys) == []
        assert output == ""


class TestMidSeriesRejectionCategories:
    @pytest.mark.parametrize(
        ("start_epoch", "valid_first", "bad_epoch", "rejected", "correction"),
        [
            pytest.param("2026", "24,9,9", "2027", "16,31", _impossible(2), id="impossible-feb-31-2027"),
            pytest.param("1899", "1", "1900", "24,29,9", _impossible(2), id="impossible-feb-29-1900"),
            pytest.param("2025", "1", "2026", "5,9,9", _silent(1), id="silent-jan-5-2026"),
            pytest.param("2027", "16,25,4", "2028", "16,12", _silent(2), id="silent-feb-12-2028"),
            pytest.param("2026", "24,9,9", "2027", "16;25;4", _impossible(1), id="semicolon-separator"),
            pytest.param("2026", "24,9,9", "2027", "16 25 4", _impossible(1), id="space-separator"),
            pytest.param("2026", "24,9,9", "2027", "16.25.4", _impossible(1), id="dot-separator"),
            pytest.param("2026", "24,9,9", "2027", "16,,4", _empty(2), id="empty-middle-field"),
            pytest.param("2026", "24,9,9", "2027", ",25,4", _empty(1), id="empty-leading-field"),
            pytest.param("2026", "24,9,9", "2027", "16,25,", _empty(3), id="empty-trailing-field"),
            pytest.param(
                "2026", "24,9,9", "2027", "1,2,3,4,6,7,8,9,10,11,13,14,15", EXCESS_POSITIONS, id="13-positions"
            ),
            pytest.param("2026", "24,9,9", "2027", SENTINEL_TOKEN, _impossible(1), id="sentinel-line"),
            pytest.param("2026", "24,9,9", "2027", f"16,{SENTINEL_TOKEN},4", _impossible(2), id="sentinel-field"),
        ],
    )
    def test_rejects_bad_line_without_deriving_or_quoting(
        self,
        capsys: pytest.CaptureFixture[str],
        epoch_key_spy: list[tuple[bytes, int]],
        start_epoch: str,
        valid_first: str,
        bad_epoch: str,
        rejected: str,
        correction: str,
    ) -> None:
        keys = keystrokes("02", start_epoch, CAFE_UNDER_STARS, valid_first, rejected)

        screen, output, _ = _run_read(capsys, keys, ending=EOFError)

        assert screen == (
            "Orbital model: 02\n"
            f"Epoch: {start_epoch}\n"
            "Gravitational constant: \n"
            f"Phases for epoch {start_epoch}: {valid_first}\n"
            f"Phases for epoch {bad_epoch}: {rejected}\n{correction}"
            f"Phases for epoch {bad_epoch}: "
        )
        assert rejected not in correction
        assert SENTINEL_TOKEN not in correction
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), int(start_epoch))]
        assert output == ""

    def test_multiple_rejections_at_2027_preserve_2026_and_derive_2027_once(
        self, capsys: pytest.CaptureFixture[str], epoch_key_spy: list[tuple[bytes, int]]
    ) -> None:
        bad_lines = ["16,31", "16;25;4", "16,,4", "1,2,3,4,6,7,8,9,10,11,13,14,15", SENTINEL_TOKEN]
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", *bad_lines, "16,25,4", ""), "ENTER"]

        screen, output, backend = _run_read(capsys, keys)

        lines = _result_lines(screen)
        assert len(lines) == 2
        assert lines[0] == 'Epoch 2026    "cat"'
        assert len(_quoted_bodies(lines[1], 2027)) == 3
        assert screen.count("Orbital model: ") == 1
        assert screen.count("Epoch: ") == 1
        assert screen.count("Gravitational constant: ") == 1
        assert epoch_key_spy == [(CAFE_UNDER_STARS.encode(), 2026), (CAFE_UNDER_STARS.encode(), 2027)]
        assert list(backend.keys) == []
        assert output == ""


class TestConstrainedMemory:
    def test_bad_2027_gets_correction_and_empty_line_preserves_2026(
        self, capsys: pytest.CaptureFixture[str], memory_fails_after_2026: list[bytes]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", "16,31", ""), "ENTER"]

        outcome = _run_read_cli(capsys, keys)

        assert outcome.status == 0
        assert outcome.screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Phases for epoch 2026: 24,9,9\n"
            f"Phases for epoch 2027: 16,31\n{_impossible(2)}"
            "Phases for epoch 2027: \n" + _results('Epoch 2026    "cat"')
        )
        assert (outcome.stdout, outcome.stderr, outcome.backend.normal_screen) == ("", "", "")
        assert memory_fails_after_2026 == [b"parade/02/y/2026"]
        assert not outcome.backend.on_alternate_screen
        assert not outcome.backend.input_hidden

    def test_bad_2027_gets_correction_and_dash_preserves_2026(
        self, capsys: pytest.CaptureFixture[str], memory_fails_after_2026: list[bytes]
    ) -> None:
        keys = [*keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", "16,31", "-", ""), "ENTER"]

        outcome = _run_read_cli(capsys, keys)

        assert outcome.status == 0
        assert _result_lines(outcome.screen) == ['Epoch 2026    "cat"', "Epoch 2027    [missing]"]
        assert f"Phases for epoch 2027: 16,31\n{_impossible(2)}Phases for epoch 2027: -\n" in outcome.screen
        assert (outcome.stdout, outcome.stderr, outcome.backend.normal_screen) == ("", "", "")
        assert memory_fails_after_2026 == [b"parade/02/y/2026"]
        assert not outcome.backend.on_alternate_screen
        assert not outcome.backend.input_hidden

    def test_valid_2027_under_memory_shortage_stops_without_leaking_2026(
        self, capsys: pytest.CaptureFixture[str], memory_fails_after_2026: list[bytes]
    ) -> None:
        keys = keystrokes("02", "2026", CAFE_UNDER_STARS, "24,9,9", "16,31", "16,25,4")

        outcome = _run_read_cli(capsys, keys)

        assert outcome.status == 1
        assert (outcome.stdout, outcome.stderr, outcome.backend.normal_screen) == ("", INSUFFICIENT_MEMORY, "")
        assert outcome.screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            "Phases for epoch 2026: 24,9,9\n"
            f"Phases for epoch 2027: 16,31\n{_impossible(2)}"
            "Phases for epoch 2027: 16,25,4\n"
        )
        combined = outcome.screen + outcome.stdout + outcome.stderr + outcome.backend.normal_screen
        assert "Observation results" not in combined
        assert "cat" not in combined
        assert "Epoch 2026    " not in combined
        assert "Traceback" not in combined
        assert CAFE_UNDER_STARS not in combined
        assert memory_fails_after_2026 == [b"parade/02/y/2026", b"parade/02/y/2027"]
        assert not outcome.backend.on_alternate_screen
        assert not outcome.backend.input_hidden

    def test_invalid_lines_receive_corrections_before_shortage_from_start(
        self, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        salts: list[bytes] = []

        def refuse(**kwargs: object) -> bytes:
            salt = kwargs["salt"]
            assert isinstance(salt, bytes)
            salts.append(salt)
            raise HashingError("Memory allocation error")

        monkeypatch.setattr(model02, "hash_secret_raw", refuse)
        keys = keystrokes(
            "02",
            "2026",
            CAFE_UNDER_STARS,
            "5,9,9",
            "16,31",
            "24,,9",
            "1,2,3,4,6,7,8,9,10,11,13,14,15",
            "24,9,9",
        )

        outcome = _run_read_cli(capsys, keys)

        assert outcome.status == 1
        assert outcome.screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            f"Phases for epoch 2026: 5,9,9\n{_silent(1)}"
            f"Phases for epoch 2026: 16,31\n{_impossible(2)}"
            f"Phases for epoch 2026: 24,,9\n{_empty(2)}"
            f"Phases for epoch 2026: 1,2,3,4,6,7,8,9,10,11,13,14,15\n{EXCESS_POSITIONS}"
            "Phases for epoch 2026: 24,9,9\n"
        )
        assert (outcome.stdout, outcome.stderr, outcome.backend.normal_screen) == ("", INSUFFICIENT_MEMORY, "")
        assert "Observation results" not in outcome.screen
        assert "Traceback" not in outcome.screen + outcome.stderr
        assert salts == [b"parade/02/y/2026"]
        assert not outcome.backend.on_alternate_screen
        assert not outcome.backend.input_hidden


@linux_only
class TestConstrainedMemoryAtTheTerminal:
    def test_invalid_lines_get_corrections_then_valid_line_stops_under_1gib(
        self, workspace: Path, parade: list[str]
    ) -> None:
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        invalid_entries = [
            ("Phases for epoch 2026: ", "5,9,9"),
            ("Phases for epoch 2026: ", "16,31"),
            ("Phases for epoch 2026: ", "24,,9"),
            ("Phases for epoch 2026: ", "1,2,3,4,6,7,8,9,10,11,13,14,15"),
        ]
        setup_entries = [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CAFE_UNDER_STARS),
        ]

        with TerminalSession(
            [*parade, "read"], terminal, cwd=workspace, env=_environment(workspace), address_space=ONE_GIB
        ) as session:
            _type_entries(session, [*setup_entries, *invalid_entries, ("Phases for epoch 2026: ", "24,9,9")])
            status = session.wait()
            lflag = session.input_settings()[3]

        assert status == 1
        assert terminal.alternate_screen == (
            "Orbital model: 02\n"
            "Epoch: 2026\n"
            "Gravitational constant: \n"
            f"Phases for epoch 2026: 5,9,9\n{_silent(1)}"
            f"Phases for epoch 2026: 16,31\n{_impossible(2)}"
            f"Phases for epoch 2026: 24,,9\n{_empty(2)}"
            f"Phases for epoch 2026: 1,2,3,4,6,7,8,9,10,11,13,14,15\n{EXCESS_POSITIONS}"
            "Phases for epoch 2026: 24,9,9\n"
        )
        assert terminal.normal_screen == SHELL + INSUFFICIENT_MEMORY
        assert terminal.alternate_screen_requests == _rechecked(terminal.alternate_screen_requests)
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON
        combined = terminal.alternate_screen + terminal.normal_screen
        assert "Observation results" not in combined
        assert "cat" not in combined
        assert "Traceback" not in combined
        assert CAFE_UNDER_STARS not in combined
        assert list(workspace.rglob("*")) == []
