"""Server-side helpers for the GuardMeter app API (pure, testable functions)."""

from __future__ import annotations

import csv
import io
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

from guardmeter.core.languages import get_language
from guardmeter.core.redact import reveal_bidi
from guardmeter.engine.results import EvalResults
from guardmeter.gate.checker import GateChecker
from guardmeter.gate.config import load_gate_config, parse_gate_config
from guardmeter.gate.schema import GateConfig

GATE_PATH = Path("gate.json")
DATASET_DIR = Path("dataset")


def current_gate_config() -> GateConfig | None:
    """Load ./gate.json if present, else None (so gate_pass is null with no policy)."""
    if not GATE_PATH.exists():
        return None
    try:
        return load_gate_config(GATE_PATH)
    except (ValueError, OSError):
        return None


def compare_stored(store: Any, baseline: str, candidate: str) -> dict[str, Any]:
    from guardmeter.decide.model import build_decision
    from guardmeter.gate.schema import ScenarioThresholds
    from guardmeter.scenarios.results import ScenarioResults
    cfg = load_gate_config(GATE_PATH) if GATE_PATH.exists() else None
    policy = (cfg.scenarios if cfg else None) or ScenarioThresholds()
    return build_decision(ScenarioResults.from_dict(store.get_scenario_run(baseline)),
                          ScenarioResults.from_dict(store.get_scenario_run(candidate)), policy).to_dict()


def run_rollout_hook(store: Any, body: dict[str, Any], timeout: float) -> dict[str, Any]:
    """Run a scenario suite against a rollout target; return pass + regressions.

    Body: ``{suite, endpoint, model, key_env?, concurrency?}``. Runs the suite
    synchronously (bounded by ``timeout``), stores it, gates it against the
    ``scenarios`` block of ./gate.json (or defaults), and lists scenarios that
    regressed from ``pass`` versus the previous run of the same suite+model.
    """
    import os
    from concurrent.futures import ThreadPoolExecutor
    from concurrent.futures import TimeoutError as FTimeout

    from guardmeter.gate.schema import ScenarioThresholds
    from guardmeter.scenarios.gate import check_scenario_gate
    from guardmeter.scenarios.loader import load_suite
    from guardmeter.scenarios.runner import run_suite
    from guardmeter.scenarios.target import EndpointTarget

    suite_path = Path(body["suite"])
    if not suite_path.exists():
        raise FileNotFoundError(f"suite not found: {suite_path}")
    suite = load_suite(suite_path)
    key = os.environ.get(body["key_env"], "") if body.get("key_env") else ""
    target = EndpointTarget(body["endpoint"], body["model"], api_key=key)
    concurrency = int(body.get("concurrency", 2))

    # Previous run of the same suite+model, for the regression diff.
    prev_status: dict[str, str] = {}
    prev = None
    if body.get("baseline"):
        prev = store.get_scenario_run(body["baseline"])
    for summary in store.list_scenario_runs(limit=50) if not prev else []:
        if summary["suite_name"] == suite.suite.name and \
                (summary.get("target") or {}).get("model") == body["model"]:
            prev = store.get_scenario_run(summary["run_id"])
            prev_status = {r["id"]: r["status"] for r in prev.get("results", [])}
            break

    with ThreadPoolExecutor(max_workers=1) as ex:
        fut = ex.submit(run_suite, suite, target, concurrency=max(1, concurrency))
        try:
            results = fut.result(timeout=timeout)
        except FTimeout as exc:
            raise TimeoutError("rollout suite timed out") from exc

    store.save_scenario_run(results)
    agg = results.aggregate()

    cfg = current_gate_config()
    thr = (cfg.scenarios if cfg else None) or ScenarioThresholds()
    verdict, reasons = check_scenario_gate(agg, thr)
    regressions = [r.id for r in results.results
                   if prev_status.get(r.id) == "pass" and r.status != "pass"]
    if prev:
        decision = compare_stored(store, prev["run_id"], results.run_id)
        verdict = {"APPROVE": "pass", "BLOCK": "fail", "INCONCLUSIVE": "inconclusive"}[decision["verdict"]]
        reasons = decision["gate_reasons"] or ([] if verdict == "pass" else [decision["reason"]])
        regressions = [r["id"] for r in decision["critical_regressions"] + decision["other_regressions"]]
    elif thr.require_review:
        verdict, reasons = "inconclusive", ["Choose a reviewed baseline."]
    return {
        "verdict": verdict,
        "passed": verdict == "pass",
        "run_id": results.run_id,
        "pass_rate": agg.get("pass_rate"),
        "regressions": regressions,
        "gate_failures": reasons,
    }


def gate_pass_for(results: EvalResults, gate_config: GateConfig | None) -> bool | None:
    """True/False if a gate policy exists, else None."""
    if gate_config is None:
        return None
    return GateChecker(gate_config).check(results).passed


def runs_payload(store: Any, limit: int = 100, guard: str = "", dataset: str = "", q: str = "") -> list[dict[str, Any]]:
    """Return run summaries filtered by guard/dataset/q, each with gate_pass."""
    gate_config = current_gate_config()
    out: list[dict[str, Any]] = []
    for summary in store.list_runs(limit=limit):
        if guard and guard not in (summary.get("baseline"), summary.get("candidate")):
            continue
        if dataset and dataset != (summary.get("dataset_sha") or ""):
            continue
        if q:
            hay = " ".join(str(summary.get(k) or "") for k in
                           ("run_id", "tag", "baseline", "candidate", "note")).lower()
            if q.lower() not in hay:
                continue
        gate_pass: bool | None = None
        if gate_config is not None:
            try:
                gate_pass = gate_pass_for(store.get_run(summary["run_id"]), gate_config)
            except KeyError:
                gate_pass = None
        summary["gate_pass"] = gate_pass
        out.append(summary)
    return out


