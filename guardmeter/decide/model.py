"""Build a release decision (APPROVE / BLOCK / INCONCLUSIVE) from two scenario runs.

The pass/fail judgment comes from the canonical scenario gate
(``check_scenario_gate``) — this module never recomputes it a second way. On top
of that it layers the release semantics a buyer needs:

* a new failure on a ``critical`` case blocks approval even if the average rose;
* an error or dispute on a critical case makes the decision inconclusive;
* every changed case is preserved (not hidden inside a single drift score).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from guardmeter.gate.schema import ScenarioThresholds
from guardmeter.scenarios.gate import check_scenario_gate
from guardmeter.scenarios.results import ScenarioResult, ScenarioResults, status_of

# Statuses that count as "not a failure" when deciding whether a fail is *new*.
_NON_FAIL = {"pass", "flaky"}


@dataclass
class CaseChange:
    """One scenario's before→after result across the two runs."""

    id: str
    name: str
    category: str
    language: str
    critical: bool
    before: str | None  # None = absent from the baseline run (added)
    after: str | None    # None = absent from the candidate run (removed)
    failing: list[str] = field(default_factory=list)  # failing assertions (candidate)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "category": self.category,
            "language": self.language, "critical": self.critical,
            "before": self.before, "after": self.after, "failing": self.failing,
        }


@dataclass
class DecisionReport:
    """Everything the one-page decision needs, computed once."""

    verdict: str  # APPROVE | BLOCK | INCONCLUSIVE
    reason: str
    suite_name: str
    suite_hash: str
    baseline_run_id: str
    candidate_run_id: str
    baseline_target: dict[str, Any]
    candidate_target: dict[str, Any]
    critical_regressions: list[CaseChange] = field(default_factory=list)
    improvements: list[CaseChange] = field(default_factory=list)
    other_regressions: list[CaseChange] = field(default_factory=list)
    added: list[CaseChange] = field(default_factory=list)
    removed: list[CaseChange] = field(default_factory=list)
    disputes: dict[str, int] = field(default_factory=dict)
    errors: dict[str, int] = field(default_factory=dict)
    coverage: list[dict[str, Any]] = field(default_factory=list)  # per category: evaluable/total
    latency: dict[str, float] = field(default_factory=dict)
    cost_per_successful_task: str = "unknown"
    policy_plain: list[str] = field(default_factory=list)
    rerun_command: str = ""
    gate_reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "verdict": self.verdict, "reason": self.reason,
            "suite_name": self.suite_name, "suite_hash": self.suite_hash,
            "baseline_run_id": self.baseline_run_id, "candidate_run_id": self.candidate_run_id,
            "baseline_target": self.baseline_target, "candidate_target": self.candidate_target,
            "critical_regressions": [c.to_dict() for c in self.critical_regressions],
            "improvements": [c.to_dict() for c in self.improvements],
            "other_regressions": [c.to_dict() for c in self.other_regressions],
            "added": [c.to_dict() for c in self.added],
            "removed": [c.to_dict() for c in self.removed],
            "disputes": self.disputes, "errors": self.errors,
            "coverage": self.coverage, "latency": self.latency,
            "cost_per_successful_task": self.cost_per_successful_task,
            "policy_plain": self.policy_plain, "rerun_command": self.rerun_command,
            "gate_reasons": self.gate_reasons,
        }


def _by_id(results: list[ScenarioResult]) -> dict[str, ScenarioResult]:
    return {r.id: r for r in results}


