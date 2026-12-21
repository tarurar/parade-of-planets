"""Unit tests for the cross-platform release compatibility gate."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.release_gate import (
    REQUIRED_RELEASE_TESTS,
    ReleaseCollector,
    ReleaseSummary,
    evaluate_matrix_summaries,
    evaluate_release_summary,
    main,
    run_release_tests,
    verify_matrix_dir,
)


def _passing(platform: str = "linux", system: str = "Linux") -> ReleaseSummary:
    total = len(REQUIRED_RELEASE_TESTS)
    return ReleaseSummary(
        platform=platform,
        system=system,
        python="3.13.0",
        exit_code=0,
        selected=total,
        passed=total,
        deselected_release=0,
        skipped=0,
        failed=0,
        errors=0,
        passed_tests=REQUIRED_RELEASE_TESTS,
    )


def _write_summary(directory: Path, summary: ReleaseSummary) -> Path:
    path = directory / f"release-summary-{summary.platform}.json"
    path.write_text(json.dumps(summary.to_dict()), encoding="utf-8")
    return path


class TestReleaseSummaryInvariants:
    @pytest.mark.parametrize(
        "field_name",
        ["selected", "passed", "deselected_release", "skipped", "failed", "errors"],
    )
    def test_rejects_negative_counts(self, field_name: str) -> None:
        kwargs = _passing().to_dict()
        kwargs["passed_tests"] = REQUIRED_RELEASE_TESTS
        kwargs[field_name] = -1

        with pytest.raises(ValueError, match=field_name):
            ReleaseSummary(**kwargs)

    def test_rejects_negative_counts_in_loaded_json(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        for name, label in (("linux", "Linux"), ("darwin", "Darwin"), ("win32", "Windows")):
            payload = _passing(name, label).to_dict()
            if name == "win32":
                payload["skipped"] = -1
                payload["failed"] = -1
                payload["errors"] = -1
            (tmp_path / f"release-summary-{name}.json").write_text(json.dumps(payload), encoding="utf-8")

        status = verify_matrix_dir(tmp_path, needs_result="success")

        assert status == 1
        assert "invalid release summary" in capsys.readouterr().err.lower()


class TestEvaluateReleaseSummary:
    def test_accepts_full_pass_with_zero_skips(self) -> None:
        reasons = evaluate_release_summary(_passing())

        assert reasons == []

    def test_rejects_zero_selected_tests(self) -> None:
        summary = ReleaseSummary("linux", "Linux", "3.13.0", 0, 0, 0, 0, 0, 0, 0, ())

        reasons = evaluate_release_summary(summary)

        assert any("no release tests" in reason.lower() for reason in reasons)

    def test_rejects_any_deselected_release_test(self) -> None:
        summary = ReleaseSummary(
            "linux",
            "Linux",
            "3.13.0",
            0,
            len(REQUIRED_RELEASE_TESTS),
            len(REQUIRED_RELEASE_TESTS),
            1,
            0,
            0,
            0,
            REQUIRED_RELEASE_TESTS,
        )

        reasons = evaluate_release_summary(summary)

        assert any("deselected" in reason.lower() for reason in reasons)

    def test_rejects_partial_selection_missing_full_2gib_reference_tests(self) -> None:
        sole_test = (REQUIRED_RELEASE_TESTS[0],)
        summary = ReleaseSummary("linux", "Linux", "3.13.0", 0, 1, 1, 73, 0, 0, 0, sole_test)

        reasons = evaluate_release_summary(summary)

        assert any("deselected" in reason.lower() for reason in reasons)
        assert any("missing" in reason.lower() and "required release" in reason.lower() for reason in reasons)

    @pytest.mark.parametrize(
        "omitted",
        [
            pytest.param(
                "tests/test_model02_release.py::TestModel02ProfileAndNormalization"
                "::test_unassigned_code_point_is_rejected_without_echo_or_argon2",
                id="unassigned-unicode",
            ),
            pytest.param(
                "tests/test_model02_release.py::TestFixedCalendarChecks"
                r"::test_fixed_silent_phases_match_and_skip_argon2[2026-01-caf\xe9 under stars]",
                id="fixed-silent-phase",
            ),
            pytest.param(
                "tests/test_model02_release.py::TestModel02ReferenceObservations"
                "::test_individual_observe_and_interpret_agree_with_reference_literals[2026-jan-24-c]",
                id="individual-observation",
            ),
        ],
    )
    def test_rejects_omitting_any_required_release_case_even_with_zero_deselections(self, omitted: str) -> None:
        incomplete = tuple(nodeid for nodeid in REQUIRED_RELEASE_TESTS if nodeid != omitted)
        summary = ReleaseSummary(
            "linux", "Linux", "3.13.0", 0, len(incomplete), len(incomplete), 0, 0, 0, 0, incomplete
        )

        reasons = evaluate_release_summary(summary)

        assert any(omitted in reason for reason in reasons)

    def test_required_manifest_covers_every_collected_release_test(self) -> None:
        collected: list[str] = []

        class _CollectOnly:
            def pytest_collection_finish(self, session: pytest.Session) -> None:
                collected.extend(item.nodeid for item in session.items)

        exit_code = pytest.main(
            ["tests/test_model02_release.py", "-m", "release", "--collect-only", "-q", "--no-cov"],
            plugins=[_CollectOnly()],
        )

        assert exit_code == 0
        assert len(REQUIRED_RELEASE_TESTS) == 74
        assert len(set(REQUIRED_RELEASE_TESTS)) == 74
        assert set(collected) == set(REQUIRED_RELEASE_TESTS)

    def test_rejects_any_skipped_release_test(self) -> None:
        partial = REQUIRED_RELEASE_TESTS[:-1]
        summary = ReleaseSummary(
            "win32", "Windows", "3.13.0", 0, len(REQUIRED_RELEASE_TESTS), len(partial), 0, 1, 0, 0, partial
        )

        reasons = evaluate_release_summary(summary)

        assert any("skipped" in reason.lower() for reason in reasons)

    def test_rejects_failed_test_even_if_exit_code_zero(self) -> None:
        partial = REQUIRED_RELEASE_TESTS[:-1]
        summary = ReleaseSummary(
            "darwin", "Darwin", "3.13.0", 0, len(REQUIRED_RELEASE_TESTS), len(partial), 0, 0, 1, 0, partial
        )

        reasons = evaluate_release_summary(summary)

        assert any("failed" in reason.lower() for reason in reasons)

    def test_rejects_setup_or_teardown_error(self) -> None:
        total = len(REQUIRED_RELEASE_TESTS)
        summary = ReleaseSummary("linux", "Linux", "3.13.0", 0, total, total, 0, 0, 0, 1, REQUIRED_RELEASE_TESTS)

        reasons = evaluate_release_summary(summary)

        assert any("error" in reason.lower() for reason in reasons)

    def test_rejects_nonzero_pytest_exit_code(self) -> None:
        total = len(REQUIRED_RELEASE_TESTS)
        summary = ReleaseSummary("linux", "Linux", "3.13.0", 5, total, total, 0, 0, 0, 0, REQUIRED_RELEASE_TESTS)

        reasons = evaluate_release_summary(summary)

        assert any("exit code" in reason.lower() for reason in reasons)

    def test_rejects_pass_count_mismatch(self) -> None:
        partial = REQUIRED_RELEASE_TESTS[:-2]
        summary = ReleaseSummary(
            "linux", "Linux", "3.13.0", 0, len(REQUIRED_RELEASE_TESTS), len(partial), 0, 0, 0, 0, partial
        )

        reasons = evaluate_release_summary(summary)

        assert any("mismatch" in reason.lower() or "expected" in reason.lower() for reason in reasons)


class TestEvaluateMatrixSummaries:
    def test_accepts_all_three_platforms_passing(self) -> None:
        summaries = [
            _passing("linux", "Linux"),
            _passing("darwin", "Darwin"),
            _passing("win32", "Windows"),
        ]

        reasons = evaluate_matrix_summaries(summaries)

        assert reasons == []

    @pytest.mark.parametrize("missing", ["linux", "darwin", "win32"])
    def test_rejects_missing_platform(self, missing: str) -> None:
        summaries = [_passing(name, name) for name in ("linux", "darwin", "win32") if name != missing]

        reasons = evaluate_matrix_summaries(summaries)

        assert any(missing in reason for reason in reasons)

    def test_rejects_duplicate_platform_reports(self) -> None:
        summaries = [
            _passing("linux", "Linux"),
            _passing("linux", "Linux"),
            _passing("darwin", "Darwin"),
            _passing("win32", "Windows"),
        ]

        reasons = evaluate_matrix_summaries(summaries)

        assert any("duplicate" in reason.lower() for reason in reasons)

    def test_rejects_skipped_test_on_one_platform(self) -> None:
        partial = REQUIRED_RELEASE_TESTS[:-1]
        summaries = [
            _passing("linux", "Linux"),
            _passing("darwin", "Darwin"),
            ReleaseSummary(
                "win32", "Windows", "3.13.0", 0, len(REQUIRED_RELEASE_TESTS), len(partial), 0, 1, 0, 0, partial
            ),
        ]

        reasons = evaluate_matrix_summaries(summaries)

        assert any("win32" in reason and "skipped" in reason.lower() for reason in reasons)


class TestVerifyMatrixDir:
    def test_passes_when_job_succeeded_and_all_three_summaries_pass(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        for name, label in (("linux", "Linux"), ("darwin", "Darwin"), ("win32", "Windows")):
            _write_summary(tmp_path, _passing(name, label))

        status = verify_matrix_dir(tmp_path, needs_result="success")

        captured = capsys.readouterr()
        assert status == 0
        assert "linux" in captured.out
        assert "darwin" in captured.out
        assert "win32" in captured.out
        assert captured.err == ""

    @pytest.mark.parametrize("needs_result", ["failure", "cancelled", "skipped", ""])
    def test_fails_when_matrix_job_did_not_succeed(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str], needs_result: str
    ) -> None:
        for name, label in (("linux", "Linux"), ("darwin", "Darwin"), ("win32", "Windows")):
            _write_summary(tmp_path, _passing(name, label))

        status = verify_matrix_dir(tmp_path, needs_result=needs_result)

        captured = capsys.readouterr()
        assert status == 1
        assert "success" in captured.err.lower()

    def test_fails_on_missing_directory_or_empty_directory(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        empty = tmp_path / "empty"
        empty.mkdir()

        missing_status = verify_matrix_dir(tmp_path / "absent", needs_result="success")
        empty_status = verify_matrix_dir(empty, needs_result="success")

        assert missing_status == 1
        assert empty_status == 1
        assert capsys.readouterr().err != ""

    def test_fails_on_malformed_summary_json(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        (tmp_path / "release-summary-linux.json").write_text("{not-json", encoding="utf-8")

        status = verify_matrix_dir(tmp_path, needs_result="success")

        assert status == 1
        assert "invalid" in capsys.readouterr().err.lower()


class TestRunReleaseTests:
    def test_reports_host_only_pass_and_writes_summary(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        summary_path = tmp_path / "summary.json"
        seen_args: list[str] = []

        def fake_runner(args: list[str], collector: ReleaseCollector) -> int:
            seen_args.extend(args)
            collector.selected = len(REQUIRED_RELEASE_TESTS)
            collector.passed = len(REQUIRED_RELEASE_TESTS)
            collector.passed_tests = list(REQUIRED_RELEASE_TESTS)
            return 0

        status = run_release_tests(summary_path=summary_path, runner=fake_runner)

        captured = capsys.readouterr()
        payload = json.loads(summary_path.read_text(encoding="utf-8"))
        assert status == 0
        assert seen_args == ["-m", "release", "-v", "--no-cov", "-W", "error"]
        assert payload["selected"] == len(REQUIRED_RELEASE_TESTS)
        assert payload["passed"] == len(REQUIRED_RELEASE_TESTS)
        assert payload["deselected_release"] == 0
        assert payload["skipped"] == 0
        assert payload["passed_tests"] == list(REQUIRED_RELEASE_TESTS)
        assert "host-only" in captured.out.lower()
        assert "linux, darwin, and win32" in captured.out.lower()

    def test_fails_when_runner_reports_skipped_test(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
        summary_path = tmp_path / "summary.json"

        def fake_runner(args: list[str], collector: ReleaseCollector) -> int:
            collector.selected = len(REQUIRED_RELEASE_TESTS)
            collector.passed = len(REQUIRED_RELEASE_TESTS) - 1
            collector.skipped = 1
            collector.passed_tests = list(REQUIRED_RELEASE_TESTS[:-1])
            return 0

        status = run_release_tests(summary_path=summary_path, runner=fake_runner)

        captured = capsys.readouterr()
        payload = json.loads(summary_path.read_text(encoding="utf-8"))
        assert status == 1
        assert payload["skipped"] == 1
        assert "skipped" in captured.err.lower()

    def test_fails_when_runner_runs_only_non_argon2_constant_check(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        summary_path = tmp_path / "summary.json"

        def filtered_runner(args: list[str], collector: ReleaseCollector) -> int:
            return int(
                pytest.main(
                    [*args, "-k", "argon2id_constants_match_rfc9106_profile"],
                    plugins=[collector],
                )
            )

        status = run_release_tests(summary_path=summary_path, runner=filtered_runner)

        captured = capsys.readouterr()
        payload = json.loads(summary_path.read_text(encoding="utf-8"))
        assert status == 1
        assert payload["selected"] == 1
        assert payload["deselected_release"] > 0
        assert "deselected" in captured.err.lower()
        assert "missing" in captured.err.lower()

    def test_cli_verify_matrix_flag(self, tmp_path: Path) -> None:
        for name, label in (("linux", "Linux"), ("darwin", "Darwin"), ("win32", "Windows")):
            _write_summary(tmp_path, _passing(name, label))

        status = main(["--verify-matrix", str(tmp_path), "--needs-result", "success"])

        assert status == 0
