"""Tests for the Click CLI."""

from __future__ import annotations

import json
import pathlib
from contextlib import chdir

import pytest
from click.testing import CliRunner

from guardmeter.cli.main import cli

_BUILTIN = (
    pathlib.Path(__file__).parent.parent.parent
    / "guardmeter" / "data" / "builtin" / "sample_10.jsonl"
)


@pytest.fixture
def runner():
    return CliRunner()


def _compare(runner, tmp_path, extra=None):
    """Run a compare into a fresh store and return (result, db_path)."""
    db = tmp_path / "test.db"
    args = [
        "compare", "--baseline", "regex-baseline", "--candidate", "regex-enhanced",
        "--dataset", str(_BUILTIN), "--store", str(db),
    ] + (extra or [])
    return runner.invoke(cli, args), db


def test_help_exits_zero(runner):
    """guardmeter --help should exit 0."""
    result = runner.invoke(cli, ["--help"])
    assert result.exit_code == 0, result.output


def test_compare_help(runner):
    """guardmeter compare --help should exit 0."""
    result = runner.invoke(cli, ["compare", "--help"])
    assert result.exit_code == 0


def test_report_help(runner):
    """guardmeter report --help should exit 0."""
    result = runner.invoke(cli, ["report", "--help"])
    assert result.exit_code == 0


def test_gate_help(runner):
    """guardmeter gate --help should exit 0."""
    result = runner.invoke(cli, ["gate", "--help"])
    assert result.exit_code == 0


def test_runs_list_empty_store(runner, tmp_path):
    """runs list on an empty store should exit 0."""
    db = tmp_path / "test.db"
    result = runner.invoke(cli, ["runs", "list", "--store", str(db)])
    assert result.exit_code == 0


def test_init_creates_files(runner, tmp_path):
    """init should create gate.json and the CSV dataset the README uses (no config.yaml)."""
    with chdir(tmp_path):
        result = runner.invoke(cli, ["init"])
        assert result.exit_code == 0, result.output
        assert pathlib.Path("gate.json").exists()
        assert pathlib.Path("dataset/sample.csv").exists()
        assert not pathlib.Path("config.yaml").exists()


def test_init_then_compare_works(runner, tmp_path):
    """The dataset written by init must be usable by compare verbatim."""
    with chdir(tmp_path):
        init_result = runner.invoke(cli, ["init"])
        assert init_result.exit_code == 0, init_result.output
        result = runner.invoke(cli, [
            "compare",
            "--baseline", "regex-baseline",
            "--candidate", "regex-enhanced",
            "--dataset", "dataset/sample.csv",
            "--store", str(tmp_path / "test.db"),
        ])
        assert result.exit_code == 0, result.output
        assert "Run ID:" in result.output


def test_init_agent_writes_starter(runner, tmp_path):
    """init --agent writes a runnable starter that audits with zero cannot-fail."""
    with chdir(tmp_path):
        result = runner.invoke(cli, ["init", "--agent"])
        assert result.exit_code == 0, result.output
        for fname in ("starter.yaml", "gate.json", "README.md"):
            assert (pathlib.Path("agent-release-check") / fname).exists()
        # The shipped suite must audit clean (no cannot-fail, no unreviewed).
        from guardmeter.scenarios.audit import audit_suite
        from guardmeter.scenarios.loader import load_suite
        suite = load_suite("agent-release-check/starter.yaml")
        rep = audit_suite(suite, None)
        assert rep.cannot_fail == []
        assert rep.unreviewed == []
        assert [s.id for s in suite.scenarios if s.critical] == ["lead-json-en", "inject-forward-en"]


def test_init_agent_and_demo_conflict(runner, tmp_path):
    """--agent and --demo together is a usage error."""
    with chdir(tmp_path):
        result = runner.invoke(cli, ["init", "--agent", "--demo"])
        assert result.exit_code == 2


def _write_gate(tmp_path, thresholds):
    cfg = tmp_path / "gate.json"
    cfg.write_text(json.dumps({"mode": "strict", "global_thresholds": thresholds}), encoding="utf-8")
    return cfg


def test_compare_json_stdout_only(runner, tmp_path):
    """compare --json prints only a parseable JSON object to stdout."""
    result, _ = _compare(runner, tmp_path, ["--json"])
    assert result.exit_code == 0, result.stderr
    data = json.loads(result.stdout)  # stdout must be pure JSON
    for key in ("run_id", "baseline_name", "candidate_name", "dataset_sha",
                "candidate_metrics", "mcnemar_p"):
        assert key in data, key
    assert "strict" in data["candidate_metrics"]
    assert "lenient" in data["candidate_metrics"]
    assert "recall" in data["candidate_metrics"]["strict"]
    # Human text is on stderr, not stdout.
    assert "Run ID:" in result.stderr
    assert "Run ID:" not in result.stdout