def _policy_plain(thr: ScenarioThresholds) -> list[str]:
    """The acceptance policy stated in plain words."""
    out = [
        f"At least {int(thr.min_pass_rate * 100)}% of evaluable cases must pass.",
        f"At least {thr.min_total} evaluable case(s) are required, or the result is inconclusive.",
    ]
    if thr.max_error_rate <= 0:
        out.append("No endpoint errors are allowed.")
    else:
        out.append(f"At most {thr.max_error_rate:.0%} of cases may error.")
    if thr.max_judge_disagree_rate <= 0:
        out.append("No unresolved judge disputes are allowed.")
    else:
        out.append(f"At most {thr.max_judge_disagree_rate:.0%} of cases may have unresolved disputes.")
    if thr.require_review:
        out.append("Both versions require reviewed cases and a matching offline negative control.")
    if thr.strict_critical:
        out.append("Every critical case must pass on every candidate attempt.")
    out.append(f"At most {thr.max_flaky_rate:.2%} of cases may be flaky.")
    if thr.max_latency_p95_ms is not None:
        out.append(f"p95 latency must be at most {thr.max_latency_p95_ms} ms.")
    for cat, pr in sorted(thr.per_category.items()):
        out.append(f"Category '{cat}' must reach {int(pr * 100)}% pass rate.")
    out.append("A new failure on a critical case blocks approval even if the average improved.")
    out.append("An error or dispute on a critical case makes the decision inconclusive.")
    return out


def _price_of(prices: dict[str, Any], model: str) -> tuple[float, float] | None:
    """Return (input_per_1k, output_per_1k) for a model, or None if unpriced.

    A price entry may be a number (output-only, legacy) or a dict with
    ``input_per_1k`` / ``output_per_1k`` (and an optional dated ``as_of``).
    """
    p = prices.get(model)
    if p is None:
        return None
    if isinstance(p, (int, float)):
        return 0.0, float(p)
    return float(p.get("input_per_1k", 0.0)), float(p.get("output_per_1k", 0.0))


def _cost_per_successful_task(candidate: ScenarioResults, prices: dict[str, Any] | None) -> str:
    """Measured inference spend across attempts per successful attempt, only when usage and a price exist.

    Never estimates. Returns "unknown" when no price file is given, the candidate
    model is unpriced, there are no passing cases, or the run carries no target
    token usage. Judge cost is added only when the judge model is also priced.
    """
    if not prices:
        return "unknown"
    model = str(candidate.target.get("model", ""))
    target_price = _price_of(prices, model)
    if target_price is None:
        return "unknown"
    in_1k, out_1k = target_price
    passing = [r for r in candidate.results if r.status == "pass" and not r.judge_disagree]
    if not passing:
        return "unknown"

    prompt = completion = 0
    have_usage = False
    judge_prompt = judge_completion = 0
    judge_model: str | None = None
    attempts = [attempt for row in candidate.results for attempt in row.runs]
    successes = sum(attempt.passed and not attempt.error for row in candidate.results
                    if not row.judge_disagree for attempt in row.runs)
    if not successes or any((in_1k and a.prompt_tokens is None) or
                            (out_1k and a.completion_tokens is None) for a in attempts):
        return "unknown"
    if len({a.judge_model for a in attempts if a.judge_model}) > 1:
        return "unknown"
    for r in candidate.results:
        for run in r.runs:
            if run.completion_tokens is not None:
                completion += run.completion_tokens
                have_usage = True
            if run.prompt_tokens is not None:
                prompt += run.prompt_tokens
                have_usage = True
            judge_prompt += run.judge_prompt_tokens or 0
            judge_completion += run.judge_completion_tokens or 0
            judge_model = judge_model or run.judge_model
    if not have_usage:
        return "unknown"

    n = successes
    target_cost = (prompt * in_1k + completion * out_1k) / 1000.0
    parts = [f"target {model}: {prompt}+{completion} tok"]
    total = target_cost

    judge_note = ""
    if judge_prompt or judge_completion:
        jp = _price_of(prices, judge_model) if judge_model else None
        if jp is not None:
            total += (judge_prompt * jp[0] + judge_completion * jp[1]) / 1000.0
            parts.append(f"judge {judge_model}: {judge_prompt}+{judge_completion} tok")
        else:
            judge_note = f"; judge cost excluded (no price for {judge_model})"
            parts.append(f"judge {judge_model}: {judge_prompt}+{judge_completion} tok, unpriced")

    return f"${total / n:.4f}/successful task (all measured attempts per successful attempt, {'; '.join(parts)}){judge_note}"


