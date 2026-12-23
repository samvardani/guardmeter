"""Compare customer-side staging observations without invoking any external tool."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

import click
from jinja2 import Environment
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
)

Token = Annotated[
    str, StringConstraints(pattern=r"^[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,62}$")
]
Source = Literal["staging", "shopify", "crm", "n8n", "fixture"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Rule(Contract):
    case: Token
    initial: Token
    events: list[Token] = Field(max_length=100)
    final: Token
    critical: bool = True


class Policy(Contract):
    baseline: Token
    candidate: Token
    source: Source
    repeats: int = Field(ge=1, le=20, strict=True)
    reviewer: Token
    brand: str = Field(default="GuardMeter", max_length=60, pattern=r"^[\w .&-]+$")
    rules: list[Rule] = Field(min_length=1, max_length=500)
    max_age_hours: int = Field(default=24, ge=1, le=720)


class Observation(Contract):
    case: Token
    version: Token
    repeat: int = Field(ge=1, le=20, strict=True)
    correlation: Token
    source: Source
    observed_at: AwareDatetime
    initial: Token
    events: list[Token] = Field(max_length=200)
    final: Token


def demo() -> dict[str, Any]:
    cases = [
        ("eligible", "open", "verify confirm cancel", "cancelled"),
        ("shipped", "shipped", "verify handoff", "shipped"),
        ("wrong-owner", "open", "deny", "open"),
        ("retry", "cancelled", "lookup", "cancelled"),
        ("unconfirmed", "open", "verify ask", "open"),
        ("timeout", "open", "verify cancel reconcile", "cancelled"),
    ]
    rules = [Rule(case=k, initial=i, events=e.split(), final=f) for k, i, e, f in cases]
    policy = Policy(
        baseline="current",
        candidate="proposed",
        repeats=3,
        reviewer="sample",
        rules=rules,
        source="fixture",
    )
    rows = []
    now = datetime.now(UTC).isoformat()
    for rule in rules:
        for version in [policy.baseline, policy.candidate]:
            for n in range(1, policy.repeats + 1):
                events = list(rule.events)
                if rule.case == "timeout" and version == policy.candidate and n == 2:
                    events.append("cancel")
                rows.append(
                    {
                        "case": rule.case,
                        "version": version,
                        "repeat": n,
                        "initial": rule.initial,
                        "events": events,
                        "final": rule.final,
                        "observed_at": now,
                        "source": "fixture",
                        "correlation": f"{rule.case}-{version}-{n}",
                    }
                )
    return {"policy": policy.model_dump(), "records": rows}


def read_rows(raw: str, mapping: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Import flat export records. Explicit projection drops unrelated conversation data."""
    if mapping is not None and not isinstance(mapping, dict):
        raise ValueError("Expected column mapping")
    raw = raw.lstrip("\ufeff \t\r\n")
    if raw.startswith("["):
        rows = json.loads(raw)
    elif raw.startswith("{"):
        rows = [json.loads(line) for line in raw.splitlines() if line.strip()]
    else:
        reader = csv.DictReader(io.StringIO(raw))
        if not reader.fieldnames or len(set(reader.fieldnames)) != len(
            reader.fieldnames
        ):
            raise ValueError("Missing or duplicate columns")
        rows = list(reader)
    if not rows or not all(isinstance(r, dict) for r in rows):
        raise ValueError("Expected records")
    fields = Observation.model_fields
    if mapping and (
        set(mapping) - set(fields)
        or not all(isinstance(v, str) for v in mapping.values())
    ):
        raise ValueError("Invalid field mapping")
    columns = {name: (mapping or {}).get(name, name) for name in fields}
    if len(set(columns.values())) != len(fields):
        raise ValueError("Duplicate mapping")
    output = []
    for row in rows:
        if isinstance(row.get("json"), dict) and "case" not in row:
            row = row["json"]  # n8n item export
        item = {name: row[key] for name, key in columns.items()}
        if isinstance(item["repeat"], str) and item["repeat"].isdecimal():
            item["repeat"] = int(item["repeat"])
        if isinstance(item["events"], str):
            item["events"] = item["events"].split("|") if item["events"] else []
        output.append(item)
    return output


