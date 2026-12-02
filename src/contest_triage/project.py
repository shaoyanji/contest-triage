"""Project-level resolution.

A single file is not enough to know what guards a function actually has. In
Solidity the guard is usually a modifier defined in a base contract:

    contract Vault is Ownable {
        function withdraw() external onlyOwner { ... }
    }

``withdraw`` has an access-control guard, but no ``require`` appears in its
body. v0.0.1 missed that entirely. This module resolves it:

* every modifier invocation is followed to its definition, across files
* inheritance is followed, so a modifier defined in a base contract is found
* a function's effective guard set is its body guards plus the guards of every
  modifier it carries, transitively
* invariants declared in comments and NatSpec are merged in

The result is a ``Project``: one index over the whole scope that the scanner,
the diff and the LLM pass all read from.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from .comments import extract_comment_invariants, merge_comment_invariants
from .invariants import Invariant, Language, Scope, classify
from .parser import FunctionInfo, ParsedFile, StateVar, parse_file


@dataclass
class Project:
    """An indexed contest scope."""

    root: Path
    files: list[ParsedFile] = field(default_factory=list)
    # Invariants found in comments, kept separate so the report can label them.
    comment_invariants: list[Invariant] = field(default_factory=list)

    # --- Aggregates ------------------------------------------------------

    @property
    def invariants(self) -> list[Invariant]:
        """Every invariant: code-enforced first, then documented claims."""
        return merge_comment_invariants(self.code_invariants, self.comment_invariants)

    @property
    def code_invariants(self) -> list[Invariant]:
        out: list[Invariant] = []
        for f in self.files:
            out.extend(f.invariants)
        return out

    @property
    def functions(self) -> list[FunctionInfo]:
        out: list[FunctionInfo] = []
        for f in self.files:
            out.extend(f.functions)
        return out

    @property
    def state_vars(self) -> list[StateVar]:
        out: list[StateVar] = []
        for f in self.files:
            out.extend(f.state_vars)
        return out

    @property
    def contracts(self) -> list[str]:
        out: list[str] = []
        for f in self.files:
            for c in f.contracts:
                if c not in out:
                    out.append(c)
        return out

    def backends(self) -> dict[str, str]:
        """Which parser ran, per language present in the scope."""
        seen: dict[str, str] = {}
        for f in self.files:
            if f.language is Language.UNKNOWN:
                continue
            seen[f.language.value] = f.backend
        return seen

    def uses_tree_sitter(self) -> bool:
        return any(b == "tree-sitter" for b in self.backends().values())

    # --- Lookups ---------------------------------------------------------

    def inheritance(self) -> dict[str, tuple[str, ...]]:
        out: dict[str, tuple[str, ...]] = {}
        for f in self.files:
            out.update(f.inheritance)
        return out

    def modifier_defs(self) -> dict[str, FunctionInfo]:
        """Modifier name -> definition, keyed by contract where possible.

        Two unrelated contracts may each define an ``onlyOwner``, and they need
        not do the same thing: one may be a real guard, the other a no-op. A
        single flat map keyed on the bare name keeps whichever definition was
        seen first and would then treat a function using the *other* contract's
        no-op modifier as guarded, hiding an unguarded entry point.

        Keys are ``Contract.name`` and, for the flat fallback, the bare ``name``.
        Callers that know the contract should prefer the qualified key.
        """
        out: dict[str, FunctionInfo] = {}
        for fn in self.functions:
            if fn.kind != "modifier":
                continue
            qualified = f"{fn.contract}.{fn.name}" if fn.contract else fn.name
            out.setdefault(qualified, fn)
            # Bare-name fallback, first definition wins, for callers that do not
            # know which contract a modifier came from.
            out.setdefault(fn.name, fn)
        return out

    def functions_by_contract(self) -> dict[str, list[FunctionInfo]]:
        out: dict[str, list[FunctionInfo]] = {}
        for fn in self.functions:
            out.setdefault(fn.contract, []).append(fn)
        return out

    def ancestors(self, contract: str) -> list[str]:
        """Base contracts of ``contract``, breadth-first, cycle-safe.

        The contract itself is never in the result, even when the inheritance
        graph has a cycle that leads back to it.
        """
        inh = self.inheritance()
        seen: list[str] = []
        queue = list(inh.get(contract, ()))
        while queue:
            name = queue.pop(0)
            # Inheritance specs can carry constructor args: "Ownable(owner)".
            base = name.split("(")[0].strip()
            if not base or base == contract or base in seen:
                continue
            seen.append(base)
            queue.extend(inh.get(base, ()))
        return seen

    def modifier_chain(self, fn: FunctionInfo) -> list[FunctionInfo]:
        """Every modifier definition a function carries, transitively.

        A modifier can itself invoke another modifier — either in its header
        (``modifier both() onlyOwner``) or as a bare statement in its body
        (``modifier both() { onlyOwner; _; }``) — so this walks both and stops
        on a cycle rather than recursing forever.
        """
        defs = self.modifier_defs()
        out: list[FunctionInfo] = []
        seen: set[str] = set()

        def lookup(name: str, contract: str) -> FunctionInfo | None:
            """Resolve a modifier in the contract that uses it, then its bases.

            Falling back to the flat map keeps the tool working when a modifier
            genuinely comes from outside the project (an imported dependency).
            """
            for scope in [contract, *self.ancestors(contract)]:
                if not scope:
                    continue
                mod = defs.get(f"{scope}.{name}")
                if mod is not None:
                    return mod
            return defs.get(name)

        queue: list[tuple[str, str]] = [
            (m.split("(")[0].strip(), fn.contract) for m in fn.modifiers
        ]
        while queue:
            name, scope = queue.pop(0)
            key = f"{scope}.{name}"
            if key in seen:
                continue
            seen.add(key)
            mod = lookup(name, scope)
            if mod is None:
                continue
            out.append(mod)
            queue.extend((m.split("(")[0].strip(), mod.contract) for m in mod.modifiers)
            # Bare modifier calls inside the modifier body.
            queue.extend((m, mod.contract) for m in mod.body_modifiers)
        return out

    def effective_guards(self, fn: FunctionInfo) -> list[tuple[str, str, str]]:
        """Guards a function really has: (expression, origin, location).

        ``origin`` is ``"body"`` or the modifier name, so a report can say the
        guard came from ``onlyOwner`` at ``src/Ownable.sol:12`` rather than
        pretending it was written in the function.
        """
        out: list[tuple[str, str, str]] = []
        for expr in fn.body_guards:
            out.append((expr, "body", f"{fn.file}:{fn.line}"))
        for mod in self.modifier_chain(fn):
            for expr in mod.body_guards:
                out.append((expr, mod.name, f"{mod.file}:{mod.line}"))
        return out

    def guarded_functions(self) -> list[FunctionInfo]:
        """Functions that carry at least one guard, directly or via a modifier."""
        return [fn for fn in self.functions if self.effective_guards(fn)]

    def unguarded_external_functions(self) -> list[FunctionInfo]:
        """External/public functions with no guard at all.

        Not a finding on its own — plenty of functions are meant to be open —
        but it is the list an auditor reads first.
        """
        out: list[FunctionInfo] = []
        for fn in self.functions:
            if fn.kind != "function":
                continue
            if fn.visibility not in ("external", "public"):
                continue
            if self.effective_guards(fn):
                continue
            out.append(fn)
        return out

    # --- Serialisation ---------------------------------------------------

    def to_dict(self) -> dict[str, object]:
        return {
            "root": str(self.root),
            "backends": self.backends(),
            "files": [f.to_dict() for f in self.files],
            "contracts": self.contracts,
            "inheritance": {k: list(v) for k, v in self.inheritance().items()},
            "comment_invariants": [i.to_dict() for i in self.comment_invariants],
        }


def build_project(scope: Scope, comments: bool = True) -> Project:
    """Parse every in-scope file into one indexed project."""
    project = Project(root=scope.root)
    for path in scope.files():
        parsed = parse_file(path, scope.root)
        project.files.append(parsed)
        if comments:
            text = path.read_text(encoding="utf-8", errors="replace")
            project.comment_invariants.extend(extract_comment_invariants(text, parsed.file))
    return project


def parse_scope(scope: Scope) -> Project:
    """Alias kept for the invariants module's import."""
    return build_project(scope)


def resolve_modifier_invariants(project: Project) -> list[Invariant]:
    """Invariants implied by modifier invocations, attributed to the function.

    A function carrying ``onlyOwner`` has an access-control invariant even
    though the ``require`` lives elsewhere. We emit it at the function's
    location, with the modifier's definition in ``message``, so the checklist
    is complete and the PoC points at the right call site.
    """
    out: list[Invariant] = []
    for fn in project.functions:
        if fn.kind != "function":
            continue
        for mod in project.modifier_chain(fn):
            for expr in mod.body_guards:
                if expr == "revert":
                    continue
                out.append(
                    Invariant(
                        expression=expr,
                        kind=classify(expr),
                        file=fn.file,
                        line=fn.line,
                        function=fn.name,
                        contract=fn.contract,
                        message=f"via modifier {mod.name} at {mod.file}:{mod.line}",
                        source="tree-sitter",
                        raw=expr,
                    )
                )
    return out