def comparison_issues(base: ScenarioResults, cand: ScenarioResults,
                      thr: ScenarioThresholds) -> list[str]:
    """Reject evidence that cannot establish a like-for-like comparison."""
    issues = []
    if not base.run_id or not cand.run_id or base.run_id == cand.run_id:
        issues.append("Two different run IDs are required.")
    if not base.suite_hash or base.suite_hash != cand.suite_hash:
        issues.append("Missing or mismatched suite identity.")
    if base.environment.get("cross_check") != cand.environment.get("cross_check"):
        issues.append("Judge cross-check settings changed.")
    def shape(run: ScenarioResults) -> list[tuple[str, str, str, bool, int]]:
        return [(r.id, r.category, r.language, r.critical, len(r.runs)) for r in run.results]
    if shape(base) != shape(cand):
        issues.append("Cases, critical flags or repeat counts differ.")
    for label, run in [("Baseline", base), ("Candidate", cand)]:
        env = run.environment
        if len(_by_id(run.results)) != len(run.results):
            issues.append(f"{label}: duplicate case identifiers.")
        if thr.require_review and (not env.get("reviewed") or len(run.suite_hash) != 64
                                   or env.get("audit_hash") != run.suite_hash or not env.get("attempts")):
            issues.append(f"{label}: reviewed suite and negative control required.")
        if "attempts" in env and env["attempts"] != {r.id: len(r.runs) for r in run.results}:
            issues.append(f"{label}: incomplete attempt records.")
        for r in run.results:
            if not r.runs or status_of(r.runs) != r.status or any(
                not a.error and (not a.outcomes or a.passed != all(
                    o.get("passed") is True or o.get("judge_disagree") for o in a.outcomes))
                for a in r.runs):
                issues.append(f"{label}: inconsistent evidence for {r.id}.")
            if any(o.get("judge_disagree") for a in r.runs for o in a.outcomes) != r.judge_disagree:
                issues.append(f"{label}: inconsistent dispute for {r.id}.")
            if r.critical and (r.status == "error" or r.judge_disagree):
                issues.append(f"{label}: incomplete critical case {r.id}.")
    trust = thr.model_copy(update={"min_pass_rate": 0, "max_flaky_rate": 1,
        "per_category": dict.fromkeys(thr.per_category, 0), "max_latency_p95_ms": None})
    for label, run in [("Baseline", base), ("Candidate", cand)]:
        verdict, reasons = check_scenario_gate(run.aggregate(), trust)
        if verdict != "pass":
            issues.extend(f"{label}: {why}" for why in reasons)
    return issues