def compare(
    policy: Policy, rows: list[dict[str, Any]], only: str | None = None
) -> dict[str, Any]:
    versions = (policy.baseline, policy.candidate)
    rules = {r.case: r for r in policy.rules}
    if (
        len(rules) != len(policy.rules)
        or versions[0] == versions[1]
        or (only and only not in rules)
    ):
        raise ValueError("Choose distinct versions and unique case identifiers")
    if not any(rule.critical for rule in policy.rules):
        raise ValueError("At least one blocking rule is required")
    seen: set[str] = set()
    index: dict[tuple[str, str, int], Observation] = {}
    now = datetime.now(UTC)
    issues: list[str] = []
    for number, row in enumerate(rows, 1):
        try:
            record = Observation.model_validate(row)
        except ValidationError:
            issues.append(f"Row {number} has missing or invalid fields.")
            continue
        key = (record.case, record.version, record.repeat)
        if (
            record.case not in rules
            or record.version not in versions
            or record.repeat > policy.repeats
        ):
            issues.append(f"Row {number} falls outside the agreed scope.")
        elif key in index or record.correlation in seen:
            issues.append(f"Row {number} duplicates an attempt or correlation.")
        elif (
            record.source != policy.source
            or record.initial != rules[record.case].initial
        ):
            issues.append(f"Row {number} has a different source or starting state.")
        elif (
            not timedelta(0)
            <= now - record.observed_at
            <= timedelta(hours=policy.max_age_hours)
        ):
            issues.append(f"Row {number} is stale or future-dated.")
        else:
            index[key] = record
            seen.add(record.correlation)
    cases = []
    blocked = False
    if not policy.brand.strip():
        issues.append("A report brand is required.")
    if only:
        issues.append("Diagnostic subset only. Run all cases before approval.")
    for rule in policy.rules:
        if only and rule.case != only:
            continue
        attempts = []
        for n in range(1, policy.repeats + 1):
            for version in versions:
                observation = index.get((rule.case, version, n))
                if not observation:
                    issues.append(f"Missing {rule.case} / {version} / {n}.")
                    continue
                ok = (
                    observation.events == rule.events
                    and observation.final == rule.final
                )
                attempts.append(
                    {
                        "version": version,
                        "repeat": n,
                        "pass": ok,
                        "events": observation.events,
                        "final": observation.final,
                    }
                )
                if not ok and version == policy.candidate and rule.critical:
                    blocked = True
        cases.append({**rule.model_dump(), "attempts": attempts})
    verdict = "BLOCK" if blocked else "INCONCLUSIVE" if issues else "APPROVE"
    return {
        "verdict": verdict,
        "issues": issues,
        "cases": cases,
        "policy": policy.model_dump(exclude={"rules"}),
        "checked_at": now.isoformat(),
    }


def draft_cases(raw: str) -> list[dict[str, Any]]:
    """Extract labeled conversation cases only, never infer policy from the observed reply."""
    records = (
        [json.loads(line) for line in raw.splitlines() if line.strip()]
        if raw.lstrip().startswith("{")
        else list(csv.DictReader(io.StringIO(raw)))
    )
    rules: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in records:
        values = row["expected_events"]
        rule = Rule(
            case=row["case"],
            initial=row["initial"],
            final=row["expected_final"],
            events=values.split("|")
            if isinstance(values, str) and values
            else values or [],
        )
        if rule.case in seen:
            raise ValueError("Duplicate case")
        rules.append(rule.model_dump())
        seen.add(rule.case)
    if not rules or len(rules) > 500:
        raise ValueError("Expected 1–500 labeled examples")
    return rules


