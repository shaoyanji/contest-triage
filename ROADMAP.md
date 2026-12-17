# Roadmap

## v0.0.1 — current

The checklist and the ranking. Everything a contest hour needs before you start reading code.

- [x] regex-based Solidity extraction for supported `require`, `assert`, and `revert` forms, with captured messages and inferred function labels (see [coverage and limitations](README.md#what-it-extracts))
- [x] Anchor extraction: `require!`, `assert!` family, `#[account(...)]` constraints
- [x] six-way invariant classification with identity-vs-value disambiguation
- [x] scope resolution with default include and exclude patterns
- [x] explainable scoring with a printed per-term breakdown
- [x] Foundry and Anchor PoC scaffolding
- [x] markdown and JSON reports
- [x] CLI: scan, poc, demo

## v0.1.0 — real parsing

- [ ] tree-sitter grammars for Solidity and Rust, replacing the regexes
- [ ] cross-file resolution: follow a modifier to its definition
- [ ] inheritance-aware: know which contract actually implements a function
- [ ] detect invariants declared in comments and NatSpec (`@invariant`, `@audit`)

## v0.2.0 — differential analysis

- [ ] compare against a reference implementation or the previous version of the same file
- [ ] flag functions whose guard set shrank between versions
- [ ] `contest-triage diff --base v1 --head v2`
- [ ] storage-layout diff for upgradeable contracts

## v0.3.0 — known-issue ingestion

- [ ] parse a contest README's "known issues" section into a suppression list
- [ ] pull existing submissions from a contest API where one exists
- [ ] auto-mark candidates that overlap a known issue as `known` so they drop out of the actionable ranking
- [ ] learn the suppression patterns across contests

## v0.4.0 — LLM pass

- [ ] model pass over the diff, constrained to the extracted invariants
- [ ] every model claim must cite an invariant location or it is discarded
- [ ] the model's reasoning is stored on the candidate, so a judge can audit it
- [ ] a `--dry-run` mode that shows what the model would be asked

## Explicitly out of scope

- Automatic submission. You write the finding; this tool gets you to it faster.
- Exploit generation. The PoC is a scaffold with a TODO, deliberately.
- Proving correctness. It matches source patterns; it does not verify that a constraint holds or that a candidate is a bug.
