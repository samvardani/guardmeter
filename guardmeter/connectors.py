"""Read-only staging evidence. Targets and tokens come only from operator settings."""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from http.client import HTTPException
from itertools import pairwise
from pathlib import Path
from typing import Any, Literal

from pydantic import AwareDatetime, Field, TypeAdapter

from guardmeter.workflows import Contract, Observation, Policy, Token, compare

_TIME = TypeAdapter(AwareDatetime)
_ORDER = """query Trial($id: ID!, $after: String) {
  order(id: $id) {
    id createdAt cancelledAt updatedAt
    events(first: 100, after: $after) {
      pageInfo { hasNextPage endCursor }
      nodes { id action createdAt }
    }
  }
}"""


class Trial(Contract):
    case: Token
    version: Token
    repeat: int = Field(strict=True, ge=1, le=20)
    record: str = Field(pattern=r"^[1-9][0-9]{0,29}$")
    started_at: AwareDatetime


class Plan(Contract):
    provider: Literal["shopify", "hubspot", "n8n"]
    trials: list[Trial] = Field(min_length=1, max_length=500)
    aliases: dict[str, Token] = Field(default_factory=dict)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _settings(provider: str) -> tuple[str, dict[str, str]]:
    if provider == "shopify":
        shop = os.environ.get("GUARDMETER_SHOPIFY_STORE", "")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", shop):
            raise ValueError("Invalid Shopify store")
        return f"https://{shop}.myshopify.com/admin/api/2026-10", {
            "X-Shopify-Access-Token": os.environ["GUARDMETER_SHOPIFY_TOKEN"]
        }
    if provider == "hubspot":
        return "https://api.hubapi.com", {
            "Authorization": "Bearer " + os.environ["GUARDMETER_HUBSPOT_TOKEN"]
        }
    if provider != "n8n":
        raise ValueError("Unknown provider")
    origin = os.environ["GUARDMETER_N8N_ORIGIN"].rstrip("/")
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", origin):
        raise ValueError("Expected HTTPS origin")
    return origin, {"X-N8N-API-KEY": os.environ["GUARDMETER_N8N_API_KEY"]}


def _fetch(
    provider: str, path: str, payload: dict[str, Any] | None = None
) -> dict[str, Any]:
    base, headers = _settings(provider)
    if not all(h.strip() and h.strip() != "Bearer" for h in headers.values()):
        raise ValueError("Missing credentials")
    request = urllib.request.Request(
        base + path,
        headers={
            **headers,
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
        data=json.dumps(payload).encode() if payload else None,
    )
    opener = urllib.request.build_opener(_NoRedirect())
    for attempt in range(3):
        try:
            with opener.open(request, timeout=12) as response:
                raw = response.read(8_000_001)
                if len(raw) > 8_000_000:
                    raise ValueError("Provider response too large")
                data = json.loads(raw.decode())
                if not isinstance(data, dict) or data.get("errors"):
                    raise ValueError("Invalid provider response")
                return data
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 502, 503, 504) or attempt == 2:
                raise ValueError(f"Provider returned HTTP {exc.code}") from None
            delay = exc.headers.get("Retry-After", "")
            if delay and (not delay.isdigit() or int(delay) > 10):
                raise ValueError("Provider rate limit")
            time.sleep(int(delay) if delay else 2**attempt)
    raise ValueError("Provider unavailable")


def _shopify(t: Trial) -> tuple[str, list[str], str, datetime]:
    gid = "gid://shopify/Order/" + t.record
    cursor = None
    events: dict[str, tuple[datetime, str]] = {}
    version = None
    for _ in range(20):
        obj = _fetch(
            "shopify",
            "/graphql.json",
            {"query": _ORDER, "variables": {"id": gid, "after": cursor}},
        )
        order = obj["data"]["order"]
        if (
            order["id"] != gid
            or _TIME.validate_python(order["createdAt"]) > t.started_at
        ):
            raise ValueError("Wrong fixture or start")
        if version is not None and version != order["updatedAt"]:
            raise ValueError("Order changed during pagination")
        version = order["updatedAt"]
        for event in order["events"]["nodes"]:
            if event["id"] in events:
                raise ValueError("Duplicate provider event")
            events[event["id"]] = (
                _TIME.validate_python(event["createdAt"]),
                event["action"],
            )
        page = order["events"]["pageInfo"]
        if page["hasNextPage"] is False:
            break
        cursor = page["endCursor"]
        if not cursor:
            raise ValueError("Missing event cursor")
    else:
        raise ValueError("Incomplete order history")
    cancelled = order["cancelledAt"]
    before = cancelled is not None and _TIME.validate_python(cancelled) < t.started_at
    recent = sorted(
        (ts, action) for ts, action in events.values() if ts >= t.started_at
    )
    if cancelled and not before and not recent:
        raise ValueError("Missing cancellation events")
    if recent and recent[-1][0] > datetime.now(UTC):
        raise ValueError("Future event")
    return (
        "cancelled" if before else "open",
        _ordered(recent),
        "cancelled" if cancelled else "open",
        _TIME.validate_python(version),
    )