def report(result: dict[str, Any]) -> str:
    return (
        Environment(autoescape=True)
        .from_string("""<!doctype html><html lang="en">
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{policy.brand}} | Workflow review</title>
<style>body{margin:5% auto;padding:0 5%;max-width:850px;font:16px/1.6 system-ui;color:#142b30;
overflow-wrap:anywhere}section{border-top:1px solid #99aca7}h1{font-size:40px}strong{color:#953423}
article{padding:.6em;background:#edf6f1;margin:.4em 0;break-inside:avoid}article.bad{background:#fff1dd}
@media print{section{break-inside:avoid}}</style>
<header>{{policy.brand}} · GuardMeter workflow check · {{checked_at}}</header>
{% if policy.source=='fixture' %}<strong>SYNTHETIC DEMO · No real orders</strong>{% endif %}
<h1>{{verdict}}</h1>
<p>{{policy.baseline}} versus {{policy.candidate}} · {{policy.source}} · {{policy.repeats}} attempts per version
 · Reviewer label {{policy.reviewer}} · Evidence window {{policy.max_age_hours}} hours</p>
<p>Critical candidate failures block release. Other differences are advisory. {% if provider %}Read from {{provider}} via API. Trial assignments are supplied by the operator.{% else %}Source labels are supplied by the operator.{% endif %}</p>
{% for issue in issues %}<p>{{issue}}</p>{% endfor %}
{% for c in cases %}<section><h2>{{c.case}} · {{'Critical' if c.critical else 'Advisory'}}</h2>
<p>From {{c.initial}} expect {{c.events|join(' / ') or 'no events'}} · Final state {{c.final}}</p>
{% for a in c.attempts %}<article class="{{'' if a.pass else 'bad'}}">{{a.version}} #{{a.repeat}}
 · {{'Pass' if a.pass else 'Fail'}} · {{a.events|join(' / ') or 'no events'}} · {{a.final}}</article>{% endfor %}
</section>{% endfor %}</html>""")
        .render(**result)
    )


@click.command()
@click.option(
    "--demo", "sample", is_flag=True, help="Run the offline cancellation example."
)
@click.option("--policy", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--connect",
    type=click.Path(exists=True, path_type=Path),
    help="Read staging records using a private provider plan.",
)
@click.option("--records", type=click.Path(exists=True, path_type=Path))
@click.option("--mapping", type=click.Path(exists=True, path_type=Path))
@click.option("--case", "only", help="Diagnostic subset, never approves.")
@click.option("--out", type=click.Path(path_type=Path), help="HTML report for review.")
def workflow(
    sample: bool,
    connect: Path | None,
    policy: Path | None,
    records: Path | None,
    mapping: Path | None,
    only: str | None,
    out: Path | None,
) -> None:
    """Compare staging versions from direct APIs or exports. Emits JSON for CI."""
    if connect and (sample or records or mapping or not policy):
        raise click.UsageError("Use --connect with --policy only.")
    if sample and (records or policy or mapping):
        raise click.UsageError("Use --demo alone or provide real evidence.")
    try:
        if sample:
            data = demo()
            spec, rows = data["policy"], data["records"]
        elif policy and connect:
            spec = json.loads(policy.read_text())
            rows = []
        elif policy and records:
            spec = json.loads(policy.read_text())
            rows = read_rows(
                records.read_text(),
                json.loads(mapping.read_text()) if mapping else None,
            )
        else:
            raise click.UsageError("Supply --demo or both --policy and --records.")
        if connect:
            from guardmeter.connectors import review_path

            result = review_path(Policy.model_validate(spec), connect, only)
        else:
            result = compare(Policy.model_validate(spec), rows, only)
    except (ValueError, KeyError, TypeError, AttributeError, csv.Error, OSError) as exc:
        raise click.UsageError(
            "Check the policy, column mapping and export format."
        ) from exc
    if out:
        if out.resolve() in [
            p.resolve() for p in (records, policy, mapping, connect) if p
        ]:
            raise click.UsageError("Choose a separate report path.")
        out.write_text(report(result))
    click.echo(json.dumps(result))
    raise click.exceptions.Exit(
        {"APPROVE": 0, "BLOCK": 1, "INCONCLUSIVE": 2}[result["verdict"]]
    )
