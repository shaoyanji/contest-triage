"""CLI for contest-triage.

    contest-triage scan --scope ./repo --out triage.md
    contest-triage scan --scope ./repo --json triage.json
    contest-triage scan --scope ./repo --known README.md --submissions subs.json
    contest-triage diff --base ./v1 --head ./v2
    contest-triage poc --scope ./repo --title "missing access check" --severity high
    contest-triage demo
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .invariants import Language, Scope, summarise
from .known import parse_known_issues_file, parse_submissions_file
from .poc import generate
from .scan import ScanOptions, scan
from .triage import Candidate, Severity


def _fmt_summary(counts: dict[str, int]) -> str:
    if not counts:
        return "none"
    return ", ".join(f"{k} {v}" for k, v in counts.items())


def _load_suppressions(args: argparse.Namespace):
    """Read known issues and submissions from the paths given."""
    issues = []
    for path in getattr(args, "known", None) or []:
        p = Path(path)
        if not p.exists():
            print(f"contest-triage: no such file {path}", file=sys.stderr)
            continue
        issues.extend(parse_known_issues_file(p))

    submissions = []
    for path in getattr(args, "submissions", None) or []:
        p = Path(path)
        if not p.exists():
            print(f"contest-triage: no such file {path}", file=sys.stderr)
            continue
        submissions.extend(parse_submissions_file(p))

    return issues, submissions


def cmd_scan(args: argparse.Namespace) -> int:
    scope = Scope(root=Path(args.scope))
    issues, submissions = _load_suppressions(args)

    options = ScanOptions(
        comments=not args.no_comments,
        unguarded=not args.no_unguarded,
        llm=args.llm,
        dry_run=args.dry_run,
        model=args.model or "",
        llm_limit=args.llm_limit,
        known_issues=issues,
        submissions=submissions,
        base_root=Path(args.base) if args.base else None,
    )

    result = scan(scope, options)
    report = result.report

    if args.dry_run:
        # A dry run prints what the model would be asked, and nothing else.
        if result.llm is None or not result.llm.prompts:
            print("contest-triage: nothing to ask the model", file=sys.stderr)
            return 0
        for n, (system, user) in enumerate(result.llm.prompts, 1):
            print(f"=== prompt {n} ===")
            print("--- system ---")
            print(system)
            print("--- user ---")
            print(user)
            print()
        print(f"{len(result.llm.prompts)} prompts, no model called", file=sys.stderr)
        return 0

    if args.out:
        Path(args.out).write_text(report.to_markdown(), encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(report.to_markdown())

    if args.json:
        Path(args.json).write_text(json.dumps(result.to_dict(), indent=2), encoding="utf-8")
        print(f"wrote {args.json}", file=sys.stderr)

    if result.diff is not None and args.diff_out:
        Path(args.diff_out).write_text(result.diff.to_markdown(), encoding="utf-8")
        print(f"wrote {args.diff_out}", file=sys.stderr)

    print(
        f"{len(report.invariants)} invariants across {len(scope.files())} files "
        f"({_fmt_summary(summarise(report.invariants))})",
        file=sys.stderr,
    )
    if result.suppressions:
        print(f"{len(result.suppressions)} suppressed as known", file=sys.stderr)
    if result.llm is not None:
        print(
            f"model: {len(result.llm.accepted)} accepted, "
            f"{len(result.llm.rejected)} rejected",
            file=sys.stderr,
        )
    return 0


def cmd_diff(args: argparse.Namespace) -> int:
    from .diff import diff_projects
    from .project import build_project

    base = build_project(Scope(root=Path(args.base)))
    head = build_project(Scope(root=Path(args.head)))
    report = diff_projects(base, head, base_name=args.base, head_name=args.head)

    if args.out:
        Path(args.out).write_text(report.to_markdown(), encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(report.to_markdown())

    if args.json:
        Path(args.json).write_text(json.dumps(report.to_dict(), indent=2), encoding="utf-8")
        print(f"wrote {args.json}", file=sys.stderr)

    print(
        f"{len(report.changes)} changes, {len(report.actionable())} actionable",
        file=sys.stderr,
    )
    return 0


def cmd_poc(args: argparse.Namespace) -> int:
    from .invariants import extract_from_scope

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
    from .triage import TriageReport

    report = TriageReport(
        scope_name="demo: vault-contest",
        invariants=demo_invariants(),
        candidates=demo_candidates(),
        backends={"solidity": "tree-sitter", "rust": "tree-sitter"},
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
    s.add_argument("--known", action="append", help="README with a known-issues section (repeatable)")
    s.add_argument("--submissions", action="append", help="JSON export of existing submissions (repeatable)")
    s.add_argument("--base", help="base version of the scope, for differential analysis")
    s.add_argument("--diff-out", help="write the diff report here")
    s.add_argument("--llm", action="store_true", help="run the constrained model pass")
    s.add_argument("--dry-run", action="store_true", help="print the model prompts, call nothing")
    s.add_argument("--model", help="model id for the LLM pass")
    s.add_argument("--llm-limit", type=int, help="cap the number of invariants sent to the model")
    s.add_argument("--no-comments", action="store_true", help="skip invariants declared in comments")
    s.add_argument("--no-unguarded", action="store_true", help="skip unguarded external functions")
    s.set_defaults(func=cmd_scan)

    d = sub.add_parser("diff", help="compare two versions of a scope")
    d.add_argument("--base", required=True, help="path to the base version")
    d.add_argument("--head", required=True, help="path to the head version")
    d.add_argument("--out", help="write the markdown report here")
    d.add_argument("--json", help="write the JSON report here")
    d.set_defaults(func=cmd_diff)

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

    dm = sub.add_parser("demo", help="run the built-in demo")
    dm.add_argument("--json", help="write the JSON report here")
    dm.set_defaults(func=cmd_demo)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
