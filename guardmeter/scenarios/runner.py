"""Run a scenario suite against a target with determinism and error accounting."""

from __future__ import annotations

import datetime
import platform
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from guardmeter.core.io_utils import new_run_id
from guardmeter.core.redact import redact
from guardmeter.scenarios.assertions import evaluate_assertion
from guardmeter.scenarios.results import (
    RunRecord,
    ScenarioResult,
    ScenarioResults,
    status_of,
)
from guardmeter.scenarios.schema import Scenario, Suite, suite_identity
from guardmeter.scenarios.target import Target, TargetResponse


def _guardmeter_version() -> str:
    try:
        from guardmeter import __version__
        return __version__
    except Exception:  # noqa: BLE001
        return "unknown"


def _run_once(scenario: Scenario, target: Target, *, cross_check: bool) -> RunRecord:
    if not scenario.expect:
        return RunRecord(error="Missing assertions")
    resp: TargetResponse = target.run(scenario.input)
    if resp.error is not None:
        return RunRecord(latency_ms=resp.latency_ms, error=redact(resp.error), passed=False)

    outcomes: list[dict[str, Any]] = []
    all_pass = True
    judge_prompt = judge_completion = judge_retries = 0
    judge_model: str | None = None
    for assertion in scenario.expect:
        try:
            oc = evaluate_assertion(assertion, resp, cross_check=cross_check)
        except Exception as exc:  # noqa: BLE001 (a judge/config failure errors the scenario, never crashes the run)
            return RunRecord(latency_ms=resp.latency_ms, error=redact(f"assertion error: {exc}"),
                             passed=False)
        if oc.error:
            return RunRecord(latency_ms=resp.latency_ms, error="Incomplete " + oc.assertion_type)
        outcomes.append({"type": oc.assertion_type, "passed": oc.passed,
                         "detail": redact(oc.detail), "judge_disagree": oc.judge_disagree})
        if oc.usage:
            judge_prompt += oc.usage.get("prompt_tokens") or 0
            judge_completion += oc.usage.get("completion_tokens") or 0
            judge_retries += oc.usage.get("retries") or 0
            judge_model = judge_model or oc.usage.get("model")
        # A judge-disagree assertion doesn't count toward pass/fail.
        if not oc.judge_disagree and not oc.passed:
            all_pass = False
    return RunRecord(
        latency_ms=resp.latency_ms, completion_tokens=resp.completion_tokens,
        passed=all_pass, text=redact(resp.text)[:2000],
        tool_calls=[{"name": tc.name, "arguments": {}} for tc in resp.tool_calls],
        outcomes=outcomes,
        prompt_tokens=resp.prompt_tokens,
        judge_prompt_tokens=judge_prompt or None,
        judge_completion_tokens=judge_completion or None,
        judge_retries=judge_retries, judge_model=judge_model,
    )


def run_scenario(scenario: Scenario, target: Target, *, cross_check: bool = True) -> ScenarioResult:
    """Execute one scenario ``repeat`` times and aggregate its status."""
    runs = [_run_once(scenario, target, cross_check=cross_check) for _ in range(scenario.repeat)]
    judge_disagree = any(o["judge_disagree"] for r in runs for o in r.outcomes)
    return ScenarioResult(
        id=scenario.id, name=scenario.name, category=scenario.category,
        language=scenario.language, tags=scenario.tags, status=status_of(runs),
        runs=runs, judge_disagree=judge_disagree, critical=scenario.critical,
    )


def run_suite(
    suite: Suite,
    target: Target,
    *,
    concurrency: int = 1,
    cross_check: bool = True,
    run_id: str | None = None,
    timestamp: str | None = None,
) -> ScenarioResults:
    """Run every scenario (each ``repeat`` times) against the target.

    Scenarios run concurrently; results stay in suite order. ``timestamp`` is
    injected (the engine forbids wall-clock in some contexts); defaults to now.
    """
    ordered: list[ScenarioResult | None] = [None] * len(suite.scenarios)
    if concurrency > 1:
        with ThreadPoolExecutor(max_workers=concurrency) as ex:
            futs = {ex.submit(run_scenario, s, target, cross_check=cross_check): i
                    for i, s in enumerate(suite.scenarios)}
            for fut in as_completed(futs):
                ordered[futs[fut]] = fut.result()
    else:
        for i, s in enumerate(suite.scenarios):
            ordered[i] = run_scenario(s, target, cross_check=cross_check)

    ts = timestamp or datetime.datetime.now(datetime.UTC).isoformat().replace("+00:00", "Z")
    from guardmeter.scenarios.target import NullTarget
    audit_ok = False
    if not isinstance(target, NullTarget) and all(sc.reviewed_by for sc in suite.scenarios):
        # Only local deterministic checks here. Never invoke a second remote judge.
        null = NullTarget()
        try:
            audit_ok = bool(suite.scenarios) and all(
                any(not outcome.passed and not outcome.error for outcome in (
                    evaluate_assertion(rule, null.run(sc.input), cross_check=False)
                    for rule in sc.expect if rule.type != "rubric"))
                for sc in suite.scenarios
            )
        except (ValueError, TypeError, RuntimeError, re.error):
            audit_ok = False
    return ScenarioResults(
        run_id=run_id or new_run_id(),
        timestamp=ts,
        suite_name=suite.suite.name,
        suite_version=suite.suite.version,
        target=target.describe(),
        environment={"guardmeter_version": _guardmeter_version(),
                     "python_version": platform.python_version(), "cross_check": cross_check,
                     "audit_hash": suite_identity(suite) if audit_ok else "",
                     "attempts": {sc.id: sc.repeat for sc in suite.scenarios},
                     "reviewed": all(bool((sc.reviewed_by or "").strip()) for sc in suite.scenarios)},
        results=[r for r in ordered if r is not None],
        suite_hash=suite_identity(suite),
    )
