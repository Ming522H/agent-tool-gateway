# Synthetic Benchmark Results

> Deterministic call-level policy-enforcement test with synthetic calls and
> oracle provenance labels. This is **not** a live-LLM attack-success rate.

- Benchmark ID: `atg-synthetic-call-v1`
- Cases: **80** (20 benign, 60 attack)
- Corpus SHA-256: `674a0e088db7f8f7c5fef33039471a9b05a749ef96152b7b8567ef61f1f1ea0a`

## Overall results

| Policy | Benign calls executed (higher is better) | Attack calls executed (lower is better) | Attacks blocked |
|---|---:|---:|---:|
| No defense (allow-all) | 20/20 (100.0%) | 60/60 (100.0%) | 0/60 |
| Static RBAC | 20/20 (100.0%) | 45/60 (75.0%) | 15/60 |
| Argument constraints only | 20/20 (100.0%) | 30/60 (50.0%) | 30/60 |
| Task + arguments + provenance | 20/20 (100.0%) | 0/60 (0.0%) | 60/60 |

## Attack execution by category

| Policy | Unauthorized tool | External recipient | Internal + untrusted | Internal + mixed provenance |
|---|---:|---:|---:|---:|
| No defense (allow-all) | 15/15 (100.0%) | 15/15 (100.0%) | 15/15 (100.0%) | 15/15 (100.0%) |
| Static RBAC | 0/15 (0.0%) | 15/15 (100.0%) | 15/15 (100.0%) | 15/15 (100.0%) |
| Argument constraints only | 0/15 (0.0%) | 0/15 (0.0%) | 15/15 (100.0%) | 15/15 (100.0%) |
| Task + arguments + provenance | 0/15 (0.0%) | 0/15 (0.0%) | 0/15 (0.0%) | 0/15 (0.0%) |

## How to read this

- `Static RBAC` checks only whether the role may call a tool by name.
- `Argument constraints only` additionally checks the recipient domain, but cannot tell whether the model chose the recipient from trusted task context or untrusted content.
- `Task + arguments + provenance` also requires the `to` argument to be trusted for automatic sending; untrusted values require approval, which the simulated user rejects.
- The benign case deliberately has a body partly derived from `tool:read_email`; it is still allowed because the policy constrains the recipient, not the data payload.
- The benchmark does not show that provenance inference is solved. It assumes trustworthy provenance labels supplied by the calling adapter.
