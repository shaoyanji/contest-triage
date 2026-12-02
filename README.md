# contest-triage

**Scope-to-findings triage for competitive audits.**

Point it at a contest repo. It extracts every constraint the code declares, turns them into a checklist of candidate findings, ranks those candidates by expected payout, and scaffolds a PoC test for the ones you confirm.

```
$ contest-triage scan --scope ./morpho-midnight
2 invariants across 1 files (access 1, bound 1)

# Triage report: ./morpho-midnight

**2 invariants extracted**, 2 candidates, 2 actionable.

## Ranked candidates

| # | Score | Sev | Title | Location | Why |
| --- | --- | --- | --- | --- | --- |
| 1 | 25.0 | info | Possible violation of access at src/Vault.sol:5 | `src/Vault.sol:5` | confidence=0.30 +8, ease=0.50 +8, kind=access +6 |
| 2 | 24.0 | info | Possible violation of bound at src/Vault.sol:6 | `src/Vault.sol:6` | confidence=0.30 +8, ease=0.50 +8, kind=bound +5 |
```

## The problem this solves

In a competitive audit the bottleneck is not finding bugs. It is not drowning in findings that get judged `known` or `invalid`. Every hour spent writing up a duplicate is an hour not spent on the one finding that pays.

Three things raise your signal-to-noise, and this tool does all three:

1. **A checklist instead of a blank page.** Every `require`, `assert`, `revert` and Anchor `constraint` in scope becomes an explicit invariant with a file and line. You work through a list, not a hunch.
2. **A ranking you can argue with.** Each candidate scores as a sum of named contributions, printed in the report. If you disagree with the order, you can see exactly which term to change.
3. **A PoC stub per candidate.** A finding with a runnable failing test is worth several without one. The stub encodes the invariant as an assertion and leaves a marked TODO where the exploit goes.

## What it extracts

| Language | Constructs |
| --- | --- |
| Solidity | `require(...)` with and without messages, `assert(...)`, `revert(...)` |
| Anchor / Rust | `require!(...)`, `assert!`/`assert_eq!`/`assert_ne!`, `#[account(...)]` constraints including `constraint =`, `has_one`, `owner`, `signer` |

Each invariant is classified, because the class changes how much it pays:

- **`access`** — an identity compared against an identity, e.g. `msg.sender == owner`. Usually the highest-value class.
- **`bound`** — a value compared against a limit, e.g. `amount <= balances[msg.sender]`.
- **`assert`** — an internal invariant the code claims always holds.
- **`constraint`** — a declarative Anchor account constraint.
- **`require`** — a plain guard with no comparison.
- **`revert`** — an explicit failure path.

The classifier distinguishes identity from value on purpose: `msg.sender == owner` is access control, but `amount <= balances[msg.sender]` is a bound even though it mentions `msg.sender`. Getting that wrong would rank every balance check as an auth bug.

## How scoring works

```
severity × 40  +  confidence × 25  +  ease × 15
  − 10 if privileged  − 8 if conditional
  + 12 if a PoC exists
  + kind bonus (access 6, bound 5, assert 4, constraint 3, require 2)
  + 10 if confirmed
  − 100 if known or rejected
```

The weights encode contest reality: a critical, easy, confirmed bug with a PoC outranks a high-severity bug that needs a privileged caller and an unlikely precondition. Known and rejected findings score negative so they fall out of the actionable list entirely.

Every term is printed in the report's "Why" column, so the ranking is auditable rather than magic.

## Install

```sh
pip install -e .
```

Python 3.10+, no runtime dependencies.

## Usage

```sh
# extract every invariant in scope and rank them
contest-triage scan --scope ./repo --out triage.md --json triage.json

# scaffold a PoC for one candidate
contest-triage poc --scope ./repo \
  --title "withdraw() lacks an owner check on the emergency path" \
  --location src/Vault.sol:42 \
  --severity critical --confidence 0.9 --difficulty 0.15 \
  --out-dir pocs

# Anchor instead of Solidity
contest-triage poc --scope ./repo --title "authority not enforced" \
  --language rust --out-dir pocs

# see it work
contest-triage demo
```

Scope defaults: `**/*.sol` and `**/*.rs`, excluding `node_modules`, `target`, `lib`, `test`, `tests`, `mocks` and `*.t.sol`. Those are the directories contest scopes normally exclude, and getting them wrong means you waste time on dependencies.

## Library use

```python
from contest_triage import Scope, extract_from_scope, Candidate, Severity, TriageReport

invariants = extract_from_scope(Scope(root="./repo"))
report = TriageReport(scope_name="my-contest", invariants=invariants)

report.candidates.append(
    Candidate(
        title="missing owner check on emergencyWithdraw",
        invariant=invariants[0],
        severity=Severity.CRITICAL,
        confidence=0.9,
        difficulty=0.15,
        poc="pocs/emergency.t.sol",
    )
)

print(report.to_markdown())
```

## Design notes

**Regex, not a parser.** v0.0.1 uses regexes over source text. That is a deliberate trade: it works on any Solidity or Rust version without a compiler, needs no toolchain, and is fast enough to run over a whole contest repo in under a second. It will miss constraints split across unusual formatting. A tree-sitter pass is the v0.2.0 upgrade.

**It does not claim to find bugs.** `scan` produces candidates at `info` severity with low confidence. The tool's job is to give you the checklist and the ranking; deciding what is real is yours. A tool that pretends otherwise would be lying to you about your own contest performance.

**The PoC is a scaffold, not an exploit.** It writes the imports, the setup, the assertion that encodes the invariant, and a TODO. Writing the exploit is the part that requires understanding the protocol.

## Status: v0.0.1

Working today:

- Solidity extraction: `require`, `assert`, `revert`, with messages and enclosing function
- Anchor extraction: `require!`, `assert!` family, `#[account(...)]` constraints
- invariant classification into six kinds, with identity-vs-value disambiguation
- scope resolution with contest-standard exclusions
- explainable scoring with a printed breakdown
- Foundry and Anchor PoC scaffolding
- markdown and JSON reports
- 64 tests, no runtime dependencies

Not in v0.0.1 (see [ROADMAP.md](ROADMAP.md)):

- tree-sitter parsing instead of regex
- differential analysis against a reference implementation or prior version
- LLM pass over the diff, constrained to the extracted invariants
- known-issue ingestion from a contest's README and existing submissions

## Development

```sh
make test     # pytest
make demo     # the built-in fixture
```

## License

MIT — see [LICENSE](LICENSE).
