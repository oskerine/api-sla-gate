from __future__ import annotations

from pytest import MonkeyPatch

from api_sla_gate.core import runner
from api_sla_gate.core.assertions import Response
from api_sla_gate.core.config import AssertionSpec, Check
from api_sla_gate.core.engine import format_breaches
from api_sla_gate.core.http import Probe
from api_sla_gate.core.models import SLABudget


def _check(*, probes: int, warmup: int, budget: SLABudget | None) -> Check:
    return Check(
        name="warmup",
        method="GET",
        url="http://example.test/health",
        display_url="http://example.test/health",
        headers={},
        body=None,
        probes=probes,
        concurrency=1,
        timeout_ms=1000,
        assertions=AssertionSpec(status=200),
        budget=budget,
        warmup=warmup,
    )


def test_warmup_probes_excluded_from_stats_and_assertions(monkeypatch: MonkeyPatch) -> None:
    probes = [
        Probe(Response(500, {}, b"cold"), 9999.0),
        Probe(Response(503, {}, b"warming"), 9999.0),
        Probe(Response(200, {}, b"ok"), 10.0),
        Probe(Response(200, {}, b"ok"), 20.0),
        Probe(Response(200, {}, b"ok"), 30.0),
    ]
    monkeypatch.setattr(runner, "send", lambda *args, **kwargs: probes.pop(0))
    check = _check(
        probes=5,
        warmup=2,
        budget=SLABudget(p95_ms=50, max_error_rate=0.0, min_samples=3),
    )

    result = runner.run_check(check)

    assert result.passed
    assert result.sla.overall.count == 3
    assert result.sla.overall.errors == 0
    assert result.sla.overall.max_ms == 30.0
    assert result.assertion_failures == []
    assert result.probes_with_assertion_failures == 0
    assert [s.warmup for s in result.samples] == [True, True, False, False, False]
    assert result.to_dict()["warmup"] == 2


def test_breach_message_does_not_list_warmup_failures(monkeypatch: MonkeyPatch) -> None:
    probes = [
        Probe(Response(500, {}, b"cold"), 9999.0),
        Probe(Response(200, {}, b"ok"), 10.0),
    ]
    monkeypatch.setattr(runner, "send", lambda *args, **kwargs: probes.pop(0))
    check = _check(probes=2, warmup=1, budget=SLABudget(max_ms=5))

    result = runner.run_check(check)

    assert result.sla.overall.count == 1
    assert result.sla.overall.errors == 0
    assert result.assertion_failures == []
    text = format_breaches(result.sla, result.samples)
    assert "SLA budget breached" in text
    assert "Failed calls" not in text
