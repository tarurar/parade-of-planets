"""Launching the observatory through the installed command and the module."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path

import pytest

from parade.cli import main
from tests.fake_terminal import FakeTerminalBackend

SENTINEL = "fictional-sentinel-phrase-42"
ALTERNATE_SCREEN_REQUIRED = "Alternate screen required. Run this command in a terminal that supports it.\n"
HIDDEN_INPUT_REQUIRED = "Hidden input required. Run this command in a terminal that can hide input.\n"
OBSERVATION_CANCELLED = "Observation cancelled.\n"
FIRST_PROMPT = "Orbital model: "
EPOCH_REMINDER = "Use a different epoch for each new constellation observed with the same gravitational constant.\n"
COMMANDS = ["observe", "interpret", "chart", "read"]
# What each observation command shows before its first prompt: new observations open with the reminder.
OPENING = {"observe": EPOCH_REMINDER, "interpret": "", "chart": EPOCH_REMINDER, "read": ""}
HELP_FLAGS = ["-h", "--help"]

HELP_INVOCATIONS = [[flag] for flag in HELP_FLAGS] + [[command, flag] for command in COMMANDS for flag in HELP_FLAGS]

FAILED_LAUNCHES = [
    [SENTINEL],
    [SENTINEL, "--help"],
    ["--help", SENTINEL],
    ["--constant", SENTINEL],
    ["-g", SENTINEL],
    ["--constellation", SENTINEL],
    [f"--secret={SENTINEL}"],
    [f"--unknown-flag={SENTINEL}"],
    ["observe", "--constant", SENTINEL],
    ["observe", "-g", SENTINEL],
    ["observe", "--body", SENTINEL],
    ["interpret", f"--unknown-flag={SENTINEL}"],
    ["interpret", "--phase", SENTINEL],
    ["chart", "--constellation", SENTINEL],
    ["chart", "-n", SENTINEL],
    ["chart", "-h", SENTINEL],
    ["read", "-g", SENTINEL],
    ["read", "--phases", SENTINEL],
    ["read", "--constant", SENTINEL, "--help"],
    ["observe", SENTINEL],
    ["observe", "chart"],
]


@dataclass(frozen=True)
class Launch:
    returncode: int
    stdout: str
    stderr: str
    written: bytes


def _installed_parade() -> list[str]:
    script = shutil.which("parade", path=sysconfig.get_path("scripts"))
    if script is None:
        pytest.fail("The installed parade command is missing. Install the package before testing.")
    return [script]


def _module_parade() -> list[str]:
    return [sys.executable, "-m", "parade"]


ENTRY_POINTS = {"installed": _installed_parade, "module": _module_parade}


def _written_files(directory: Path) -> bytes:
    return b"".join(path.read_bytes() for path in sorted(directory.rglob("*")) if path.is_file())


def _launch(entry_point: str, arguments: list[str], workspace: Path, stdin: str | None = None) -> Launch:
    workspace.mkdir(parents=True, exist_ok=True)
    environment = {
        **os.environ,
        "HOME": str(workspace),
        "USERPROFILE": str(workspace),
        "TMPDIR": str(workspace),
        "XDG_CACHE_HOME": str(workspace),
        "XDG_STATE_HOME": str(workspace),
        "XDG_DATA_HOME": str(workspace),
    }
    completed = subprocess.run(
        [*ENTRY_POINTS[entry_point](), *arguments],
        cwd=workspace,
        env=environment,
        input=stdin,
        stdin=None if stdin is not None else subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    return Launch(completed.returncode, completed.stdout, completed.stderr, _written_files(workspace))


@pytest.fixture(params=list(ENTRY_POINTS))
def entry_point(request: pytest.FixtureRequest) -> str:
    return str(request.param)


def _rejected_tokens(arguments: list[str]) -> list[str]:
    accepted = {*COMMANDS, *HELP_FLAGS}
    return [token for token in arguments if token not in accepted]


class TestHelp:
    @pytest.mark.parametrize("flag", HELP_FLAGS)
    def test_overview_lists_every_observation_command(self, entry_point, tmp_path, flag):
        launch = _launch(entry_point, [flag], tmp_path)

        assert launch.returncode == 0
        assert launch.stderr == ""
        assert launch.stdout.startswith("usage: parade <command>\n")
        for command in COMMANDS:
            assert re.search(rf"^  {command} ", launch.stdout, re.MULTILINE)

    @pytest.mark.parametrize("command", COMMANDS)
    @pytest.mark.parametrize("flag", HELP_FLAGS)
    def test_command_help_names_its_command(self, entry_point, tmp_path, command, flag):
        launch = _launch(entry_point, [command, flag], tmp_path)

        assert launch.returncode == 0
        assert launch.stderr == ""
        assert launch.stdout.startswith(f"usage: parade {command}\n")

    @pytest.mark.parametrize("arguments", HELP_INVOCATIONS)
    def test_help_uses_observatory_vocabulary(self, entry_point, tmp_path, arguments):
        launch = _launch(entry_point, arguments, tmp_path)

        text = " ".join(launch.stdout.lower().split())
        for term in ("orbital model", "epoch", "gravitational constant", "protected terminal session"):
            assert term in text

    @pytest.mark.parametrize("arguments", HELP_INVOCATIONS)
    def test_help_offers_no_option_for_private_entries(self, entry_point, tmp_path, arguments):
        launch = _launch(entry_point, arguments, tmp_path)

        options = set(re.findall(r"(?<![\w-])--?[a-z][\w-]*", launch.stdout))
        assert options == {"-h", "--help"}


class TestFailedLaunch:
    @pytest.mark.parametrize("arguments", [[], *FAILED_LAUNCHES])
    def test_explains_briefly_on_standard_error(self, entry_point, tmp_path, arguments):
        launch = _launch(entry_point, arguments, tmp_path)

        assert launch.returncode != 0
        assert launch.stdout == ""
        assert launch.stderr.endswith("\n")
        assert launch.stderr.count("\n") == 1
        assert 0 < len(launch.stderr) <= 160
        assert "Traceback" not in launch.stderr

    @pytest.mark.parametrize("arguments", FAILED_LAUNCHES)
    def test_never_repeats_a_rejected_argument(self, entry_point, tmp_path, arguments):
        launch = _launch(entry_point, arguments, tmp_path)

        for token in _rejected_tokens(arguments):
            assert token not in launch.stdout
            assert token not in launch.stderr
        assert SENTINEL not in launch.stdout + launch.stderr
        assert SENTINEL.encode() not in launch.written

    @pytest.mark.parametrize("command", COMMANDS)
    def test_observation_ignores_redirected_input(self, entry_point, tmp_path, command):
        launch = _launch(entry_point, [command], tmp_path, stdin=f"{SENTINEL}\n")

        assert launch.returncode != 0
        assert launch.stdout == ""
        assert launch.stderr.count("\n") == 1
        assert SENTINEL not in launch.stderr
        assert SENTINEL.encode() not in launch.written


class TestEntryPointsAgree:
    @pytest.mark.parametrize("arguments", [[], *HELP_INVOCATIONS, *FAILED_LAUNCHES, *[[c] for c in COMMANDS]])
    def test_installed_command_and_module_behave_alike(self, tmp_path, arguments):
        installed = _launch("installed", arguments, tmp_path / "installed")
        module = _launch("module", arguments, tmp_path / "module")

        assert (installed.returncode, installed.stdout, installed.stderr) == (
            module.returncode,
            module.stdout,
            module.stderr,
        )


class TestTerminalProtections:
    @pytest.mark.parametrize("command", COMMANDS)
    def test_unconfirmed_alternate_screen_stops_before_the_observation(self, capsys, command):
        backend = FakeTerminalBackend(confirms=False)

        status = main([command], terminal=lambda: backend)

        captured = capsys.readouterr()
        assert status != 0
        assert captured.out == ""
        assert captured.err == ALTERNATE_SCREEN_REQUIRED
        assert not backend.on_alternate_screen

    @pytest.mark.parametrize("command", COMMANDS)
    def test_observation_prompts_on_the_confirmed_alternate_screen(self, capsys, command):
        backend = FakeTerminalBackend(confirms=True)

        status = main([command], terminal=lambda: backend)

        captured = capsys.readouterr()
        assert status == 130
        assert backend.screen == OPENING[command] + FIRST_PROMPT
        assert captured.out == ""
        assert captured.err == OBSERVATION_CANCELLED
        assert not backend.on_alternate_screen
        assert not backend.input_hidden

    @pytest.mark.parametrize("command", COMMANDS)
    def test_unavailable_hidden_input_stops_before_the_observation(self, capsys, command):
        backend = FakeTerminalBackend(hides_input=False)

        status = main([command], terminal=lambda: backend)

        captured = capsys.readouterr()
        assert status != 0
        assert captured.out == ""
        assert captured.err == HIDDEN_INPUT_REQUIRED
        assert not backend.on_alternate_screen

    @pytest.mark.parametrize("command", COMMANDS)
    def test_missing_protections_report_the_alternate_screen(self, capsys, command):
        backend = FakeTerminalBackend(confirms=False, hides_input=False)

        status = main([command], terminal=lambda: backend)

        assert status != 0
        assert capsys.readouterr().err == ALTERNATE_SCREEN_REQUIRED

    @pytest.mark.parametrize("arguments", [[], *HELP_INVOCATIONS, *FAILED_LAUNCHES])
    def test_help_and_failed_launches_leave_the_terminal_alone(self, capsys, arguments):
        backend = FakeTerminalBackend()

        main(arguments, terminal=lambda: backend)

        assert backend.requests == []


class _FailingStream:
    def __init__(self, error: BaseException) -> None:
        self._error = error

    def write(self, text: str) -> int:
        raise self._error

    def flush(self) -> None:
        pass


class TestUnexpectedFailure:
    def test_reports_failure_without_exception_details(self, capsys, monkeypatch):
        monkeypatch.setattr(sys, "stdout", _FailingStream(RuntimeError(SENTINEL)))

        status = main(["--help"])

        stderr = capsys.readouterr().err
        assert status != 0
        assert stderr.count("\n") == 1
        assert SENTINEL not in stderr
        assert "RuntimeError" not in stderr
        assert "Traceback" not in stderr

    def test_reports_cancellation_without_traceback(self, capsys, monkeypatch):
        monkeypatch.setattr(sys, "stdout", _FailingStream(KeyboardInterrupt()))

        status = main(["--help"])

        stderr = capsys.readouterr().err
        assert status != 0
        assert stderr.count("\n") == 1
        assert "Traceback" not in stderr
        assert "KeyboardInterrupt" not in stderr

    def test_reads_the_process_arguments_by_default(self, capsys, monkeypatch):
        monkeypatch.setattr(sys, "argv", ["parade", "--constant", SENTINEL])

        status = main()

        captured = capsys.readouterr()
        assert status != 0
        assert SENTINEL not in captured.out + captured.err
