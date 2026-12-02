"""CLI for contest-triage.

    contest-triage scan --scope ./repo --out triage.md
    contest-triage scan --scope ./repo --json triage.json
    contest-triage poc --scope ./repo --title "missing access check" --severity high
    contest-triage demo
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .invariants import Language, Scope, extract_from_scope, summarise
from .poc import generate
from .triage import Candidate, Severity, Status, TriageReport


def _fmt_summary(counts: dict[str, int]) -> str:
    if not counts:
        return "none"
    return ", ".join(f"{k} {v}" for k, v in counts.items())


def cmd_scan(args: argparse.Namespace) -> int:
    scope = Scope(root=Path(args.scope))
    invariants = extract_from_scope(scope)

    report = TriageReport(scope_name=args.scope, invariants=invariants)

    # Every invariant becomes a NEW candidate at INFO severity by default.
    # The point of the scan is to give you the checklist, not to pretend the
    # tool knows which ones are exploitable.
    for inv in invariants:
        report.candidates.append(
            Candidate(
                title=f"Possible violation of {inv.kind.value} at {inv.location}",
                invariant=inv,
                severity=Severity.INFO,
                status=Status.NEW,
                confidence=0.3,
            )
        )

    if args.out:
        Path(args.out).write_text(report.to_markdown(), encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(report.to_markdown())

    if args.json:
        Path(args.json).write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
        print(f"wrote {args.json}", file=sys.stderr)

    print(
        f"{len(invariants)} invariants across {len(scope.files())} files "
        f"({_fmt_summary(summarise(invariants))})",
        file=sys.stderr,
    )
    return 0


def cmd_poc(args: argparse.Namespace) -> int:
    scope = Scope(root=Path(args.scope))
    invariants = extract_from_scope(scope)

    inv = None
    if args.location:
        inv = next((i for i in invariants if i.location == args.location), None)
        if inv is None:
            print(f"contest-triage: no invariant at {args.location}", file=sys.stderr)
            return 1

    lang = Language(args.language)
    candidate = Candidate(
        title=args.title,
        invariant=inv,
        severity=Severity(args.severity),
        confidence=args.confidence,
        difficulty=args.difficulty,
        privileged=args.privileged,
        conditional=args.conditional,
    )
    poc = generate(candidate, lang, contract=args.contract)
    path = poc.write(Path(args.out_dir))
    print(f"wrote {path}")
    total, parts = candidate.score()
    print(f"score {total:.1f} ({', '.join(f'{r} {p:+.0f}' for r, p in parts)})")
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from .demo import demo_candidates, demo_invariants

    report = TriageReport(
        scope_name="demo: vault-contest",
        invariants=demo_invariants(),
        candidates=demo_candidates(),
    )
    if args.json:
        Path(args.json).write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
        print(f"wrote {args.json}", file=sys.stderr)
    print(report.to_markdown())
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="contest-triage",
        description="Scope-to-findings triage for competitive audits.",
    )
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("scan", help="extract invariants from a scope")
    s.add_argument("--scope", required=True, help="path to the contest repo")
    s.add_argument("--out", help="write a markdown report here")
    s.add_argument("--json", help="write the JSON report here")
    s.set_defaults(func=cmd_scan)

    c = sub.add_parser("poc", help="generate a PoC test stub")
    c.add_argument("--scope", required=True)
    c.add_argument("--title", required=True, help="short description of the finding")
    c.add_argument("--location", help="invariant location, e.g. src/Vault.sol:42")
    c.add_argument("--severity", default="medium", choices=[s.value for s in Severity])
    c.add_argument("--confidence", type=float, default=0.5)
    c.add_argument("--difficulty", type=float, default=0.5)
    c.add_argument("--privileged", action="store_true")
    c.add_argument("--conditional", action="store_true")
    c.add_argument(
        "--language",
        default="solidity",
        choices=[l.value for l in Language if l is not Language.UNKNOWN],
    )
    c.add_argument("--contract", default="Target")
    c.add_argument("--out-dir", default="pocs")
    c.set_defaults(func=cmd_poc)

    d = sub.add_parser("demo", help="run the built-in demo")
    d.add_argument("--json", help="write the JSON report here")
    d.set_defaults(func=cmd_demo)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