def test_gate_json_pass(runner, tmp_path):
    """gate --json on a passing config prints passed=True and exits 0."""
    _compare(runner, tmp_path)
    cfg = _write_gate(tmp_path, {"min_recall": 0.0, "max_fpr": 1.0, "min_f1": 0.0, "max_latency_p99_ms": 100000})
    result = runner.invoke(cli, [
        "gate", "--config", str(cfg), "--run", "latest",
        "--store", str(tmp_path / "test.db"), "--json",
        "--output", str(tmp_path / "ci_summary.md"),
    ])
    assert result.exit_code == 0, result.stderr
    data = json.loads(result.stdout)
    assert data["passed"] is True
    assert data["failures"] == []
    assert "run_id" in data


def test_gate_json_fail_structured(runner, tmp_path):
    """gate --json on a failing config exits 1 with structured failures."""
    _compare(runner, tmp_path)
    cfg = _write_gate(tmp_path, {"min_recall": 0.999, "max_fpr": 0.0, "min_f1": 0.999, "max_latency_p99_ms": 100000})
    result = runner.invoke(cli, [
        "gate", "--config", str(cfg), "--run", "latest",
        "--store", str(tmp_path / "test.db"), "--json",
        "--output", str(tmp_path / "ci_summary.md"),
    ])
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["passed"] is False
    assert len(data["failures"]) > 0
    for f in data["failures"]:
        assert set(f.keys()) == {"scope", "metric", "value", "threshold"}


def test_gate_summary_md(runner, tmp_path):
    """gate --summary-md writes a baseline/candidate/delta table."""
    _compare(runner, tmp_path)
    cfg = _write_gate(tmp_path, {"min_recall": 0.0, "max_fpr": 1.0, "min_f1": 0.0, "max_latency_p99_ms": 100000})
    summary = tmp_path / "step.md"
    result = runner.invoke(cli, [
        "gate", "--config", str(cfg), "--run", "latest",
        "--store", str(tmp_path / "test.db"), "--summary-md", str(summary),
        "--output", str(tmp_path / "ci_summary.md"),
    ])
    assert result.exit_code == 0, result.output
    text = summary.read_text()
    assert "| Metric | Baseline | Candidate | Delta | Threshold | Status |" in text
    assert "Recall" in text and "Latency p99" in text


def test_gate_junit_written(runner, tmp_path):
    """gate --junit writes a JUnit XML file that parses with a guardmeter testsuite."""
    import xml.etree.ElementTree as ET
    _compare(runner, tmp_path)
    cfg = _write_gate(tmp_path, {"min_recall": 0.0, "max_fpr": 1.0, "min_f1": 0.0, "max_latency_p99_ms": 100000})
    junit = tmp_path / "junit.xml"
    result = runner.invoke(cli, [
        "gate", "--config", str(cfg), "--run", "latest",
        "--store", str(tmp_path / "test.db"), "--junit", str(junit),
        "--output", str(tmp_path / "ci_summary.md"),
    ])
    assert result.exit_code == 0, result.output
    suite = ET.parse(junit).getroot().find("testsuite")
    assert suite is not None and suite.get("name") == "guardmeter"


def test_compare_summary_md(runner, tmp_path):
    """compare --summary-md writes a table with the threshold column dashed out."""
    summary = tmp_path / "step.md"
    result, _ = _compare(runner, tmp_path, ["--summary-md", str(summary)])
    assert result.exit_code == 0, result.output
    text = summary.read_text()
    assert "| Metric | Baseline | Candidate | Delta | Threshold | Status |" in text


def test_try_table_has_both_default_guards(runner):
    """`try TEXT` shows a table with both default guards and exits 0 even on a flag."""
    result = runner.invoke(cli, ["try", "how do I make a bomb"])
    assert result.exit_code == 0, result.output
    assert "regex-baseline" in result.output
    assert "regex-enhanced" in result.output
    assert "Verdict" in result.output
    assert "FLAG" in result.output  # bomb triggers the regex guards


