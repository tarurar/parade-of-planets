"""Strict runner and matrix verifier for Orbital model 02 release checks.

Run directly on a host OS to execute ``pytest -m release -v --no-cov -W error``
and fail if zero release tests run or any test is skipped, failed or errored:

    python -m tests.release_gate
    python -m tests.release_gate --summary release-summary-linux.json

In CI, after all three OS matrix jobs upload their summary JSON files:

    python -m tests.release_gate --verify-matrix release-summaries --needs-result success
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pytest

REQUIRED_PLATFORMS: tuple[str, ...] = ("linux", "darwin", "win32")
_SUMMARY_KEYS = ("platform", "system", "python", "exit_code", "selected", "passed", "skipped", "failed", "errors")


@dataclass(frozen=True)
class ReleaseSummary:
    """Outcome counts for one OS execution of the release compatibility suite."""

    platform: str
    system: str
    python: str
    exit_code: int
    selected: int
    passed: int
    skipped: int
    failed: int
    errors: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ReleaseCollector:
    """Pytest plugin recording selected, passed, skipped, failed and errored release tests."""

    def __init__(self) -> None:
        self.selected = 0
        self.passed = 0
        self.skipped = 0
        self.failed = 0
        self.errors = 0

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        self.selected = len(session.items)

    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.skipped or hasattr(report, "wasxfail"):
            self.skipped += 1
        elif report.failed:
            if report.when == "call":
                self.failed += 1
            else:
                self.errors += 1
        elif report.when == "call" and report.passed:
            self.passed += 1


def evaluate_release_summary(summary: ReleaseSummary) -> list[str]:
    """Return failure reasons for a single OS release summary, or an empty list on pass."""
    reasons: list[str] = []
    prefix = f"{summary.platform} ({summary.system})"
    if summary.exit_code != 0:
        reasons.append(f"{prefix}: pytest exited with exit code {summary.exit_code}.")
    if summary.selected <= 0:
        reasons.append(f"{prefix}: no release tests were selected.")
    if summary.passed <= 0:
        reasons.append(f"{prefix}: no release tests passed.")
    if summary.skipped > 0:
        reasons.append(f"{prefix}: {summary.skipped} release test(s) were skipped or xfailed.")
    if summary.failed > 0:
        reasons.append(f"{prefix}: {summary.failed} release test(s) failed.")
    if summary.errors > 0:
        reasons.append(f"{prefix}: {summary.errors} release setup/teardown error(s) occurred.")
    if summary.selected > 0 and summary.passed != summary.selected:
        reasons.append(f"{prefix}: pass count mismatch (passed {summary.passed}, expected {summary.selected}).")
    return reasons


def evaluate_matrix_summaries(
    summaries: Sequence[ReleaseSummary],
    *,
    required_platforms: tuple[str, ...] = REQUIRED_PLATFORMS,
) -> list[str]:
    """Return failure reasons across the full OS release matrix."""
    reasons: list[str] = []
    seen: list[str] = []
    for summary in summaries:
        if summary.platform in seen:
            reasons.append(f"Duplicate release summary for platform {summary.platform}.")
        seen.append(summary.platform)
        reasons.extend(evaluate_release_summary(summary))
    for required in required_platforms:
        if required not in seen:
            reasons.append(f"Missing release summary for required platform {required}.")
    return reasons


def _default_runner(args: list[str], collector: ReleaseCollector) -> int:
    import pytest

    return int(pytest.main(args, plugins=[collector]))


def run_release_tests(
    summary_path: Path | None = None,
    *,
    pytest_args: Sequence[str] = (),
    runner: Callable[[list[str], ReleaseCollector], int] = _default_runner,
) -> int:
    """Execute ``pytest -m release -v --no-cov -W error`` and enforce zero skips."""
    collector = ReleaseCollector()
    args = ["-m", "release", "-v", "--no-cov", "-W", "error", *pytest_args]
    exit_code = runner(args, collector)
    summary = ReleaseSummary(
        platform=sys.platform,
        system=platform.system(),
        python=platform.python_version(),
        exit_code=exit_code,
        selected=collector.selected,
        passed=collector.passed,
        skipped=collector.skipped,
        failed=collector.failed,
        errors=collector.errors,
    )
    if summary_path is not None:
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(json.dumps(summary.to_dict(), indent=2) + "\n", encoding="utf-8")

    reasons = evaluate_release_summary(summary)
    if reasons:
        print("Release compatibility check FAILED:", file=sys.stderr)
        for reason in reasons:
            print(f"- {reason}", file=sys.stderr)
        return 1

    print(
        f"Host-only check passed for {summary.system} ({summary.platform}), "
        f"Python {summary.python}: {summary.passed}/{summary.selected} passed, 0 skipped. "
        f"Full release verification requires {', '.join(REQUIRED_PLATFORMS[:-1])}, and {REQUIRED_PLATFORMS[-1]}."
    )
    return 0


def _load_summary(path: Path) -> ReleaseSummary:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or any(key not in payload for key in _SUMMARY_KEYS):
        raise ValueError(f"Invalid summary schema in {path.name}.")
    str_fields = {key: payload[key] for key in ("platform", "system", "python")}
    if any(not isinstance(value, str) or not value for value in str_fields.values()):
        raise ValueError(f"Invalid string field in {path.name}.")
    int_fields = {key: payload[key] for key in ("exit_code", "selected", "passed", "skipped", "failed", "errors")}
    if any(type(value) is not int for value in int_fields.values()):
        raise ValueError(f"Invalid integer field in {path.name}.")
    return ReleaseSummary(**str_fields, **int_fields)


def verify_matrix_dir(directory: Path, *, needs_result: str | None = None) -> int:
    """Verify the matrix job result and every required platform's summary JSON."""
    reasons: list[str] = []
    if needs_result is not None and needs_result != "success":
        reasons.append(f"Matrix job did not report success (got {needs_result!r}).")

    if not directory.is_dir():
        reasons.append(f"Release summary directory does not exist: {directory}.")
        return _report_matrix_failure(reasons)

    files = sorted(directory.rglob("*.json"))
    if not files:
        reasons.append(f"No release summary JSON files found in {directory}.")
        return _report_matrix_failure(reasons)

    summaries: list[ReleaseSummary] = []
    for path in files:
        try:
            summaries.append(_load_summary(path))
        except (OSError, ValueError, json.JSONDecodeError) as error:
            reasons.append(f"Invalid release summary {path.name}: {error}")

    reasons.extend(evaluate_matrix_summaries(summaries))
    if reasons:
        return _report_matrix_failure(reasons)

    print(f"All required release platforms passed: {', '.join(REQUIRED_PLATFORMS)}.")
    return 0


def _report_matrix_failure(reasons: Sequence[str]) -> int:
    print("Release matrix gate FAILED:", file=sys.stderr)
    for reason in reasons:
        print(f"- {reason}", file=sys.stderr)
    return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify Orbital model 02 release compatibility checks.")
    parser.add_argument("--summary", type=Path, default=None, help="Write JSON summary for this host OS run.")
    parser.add_argument(
        "--verify-matrix",
        type=Path,
        default=None,
        help="Verify uploaded summary JSON files for all required platforms.",
    )
    parser.add_argument(
        "--needs-result",
        default=None,
        help="GitHub Actions matrix job result (must be 'success' when provided).",
    )
    args = parser.parse_args(argv)
    if args.verify_matrix is not None:
        return verify_matrix_dir(args.verify_matrix, needs_result=args.needs_result)
    return run_release_tests(summary_path=args.summary)


if __name__ == "__main__":
    raise SystemExit(main())
