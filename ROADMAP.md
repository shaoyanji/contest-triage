# Roadmap

## v0.0.1 — the checklist and the ranking

Everything a contest hour needs before you start reading code.

- [x] Solidity extraction: `require`, `assert`, `revert`, with messages and enclosing function
- [x] Anchor extraction: `require!`, `assert!` family, `#[account(...)]` constraints
- [x] six-way invariant classification with identity-vs-value disambiguation
- [x] scope resolution with contest-standard exclusions
- [x] explainable scoring with a printed per-term breakdown
- [x] Foundry and Anchor PoC scaffolding
- [x] markdown and JSON reports
- [x] CLI: scan, poc, demo

## v0.1.0 — real parsing, diffs, suppression, the model pass

Shipped. The regexes are still there as a fallback, but they are no longer the
default and the report always says which backend ran.

### Real parsing

- [x] tree-sitter grammars for Solidity and Rust, replacing the regexes
- [x] regex fallback when the grammars are absent, reported per language
- [x] cross-file resolution: follow a modifier to its definition
- [x] inheritance-aware: follow a base contract transitively, cycle-safe
- [x] modifier-aware guard sets: `onlyOwner` counts as a guard on the function
- [x] bare modifier calls inside a modifier body (`modifier both() { onlyOwner; _; }`)
- [x] storage variable indexing with types and visibility
- [x] detect invariants declared in comments and NatSpec (`@invariant`, `@audit`, `INVARIANT:`, claiming `@dev`)
- [x] dedupe a comment that merely restates a code guard

### Differential analysis

- [x] compare against the previous version of the same scope
- [x] flag functions whose guard set shrank
- [x] flag functions that stayed external and lost every guard
- [x] `contest-triage diff --base v1 --head v2`
- [x] storage-layout diff for upgradeable contracts
- [x] report a lost guard once, not twice under two change kinds
- [x] fold the diff into `scan --base` as high-severity regression candidates

### Known-issue ingestion

- [x] parse a contest README's known-issues section into a suppression list
- [x] parse an existing-submissions JSON export
- [x] auto-mark candidates that overlap a known issue as `known` so they drop out of the ranking
- [x] conservative matching: strip audit boilerplate and path fragments first
- [ ] pull existing submissions from a contest API where one exists
- [ ] learn the suppression patterns across contests

### The constrained model pass

- [x] model pass over the extracted invariants, one invariant per call
- [x] every model claim must cite an invariant location or it is discarded
- [x] the model's reasoning is stored on the candidate, so a judge can audit it
- [x] a `--dry-run` mode that shows what the model would be asked
- [x] a deterministic heuristic backend when no model is configured
- [x] `--llm-limit` for cost control on a big scope

## v0.2.0 — deeper structure

- [ ] Solidity NatSpec as first-class tree-sitter nodes rather than a text scan
- [ ] resolve a guard through an interface to its implementation
- [ ] track a value across a function: which guard bounds which variable
- [ ] detect a guard that exists but is unreachable (dead branch)
- [ ] Anchor: resolve `seeds` and `bump` into a PDA identity check

## v0.3.0 — contest platform integration

- [ ] pull submissions from Code4rena and Cantina APIs directly
- [ ] ingest a contest's scope list from its own metadata
- [ ] track your own submissions across contests and learn what got judged `known`
- [ ] a local cache of suppression patterns, so the second contest is faster

## v0.4.0 — the model pass, widened

- [ ] multi-invariant reasoning: a model sees a function's whole guard set at once
- [ ] cross-function reasoning constrained to a call graph the extractor built
- [ ] a confidence calibration pass against judged outcomes
- [ ] cost accounting per scan

## Explicitly out of scope

- Automatic submission. You write the finding; this tool gets you to it faster.
- Exploit generation. The PoC is a scaffold with a TODO, deliberately.
- Being right. It extracts what the code claims, not what the code does. A wrong invariant in the source produces a wrong candidate, and that is information too.
- A web UI. The report is markdown and JSON; pipe it wherever you like.
