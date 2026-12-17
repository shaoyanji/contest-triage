# contest-triage

**Scope-to-findings triage for competitive audits.**

Point it at a contest repo. It uses regexes to extract supported guard and assertion patterns, turns the matches into a checklist of candidate findings, and ranks them with a heuristic score. A separate command scaffolds a test for a candidate you supply.

Example scan output (excerpt):

```
$ contest-triage scan --scope ./morpho-midnight
2 invariants across 1 files (access 1, bound 1)

# Triage report: ./morpho-midnight

**2 invariants extracted**, 2 candidates, 2 actionable.
Status: new ×2

## Ranked candidates

| # | Score | Sev | Title | Location | Why |
| --- | --- | --- | --- | --- | --- |
| 1 | 25.0 | info | Possible violation of access at src/Vault.sol:5 | `src/Vault.sol:5` | confidence=0.30 +8, ease=0.50 +8, kind=access +6 |
| 2 | 24.0 | info | Possible violation of bound at src/Vault.sol:6 | `src/Vault.sol:6` | confidence=0.30 +8, ease=0.50 +8, kind=bound +5 |
```

## The problem this solves

In a competitive audit the bottleneck is not finding bugs. It is not drowning in findings that get judged `known` or `invalid`. Every hour spent writing up a duplicate is an hour not spent on the one finding that pays.

Three things raise your signal-to-noise, and this tool does all three:

1. **A checklist instead of a blank page.** Each matched guard, assertion, revert, or Anchor account constraint becomes an invariant with a file and line. The checklist is a starting point, not an inventory of all constraints.
2. **A ranking you can argue with.** Each score is a sum of named contributions. The Markdown report highlights the larger ones, and the JSON report gives the full breakdown.
3. **A test stub on request.** The scaffold provides a test outline and TODOs. If you supply a matched location, it includes the invariant as a comment.

## What it extracts

| Language | Constructs |
| --- | --- |
| Solidity | `require(...)` and `assert(...)` statements; `revert;`, `revert();`, and reverts with a string literal such as `revert("denied");` |
| Anchor / Rust | `require!(...)` and `assert!`/`assert_eq!`/`assert_ne!` statements; `#[account(...)]` attributes matching `constraint`, `has_one`, `owner`, `signer`, `mut`, `init`, or `close` |

Solidity custom-error reverts such as `revert Denied();` are not extracted, including when used after an `if`. For matched Solidity guards and reverts, the extractor records a string-literal message when captured.

Each invariant is classified, and its kind can affect the score:

- **`access`** — a guard comparing two identities, e.g. `msg.sender == owner`, or a guard with an identity token and no comparison.
- **`bound`** — a guard with a comparison not classified as access, e.g. `amount <= balances[msg.sender]`.
- **`assert`** — an internal invariant the code claims always holds.
- **`constraint`** — a declarative Anchor account constraint.
- **`require`** — a plain guard with no comparison or recognized identity token.
- **`revert`** — an explicit failure path.

The classifier distinguishes identity from value on purpose: `msg.sender == owner` is access control, but `amount <= balances[msg.sender]` is a bound even though it mentions `msg.sender`. Getting that wrong would rank every balance check as an auth bug.

## How scoring works

```
severity weight × 40  +  confidence × 25  +  (1 − difficulty) × 15
  − 10 if privileged  − 8 if conditional
  + 12 if the candidate has a nonempty PoC reference
  + kind bonus (access 6, bound 5, assert 4, constraint 3, require 2, revert 0)
  + 10 if confirmed
  − 100 if known or rejected
```

Severity weights are `critical` 1.0, `high` 0.75, `medium` 0.5, `low` 0.25, and `info` 0.1. The actionable list includes only `new`, `investigating`, and `confirmed` candidates, regardless of score. `known` and `rejected` candidates appear under “Dropped” in Markdown and remain in the ranked JSON output.

Markdown's “Why” column shows contributions of at least 5 points in absolute value, rounded to whole points. JSON includes all recorded contributions in `score_breakdown`.

## Install

```sh
pip install -e .
```

Python 3.10+, no runtime dependencies.

## Usage

```sh
# extract supported patterns in scope and rank the resulting candidates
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

`scan` prints Markdown to stdout unless `--out` is supplied, and prints the extraction summary to stderr. Add `--json` to write a JSON report. `demo` prints Markdown for the built-in fixture and also accepts `--json`.

`poc` accepts an optional `--location` matching an extracted `file:line`; it exits with an error if the supplied location was not extracted. Without a location it generates a stub with a generic assertion TODO.

Scope defaults: scan `**/*.sol` and `**/*.rs`. The default exclusions skip `*.t.sol` files and files directly inside `node_modules`, `target`, `lib`, `test`, `tests`, or `mocks`; the directory patterns do not prune nested subdirectories.

## Library use

```python
from pathlib import Path

from contest_triage import Scope, extract_from_scope, Candidate, Severity, TriageReport

invariants = extract_from_scope(Scope(root=Path("./repo")))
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

**Regex, not a parser.** Extraction runs on source text without a Solidity or Rust compiler. The patterns can miss unsupported syntax or formatting, and they can match text in comments. Function labels are inferred from the nearest preceding function declaration matched by the regex, not from parsed scope. Tree-sitter parsing is planned for v0.1.0.

**It does not claim to find bugs.** `scan` produces candidates at `info` severity with low confidence. The tool's job is to give you the checklist and the ranking; deciding what is real is yours. A tool that pretends otherwise would be lying to you about your own contest performance.

**The PoC is a scaffold, not an exploit.** The generated Foundry or Anchor test needs project-specific setup and assertions before it can verify anything.

## Status: v0.0.1

Working today:

- Solidity extraction: supported `require`, `assert`, and `revert` forms, with file and line, captured messages, and inferred function labels
- Anchor extraction: `require!`, `assert!` family, `#[account(...)]` constraints
- invariant classification into six kinds, with identity-vs-value disambiguation
- scope resolution with default include and exclude patterns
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
pip install -e ".[dev]"
make test     # pytest
make demo     # the built-in fixture
```

## License

MIT — see [LICENSE](LICENSE).