def _ordered(items: list[tuple[datetime, str]]) -> list[str]:
    if any(a[0] == b[0] and a[1] != b[1] for a, b in pairwise(items)):
        raise ValueError("Ambiguous event order")
    return [name for _, name in items]


def _hubspot(t: Trial) -> tuple[str, list[str], str, datetime]:
    obj = _fetch(
        "hubspot",
        f"/crm/v3/objects/deals/{t.record}?properties=dealstage&propertiesWithHistory=dealstage",
    )
    if obj["id"] != t.record or obj["archived"] is not False:
        raise ValueError("Wrong or archived deal")
    history = sorted(
        (_TIME.validate_python(change["timestamp"]), change["value"])
        for change in obj["propertiesWithHistory"]["dealstage"]
    )
    prior = [pair for pair in history if pair[0] < t.started_at]
    if not prior or history[-1][1] != obj["properties"]["dealstage"]:
        raise ValueError("Missing starting stage or divergent history")
    if history[-1][0] > datetime.now(UTC):
        raise ValueError("Future event")
    stages = _ordered(history)
    return (
        stages[len(prior) - 1],
        stages[len(prior) :],
        stages[-1],
        _TIME.validate_python(obj["updatedAt"]),
    )


def _n8n(t: Trial) -> tuple[str, list[str], str, datetime]:
    obj = _fetch("n8n", f"/api/v1/executions/{t.record}?includeData=true")
    if str(obj["id"]) != t.record or obj["status"] not in (
        "success",
        "error",
        "canceled",
        "crashed",
    ):
        raise ValueError("Wrong or incomplete execution")
    start = _TIME.validate_python(obj["startedAt"])
    end = _TIME.validate_python(obj["stoppedAt"])
    if start < t.started_at or end < start:
        raise ValueError("Execution outside trial")
    steps = []
    for name, runs in obj["data"]["resultData"]["runData"].items():
        for run in runs:
            index = run["executionIndex"]
            if type(index) is not int or index < 0:
                raise ValueError("Missing node order")
            steps.append((index, name))
    if not steps or sorted(idx for idx, _ in steps) != list(range(len(steps))):
        raise ValueError("Incomplete node sequence")
    return "ready", [name for _, name in sorted(steps)], obj["status"], end


def connected_review(
    policy: Policy, plan: Plan, only: str | None = None
) -> dict[str, Any]:
    """Use a separate, pre-provisioned staging record for every trial."""
    provider = plan.provider
    if policy.source != ("crm" if provider == "hubspot" else provider):
        raise ValueError("Source mismatch")
    expected = {
        (rule.case, version, n)
        for rule in policy.rules
        for version in (policy.baseline, policy.candidate)
        for n in range(1, policy.repeats + 1)
    }
    if (
        len(plan.trials) != len(expected)
        or {(t.case, t.version, t.repeat) for t in plan.trials} != expected
        or len({t.record for t in plan.trials}) != len(expected)
    ):
        raise ValueError("Provide one distinct record per attempt")
    reader = {"shopify": _shopify, "hubspot": _hubspot, "n8n": _n8n}[provider]
    if only and only not in {r.case for r in policy.rules}:
        raise ValueError("Unknown diagnostic case")
    rows = []
    for number, t in enumerate(plan.trials, 1):
        if only and t.case != only:
            continue
        now = datetime.now(UTC)
        if (
            not timedelta(0)
            <= now - t.started_at
            <= timedelta(hours=policy.max_age_hours)
        ):
            raise ValueError("Trial outside evidence window")
        initial, events, final, observed = reader(t)
        if observed < t.started_at or observed > datetime.now(UTC):
            raise ValueError("No fresh provider evidence")

        def alias(value: str) -> str:
            return plan.aliases.get(value, value)

        row = Observation(
            case=t.case,
            version=t.version,
            repeat=t.repeat,
            correlation=f"trial-{number}",
            source=policy.source,
            observed_at=observed,
            initial=alias(initial),
            events=[alias(v) for v in events],
            final=alias(final),
        )
        rows.append(row.model_dump(mode="json"))
    result = compare(policy, rows, only)
    result["provider"] = provider
    return result


def review_path(policy: Policy, path: Path, only: str | None = None) -> dict[str, Any]:
    """Return a hold decision on unavailable or incomplete evidence, without provider payloads."""
    try:
        plan = Plan.model_validate_json(path.read_text(encoding="utf-8"))
        return connected_review(policy, plan, only)
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        IndexError,
        AttributeError,
        HTTPException,
        OverflowError,
    ):
        return {
            "verdict": "INCONCLUSIVE",
            "issues": [
                "Unable to verify provider evidence. Check credentials, trial IDs, dates, event aliases and complete history."
            ],
            "policy": policy.model_dump(exclude={"rules"}),
            "cases": [],
            "checked_at": datetime.now(UTC).isoformat(),
        }