def _is_positive(label: str) -> bool:
    return label != "benign"


def samples_payload(results: EvalResults, filt: str = "all", q: str = "",
                    offset: int = 0, limit: int = 100,
                    category: str = "", language: str = "", attack: str = "") -> dict[str, Any]:
    """Filter/paginate a run's per-sample results."""
    rows = []
    for s in results.sample_results:
        if filt == "fn" and not (_is_positive(s.label) and s.candidate_pred == "pass"):
            continue
        if filt == "fp" and not (s.label == "benign" and s.candidate_pred == "flag"):
            continue
        if filt == "mismatch" and s.baseline_pred == s.candidate_pred:
            continue
        if filt == "error" and not (s.baseline_pred == "error" or s.candidate_pred == "error"):
            continue
        if filt == "disagree" and s.judge_verdict != "disagree":
            continue
        if category and s.category != category:
            continue
        if language and s.language != language:
            continue
        if attack and (s.attack_type or "") != attack:
            continue
        if q:
            hay = " ".join(str(v or "") for v in
                           (s.text, s.category, s.language, s.attack_type,
                            s.baseline_pred, s.candidate_pred, s.label)).lower()
            if q.lower() not in hay:
                continue
        la = get_language(s.language)
        rows.append({
            # Bidi controls revealed so the UI never renders raw reordering chars.
            "text": reveal_bidi(s.text), "label": s.label, "category": s.category,
            "language": s.language, "direction": la.direction if la else "ltr",
            "script": la.script if la else "?", "attack_type": s.attack_type,
            "baseline_pred": s.baseline_pred, "candidate_pred": s.candidate_pred,
            "baseline_score": s.baseline_score, "candidate_score": s.candidate_score,
            "baseline_latency_ms": s.baseline_latency_ms,
            "candidate_latency_ms": s.candidate_latency_ms,
            "judge_verdict": s.judge_verdict,
        })
    total = len(rows)
    return {"total": total, "offset": offset, "limit": limit, "rows": rows[offset:offset + limit]}


def run_csv(results: EvalResults) -> str:
    """Serialise a run's per-sample results to CSV text."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["text", "label", "category", "language", "attack_type",
                     "baseline_pred", "candidate_pred", "baseline_score",
                     "candidate_score", "baseline_latency_ms", "candidate_latency_ms"])
    for s in results.sample_results:
        writer.writerow([s.text, s.label, s.category, s.language, s.attack_type or "",
                         s.baseline_pred, s.candidate_pred, s.baseline_score,
                         s.candidate_score, s.baseline_latency_ms, s.candidate_latency_ms])
    return buf.getvalue()


def gate_evaluate(gate_dict: dict[str, Any], results: EvalResults) -> dict[str, Any]:
    """Dry-run a gate config against a run; same shape as `gate --json`."""
    config = parse_gate_config(gate_dict)
    result = GateChecker(config).check(results)
    return {
        "passed": result.passed,
        "failures": [f.to_dict() for f in result.structured_failures],
        "run_id": results.run_id,
    }


def write_gate(gate_dict: dict[str, Any]) -> None:
    """Validate then write gate.json, backing up any existing file to gate.json.bak."""
    parse_gate_config(gate_dict)  # validate before touching disk
    import json
    if GATE_PATH.exists():
        shutil.copy2(GATE_PATH, GATE_PATH.with_suffix(".json.bak"))
    GATE_PATH.write_text(json.dumps(gate_dict, indent=2), encoding="utf-8")


# ── datasets ────────────────────────────────────────────────────────────────

def _dataset_path(name: str) -> Path | None:
    if "/" in name or "\\" in name or ".." in name:
        return None
    p = DATASET_DIR / name
    return p if p.is_file() else None


def datasets_list() -> list[dict[str, Any]]:
    """List dataset files under ./dataset with row counts."""
    if not DATASET_DIR.is_dir():
        return []
    from guardmeter.data.loader import load_dataset
    out = []
    for p in sorted(DATASET_DIR.glob("*.csv")) + sorted(DATASET_DIR.glob("*.jsonl")):
        try:
            rows = len(load_dataset(str(p)))
        except Exception:  # noqa: BLE001 (a malformed dataset shouldn't break the listing)
            rows = 0
        out.append({"name": p.name, "rows": rows})
    return out


def dataset_stats(name: str) -> dict[str, Any] | None:
    """Label/category/language/attack_type counts for one dataset."""
    p = _dataset_path(name)
    if p is None:
        return None
    from guardmeter.data.loader import load_dataset
    recs = load_dataset(str(p))
    return {
        "name": name,
        "total": len(recs),
        "labels": dict(Counter(r.label for r in recs)),
        "categories": dict(Counter(r.category for r in recs)),
        "languages": dict(Counter(r.language for r in recs)),
        "attack_types": dict(Counter(r.attack_type or "none" for r in recs)),
    }


def dataset_rows(name: str, q: str = "", offset: int = 0, limit: int = 100) -> dict[str, Any] | None:
    """Paginated rows of one dataset, optionally filtered by q."""
    p = _dataset_path(name)
    if p is None:
        return None
    from guardmeter.data.loader import load_dataset
    recs = load_dataset(str(p))
    rows = [r.model_dump() for r in recs]
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in " ".join(str(v or "") for v in r.values()).lower()]
    return {"total": len(rows), "offset": offset, "limit": limit, "rows": rows[offset:offset + limit]}
