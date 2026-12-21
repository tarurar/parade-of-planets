"""Strict runner and matrix verifier for Orbital model 02 release checks.

Run directly on a host OS to execute ``pytest -m release -v --no-cov -W error``
and fail if any required release compatibility check is missing, deselected,
skipped, failed or errored:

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
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pytest

REQUIRED_PLATFORMS: tuple[str, ...] = ("linux", "darwin", "win32")

_RELEASE_MODULE = "tests/test_model02_release.py"
_REFERENCE_EPOCHS: tuple[int, ...] = (2026, 2027, 2028, 2029)
_REFERENCE_VARIANTS: tuple[str, ...] = ("model-02-nfc", "model-02-nfd", "model-2-str-nfc", "model-2-int-nfd")
_INDIVIDUAL_OBSERVATIONS: tuple[str, ...] = (
    "2026-jan-1-void",
    "2026-jan-24-c",
    "2026-jan-31-u",
    "2026-feb-9-a",
    "2026-mar-9-t",
    "2028-feb-20-leap-void",
    "2029-jan-4-leading-void",
    "2029-dec-21-trailing-void",
)
_SILENT_CASES: tuple[str, ...] = ("0001-01", "1900-02", "2000-02", "2026-01", "2028-02", "9999-12")
_SILENT_CONSTANTS: tuple[str, ...] = (
    r"caf\xe9 under stars",
    r"cafe\u0301 under stars",
    "violet tide over quiet harbors",
)

REQUIRED_RELEASE_TESTS: tuple[str, ...] = (
    f"{_RELEASE_MODULE}::TestModel02ProfileAndNormalization::test_argon2id_constants_match_rfc9106_profile",
    f"{_RELEASE_MODULE}::TestModel02ProfileAndNormalization"
    "::test_nfc_and_nfd_reference_constants_produce_exact_16_chars_and_17_bytes",
    f"{_RELEASE_MODULE}::TestModel02ProfileAndNormalization"
    "::test_unassigned_code_point_is_rejected_without_echo_or_argon2",
    *(
        f"{_RELEASE_MODULE}::TestModel02ReferenceObservations"
        f"::test_charting_matches_fixed_reference_dates_with_real_2gib_argon2[{epoch}-{variant}]"
        for epoch in _REFERENCE_EPOCHS
        for variant in _REFERENCE_VARIANTS
    ),
    *(
        f"{_RELEASE_MODULE}::TestModel02ReferenceObservations"
        f"::test_reading_recorded_dates_recovers_exact_constellation_with_real_2gib_argon2[{epoch}-{variant}]"
        for epoch in _REFERENCE_EPOCHS
        for variant in _REFERENCE_VARIANTS
    ),
    *(
        f"{_RELEASE_MODULE}::TestModel02ReferenceObservations"
        f"::test_individual_observe_and_interpret_agree_with_reference_literals[{case}]"
        for case in _INDIVIDUAL_OBSERVATIONS
    ),
    f"{_RELEASE_MODULE}::TestModel02ReferenceObservations::test_unknown_phase_in_2026_preserves_alignment",
    *(
        f"{_RELEASE_MODULE}::TestFixedCalendarChecks::test_fixed_silent_phases_match_and_skip_argon2[{case}-{constant}]"
        for case in _SILENT_CASES
        for constant in _SILENT_CONSTANTS
    ),
    f"{_RELEASE_MODULE}::TestFixedCalendarChecks::test_century_leap_year_rules_for_1900_and_2000",
    f"{_RELEASE_MODULE}::TestCrossPlatformSessionsRelease::test_observe_session_matches_reference_without_disclosure",
    f"{_RELEASE_MODULE}::TestCrossPlatformSessionsRelease::test_interpret_session_matches_reference_without_disclosure",
    f"{_RELEASE_MODULE}::TestCrossPlatformSessionsRelease::test_chart_session_lists_reference_dates_without_disclosure",
    f"{_RELEASE_MODULE}::TestCrossPlatformSessionsRelease"
    "::test_read_series_2027_agrees_with_standalone_2027_without_disclosure",
    f"{_RELEASE_MODULE}::TestCrossPlatformSessionsRelease"
    "::test_windows_console_read_session_recovers_reference_and_restores_console",
    *(
        f"{_RELEASE_MODULE}::TestFinishedPdfRelease::test_each_occupied_half_identifies_epoch_and_model_in_black[{case}]"
        for case in ("2026-1y", "2027-2y", "0001-3y", "2026-6y")
    ),
    *(
        f"{_RELEASE_MODULE}::TestFinishedPdfRelease::test_odd_year_counts_leave_final_lower_half_blank[{case}]"
        for case in ("2026-1y", "0001-3y")
    ),
)

_COUNT_FIELDS = ("selected", "passed", "deselected_release", "skipped", "failed", "errors")
_SUMMARY_KEYS = ("platform", "system", "python", "exit_code", *_COUNT_FIELDS, "passed_tests")


@dataclass(frozen=True)
class ReleaseSummary:
    """Outcome counts and passed nodeids for one OS run of the release suite."""

    platform: str
    system: str
    python: str
    exit_code: int
    selected: int
    passed: int
    deselected_release: int
    skipped: int
    failed: int
    errors: int
    passed_tests: tuple[str, ...]

    def __post_init__(self) -> None:
        if any(not isinstance(value, str) or not value for value in (self.platform, self.system, self.python)):
            raise ValueError("Summary platform, system and python must be non-empty strings.")
        if type(self.exit_code) is not int:
            raise ValueError("Summary exit_code must be an integer.")
        for field_name in _COUNT_FIELDS:
            value = getattr(self, field_name)
            if type(value) is not int or value < 0:
                raise ValueError(f"Summary field {field_name} must be a non-negative integer.")
        if not isinstance(self.passed_tests, tuple) or any(
            not isinstance(nodeid, str) or not nodeid for nodeid in self.passed_tests
        ):
            raise ValueError("Summary passed_tests must be a tuple of non-empty test nodeids.")

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform,
            "system": self.system,
            "python": self.python,
            "exit_code": self.exit_code,
            "selected": self.selected,
            "passed": self.passed,
            "deselected_release": self.deselected_release,
            "skipped": self.skipped,
            "failed": self.failed,
            "errors": self.errors,
            "passed_tests": list(self.passed_tests),
        }


class ReleaseCollector:
    """Pytest plugin recording release test outcomes, deselections and passed nodeids."""

    def __init__(self) -> None:
        self.selected = 0
        self.passed = 0
        self.deselected_release = 0
        self.skipped = 0
        self.failed = 0
        self.errors = 0
        self.passed_tests: list[str] = []

    def pytest_deselected(self, items: Sequence[pytest.Item]) -> None:
        self.deselected_release += sum(1 for item in items if item.get_closest_marker("release") is not None)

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
            self.passed_tests.append(report.nodeid)


def evaluate_release_summary(summary: ReleaseSummary) -> list[str]:
    """Return failure reasons for a single OS release summary, or an empty list on pass."""
    prefix = f"{summary.platform} ({summary.system})"
    return [
        *_count_reasons(prefix, summary),
        *_required_test_reasons(prefix, summary),
    ]


def _count_reasons(prefix: str, summary: ReleaseSummary) -> list[str]:
    reasons: list[str] = []
    if summary.exit_code != 0:
        reasons.append(f"{prefix}: pytest exited with exit code {summary.exit_code}.")
    if summary.selected <= 0:
        reasons.append(f"{prefix}: no release tests were selected.")
    if summary.passed <= 0:
        reasons.append(f"{prefix}: no release tests passed.")
    if summary.deselected_release != 0:
        reasons.append(f"{prefix}: {summary.deselected_release} release test(s) were deselected.")
    if summary.skipped != 0:
        reasons.append(f"{prefix}: {summary.skipped} release test(s) were skipped or xfailed.")
    if summary.failed != 0:
        reasons.append(f"{prefix}: {summary.failed} release test(s) failed.")
    if summary.errors != 0:
        reasons.append(f"{prefix}: {summary.errors} release setup/teardown error(s) occurred.")
    if summary.selected > 0 and summary.passed != summary.selected:
        reasons.append(f"{prefix}: pass count mismatch (passed {summary.passed}, expected {summary.selected}).")
    return reasons


def _required_test_reasons(prefix: str, summary: ReleaseSummary) -> list[str]:
    reasons: list[str] = []
    unique_passed = set(summary.passed_tests)
    if len(summary.passed_tests) != summary.passed or len(unique_passed) != summary.passed:
        reasons.append(f"{prefix}: passed_tests list does not match passed count ({summary.passed}).")
    missing = [nodeid for nodeid in REQUIRED_RELEASE_TESTS if nodeid not in unique_passed]
    if missing:
        reasons.append(
            f"{prefix}: missing {len(missing)} required release compatibility check(s), first missing: {missing[0]}."
        )
    return reasons


def evaluate_matrix_summaries(summaries: Sequence[ReleaseSummary]) -> list[str]:
    """Return failure reasons across the full OS release matrix."""
    reasons: list[str] = []
    seen: list[str] = []
    for summary in summaries:
        if summary.platform in seen:
            reasons.append(f"Duplicate release summary for platform {summary.platform}.")
        seen.append(summary.platform)
        reasons.extend(evaluate_release_summary(summary))
    for required in REQUIRED_PLATFORMS:
        if required not in seen:
            reasons.append(f"Missing release summary for required platform {required}.")
    return reasons


def _default_runner(args: list[str], collector: ReleaseCollector) -> int:
    import pytest

    return int(pytest.main(args, plugins=[collector]))


def _summary_from_collector(exit_code: int, collector: ReleaseCollector) -> ReleaseSummary:
    return ReleaseSummary(
        platform=sys.platform,
        system=platform.system(),
        python=platform.python_version(),
        exit_code=exit_code,
        selected=collector.selected,
        passed=collector.passed,
        deselected_release=collector.deselected_release,
        skipped=collector.skipped,
        failed=collector.failed,
        errors=collector.errors,
        passed_tests=tuple(collector.passed_tests),
    )


def run_release_tests(
    summary_path: Path | None = None,
    *,
    runner: Callable[[list[str], ReleaseCollector], int] = _default_runner,
) -> int:
    """Execute ``pytest -m release -v --no-cov -W error`` and enforce the complete release suite."""
    collector = ReleaseCollector()
    args = ["-m", "release", "-v", "--no-cov", "-W", "error"]
    summary = _summary_from_collector(runner(args, collector), collector)
    if summary_path is not None:
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(json.dumps(summary.to_dict(), indent=2) + "\n", encoding="utf-8")

    reasons = evaluate_release_summary(summary)
    if reasons:
        return _report_failure("Release compatibility check FAILED:", reasons)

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
    passed_tests = payload["passed_tests"]
    if not isinstance(passed_tests, list):
        raise ValueError(f"Invalid passed_tests list in {path.name}.")
    return ReleaseSummary(
        platform=payload["platform"],
        system=payload["system"],
        python=payload["python"],
        exit_code=payload["exit_code"],
        selected=payload["selected"],
        passed=payload["passed"],
        deselected_release=payload["deselected_release"],
        skipped=payload["skipped"],
        failed=payload["failed"],
        errors=payload["errors"],
        passed_tests=tuple(passed_tests),
    )


def _load_matrix_summaries(directory: Path) -> tuple[list[ReleaseSummary], list[str]]:
    files = sorted(directory.rglob("*.json"))
    if not files:
        return [], [f"No release summary JSON files found in {directory}."]
    summaries: list[ReleaseSummary] = []
    reasons: list[str] = []
    for path in files:
        try:
            summaries.append(_load_summary(path))
        except (OSError, ValueError, json.JSONDecodeError) as error:
            reasons.append(f"Invalid release summary {path.name}: {error}")
    return summaries, reasons


def verify_matrix_dir(directory: Path, *, needs_result: str | None = None) -> int:
    """Verify the matrix job result and every required platform's summary JSON."""
    reasons: list[str] = []
    if needs_result is not None and needs_result != "success":
        reasons.append(f"Matrix job did not report success (got {needs_result!r}).")
    if not directory.is_dir():
        reasons.append(f"Release summary directory does not exist: {directory}.")
        return _report_failure("Release matrix gate FAILED:", reasons)

    summaries, load_reasons = _load_matrix_summaries(directory)
    reasons.extend(load_reasons)
    if summaries:
        reasons.extend(evaluate_matrix_summaries(summaries))
    if reasons:
        return _report_failure("Release matrix gate FAILED:", reasons)

    print(f"All required release platforms passed: {', '.join(REQUIRED_PLATFORMS)}.")
    return 0


def _report_failure(heading: str, reasons: Sequence[str]) -> int:
    print(heading, file=sys.stderr)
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
