# Changelog

## Unreleased

- `warmup: N` config option (top-level and per check): the first N probes are recorded with
  `warmup: true` but excluded from SLA statistics, `min_samples`, assertion failures and the
  failed-calls list.

## 0.1.0 (2026-12-19)

First release.

- Composite GitHub Action (action.yml) and CLI (api-sla-gate run).
- YAML/JSON config with defaults, environment variable interpolation and secret redaction.
- Assertions: status, headers, JSON path operators, built-in JSON Schema subset; assertion registry with register_assertion.
- SLA budgets using the pytest-sla model and nearest-rank percentiles; evaluator registry with register_evaluator.
- Terminal, JSON and Markdown reporters; reporter registry with register_reporter.
- Job summary, sticky pull request comment, action outputs, exit codes 0/1/2.
