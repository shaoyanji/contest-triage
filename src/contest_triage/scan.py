"""The scan pipeline.

One function that goes from a scope on disk to a ranked, suppressed, optionally
model-reviewed report. The CLI is a thin shell over this; the library user can
call it directly and get the same object.

The pipeline is deliberately staged so each stage is inspectable:

1. **index** — parse every file, resolve modifiers and inheritance
2. **extract** — code guards plus documented invariants
3. **candidates** — one per invariant, plus unguarded externals
4. **suppress** — drop anything overlapping a known issue or submission
5. **review** — optional constrained model pass
6. **rank** — score and order

Each stage can be turned off, so ``--no-comments`` or ``--no-llm`` gives you
exactly the v0.0.1 behaviour plus real parsing.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .diff import DiffReport, diff_projects
from .invariants import Invariant, InvariantKind, Scope
from .known import (
    KnownIssue,
    Submission,
    Suppression,
    suppress,
)
from .llm import LLMPassResult, claims_to_candidates, run_pass
from .project import Project, build_project
from .triage import Candidate, Severity, Status, TriageReport


@dataclass
class ScanOptions:
    """Everything the pipeline can be told to do."""

    # Include invariants declared in comments and NatSpec.
    comments: bool = True
    # Emit a candidate for every external function with no guard.
    unguarded: bool = True
    # Run the constrained model pass.
    llm: bool = False
    # Build prompts but call no model.
    dry_run: bool = False
    model: str = ""
    # Cap the model pass, for cost control on a big scope.
    llm_limit: int | None = None
    # Known issues and existing submissions to suppress against.
    known_issues: list[KnownIssue] = field(default_factory=list)
    submissions: list[Submission] = field(default_factory=list)
    # Base scope for differential analysis.
    base_root: Path | None = None


@dataclass
class ScanResult:
    """Everything one scan produced."""

    report: TriageReport
    project: Project
    suppressions: list[Suppression] = field(default_factory=list)
    llm: LLMPassResult | None = None
    diff: DiffReport | None = None

    def to_dict(self) -> dict[str, object]:
        out = self.report.to_dict()
        if self.llm is not None:
            out["llm"] = self.llm.to_dict()
        if self.diff is not None:
            out["diff"] = self.diff.to_dict()
        return out


def build_candidates(project: Project, options: ScanOptions) -> list[Candidate]:
    """One candidate per invariant, plus unguarded externals when asked."""
    out: list[Candidate] = []

    for inv in project.invariants:
        out.append(
            Candidate(
                title=f"Possible violation of {inv.kind.value} at {inv.location}",
                invariant=inv,
                severity=Severity.INFO,
                status=Status.NEW,
                confidence=0.3,
            )
        )

    if options.unguarded:
        for fn in project.unguarded_external_functions():
            out.append(
                Candidate(
                    title=f"{fn.qualified} is external with no guard",
                    severity=Severity.INFO,
                    status=Status.NEW,
                    confidence=0.2,
                    unguarded=True,
                    notes=f"{fn.file}:{fn.line}",
                )
            )

    return out


def scan(scope: Scope, options: ScanOptions | None = None) -> ScanResult:
    """Run the full pipeline over a scope."""
    options = options or ScanOptions()

    project = build_project(scope, comments=options.comments)
    candidates = build_candidates(project, options)

    # --- Suppression ----------------------------------------------------
    suppressions: list[Suppression] = []
    if options.known_issues or options.submissions:
        suppressions = suppress(candidates, options.known_issues, options.submissions)

    # --- Model pass -----------------------------------------------------
    llm_result: LLMPassResult | None = None
    if options.llm or options.dry_run:
        llm_result = run_pass(
            project,
            dry_run=options.dry_run,
            model=options.model,
            limit=options.llm_limit,
        )
        if not options.dry_run:
            # Model candidates join the list, then get suppressed too, so a
            # model finding about a known issue still drops out.
            model_candidates = claims_to_candidates(llm_result)
            if options.known_issues or options.submissions:
                extra = suppress(model_candidates, options.known_issues, options.submissions)
                suppressions.extend(extra)
            candidates.extend(model_candidates)

    # --- Diff -----------------------------------------------------------
    diff_report: DiffReport | None = None
    if options.base_root is not None:
        base_project = build_project(Scope(root=options.base_root), comments=options.comments)
        diff_report = diff_projects(
            base_project,
            project,
            base_name=str(options.base_root),
            head_name=str(scope.root),
        )
        regression_candidates: list[Candidate] = []
        for change in diff_report.actionable():
            regression_candidates.append(
                Candidate(
                    title=f"{change.kind.value}: {change.subject}",
                    # Carry the location so a known-issue or submission match can
                    # key on the exact spot, not just the wording.
                    invariant=Invariant(
                        expression=change.subject,
                        kind=InvariantKind.REQUIRE,
                        file=change.file,
                        line=change.line,
                        function=change.subject,
                        # The subject is "Contract.member"; the contract half is
                        # what a known-issue match keys on.
                        contract=change.subject.split(".", 1)[0] if "." in change.subject else "",
                    )
                    if change.file
                    else None,
                    severity=Severity.HIGH if change.severity == "high" else Severity.MEDIUM,
                    status=Status.NEW,
                    confidence=0.6,
                    regression=change.kind.value in ("guard_shrank", "unguarded_external"),
                    notes=change.detail,
                )
            )

        # Regression candidates are appended after the earlier suppression pass,
        # so a regression that is already a known issue would stay actionable.
        # Suppress them too, and record what was dropped.
        if options.known_issues or options.submissions:
            extra = suppress(regression_candidates, options.known_issues, options.submissions)
            suppressions.extend(extra)
        candidates.extend(regression_candidates)

    report = TriageReport(
        scope_name=str(scope.root),
        candidates=candidates,
        invariants=project.invariants,
        backends=project.backends(),
        suppressions=[s.to_dict() for s in suppressions],
    )

    return ScanResult(
        report=report,
        project=project,
        suppressions=suppressions,
        llm=llm_result,
        diff=diff_report,
    )
