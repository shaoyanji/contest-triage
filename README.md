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
| Solidity | `require(...)` with and without messages, `assert(...)`, `revert(...)` and custom errors, guards inside `modifier` bodies |
| Anchor / Rust | `require!(...)`, `assert!`/`assert_eq!`/`assert_ne!`, `#[account(...)]` constraints including `constraint =`, `has_one`, `owner`, `signer`, `seeds`, `init`, `close` |
| Comments | `@invariant`, `@audit`, `INVARIANT:`, and `@dev` lines that make a claim |

Each invariant is classified, because the class changes how much it pays:

- **`access`** — an identity compared against an identity, e.g. `msg.sender == owner`. Usually the highest-value class.
- **`bound`** — a value compared against a limit, e.g. `amount <= balances[msg.sender]`.
- **`assert`** — an internal invariant the code claims always holds.
- **`constraint`** — a declarative Anchor account constraint.
- **`require`** — a plain guard with no comparison.
- **`revert`** — an explicit failure path.

The classifier distinguishes identity from value on purpose: `msg.sender == owner` is access control, but `amount <= balances[msg.sender]` is a bound even though it mentions `msg.sender`. Getting that wrong would rank every balance check as an auth bug.

## Real parsing, with an honest fallback

v0.1.0 parses with [tree-sitter](https://tree-sitter.github.io/) instead of regexes. That buys structure regexes cannot see:

- **which contract a guard belongs to**, and the inheritance list
- **which modifiers a function carries**, so `onlyOwner` counts as a guard even though the `require` lives in the modifier
- **cross-file resolution**: a modifier defined in a base contract is followed to its definition
- **storage variable declarations**, for the layout diff
- **bare modifier calls in a modifier body** (`modifier both() { onlyOwner; _; }`)

```
$ contest-triage scan --scope ./repo
...
Parser: solidity: tree-sitter, rust: tree-sitter
```

tree-sitter is an **optional** dependency. Without it the tool falls back to the v0.0.1 regexes, still works, and says so in the report (`Parser: solidity: regex`). The CI runs both paths, because a tool that silently degrades is worse than one that refuses.

## Differential analysis

The highest-yield question in a contest is not "is this wrong?" It is "what changed?". `diff` compares two versions and reports the drift:

```
$ contest-triage diff --base ./v1 --head ./v2

| Sev | Kind | Subject | Location | Detail |
| --- | --- | --- | --- | --- |
| high | `guard_shrank` | `Vault.emergencyWithdraw` | `src/Vault.sol:13` | lost 1 guard(s): msg.sender==owner |
| high | `layout_drift` | `Vault.totalSupply` | `src/Vault.sol:9` | storage slot moved from index 2 to 1 |
| medium | `invariant_removed` | `Vault.report|totalAssets>=totalSupply` | `src/Vault.sol:31` | assert constraint no longer present |
```

It catches four things:

- **`guard_shrank`** — a function that had guards and now has fewer. This is the one that pays.
- **`unguarded_external`** — a function that stayed external and lost every guard.
- **`layout_drift`** — a state variable whose slot moved, which breaks upgradeable contracts.
- **`invariant_removed`** — a constraint that disappeared, including a documented one.

A lost guard is reported **once**. The same loss would also show up as `invariant_removed`, and reporting both makes the diff look twice as alarming as it is.

`scan --base` folds the diff into the triage report, so regressions arrive as high-severity candidates with the `regression` bonus.

## Known-issue suppression

Every contest ships a README with a known-issues section, and by the time you read it there are already submissions. Both are suppression lists.

```
$ contest-triage scan --scope ./repo --known README.md --submissions subs.json
5 invariants across 2 files (bound 3, access 1, assert 1)
1 suppressed as known
```

It parses `## Known issues`, `## Out of scope`, `## Do not report` and similar headings, plus a JSON export of existing submissions. A candidate is suppressed when its location matches exactly, or when it shares **two distinctive content words** with an issue.

That vocabulary filter is load-bearing. Matching on any two shared words suppressed five of six candidates in a test fixture, because they all shared "src", "vault" and "sol". Audit boilerplate ("possible", "violation", "function", "contract") and path fragments are stripped before matching, so only words that actually identify a finding — "reentrancy", "liquidation", "twap" — count.

## The constrained model pass

A model reading a whole contest repo produces plausible nonsense. A model reading **one specific invariant** and asked one narrow question produces something an auditor can check in thirty seconds.

```
$ contest-triage scan --scope ./repo --llm --llm-limit 20
$ contest-triage scan --scope ./repo --dry-run     # see the prompts, call nothing
```

The constraints are the point:

- the model only ever sees an invariant the extractor already found, with its file, line and expression
- **every claim must cite that invariant's location, or the claim is discarded**
- the reasoning is stored on the candidate, so a judge can audit it
- `--dry-run` shows exactly what would be sent, with no model call

The citation rule is the whole safety property: the model cannot smuggle in a finding about code the extractor never looked at. A claim that says "this constraint holds" needs no citation, because it makes no claim.

Without a model configured, the pass uses a deterministic heuristic that asks the same questions and answers them from the code shape. That keeps the tool usable offline and the tests hermetic.

## How scoring works

```
severity × 40  +  confidence × 25  +  ease × 15
  − 10 if privileged  − 8 if conditional
  + 12 if a PoC exists
  + 14 if a regression vs base
  +  8 if a documented invariant
  +  4 if the function has no guard at all
  + kind bonus (access 6, bound 5, assert 4, constraint 3, require 2)
  + 10 if confirmed
  − 100 if known or rejected
```

The weights encode contest reality: a critical, easy, confirmed bug with a PoC outranks a high-severity bug that needs a privileged caller and an unlikely precondition. A regression outranks almost everything, because it comes with a diff. Known and rejected findings score negative so they fall out of the actionable list entirely.

Every term is printed in the report's "Why" column, so the ranking is auditable rather than magic.

## Install

```sh
pip install -e ".[parse]"   # with tree-sitter
pip install -e .            # regex fallback only
pip install -e ".[all]"     # everything, for development
```

Python 3.10+. No required runtime dependencies.

## Usage

```sh
# extract every invariant in scope and rank them
contest-triage scan --scope ./repo --out triage.md --json triage.json

# suppress what is already known
contest-triage scan --scope ./repo --known README.md --submissions subs.json

# compare against the previous version
contest-triage diff --base ./v1 --head ./v2 --out diff.md

# fold the diff into the triage report
contest-triage scan --scope ./v2 --base ./v1 --diff-out diff.md

# see what the model would be asked, without calling it
contest-triage scan --scope ./repo --dry-run

# run the model pass
contest-triage scan --scope ./repo --llm --llm-limit 20 --model claude-haiku-5-5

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
from contest_triage import Scope, ScanOptions, scan

result = scan(Scope(root="./repo"), ScanOptions(comments=True, unguarded=True))
print(result.report.to_markdown())

for candidate in result.report.actionable():
    total, parts = candidate.score()
    print(candidate.title, total)
```

The staged API is available when you want one piece:

```python
from contest_triage import Scope, build_project, diff_projects, run_pass

project = build_project(Scope(root="./repo"))
print(project.backends())                     # {'solidity': 'tree-sitter'}
print(project.unguarded_external_functions()) # the list you read first
print(project.effective_guards(fn))           # body guards plus modifier guards
```

## Design notes

**Regex fallback, not regex-only.** v0.0.1 used regexes over source text as a deliberate trade: it works on any Solidity or Rust version without a compiler. That trade is still available, but it is no longer the default, and the report always says which backend ran. A tool that overstates how much it understood is lying to you about your own contest performance.

**It does not claim to find bugs.** `scan` produces candidates at `info` severity with low confidence. The tool's job is to give you the checklist and the ranking; deciding what is real is yours.

**The PoC is a scaffold, not an exploit.** It writes the imports, the setup, the assertion that encodes the invariant, and a TODO. Writing the exploit is the part that requires understanding the protocol.

**Suppression errs toward keeping.** A false suppression costs you a real finding, which is worse than a false negative. The keyword matcher is tuned to under-suppress.

## Status: v0.1.0

Working today:

- **tree-sitter parsing** for Solidity and Rust, with a regex fallback that reports itself
- **cross-file resolution**: modifiers followed to their definitions, inheritance followed transitively
- **modifier-aware guards**: `onlyOwner` counts as an access check on the function that carries it
- **bare modifier calls** in a modifier body resolved
- **storage variable indexing**, for the layout diff
- **invariants in comments and NatSpec**: `@invariant`, `@audit`, `INVARIANT:`, claiming `@dev` lines
- **differential analysis**: guard shrinkage, unguarded externals, layout drift, invariant removal
- **known-issue ingestion** from READMEs and submission JSON, with conservative matching
- **constrained model pass** with a citation rule and a `--dry-run`
- Solidity extraction: `require`, `assert`, `revert`, custom errors
- Anchor extraction: `require!`, `assert!` family, `#[account(...)]` constraints
- six-way invariant classification with identity-vs-value disambiguation
- scope resolution with contest-standard exclusions
- explainable scoring with a printed breakdown
- Foundry and Anchor PoC scaffolding
- markdown and JSON reports
- **240 tests**, no required runtime dependencies

Not yet (see [ROADMAP.md](ROADMAP.md)):

- pulling submissions from a contest API (the JSON export path works)
- learning suppression patterns across contests
- a tree-sitter grammar for Solidity NatSpec as first-class nodes

## Development

```sh
make test     # pytest
make demo     # the built-in fixture
make lint     # ruff, if installed
```

## License

MIT — see [LICENSE](LICENSE).
