"""Differential analysis.

The highest-yield question in a competitive audit is not "is this code wrong?"
It is "what changed?". A guard that was there in v1 and is gone in v2 is a
finding with a diff attached, and a diff is what a judge wants.

This module compares two versions of a scope and reports:

* **guard shrinkage** — a function that had guards and now has fewer, or none
* **new unguarded externals** — a function that became externally callable with
  no guard
* **storage layout drift** — a state variable whose slot moved, which breaks
  upgradeable contracts
* **removed invariants** — a constraint that existed and no longer does

Everything is keyed on ``Contract.function`` and ``Contract.variable``, so a
file rename does not produce noise. The output is a ``DiffReport`` that renders
to markdown and JSON like the main triage report.

One deliberate piece of restraint: a lost guard is reported once, as
``guard_shrank``. The same loss would also show up as ``invariant_removed``,
and reporting both makes the diff look twice as alarming as it is. The
invariant-level entry is only emitted when it is *not* already covered by a
guard change — for example a documented invariant that was deleted from a
comment, which no guard diff would catch.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum

from .invariants import Invariant
from .parser import FunctionInfo, StateVar
from .project import Project


class ChangeKind(str, Enum):
    """What sort of drift this is."""

    GUARD_SHRANK = "guard_shrank"  # a function lost guards
    GUARD_GREW = "guard_grew"  # a function gained guards (usually a fix)
    UNGUARDED_EXTERNAL = "unguarded_external"  # became external with no guard
    INVARIANT_REMOVED = "invariant_removed"  # a constraint disappeared
    INVARIANT_ADDED = "invariant_added"  # a constraint appeared
    LAYOUT_DRIFT = "layout_drift"  # a storage slot moved
    FUNCTION_REMOVED = "function_removed"
    FUNCTION_ADDED = "function_added"


# How much each change kind matters. Shrinkage is the one that pays.
_SEVERITY = {
    ChangeKind.GUARD_SHRANK: "high",
    ChangeKind.UNGUARDED_EXTERNAL: "high",
    ChangeKind.LAYOUT_DRIFT: "high",
    ChangeKind.INVARIANT_REMOVED: "medium",
    ChangeKind.FUNCTION_REMOVED: "low",
    ChangeKind.GUARD_GREW: "info",
    ChangeKind.INVARIANT_ADDED: "info",
    ChangeKind.FUNCTION_ADDED: "info",
}


@dataclass(frozen=True)
class Change:
    """One difference between two versions."""

    kind: ChangeKind
    subject: str  # "Vault.withdraw" or "Vault.balances"
    detail: str
    before: str = ""
    after: str = ""
    file: str = ""
    line: int = 0

    @property
    def severity(self) -> str:
        return _SEVERITY.get(self.kind, "info")

    @property
    def location(self) -> str:
        return f"{self.file}:{self.line}" if self.file else "—"

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "subject": self.subject,
            "detail": self.detail,
            "before": self.before,
            "after": self.after,
            "severity": self.severity,
            "file": self.file,
            "line": self.line,
            "location": self.location,
        }


@dataclass
class DiffReport:
    """The result of comparing a base and a head scope."""

    base_name: str
    head_name: str
    changes: list[Change] = field(default_factory=list)

    def ranked(self) -> list[Change]:
        """Changes ordered by how much they matter, then by location."""
        order = {"high": 0, "medium": 1, "low": 2, "info": 3}
        return sorted(
            self.changes,
            key=lambda c: (order.get(c.severity, 9), c.file, c.line),
        )

    def by_kind(self, kind: ChangeKind) -> list[Change]:
        return [c for c in self.changes if c.kind is kind]

    def actionable(self) -> list[Change]:
        """Changes worth writing a finding about."""
        return [c for c in self.ranked() if c.severity in ("high", "medium")]

    def summary(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for c in self.changes:
            counts[c.kind.value] = counts.get(c.kind.value, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: -kv[1]))

    def to_dict(self) -> dict[str, object]:
        return {
            "base": self.base_name,
            "head": self.head_name,
            "summary": {
                "total": len(self.changes),
                "actionable": len(self.actionable()),
                "by_kind": self.summary(),
            },
            "changes": [c.to_dict() for c in self.ranked()],
        }

    def to_markdown(self) -> str:
        return render_markdown(self)


def _norm(expr: str) -> str:
    """Normalise an expression so cosmetic differences do not read as changes."""
    e = re.sub(r"\s+", "", expr)
    return e.replace("()", "").lower()


def _guard_set(project: Project, fn: FunctionInfo) -> set[str]:
    """The normalised guard expressions a function effectively has."""
    return {_norm(expr) for expr, _, _ in project.effective_guards(fn)}


def _key(fn: FunctionInfo) -> str:
    """Identity of a function for matching base to head.

    The parameter list is part of the identity: a contract may overload a name,
    and collapsing the overloads onto one key would keep only the last one, so a
    guard lost on a shadowed overload would go unreported.
    """
    if fn.params:
        return f"{fn.qualified}({','.join(fn.params)})"
    return fn.qualified


def _display(fn: FunctionInfo) -> str:
    """The name a report should show: qualified, without the parameter list."""
    return fn.qualified


def _var_key(v: StateVar) -> str:
    return f"{v.contract}.{v.name}" if v.contract else v.name


def diff_projects(
    base: Project,
    head: Project,
    base_name: str = "base",
    head_name: str = "head",
) -> DiffReport:
    """Compare two indexed projects and report the drift."""
    report = DiffReport(base_name=base_name, head_name=head_name)

    base_fns = {_key(f): f for f in base.functions if f.kind == "function"}
    head_fns = {_key(f): f for f in head.functions if f.kind == "function"}

    # Expressions already reported as a guard change, so the invariant pass
    # below does not repeat them.
    covered: set[tuple[str, str]] = set()

    # --- Guard shrinkage and growth -------------------------------------
    for key, bfn in base_fns.items():
        hfn = head_fns.get(key)
        if hfn is None:
            report.changes.append(
                Change(
                    kind=ChangeKind.FUNCTION_REMOVED,
                    subject=_display(bfn),
                    detail="function no longer exists in head",
                    before=f"{len(_guard_set(base, bfn))} guards",
                    file=bfn.file,
                    line=bfn.line,
                )
            )
            continue

        before = _guard_set(base, bfn)
        after = _guard_set(head, hfn)
        lost = before - after
        gained = after - before

        if lost:
            for expr in lost:
                covered.add((_display(hfn), expr))
            report.changes.append(
                Change(
                    kind=ChangeKind.GUARD_SHRANK,
                    subject=_display(hfn),
                    detail=f"lost {len(lost)} guard(s): " + "; ".join(sorted(lost)),
                    before="; ".join(sorted(before)) or "none",
                    after="; ".join(sorted(after)) or "none",
                    file=hfn.file,
                    line=hfn.line,
                )
            )
        if gained:
            report.changes.append(
                Change(
                    kind=ChangeKind.GUARD_GREW,
                    subject=_display(hfn),
                    detail=f"gained {len(gained)} guard(s): " + "; ".join(sorted(gained)),
                    before="; ".join(sorted(before)) or "none",
                    after="; ".join(sorted(after)) or "none",
                    file=hfn.file,
                    line=hfn.line,
                )
            )

        # A function that stayed external but lost every guard is the sharpest
        # version of the same signal, so it gets its own entry.
        if hfn.visibility in ("external", "public") and not after and before:
            report.changes.append(
                Change(
                    kind=ChangeKind.UNGUARDED_EXTERNAL,
                    subject=_display(hfn),
                    detail=f"external function went from {len(before)} guard(s) to none",
                    before="; ".join(sorted(before)),
                    after="none",
                    file=hfn.file,
                    line=hfn.line,
                )
            )

    for key, hfn in head_fns.items():
        if key not in base_fns:
            report.changes.append(
                Change(
                    kind=ChangeKind.FUNCTION_ADDED,
                    subject=_display(hfn),
                    detail=f"new {hfn.visibility or 'internal'} function",
                    after=f"{len(_guard_set(head, hfn))} guards",
                    file=hfn.file,
                    line=hfn.line,
                )
            )

    # --- Invariant removal ----------------------------------------------
    def inv_key(i: Invariant) -> str:
        return f"{i.contract}.{i.function}" if i.function else i.contract

    base_invs = {(inv_key(i), _norm(i.expression)): i for i in base.invariants}
    head_invs = {(inv_key(i), _norm(i.expression)): i for i in head.invariants}

    for key, inv in base_invs.items():
        if key in head_invs:
            continue
        # Skip anything the guard pass already reported for this function.
        if key in covered:
            continue
        report.changes.append(
            Change(
                kind=ChangeKind.INVARIANT_REMOVED,
                subject=f"{key[0]}|{inv.expression}",
                detail=f"{inv.kind.value} constraint no longer present",
                before=inv.expression,
                file=inv.file,
                line=inv.line,
            )
        )

    for key, inv in head_invs.items():
        if key in base_invs:
            continue
        report.changes.append(
            Change(
                kind=ChangeKind.INVARIANT_ADDED,
                subject=f"{key[0]}|{inv.expression}",
                detail=f"new {inv.kind.value} constraint",
                after=inv.expression,
                file=inv.file,
                line=inv.line,
            )
        )

    # --- Storage layout drift -------------------------------------------
    #
    # Indices are per contract, not per project. Flattening every contract's
    # variables into one list would make a variable added to contract A shift
    # the indices of every variable in contract B, reporting high-severity drift
    # for contracts whose layout never changed.
    base_by_contract = _vars_by_contract(base.state_vars)
    head_by_contract = _vars_by_contract(head.state_vars)

    for contract, base_vars in base_by_contract.items():
        head_vars = head_by_contract.get(contract, [])
        head_index = {v.name: i for i, v in enumerate(head_vars)}
        for b_idx, bv in enumerate(base_vars):
            h_idx = head_index.get(bv.name)
            if h_idx is None:
                continue
            hv = head_vars[h_idx]
            if b_idx != h_idx:
                report.changes.append(
                    Change(
                        kind=ChangeKind.LAYOUT_DRIFT,
                        subject=f"{contract}.{bv.name}" if contract else bv.name,
                        detail=f"storage slot moved from index {b_idx} to {h_idx}",
                        before=f"slot {b_idx} ({bv.type_name})",
                        after=f"slot {h_idx} ({hv.type_name})",
                        file=hv.file,
                        line=hv.line,
                    )
                )
            elif bv.type_name != hv.type_name:
                # Same slot, different type. For an upgradeable contract this is
                # as dangerous as a move: the stored bytes are reinterpreted, and
                # packing can silently corrupt neighbouring variables.
                report.changes.append(
                    Change(
                        kind=ChangeKind.LAYOUT_DRIFT,
                        subject=f"{contract}.{bv.name}" if contract else bv.name,
                        detail=f"storage slot {b_idx} changed type",
                        before=f"slot {b_idx} ({bv.type_name})",
                        after=f"slot {h_idx} ({hv.type_name})",
                        file=hv.file,
                        line=hv.line,
                    )
                )

    return report


def _vars_by_contract(vars_: list[StateVar]) -> dict[str, list[StateVar]]:
    """Group state variables by contract, preserving declaration order."""
    out: dict[str, list[StateVar]] = {}
    for v in vars_:
        out.setdefault(v.contract, []).append(v)
    return out


def render_markdown(report: DiffReport) -> str:
    lines: list[str] = []
    lines.append(f"# Diff report: {report.base_name} → {report.head_name}")
    lines.append("")

    actionable = report.actionable()
    lines.append(f"**{len(report.changes)} changes**, {len(actionable)} actionable.")
    if report.summary():
        parts = ", ".join(f"{k} ×{v}" for k, v in report.summary().items())
        lines.append(f"By kind: {parts}")
    lines.append("")

    if actionable:
        lines.append("## Actionable changes")
        lines.append("")
        lines.append("| Sev | Kind | Subject | Location | Detail |")
        lines.append("| --- | --- | --- | --- | --- |")
        for c in actionable:
            detail = c.detail.replace("|", "\\|")[:100]
            lines.append(
                f"| {c.severity} | `{c.kind.value}` | `{c.subject}` | `{c.location}` | {detail} |"
            )
        lines.append("")

    informational = [c for c in report.ranked() if c.severity in ("low", "info")]
    if informational:
        lines.append("## Informational")
        lines.append("")
        for c in informational:
            lines.append(f"- `{c.kind.value}` **{c.subject}** — {c.detail}")
        lines.append("")

    return "\n".join(lines)
