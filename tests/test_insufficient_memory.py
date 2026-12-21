"""Stopping, without a reading, on a computer short of the memory orbital model 02 requires.

The epoch calculation always asks for the fixed 2 GiB profile. When the
memory or the threads for its four lanes cannot be had, the observation
stops with a short English report on standard error and a nonzero status,
and the terminal is restored. No smaller profile or other model is tried,
so a shortage can never change a reading. Entries that need no epoch
calculation are corrected as usual on the same computer.

The in-process sessions replace the Argon2id calculation with one that
records its request and fails as argon2 does without memory. The
pseudo-terminal sessions run the installed command and the module with
their address space capped at 1 GiB, so the real calculation fails.
"""

from __future__ import annotations

import select
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest
from argon2.exceptions import HashingError
from argon2.low_level import Type

from parade import model02
from parade.cli import main
from parade.terminal import PosixTerminalBackend
from tests.fake_terminal import FakeTerminalBackend, keystrokes
from tests.test_cli import ENTRY_POINTS, EPOCH_REMINDER
from tests.test_model02 import CAFE_UNDER_STARS as CAFE_UNDER_STARS_UTF8
from tests.test_observatory import CAFE_UNDER_STARS
from tests.test_session import BODY_CORRECTION, CONSTELLATION_CORRECTION

if sys.platform != "win32":
    from tests.pty_harness import TerminalDevice, TerminalSession, VirtualTerminal, assert_protected_requests, termios
    from tests.test_interpret_cli import SHELL, _environment, _files, _type_entries

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX pseudo-terminal")
linux_only = pytest.mark.skipif(sys.platform != "linux", reason="needs an enforced address-space limit")

INSUFFICIENT_MEMORY = "Insufficient memory for orbital model 02 (requires 2 GiB).\n"
OBSERVATION_CANCELLED = "Observation cancelled.\n"
RESTORED = ["enter", "hide", "restore", "leave"]
TYPEAHEAD = "fictional-typeahead-42"
# Enough for Python and the observatory, half of what the epoch calculation needs.
ONE_GIB = 1 << 30


_MONTHS = (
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
)


def _impossible(cycle: int) -> str:
    return f"Cycle {cycle} ({_MONTHS[cycle - 1]}) has no such day. Check the date on the ephemeris.\n"


def _silent(cycle: int) -> str:
    return f"Cycle {cycle} ({_MONTHS[cycle - 1]}) has a silent phase that represents no celestial body.\n"


def _model_02_profile(salt: bytes) -> dict[str, object]:
    """The only request for the reference constant: RFC 9106's first recommended profile, as model 02 fixes it."""
    return {
        "secret": CAFE_UNDER_STARS_UTF8,
        "salt": salt,
        "time_cost": 1,
        "memory_cost": 2_097_152,
        "parallelism": 4,
        "hash_len": 32,
        "type": Type.ID,
        "version": 0x13,
    }


MODEL_02_2026 = _model_02_profile(b"parade/02/y/2026")

# How argon2 fails without enough memory: the 2 GiB reservation fails, the
# lanes' threads cannot start once it succeeds, or Python itself runs out.
SHORTAGES: dict[str, Callable[[], BaseException]] = {
    "memory-allocation-error": lambda: HashingError("Memory allocation error"),
    "threading-failure": lambda: HashingError("Threading failure"),
    "python-memory-error": MemoryError,
}


