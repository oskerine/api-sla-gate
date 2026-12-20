"""Run the checks of a gate config and evaluate assertions and SLA budgets."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from .assertions import (
    AssertionFailure,
    Response,
    run_assertions,
    status_matches,
    validate_assertions,
)
from .config import Check, GateConfig
from .engine import evaluate
from .errors import ConfigError
from .http import Probe, send
from .models import EvaluationResult, Sample


@dataclass
class CheckResult:
    check: Check
    samples: list[Sample]
    sla: EvaluationResult
    assertion_failures: list[AssertionFailure] = field(default_factory=list)
    """Distinct assertion failures, with the number of probes that had each one."""
    failure_counts: dict[tuple[str, str], int] = field(default_factory=dict)
    probes_with_assertion_failures: int = 0

    @property
    def sla_breached(self) -> bool:
        return self.check.budget is not None and not self.sla.passed

    @property
    def passed(self) -> bool:
        return not self.assertion_failures and not self.sla_breached

    @property
    def verdict(self) -> str:
        return "pass" if self.passed else "fail"

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.check.name,
            "method": self.check.method,
            "url": self.check.display_url,
            "verdict": self.verdict,
            "probes": self.check.probes,
            "warmup": self.check.warmup,
            "concurrency": self.check.concurrency,
            "sla": self.sla.to_dict(),
            "assertion_failures": [
                {
                    "assertion": f.assertion,
                    "message": f.message,
                    "probes": self.failure_counts.get((f.assertion, f.message), 1),
                }
                for f in self.assertion_failures
            ],
            "probes_with_assertion_failures": self.probes_with_assertion_failures,
            "samples": [s.to_dict() for s in self.samples],
        }


@dataclass
class GateResult:
    config_path: str
    checks: list[CheckResult]
    duration_ms: float

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)

    @property
    def total_checks(self) -> int:
        return len(self.checks)

    @property
    def failed_checks(self) -> int:
        return sum(1 for c in self.checks if not c.passed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": "api-sla-gate",
            "config": self.config_path,
            "passed": self.passed,
            "total_checks": self.total_checks,
            "failed_checks": self.failed_checks,
            "duration_ms": round(self.duration_ms, 1),
            "percentile_method": "nearest-rank",
            "checks": [c.to_dict() for c in self.checks],
        }


def _sample_ok(check: Check, response: Response) -> bool:
    """A probe counts as successful unless it failed at transport level or returned an error status.

    When the check asserts a status, a status that satisfies the assertion is successful
    even if it is 4xx (for example an asserted 404). Otherwise status >= 400 is an error.
    """
    if response.status_code is None:
        return False
    if check.assertions.status is not None:
        return status_matches(response.status_code, check.assertions.status)
    return response.status_code < 400


def run_check(check: Check) -> CheckResult:
    def one(_: int) -> Probe:
        return send(check.method, check.url, check.headers, check.body, check.timeout_ms)

    if check.concurrency > 1:
        with ThreadPoolExecutor(max_workers=check.concurrency) as pool:
            probes = list(pool.map(one, range(check.probes)))
    else:
        probes = [one(i) for i in range(check.probes)]

    label = check.name
    samples = [
        Sample(
            endpoint=label,
            duration_ms=p.duration_ms,
            ok=_sample_ok(check, p.response),
            status_code=p.response.status_code,
            error=p.response.error,
            warmup=index < check.warmup,
        )
        for index, p in enumerate(probes)
    ]

    counts: dict[tuple[str, str], int] = {}
    order: list[tuple[str, str]] = []
    probes_failed = 0
    for index, probe in enumerate(probes):
        if index < check.warmup:
            continue
        failures = run_assertions(check.assertions, probe.response)
        if failures:
            probes_failed += 1
        for failure in failures:
            key = (failure.assertion, failure.message)
            if key not in counts:
                order.append(key)
            counts[key] = counts.get(key, 0) + 1

    sla = evaluate(check.name, samples, check.budget)
    return CheckResult(
        check=check,
        samples=samples,
        sla=sla,
        assertion_failures=[AssertionFailure(a, m) for a, m in order],
        failure_counts=counts,
        probes_with_assertion_failures=probes_failed,
    )


def validate_config(config: GateConfig) -> None:
    for check in config.checks:
        try:
            validate_assertions(check.assertions, f"check {check.name!r}")
        except ConfigError as exc:
            raise ConfigError(config.secrets.redact(str(exc))) from None


def run_gate(config: GateConfig) -> GateResult:
    validate_config(config)
    start = time.perf_counter()
    results = [run_check(check) for check in config.checks]
    return GateResult(
        config_path=config.source,
        checks=results,
        duration_ms=(time.perf_counter() - start) * 1000.0,
    )
