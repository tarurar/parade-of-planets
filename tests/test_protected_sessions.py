"""Complete observations in a real pseudo-terminal, through the installed command and the module.

Sessions that reach their results run the full orbital model 02 calculation, once per session.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from tests.pty_harness import (
    TerminalSession,
    VirtualTerminal,
    assert_protected_requests,
    run_in_terminal,
    termios,
)
from tests.test_cli import (
    ALTERNATE_SCREEN_REQUIRED,
    COMMANDS,
    ENTRY_POINTS,
    EPOCH_REMINDER,
    OBSERVATION_CANCELLED,
    OPENING,
)

SHELL = "observer@fictional-observatory:~$ "
CONSTANT = "café under stars"
SENTINEL = "fictional-sentinel-phrase-42"
RESULTS_FOOTER = "\nPress Enter to exit"
ALTERNATE_SCREEN_LOST = "Alternate screen lost during observation. Session stopped.\n"
HIDDEN_INPUT_LOST = "Hidden input lost during observation. Session stopped.\n"

# Places an observer might hope the observatory would find a private entry.
PRIVATE_ENVIRONMENT = {
    name: f"{SENTINEL} {name}"
    for name in (
        "PARADE_CONSTANT",
        "PARADE_GRAVITATIONAL_CONSTANT",
        "GRAVITATIONAL_CONSTANT",
        "PARADE_CONSTELLATION",
        "PARADE_BODY",
        "PARADE_PHASES",
        "PARADE_SECRET",
        "PARADE_EPOCH",
        "PARADE_CYCLE",
        "PARADE_MODEL",
    )
}
PRIVATE_FILES = {
    ".parade": f"constant={SENTINEL}\n",
    ".env": f"PARADE_CONSTANT={SENTINEL}\n",
    "constant.txt": f"{SENTINEL}\n",
    ".config/parade/constant": f"{SENTINEL}\n",
}

Entries = list[tuple[str, str]]

OBSERVATIONS: dict[str, tuple[Entries, str]] = {
    "observe": (
        [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Cycle: ", "1"),
            ("Gravitational constant: ", CONSTANT),
            ("Confirm gravitational constant: ", CONSTANT),
            ("Celestial body: ", "c"),
        ],
        EPOCH_REMINDER + "Orbital model: 02\n"
        "Epoch: 2026\n"
        "Cycle: 1\n"
        "Gravitational constant: \n"
        "Confirm gravitational constant: \n"
        "Celestial body: \n"
        "Observation results\n\n"
        "Epoch 2026    Cycle 1    Phase 24\n" + RESULTS_FOOTER,
    ),
    "interpret": (
        [
            ("Orbital model: ", "2"),
            ("Epoch: ", "2026"),
            ("Cycle: ", "3"),
            ("Gravitational constant: ", CONSTANT),
            ("Phase: ", "9"),
        ],
        "Orbital model: 2\n"
        "Epoch: 2026\n"
        "Cycle: 3\n"
        "Gravitational constant: \n"
        "Phase: 9\n"
        "Observation results\n\n"
        'Epoch 2026    Cycle 3    Phase 9    "t"\n' + RESULTS_FOOTER,
    ),
    "chart": (
        [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CONSTANT),
            ("Confirm gravitational constant: ", CONSTANT),
            ("Constellation for epoch 2026: ", "cat"),
            ("Copy check (enter copied phases, or press Enter to skip): ", ""),
            ("Constellation for epoch 2027: ", ""),
        ],
        EPOCH_REMINDER + "Orbital model: 02\n"
        "Epoch: 2026\n"
        "Gravitational constant: \n"
        "Confirm gravitational constant: \n"
        "Constellation for epoch 2026: \n"
        "Epoch 2026    Orbital model 02\n"
        "January     24\n"
        "February     9\n"
        "March        9\n"
        "Copy check (enter copied phases, or press Enter to skip): \n"
        "Constellation for epoch 2027: \n",
    ),
    "read": (
        [
            ("Orbital model: ", "02"),
            ("Epoch: ", "2026"),
            ("Gravitational constant: ", CONSTANT),
            ("Phases for epoch 2026: ", "24,9,9"),
            ("Phases for epoch 2027: ", ""),
        ],
        "Orbital model: 02\n"
        "Epoch: 2026\n"
        "Gravitational constant: \n"
        'Phases for epoch 2026: 24,9,9\nPhases for epoch 2027: \nObservation results\n\nEpoch 2026    "cat"\n'
        + RESULTS_FOOTER,
    ),
}


@dataclass(frozen=True)
class Observation:
    status: int
    terminal: VirtualTerminal
    input_settings: list[object]


def _shows(prompt: str) -> Callable[[VirtualTerminal], bool]:
    return lambda shown: shown.alternate_screen.endswith(prompt)


def _environment(workspace: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    return {
        **os.environ,
        "HOME": str(workspace),
        "USERPROFILE": str(workspace),
        "TMPDIR": str(workspace),
        "XDG_CACHE_HOME": str(workspace),
        "XDG_CONFIG_HOME": str(workspace / ".config"),
        "XDG_STATE_HOME": str(workspace),
        "XDG_DATA_HOME": str(workspace),
        **(extra or {}),
    }


def _workspace(tmp_path: Path, files: dict[str, str] | None = None) -> Path:
    workspace = tmp_path / "observer"
    workspace.mkdir()
    for name, content in (files or {}).items():
        (workspace / name).parent.mkdir(parents=True, exist_ok=True)
        (workspace / name).write_text(content)
    return workspace


def _files(workspace: Path) -> dict[str, bytes]:
    return {str(path.relative_to(workspace)): path.read_bytes() for path in workspace.rglob("*") if path.is_file()}


def _observe(
    argv: list[str], entries: Entries, workspace: Path, env: dict[str, str], *, dismiss: bool = True
) -> Observation:
    """Type each entry once its prompt appears, then dismiss the results with a separate Enter when shown."""
    terminal = VirtualTerminal("supported", normal_screen=SHELL)
    with TerminalSession(argv, terminal, cwd=workspace, env=env) as session:
        for prompt, entry in entries:
            session.wait_for(_shows(prompt))
            session.type(f"{entry}\r")
        if dismiss:
            session.wait_for(_shows(RESULTS_FOOTER))
            session.type("\r")
        status = session.wait()
        settings = session.input_settings()
    return Observation(status, terminal, settings)


@pytest.fixture(params=list(ENTRY_POINTS))
def parade(request: pytest.FixtureRequest) -> list[str]:
    return ENTRY_POINTS[request.param]()


class TestCompleteObservation:
    def test_entries_typed_ahead_all_arrive(self, tmp_path):
        entries, transcript = OBSERVATIONS["interpret"]
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        workspace = _workspace(tmp_path)

        with TerminalSession(_module_parade("interpret"), terminal, cwd=workspace) as session:
            session.wait_for(_shows("Orbital model: "))
            session.type("".join(f"{entry}\r" for _, entry in entries))
            session.wait_for(_shows(RESULTS_FOOTER))
            session.type("\r")
            status = session.wait()

        assert status == 0
        assert terminal.alternate_screen == transcript
        assert terminal.normal_screen == SHELL

    @pytest.mark.parametrize("command", COMMANDS)
    def test_result_appears_only_on_the_alternate_screen(self, tmp_path, parade, command):
        entries, transcript = OBSERVATIONS[command]
        workspace = _workspace(tmp_path)

        observation = _observe(
            [*parade, command], entries, workspace, _environment(workspace), dismiss=RESULTS_FOOTER in transcript
        )

        assert observation.status == 0
        assert observation.terminal.alternate_screen == transcript
        assert observation.terminal.erasures == ([] if command == "chart" else [True])
        assert observation.terminal.normal_screen == SHELL
        assert_protected_requests(observation.terminal.alternate_screen_requests, min_rechecks=6)
        assert not observation.terminal.on_alternate_screen
        assert _files(workspace) == {}

    def test_terminal_input_settings_are_restored(self, tmp_path, parade):
        entries, _ = OBSERVATIONS["interpret"]
        workspace = _workspace(tmp_path)

        observation = _observe([*parade, "interpret"], entries, workspace, _environment(workspace))

        lflag = observation.input_settings[3]
        assert isinstance(lflag, int)
        assert lflag & termios.ECHO
        assert lflag & termios.ICANON

    def test_environment_and_files_supply_no_private_entry(self, tmp_path, parade):
        entries, transcript = OBSERVATIONS["interpret"]
        workspace = _workspace(tmp_path, PRIVATE_FILES)
        planted = _files(workspace)

        observation = _observe([*parade, "interpret"], entries, workspace, _environment(workspace, PRIVATE_ENVIRONMENT))

        assert observation.status == 0
        assert observation.terminal.alternate_screen == transcript
        assert observation.terminal.normal_screen == SHELL
        assert _files(workspace) == planted


class TestCancelledObservation:
    @pytest.mark.parametrize("command", ["chart", "read"])
    def test_cancelling_during_the_constant_leaves_no_trace(self, tmp_path, parade, command):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        workspace = _workspace(tmp_path)

        with TerminalSession([*parade, command], terminal, cwd=workspace, env=_environment(workspace)) as session:
            for prompt, entry in [("Orbital model: ", "02"), ("Epoch: ", "2026")]:
                session.wait_for(_shows(prompt))
                session.type(f"{entry}\r")
            session.wait_for(_shows("Gravitational constant: "))
            session.type("café under")
            session.type("\x03")
            status = session.wait()

        assert status == 130
        assert (
            terminal.alternate_screen == OPENING[command] + "Orbital model: 02\nEpoch: 2026\nGravitational constant: "
        )
        assert terminal.normal_screen == SHELL + OBSERVATION_CANCELLED
        assert _files(workspace) == {}


def _module_parade(command: str) -> list[str]:
    return [*ENTRY_POINTS["module"](), command]


def _turn_echo_on(session: TerminalSession) -> None:
    """Turn echo back on from outside the observatory, as ``stty echo`` in another shell would."""
    settings = session.input_settings()
    settings[3] |= termios.ECHO
    session.change_input_settings(settings)


def _drop_alternate_screen(session: TerminalSession) -> None:
    session.terminal.lose_alternate_screen()


LOSSES = [
    pytest.param(_drop_alternate_screen, ALTERNATE_SCREEN_LOST, id="alternate-screen"),
    pytest.param(_turn_echo_on, HIDDEN_INPUT_LOST, id="hidden-input"),
]


class TestLostProtection:
    @pytest.mark.parametrize(("lose", "message"), LOSSES)
    @pytest.mark.parametrize("command", ["chart", "read"])
    def test_loss_during_an_entry_stops_without_a_trace(self, tmp_path, parade, command, lose, message):
        *earlier, (prompt, entry) = OBSERVATIONS[command][0]
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        workspace = _workspace(tmp_path)

        with TerminalSession([*parade, command], terminal, cwd=workspace, env=_environment(workspace)) as session:
            for shown, typed in earlier:
                session.wait_for(_shows(shown))
                session.type(f"{typed}\r")
            session.wait_for(_shows(prompt))
            lose(session)
            session.type(f"{entry}\r")
            status = session.wait()
            settings = session.input_settings()

        assert status == 1
        assert terminal.normal_screen == SHELL + message
        assert not terminal.on_alternate_screen
        assert settings[3] & termios.ECHO
        assert settings[3] & termios.ICANON
        assert _files(workspace) == {}

    @pytest.mark.parametrize(("lose", "message"), LOSSES)
    def test_loss_while_viewing_the_reading_stops_without_repeating_it(self, tmp_path, lose, message):
        entries, transcript = OBSERVATIONS["read"]
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        workspace = _workspace(tmp_path)

        with TerminalSession(_module_parade("read"), terminal, cwd=workspace, env=_environment(workspace)) as session:
            for prompt, entry in entries:
                session.wait_for(_shows(prompt))
                session.type(f"{entry}\r")
            session.wait_for(_shows(RESULTS_FOOTER))
            lose(session)
            session.type("\r")
            status = session.wait()

        assert status == 1
        assert terminal.alternate_screen.startswith(transcript)
        assert terminal.normal_screen == SHELL + message
        assert not terminal.on_alternate_screen
        assert _files(workspace) == {}


OBSOLETE_OPTIONS = [
    "--constant",
    "-g",
    "--constellation",
    "-n",
    "--body",
    "-b",
    "--phase",
    "-p",
    "--phases",
    "--epoch",
    "-y",
    "--cycle",
    "-c",
    "--format",
    "-f",
    "--file",
    "--constant-file",
]
OBSOLETE_SWITCHES = ["--ephemeris", "-e", "--no-color"]


def _obsolete_invocations() -> list[tuple[list[str], list[str]]]:
    invocations: list[list[str]] = []
    for index, option in enumerate(OBSOLETE_OPTIONS):
        command = COMMANDS[index % len(COMMANDS)]
        attached = f"{option}={SENTINEL}" if option.startswith("--") else f"{option}{SENTINEL}"
        invocations += [[command, option, SENTINEL], [command, attached], [option, SENTINEL]]
    invocations += [[COMMANDS[index % len(COMMANDS)], switch] for index, switch in enumerate(OBSOLETE_SWITCHES)]
    invocations += [["chart", f"@{SENTINEL}.txt"], ["read", "--", SENTINEL]]
    return [(arguments, [arg for arg in arguments if arg not in COMMANDS]) for arguments in invocations]


class TestRejectedInvocation:
    @pytest.mark.parametrize(
        ("arguments", "rejected"),
        _obsolete_invocations(),
        ids=lambda value: " ".join(value),
    )
    def test_obsolete_option_is_refused_without_repeating_it(self, tmp_path, parade, arguments, rejected):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        workspace = _workspace(tmp_path)

        status = run_in_terminal([*parade, *arguments], terminal, cwd=workspace, env=_environment(workspace))

        message = terminal.normal_screen.removeprefix(SHELL)
        assert status != 0
        assert terminal.alternate_screen_requests == []
        assert message.count("\n") == 1
        assert "Traceback" not in message
        for argument in rejected:
            assert argument not in message
        assert SENTINEL not in message
        assert _files(workspace) == {}

    @pytest.mark.parametrize("command", COMMANDS)
    def test_entries_in_a_redirected_file_stay_unread(self, tmp_path, parade, command):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        workspace = _workspace(tmp_path)
        entries = tmp_path / "entries.txt"
        entries.write_text(f"02\n2026\n1\n{CONSTANT}\nc\n")

        with entries.open("rb") as stdin:
            status = run_in_terminal(
                [*parade, command], terminal, cwd=workspace, env=_environment(workspace), stdin=stdin
            )
            offset = os.lseek(stdin.fileno(), 0, os.SEEK_CUR)

        assert status != 0
        assert offset == 0
        assert terminal.normal_screen == SHELL + ALTERNATE_SCREEN_REQUIRED
        assert terminal.alternate_screen_requests == []
        assert _files(workspace) == {}

    @pytest.mark.parametrize("command", COMMANDS)
    def test_redirected_input_with_private_environment_is_refused(self, tmp_path, parade, command):
        terminal = VirtualTerminal("supported", normal_screen=SHELL)
        workspace = _workspace(tmp_path)

        status = run_in_terminal(
            [*parade, command],
            terminal,
            cwd=workspace,
            env=_environment(workspace, PRIVATE_ENVIRONMENT),
            stdin=f"02\n2026\n1\n{CONSTANT}\nc\n".encode(),
        )

        assert status != 0
        assert terminal.normal_screen == SHELL + ALTERNATE_SCREEN_REQUIRED
        assert terminal.alternate_screen_requests == []
        assert _files(workspace) == {}