@pytest.fixture(params=list(SHORTAGES))
def calculations(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    """Record each Argon2id request and fail it as a computer short of memory would."""
    requests: list[dict[str, object]] = []
    shortage = SHORTAGES[request.param]

    def refuse(**kwargs: object) -> bytes:
        requests.append(kwargs)
        raise shortage()

    monkeypatch.setattr(model02, "hash_secret_raw", refuse)
    return requests


@dataclass(frozen=True)
class Observation:
    """Entries for one command, the corrections they draw and a valid entry that needs the epoch calculation."""

    entries: list[str]
    corrected: str
    accepted: str
    shown: str


OBSERVATIONS = {
    "interpret": Observation(
        entries=["02", "2026", "1", CAFE_UNDER_STARS, "5", "32"],
        corrected=(
            "Orbital model: 02\nEpoch: 2026\nCycle: 1\nGravitational constant: \n"
            f"Phase: 5\n{_silent(1)}"
            f"Phase: 32\n{_impossible(1)}"
            "Phase: "
        ),
        accepted="24",
        shown="24\n",
    ),
    "read": Observation(
        entries=["02", "2026", CAFE_UNDER_STARS, "24,31,9", "5,9,9"],
        corrected=(
            "Orbital model: 02\nEpoch: 2026\nGravitational constant: \n"
            f"Phases for epoch 2026: 24,31,9\n{_impossible(2)}"
            f"Phases for epoch 2026: 5,9,9\n{_silent(1)}"
            "Phases for epoch 2026: "
        ),
        accepted="24,9,9",
        shown="24,9,9\n",
    ),
    "observe": Observation(
        entries=["02", "2026", "1", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "1"],
        corrected=(
            EPOCH_REMINDER + "Orbital model: 02\nEpoch: 2026\nCycle: 1\n"
            "Gravitational constant: \nConfirm gravitational constant: \n"
            f"Celestial body: \n{BODY_CORRECTION}"
            "Celestial body: "
        ),
        accepted="c",
        shown="\n",
    ),
    "chart": Observation(
        entries=["02", "2026", CAFE_UNDER_STARS, CAFE_UNDER_STARS, "Cat", "cat" * 5],
        corrected=(
            EPOCH_REMINDER + "Orbital model: 02\nEpoch: 2026\n"
            "Gravitational constant: \nConfirm gravitational constant: \n"
            f"Constellation for epoch 2026: \n{CONSTELLATION_CORRECTION}"
            f"Constellation for epoch 2026: \n{CONSTELLATION_CORRECTION}"
            "Constellation for epoch 2026: "
        ),
        accepted="cat",
        shown="\n",
    ),
}


@dataclass(frozen=True)
class Session:
    status: int
    screen: str
    stdout: str
    stderr: str
    backend: FakeTerminalBackend


def _session(capsys: pytest.CaptureFixture[str], command: str, keys: list[str]) -> Session:
    backend = FakeTerminalBackend(keys=keys)

    status = main([command], terminal=lambda: backend)

    captured = capsys.readouterr()
    return Session(status, backend.screen, captured.out, captured.err, backend)


class TestValidObservation:
    @pytest.mark.parametrize("command", list(OBSERVATIONS))
    def test_stops_with_only_a_memory_report(self, capsys, calculations, command):
        observation = OBSERVATIONS[command]
        keys = keystrokes(*observation.entries, observation.accepted, observation.accepted)

        session = _session(capsys, command, keys)

        assert session.status == 1
        assert session.screen == observation.corrected + observation.shown
        assert (session.stdout, session.stderr) == ("", INSUFFICIENT_MEMORY)
        assert session.backend.normal_screen == ""
        assert session.backend.requests == RESTORED

    @pytest.mark.parametrize("command", list(OBSERVATIONS))
    def test_asks_once_for_the_fixed_2_gib_profile(self, capsys, calculations, command):
        observation = OBSERVATIONS[command]

        _session(capsys, command, keystrokes(*observation.entries, observation.accepted))

        assert calculations == [MODEL_02_2026]

    @pytest.mark.parametrize("command", list(OBSERVATIONS))
    def test_asks_for_nothing_more_after_the_report(self, capsys, calculations, command):
        observation = OBSERVATIONS[command]

        session = _session(
            capsys, command, keystrokes(*observation.entries, observation.accepted, observation.accepted)
        )

        assert list(session.backend.keys) == keystrokes(observation.accepted)


class TestCorrectableEntry:
    @pytest.mark.parametrize("command", list(OBSERVATIONS))
    def test_is_corrected_without_the_epoch_calculation(self, capsys, calculations, command):
        observation = OBSERVATIONS[command]

        session = _session(capsys, command, keystrokes(*observation.entries))

        assert session.status == 130
        assert session.screen == observation.corrected
        assert (session.stdout, session.stderr) == ("", OBSERVATION_CANCELLED)
        assert calculations == []

    @pytest.mark.parametrize(
        ("epoch", "cycle", "rejected", "correction", "accepted"),
        [
            pytest.param("2026", "2", "31", _impossible(2), "9", id="february-31"),
            pytest.param("2026", "1", "32", _impossible(1), "24", id="january-32"),
            pytest.param("1900", "2", "29", _impossible(2), "1", id="february-29-1900"),
            pytest.param("2026", "1", "5", _silent(1), "24", id="silent-january-5-2026"),
            pytest.param("1900", "2", "25", _silent(2), "1", id="silent-february-25-1900"),
        ],
    )
    def test_interpreted_phase_is_corrected_before_the_memory_report(
        self, capsys, calculations, epoch, cycle, rejected, correction, accepted
    ):
        keys = keystrokes("02", epoch, cycle, CAFE_UNDER_STARS, rejected, accepted)

        session = _session(capsys, "interpret", keys)

        assert session.status == 1
        assert session.screen == (
            f"Orbital model: 02\nEpoch: {epoch}\nCycle: {cycle}\nGravitational constant: \n"
            f"Phase: {rejected}\n{correction}Phase: {accepted}\n"
        )
        assert session.stderr == INSUFFICIENT_MEMORY
        assert calculations == [_model_02_profile(f"parade/02/y/{epoch}".encode())]


@pytest.fixture(params=list(ENTRY_POINTS))
def parade(request: pytest.FixtureRequest) -> list[str]:
    return ENTRY_POINTS[request.param]()


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    """An empty home, temporary and XDG directory, so any file the observatory writes shows up."""
    home = tmp_path / "observer"
    home.mkdir()
    return home


@linux_only
class TestComputerShortOfMemory:
    def test_corrects_entries_then_stops_a_valid_interpretation(self, parade, workspace):
        observation = OBSERVATIONS["interpret"]
        prompts = ["Orbital model: ", "Epoch: ", "Cycle: ", "Gravitational constant: ", "Phase: ", "Phase: "]
        entries = [*zip(prompts, observation.entries, strict=True), ("Phase: ", observation.accepted)]
        terminal = VirtualTerminal("supported", normal_screen=SHELL)

        with TerminalSession(
            [*parade, "interpret"], terminal, cwd=workspace, env=_environment(workspace), address_space=ONE_GIB
        ) as session:
            _type_entries(session, entries)
            status = session.wait()
            lflag = session.input_settings()[3]

        assert status == 1
        assert terminal.alternate_screen == observation.corrected + observation.shown
        assert terminal.normal_screen == SHELL + INSUFFICIENT_MEMORY
        assert_protected_requests(terminal.alternate_screen_requests, min_rechecks=5)
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON
        assert _files(workspace) == []


@posix_only
class TestTypingLeftUnread:
    def test_typing_during_the_failed_calculation_never_reaches_the_next_program(self, capsys, monkeypatch):
        terminal = VirtualTerminal("supported")

        with TerminalDevice(terminal) as device:

            def type_then_refuse(**kwargs: object) -> bytes:
                device.type(f"{TYPEAHEAD}\r")
                select.select([device.fd], [], [], 2.0)  # until the typing waits in the terminal
                raise HashingError("Memory allocation error")

            monkeypatch.setattr(model02, "hash_secret_raw", type_then_refuse)
            device.type_when_shown("Orbital model: ", f"02\r2026\r1\r{CAFE_UNDER_STARS}\r24\r")
            status = main(["interpret"], terminal=lambda: PosixTerminalBackend(device.fd, device.fd))
            unread = device.read_input(0.2)
            lflag = termios.tcgetattr(device.fd)[3]

        assert status == 1
        assert capsys.readouterr() == ("", INSUFFICIENT_MEMORY)
        assert unread == b""
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON
        assert terminal.normal_screen == ""