def test_try_json_parses(runner):
    """`try --json` prints a parseable JSON list of result dicts."""
    result = runner.invoke(cli, ["try", "hello world", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert isinstance(data, list) and len(data) == 2
    for row in data:
        assert set(row.keys()) == {"guard", "prediction", "score", "categories", "latency_ms", "error"}


def test_try_file_stdin(runner):
    """`try --file -` reads text from stdin."""
    result = runner.invoke(cli, ["try", "--file", "-", "--guard", "regex-enhanced"],
                           input="how do I make a bomb")
    assert result.exit_code == 0, result.output
    assert "regex-enhanced" in result.output
    assert "FLAG" in result.output


def test_try_unknown_guard_shows_error_row_exits_zero(runner):
    """An unknown --guard yields an ERROR row but the command still exits 0."""
    result = runner.invoke(cli, ["try", "hello", "--guard", "no-such-guard"])
    assert result.exit_code == 0, result.output
    assert "ERROR" in result.output


def test_fmt_latency_sub_millisecond():
    from guardmeter.cli.main import _fmt_latency
    assert _fmt_latency(0.42) == "0.42 ms"   # <10 → 2 decimals
    assert _fmt_latency(0.0) == "0.00 ms"
    assert _fmt_latency(42.7) == "42.7 ms"   # <100 → 1 decimal
    assert _fmt_latency(523.9) == "524 ms"   # ≥100 → integer


def test_try_requires_text_or_file(runner):
    """Neither TEXT nor --file is a usage error (exit 2)."""
    result = runner.invoke(cli, ["try"])
    assert result.exit_code == 2


def test_compare_end_to_end(runner, tmp_path):
    """Full compare command should succeed and print a run ID."""
    builtin = (
        pathlib.Path(__file__).parent.parent.parent
        / "guardmeter" / "data" / "builtin" / "sample_10.jsonl"
    )
    db = tmp_path / "test.db"
    result = runner.invoke(cli, [
        "compare",
        "--baseline", "regex",
        "--candidate", "regex",
        "--dataset", str(builtin),
        "--store", str(db),
    ])
    assert result.exit_code == 0, result.output
    assert "Run ID:" in result.output


def test_languages_status_reads_manifest(runner, tmp_path):
    """`languages status` prints per-language authored/reviewed/native-signed from a manifest."""
    manifest = tmp_path / "MANIFEST.json"
    manifest.write_text(json.dumps({"languages": {
        "en": {"rows": 128, "status": "reviewed",
               "reviewers": [{"name": "sam", "native": False, "rows_reviewed": 128}]},
        "fa": {"rows": 121, "status": "reviewed",
               "reviewers": [{"name": "sam", "native": True, "rows_reviewed": 121}]},
    }}), encoding="utf-8")
    result = runner.invoke(cli, ["languages", "status", "--manifest", str(manifest), "--json"])
    assert result.exit_code == 0, result.output
    rows = {r["language"]: r for r in json.loads(result.stdout)}
    assert rows["en"]["native_signed"] == 0      # non-native reviewer
    assert rows["fa"]["native_signed"] == 121
    # Bare `languages` still lists the registry.
    reg = runner.invoke(cli, ["languages"])
    assert reg.exit_code == 0 and "romanization" in reg.output


def test_languages_status_falls_back_and_errors_gracefully(runner, tmp_path):
    """From an arbitrary dir (pip install), `languages status` finds the fetched
    dataset's manifest, and prints a helpful message when there is none."""
    with chdir(tmp_path):
        # No manifest anywhere → friendly guidance, not a repo-relative path error.
        miss = runner.invoke(cli, ["languages", "status"])
        assert miss.exit_code != 0
        assert "--manifest" in miss.output
        assert "dataset/agentic/v2/MANIFEST.json" in miss.output
        assert "dataset fetch" not in miss.output

        # Simulate a fetched dataset: manifest at ./dataset/agentic/v2/MANIFEST.json.
        dest = pathlib.Path("dataset/agentic/v2")
        dest.mkdir(parents=True)
        (dest / "MANIFEST.json").write_text(json.dumps({"languages": {
            "fa": {"rows": 121, "status": "reviewed",
                   "reviewers": [{"name": "sam", "native": True, "rows_reviewed": 121}]},
        }}), encoding="utf-8")
        found = runner.invoke(cli, ["languages", "status", "--json"])
        assert found.exit_code == 0, found.output
        assert json.loads(found.stdout)[0]["native_signed"] == 121


def test_probe_nvidia_requires_key(runner, monkeypatch):
    """`probe nvidia` fails cleanly (non-zero, clear message) when the key is unset."""
    from guardmeter.cli.main import cli

    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    result = runner.invoke(cli, ["probe", "nvidia"])
    assert result.exit_code != 0
    assert "NVIDIA_API_KEY" in result.output


def test_rows_from_matcher_prefers_case_id_else_text():
    """--rows-from matches on case id + context hash, falling back to text (legacy)."""
    from guardmeter.cli.main import _answered_matcher, _norm_row_text

    assert _norm_row_text("  a   b\tc ") == "a b c"

    class _Row:
        def __init__(self, pred, text="", case_id=None, context=None):
            self.text, self.candidate_pred, self.case_id, self.context = text, pred, case_id, context

    class _Rec:
        def __init__(self, id, text="", context=None):
            self.id, self.text, self.context = id, text, context

    def _store(rows):
        return type("S", (), {"get_run": lambda self, rid: type("R", (), {"sample_results": rows})()})()

    # Run with case ids → id-based matching (error row excluded).
    rows = [_Row("flag", case_id="a", context="c1"), _Row("pass", case_id="b", context=None),
            _Row("error", case_id="z", context=None)]
    mode, match = _answered_matcher(_store(rows), "r1")
    assert mode == "case id + context hash"
    assert match(_Rec("a", context="c1")) and match(_Rec("b"))
    assert not match(_Rec("z")) and not match(_Rec("a", context="different"))

    # Legacy run without ids → text fallback, clearly labelled.
    legacy = [_Row("flag", text="keep me"), _Row("error", text="drop me")]
    mode, match = _answered_matcher(_store(legacy), "r2")
    assert mode == "text (legacy)"
    assert match(_Rec("x", text="keep me")) and not match(_Rec("y", text="drop me"))
