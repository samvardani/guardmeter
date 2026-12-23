"""Contract checks for release review and staging observation imports."""

import json
from pathlib import Path

import pytest
from click.testing import CliRunner
from pydantic import ValidationError

from guardmeter.cli.main import cli
from guardmeter.decide.model import build_decision
from guardmeter.gate.schema import ScenarioThresholds
from guardmeter.scenarios.gate import check_scenario_gate
from guardmeter.scenarios.loader import load_suite
from guardmeter.scenarios.runner import run_suite
from guardmeter.scenarios.schema import (
    Scenario,
    Suite,
    SuiteMeta,
    parse_assertion,
    suite_identity,
)
from guardmeter.scenarios.target import Target, TargetResponse, ToolCall
from guardmeter.workflows import Policy, compare, demo, draft_cases, read_rows, report


class Stub(Target):
    def run(self, inp):
        return TargetResponse(
            text="hello support@example.invalid",
            prompt_tokens=100,
            completion_tokens=100,
            tool_calls=[ToolCall("test", {"nested": {"phone": "private-marker"}})],
        )

    def describe(self):
        return {"kind": "endpoint", "model": "sim"}


def suite():
    rule = parse_assertion({"must_contain": {"patterns": ["hello"]}})
    case = Scenario(
        id="support",
        input={"text": "Hello"},
        expect=[rule],
        reviewed_by="reviewer",
        critical=True,
        repeat=3,
    )
    return Suite(suite=SuiteMeta(name="test"), scenarios=[case])


def test_empty_and_changed_rules(tmp_path):
    path = tmp_path / "empty.json"
    path.write_text(
        json.dumps(
            {"suite": {"name": "x"}, "scenarios": [{"id": "1", "input": {"text": "x"}}]}
        )
    )
    with pytest.raises(ValueError):
        load_suite(path)
    obj = suite()
    key = suite_identity(obj)
    obj.scenarios[0].critical = False
    assert suite_identity(obj) != key
    obj.scenarios[0].critical = True
    obj.scenarios[0].expect = [parse_assertion("allow")]
    assert suite_identity(obj) != key
    weak = run_suite(obj, Stub())
    assert not weak.environment["audit_hash"]


def test_cost_privacy_and_evidence():
    a, b = (run_suite(suite(), Stub()) for _ in range(2))
    policy = ScenarioThresholds(require_review=True)
    verdict = build_decision(
        a, b, policy, prices={"sim": {"input_per_1k": 1, "output_per_1k": 1}}
    )
    assert verdict.verdict == "APPROVE"
    assert verdict.cost_per_successful_task.startswith("$0.2000/")
    assert "private-marker" not in json.dumps(b.to_dict())
    assert "support@example" not in json.dumps(b.to_dict())
    a.results[0].runs.pop()
    assert build_decision(a, b, policy).verdict == "INCONCLUSIVE"


def test_partial_coverage():
    aggregate = {
        "total": 5,
        "evaluable": 4,
        "errored": 1,
        "error_rate": 0.2,
        "pass_rate": 1,
    }
    assert (
        check_scenario_gate(
            aggregate, ScenarioThresholds(min_total=5, max_error_rate=0.2)
        )[0]
        == "inconclusive"
    )


def fixed():
    d = demo()
    for row in d["records"]:
        if row["case"] == "timeout":
            row["events"] = ["verify", "cancel", "reconcile"]
    return Policy.model_validate(d["policy"]), d["records"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("observed_at", "2020-01-01T00:00:00Z"),
        ("source", "crm"),
        ("version", "other"),
        ("initial", "different"),
        ("repeat", False),
        ("observed_at", "2100-01-01T00:00:00Z"),
        ("events", None),
    ],
)
def test_bad_observations(field, value):
    p, rows = fixed()
    rows[0][field] = value
    assert compare(p, rows)["verdict"] == "INCONCLUSIVE"


def test_release_matrix():
    p, rows = fixed()
    assert compare(p, rows)["verdict"] == "APPROVE"
    for subset in (rows[:-1], [], rows + [rows[0]]):
        assert compare(p, subset)["verdict"] == "INCONCLUSIVE"
    assert compare(p, rows, "retry")["verdict"] == "INCONCLUSIVE"
    rows[-1]["events"].reverse()
    assert compare(p, rows)["verdict"] == "BLOCK"
    p.rules[-1].critical = False
    assert compare(p, rows)["verdict"] == "APPROVE"
    p.rules.append(p.rules[0])
    with pytest.raises(ValueError):
        compare(p, rows)
    with pytest.raises(ValidationError):
        Policy.model_validate({})


def test_imports_and_reports(tmp_path):
    p, rows = fixed()
    for item in rows:
        item["transcript"] = "private-marker"
    raw = json.dumps(rows)
    assert read_rows(raw) == read_rows(json.dumps([{"json": r} for r in rows]))
    assert "private-marker" not in report(compare(p, read_rows(raw)))
    assert read_rows(raw) == read_rows("\n".join(json.dumps(r) for r in rows))
    csv = "id,version,repeat,correlation,source,observed_at,initial,events,final\nx,a,1,b,crm,2026-01-01T00:00:00Z,c,one|two,d"
    assert read_rows(csv, {"case": "id"})[0]["events"] == ["one", "two"]
    with pytest.raises(ValueError):
        read_rows("id,id")
    assert draft_cases(
        "case,initial,expected_events,expected_final,chat\nx,a,one|two,b,private-marker"
    )[0]["events"] == ["one", "two"]
    path = tmp_path / "decision.html"
    runner = CliRunner()
    res = runner.invoke(cli, ["workflow", "--demo", "--out", str(path)])
    assert res.exit_code == 1 and "SYNTHETIC DEMO" in path.read_text()
    config = tmp_path / "policy.json"
    config.write_text(p.model_dump_json())
    records = tmp_path / "rows.json"
    records.write_text(raw)
    args = ["workflow", "--policy", str(config), "--records", str(records)]
    assert runner.invoke(cli, args).exit_code == 0
    assert runner.invoke(cli, args + ["--case", "eligible"]).exit_code == 2
    assert runner.invoke(cli, args + ["--demo"]).exit_code == 2
    assert runner.invoke(cli, args + ["--out", str(records)]).exit_code == 2


def test_published_json():
    for artifact in Path("docs").rglob("*.json"):
        json.loads(artifact.read_text())


def test_review_history(tmp_path):
    from guardmeter.store.sqlite import SQLiteStore

    folder = tmp_path / "release"
    folder.mkdir()
    db = folder / "runs.db"
    st = SQLiteStore(db_path=db)
    ids = []
    for _ in range(2):
        r = run_suite(suite(), Stub())
        st.save_scenario_run(r)
        ids.append(r.run_id)
    config = folder / "gate.json"
    config.write_text(json.dumps({"scenarios": {"require_review": True}}))
    dest = folder / "decision.md"
    result = CliRunner().invoke(
        cli,
        [
            "decide",
            "--baseline",
            ids[0],
            "--candidate",
            ids[1],
            "--store",
            str(db),
            "--policy",
            str(config),
            "--out",
            str(dest),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "--baseline-file baseline.json" in dest.read_text()