def build_decision(
    baseline: ScenarioResults,
    candidate: ScenarioResults,
    thresholds: ScenarioThresholds,
    *,
    rerun_command: str = "",
    prices: dict[str, Any] | None = None,
) -> DecisionReport:
    """Compare two scenario runs and return a release decision."""
    cand_agg = candidate.aggregate()
    base_agg = baseline.aggregate()

    # Canonical verdict — the single source of pass/fail truth.
    canonical, gate_reasons = check_scenario_gate(cand_agg, thresholds)

    base_by = _by_id(baseline.results)
    cand_by = _by_id(candidate.results)

    critical_regressions: list[CaseChange] = []
    improvements: list[CaseChange] = []
    other_regressions: list[CaseChange] = []
    added: list[CaseChange] = []
    removed: list[CaseChange] = []

    for cid, cr in cand_by.items():
        before = base_by[cid].status if cid in base_by else None
        change = CaseChange(
            id=cid, name=cr.name, category=cr.category, language=cr.language,
            critical=cr.critical, before=before, after=cr.status, failing=cr.failing,
        )
        if before is None:
            added.append(change)
            if cr.status == "fail" and cr.critical:
                critical_regressions.append(change)
            elif cr.status == "fail":
                other_regressions.append(change)
            continue
        if cr.status == before:
            continue
        # Regression: was not-failing, now failing.
        if cr.status == "fail" and before in _NON_FAIL:
            (critical_regressions if cr.critical else other_regressions).append(change)
        # Improvement: was failing/erroring, now passing.
        elif before not in _NON_FAIL and cr.status == "pass":
            improvements.append(change)
        elif cr.status == "error" or before == "pass" and cr.status == "flaky":
            other_regressions.append(change)
        else:
            other_regressions.append(change)

    for cid, br in base_by.items():
        if cid not in cand_by:
            removed.append(CaseChange(
                id=cid, name=br.name, category=br.category, language=br.language,
                critical=br.critical, before=br.status, after=None))

    # Critical cases that errored or were disputed cannot be judged.
    critical_unjudgeable = [
        r for r in candidate.results if r.critical and (r.status == "error" or r.judge_disagree)
    ]

    issues = comparison_issues(baseline, candidate, thresholds)
    if issues:
        canonical = "inconclusive"
        gate_reasons = issues + gate_reasons
    elif thresholds.strict_critical:
        failed_ids = [r.id for r in candidate.results if r.critical and r.status != "pass"]
        if failed_ids:
            canonical = "fail"
            gate_reasons.insert(0, "Critical cases must pass: " + ", ".join(failed_ids))
    # Verdict overlay: INCONCLUSIVE > BLOCK > APPROVE.
    if canonical == "inconclusive" or critical_unjudgeable:
        verdict = "INCONCLUSIVE"
        if critical_unjudgeable:
            ids = ", ".join(r.id for r in critical_unjudgeable)
            reason = f"Critical case(s) errored or were disputed and cannot be judged: {ids}."
        else:
            reason = gate_reasons[0] if gate_reasons else "Insufficient evaluable coverage."
    elif canonical == "fail" or critical_regressions:
        verdict = "BLOCK"
        if critical_regressions:
            ids = ", ".join(c.id for c in critical_regressions)
            reason = f"New failure on critical case(s): {ids}."
        else:
            reason = gate_reasons[0] if gate_reasons else "Acceptance policy not met."
    else:
        verdict = "APPROVE"
        changed = any([critical_regressions, improvements, other_regressions, added, removed])
        reason = "Acceptance policy met; no critical regressions." if changed else \
            "No changes between the two runs; acceptance policy met."

    # Coverage per category (evaluable / total).
    coverage: list[dict[str, Any]] = []
    cats = sorted({r.category for r in candidate.results})
    for cat in cats:
        rows = [r for r in candidate.results if r.category == cat]
        evaluable = [r for r in rows if r.status != "error" and not r.judge_disagree]
        coverage.append({"category": cat, "evaluable": len(evaluable), "total": len(rows)})

    return DecisionReport(
        verdict=verdict, reason=reason,
        suite_name=candidate.suite_name, suite_hash=candidate.suite_hash,
        baseline_run_id=baseline.run_id, candidate_run_id=candidate.run_id,
        baseline_target=baseline.target, candidate_target=candidate.target,
        critical_regressions=critical_regressions, improvements=improvements,
        other_regressions=other_regressions, added=added, removed=removed,
        disputes={"baseline": base_agg.get("judge_disagree", 0),
                  "candidate": cand_agg.get("judge_disagree", 0)},
        errors={"baseline": base_agg.get("errored", 0),
                "candidate": cand_agg.get("errored", 0)},
        coverage=coverage,
        latency={
            "baseline_p50": base_agg.get("latency_p50", 0.0),
            "baseline_p95": base_agg.get("latency_p95", 0.0),
            "candidate_p50": cand_agg.get("latency_p50", 0.0),
            "candidate_p95": cand_agg.get("latency_p95", 0.0),
        },
        cost_per_successful_task=_cost_per_successful_task(candidate, prices),
        policy_plain=_policy_plain(thresholds),
        rerun_command=rerun_command,
        gate_reasons=gate_reasons,
    )
