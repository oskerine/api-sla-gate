from __future__ import annotations

import json
from pathlib import Path

import pytest

from api_sla_gate.core.config import Secrets, interpolate, load_config
from api_sla_gate.core.errors import ConfigError


def write(tmp_path: Path, text: str, name: str = "sla-gate.yml") -> Path:
    p = tmp_path / name
    p.write_text(text)
    return p


def test_interpolation_forms() -> None:
    s = Secrets()
    env = {"TOKEN": "abc123", "HOST": "example.com"}
    text = "Bearer ${TOKEN} $HOST ${MISSING_ONE:-fallback} $$HOME"
    assert interpolate(text, env, s, "w") == "Bearer abc123 example.com fallback $HOME"
    assert len(s) == 2
    assert s.redact("abc123 and example.com") == "*** and ***"


def test_interpolation_missing_variable() -> None:
    with pytest.raises(ConfigError, match="environment variable NOPE is not set"):
        interpolate("${NOPE}", {}, Secrets(), "cfg")


def test_yaml_config_and_defaults(tmp_path: Path) -> None:
    cfg = load_config(
        write(
            tmp_path,
            """
base_url: http://localhost:8000/
headers:
  Authorization: Bearer ${TOKEN}
probes: 3
timeout_ms: 2000
sla:
  p95_ms: 500
checks:
  - name: health
    path: /health
  - path: /items
    method: post
    json: {a: 1}
    probes: 1
    sla:
      p99_ms: 100
  - name: ext
    url: https://other.example/x
    sla: false
""",
        ),
        env={"TOKEN": "s3cr3t-value"},
    )
    health, items, ext = cfg.checks
    assert health.url == "http://localhost:8000/health"
    assert health.probes == 3 and health.timeout_ms == 2000
    assert health.headers["Authorization"] == "Bearer s3cr3t-value"
    assert health.budget is not None and health.budget.p95_ms == 500
    assert items.name == "POST /items" and items.method == "POST"
    assert items.body == b'{"a": 1}' and items.headers["Content-Type"] == "application/json"
    assert items.budget is not None
    assert items.budget.p95_ms == 500 and items.budget.p99_ms == 100
    assert ext.budget is None
    assert cfg.secrets.redact("s3cr3t-value") == "***"


def test_json_config_and_base_url_override(tmp_path: Path) -> None:
    data = {"endpoints": [{"path": "/health"}]}
    cfg = load_config(
        write(tmp_path, json.dumps(data), "gate.json"), base_url="http://127.0.0.1:9", env={}
    )
    assert cfg.checks[0].url == "http://127.0.0.1:9/health"


def test_secret_in_url_is_redacted_in_display(tmp_path: Path) -> None:
    cfg = load_config(
        write(tmp_path, "base_url: ${BASE}\nchecks:\n  - path: /x?key=${KEY}\n"),
        env={"BASE": "http://internal-host", "KEY": "topsecret"},
    )
    assert cfg.checks[0].url == "http://internal-host/x?key=topsecret"
    assert "topsecret" not in cfg.checks[0].display_url
    assert "internal-host" not in cfg.checks[0].display_url


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("checks: []", "non-empty"),
        ("checks:\n  - name: a", "path or url"),
        ("checks:\n  - path: /a", "needs a base_url"),
        ("base_url: http://x\nchecks:\n  - path: /a\n    bogus: 1", "unknown key"),
        ("base_url: http://x\nfoo: 1\nchecks:\n  - path: /a", "unknown top-level"),
        ("base_url: http://x\nchecks:\n  - path: /a\n    method: FETCH", "unsupported method"),
        ("base_url: http://x\nchecks:\n  - path: /a\n    probes: 0", "greater than 0"),
        (
            "base_url: http://x\nchecks:\n  - path: /a\n    sla: {max_error_rate: 5}",
            "between 0 and 1",
        ),
        (
            "base_url: http://x\nchecks:\n  - path: /a\n    sla: {p42_ms: 5}",
            "Unknown SLA budget",
        ),
        ("base_url: http://x\nchecks:\n  - path: /a\n  - path: /a", "duplicate check name"),
        ("- 1\n- 2", "mapping at the top level"),
        ("base_url: ftp://x\nchecks:\n  - path: /a", "http://"),
    ],
)
def test_invalid_configs(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(write(tmp_path, text), env={})


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.yml")


def test_parse_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Cannot parse"):
        load_config(write(tmp_path, "checks: [unclosed"))


def test_warmup_is_inherited_and_overridden(tmp_path: Path) -> None:
    cfg = load_config(
        write(
            tmp_path,
            """
base_url: http://x
probes: 4
warmup: 1
checks:
  - name: inherited
    path: /a
  - name: overridden
    path: /b
    warmup: 2
  - name: disabled
    path: /c
    warmup: 0
""",
        )
    )
    inherited, overridden, disabled = cfg.checks
    assert (inherited.probes, inherited.warmup) == (4, 1)
    assert (overridden.probes, overridden.warmup) == (4, 2)
    assert (disabled.probes, disabled.warmup) == (4, 0)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("base_url: http://x\nwarmup: -1\nchecks:\n  - path: /a", "non-negative integer"),
        ("base_url: http://x\nwarmup: true\nchecks:\n  - path: /a", "non-negative integer"),
        (
            "base_url: http://x\nprobes: 2\nwarmup: 2\nchecks:\n  - path: /a",
            "must be smaller than probes",
        ),
        (
            "base_url: http://x\nprobes: 2\nchecks:\n  - path: /a\n    warmup: 3",
            "must be smaller than probes",
        ),
    ],
)
def test_invalid_warmup_configs(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_config(write(tmp_path, text), env={})
