"""Invariant extraction for audit contests.

The premise: most wasted effort in a competitive audit is not finding bugs, it
is chasing findings that get marked "known" or "invalid". A tool that raises
your signal-to-noise is worth more than a tool that finds more.

This module reads source files and pulls out the constraints the code itself
declares — ``require``/``revert``/``assert`` in Solidity, ``require!``/
``constraint`` in Anchor — and turns them into a checkable list. Each invariant
carries the file, line and the raw expression, so a candidate finding can be
traced back to the constraint it violates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Sequence


class Language(str, Enum):
    SOLIDITY = "solidity"
    RUST = "rust"
    UNKNOWN = "unknown"


class InvariantKind(str, Enum):
    """What sort of constraint this is."""

    REQUIRE = "require"  # a plain guard with no comparison
    REVERT = "revert"  # an explicit failure path
    ASSERT = "assert"  # an internal invariant
    CONSTRAINT = "constraint"  # Anchor's declarative constraint
    ACCESS = "access"  # an access-control check
    BOUND = "bound"  # a numeric or range bound


@dataclass(frozen=True)
class Invariant:
    """One constraint declared in the source."""

    expression: str
    kind: InvariantKind
    file: str
    line: int
    function: str = ""
    message: str = ""

    @property
    def location(self) -> str:
        return f"{self.file}:{self.line}"

    def to_dict(self) -> dict[str, object]:
        return {
            "expression": self.expression,
            "kind": self.kind.value,
            "file": self.file,
            "line": self.line,
            "function": self.function,
            "message": self.message,
            "location": self.location,
        }


@dataclass
class Scope:
    """A contest scope: which files are in, and what to skip."""

    root: Path
    include: tuple[str, ...] = ("**/*.sol", "**/*.rs")
    exclude: tuple[str, ...] = (
        "**/node_modules/**",
        "**/target/**",
        "**/lib/**",
        "**/test/**",
        "**/tests/**",
        "**/mocks/**",
        "**/*.t.sol",
    )

    def files(self) -> list[Path]:
        """Resolve the in-scope files, sorted for determinism."""
        out: set[Path] = set()
        for pattern in self.include:
            for p in self.root.glob(pattern):
                if not p.is_file():
                    continue
                rel = p.relative_to(self.root).as_posix()
                if any(p.match(ex) or Path(rel).match(ex) for ex in self.exclude):
                    continue
                out.add(p)
        return sorted(out)


def detect_language(path: Path) -> Language:
    suffix = path.suffix.lower()
    if suffix == ".sol":
        return Language.SOLIDITY
    if suffix == ".rs":
        return Language.RUST
    return Language.UNKNOWN


# --- Solidity -----------------------------------------------------------

_SOL_FUNC = re.compile(r"\bfunction\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(")
_SOL_REQUIRE = re.compile(r"\brequire\s*\((?P<expr>.*?)(?:,\s*(?P<msg>\"[^\"]*\"|'[^']*'))?\)\s*;", re.S)
_SOL_REVERT = re.compile(r"\brevert\s*(?:\(\s*(?P<msg>\"[^\"]*\"|'[^']*')?\s*\))?\s*;")
_SOL_ASSERT = re.compile(r"\bassert\s*\((?P<expr>.*?)\)\s*;", re.S)
_COMPARE = re.compile(r"(<=|>=|==|!=|<|>)")

# --- Rust / Anchor ------------------------------------------------------

_RS_FN = re.compile(r"\bfn\s+([A-Za-z_][A-Za-z0-9_]*)")
_RS_REQUIRE = re.compile(r"\brequire!?\s*\((?P<expr>.*?)\)\s*;", re.S)
_RS_ASSERT = re.compile(r"\bassert(?:_eq|_ne)?!?\s*\((?P<expr>.*?)\)\s*;", re.S)
_RS_CONSTRAINT = re.compile(r"#\[\s*account\s*\((.*?)\)\s*\]", re.S)
_RS_CONSTRAINT_ATTR = re.compile(r"\b(constraint|has_one|owner|signer|mut|init|close)\b\s*=?\s*([^,\]]*)?")

# --- Classification -----------------------------------------------------

# Tokens that name a caller or an authority. An access-control check compares
# one of these against another identity, not against a number.
_IDENTITY = re.compile(
    r"\b(msg\.sender|_msgSender|tx\.origin|hasRole|only[A-Z][A-Za-z0-9_]*"
    r"|owner|admin|authority|governance|keeper|operator|manager|signer"
    r"|caller|guardian|controller|role)\b",
    re.I,
)

# Tokens that mark a value rather than an identity, so a comparison involving
# them is a numeric bound even if the other side mentions msg.sender.
_VALUE = re.compile(
    r"\b(amount|balance|balances|value|total|supply|price|fee|shares|assets"
    r"|limit|cap|max|min|threshold|nonce|deadline|timestamp|block\.number)\b",
    re.I,
)


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _current_function(text: str, index: int, pattern: re.Pattern[str]) -> str:
    """The name of the nearest enclosing function declared before index."""
    name = ""
    for m in pattern.finditer(text, 0, index):
        name = m.group(1)
    return name


def _clean(expr: str) -> str:
    return re.sub(r"\s+", " ", expr).strip()


def classify(expr: str) -> InvariantKind:
    """Classify a guard expression.

    Access control wins when both sides of the comparison are identities, e.g.
    ``msg.sender == owner``. A comparison that mentions a value on either side
    is a bound, even if the other side is ``msg.sender`` — which is why
    ``amount <= balances[msg.sender]`` is a bound and not an access check.
    """
    if not _COMPARE.search(expr):
        # A bare call like hasRole(...) or a modifier is still access control.
        return InvariantKind.ACCESS if _IDENTITY.search(expr) else InvariantKind.REQUIRE

    sides = _COMPARE.split(expr, maxsplit=1)
    if len(sides) != 3:
        return InvariantKind.BOUND
    left, _, right = sides

    left_identity = bool(_IDENTITY.search(left)) and not _VALUE.search(left)
    right_identity = bool(_IDENTITY.search(right)) and not _VALUE.search(right)
    if left_identity and right_identity:
        return InvariantKind.ACCESS
    return InvariantKind.BOUND


def extract_solidity(text: str, file: str) -> list[Invariant]:
    out: list[Invariant] = []

    for m in _SOL_REQUIRE.finditer(text):
        expr = _clean(m.group("expr"))
        msg = (m.group("msg") or "").strip("\"'")
        out.append(
            Invariant(
                expression=expr,
                kind=classify(expr),
                file=file,
                line=_line_of(text, m.start()),
                function=_current_function(text, m.start(), _SOL_FUNC),
                message=msg,
            )
        )

    for m in _SOL_ASSERT.finditer(text):
        out.append(
            Invariant(
                expression=_clean(m.group("expr")),
                kind=InvariantKind.ASSERT,
                file=file,
                line=_line_of(text, m.start()),
                function=_current_function(text, m.start(), _SOL_FUNC),
            )
        )

    for m in _SOL_REVERT.finditer(text):
        msg = (m.group("msg") or "").strip("\"'")
        out.append(
            Invariant(
                expression="revert",
                kind=InvariantKind.REVERT,
                file=file,
                line=_line_of(text, m.start()),
                function=_current_function(text, m.start(), _SOL_FUNC),
                message=msg,
            )
        )

    return sorted(out, key=lambda i: i.line)


def extract_rust(text: str, file: str) -> list[Invariant]:
    out: list[Invariant] = []

    for m in _RS_REQUIRE.finditer(text):
        expr = _clean(m.group("expr"))
        out.append(
            Invariant(
                expression=expr,
                kind=classify(expr),
                file=file,
                line=_line_of(text, m.start()),
                function=_current_function(text, m.start(), _RS_FN),
            )
        )

    for m in _RS_ASSERT.finditer(text):
        out.append(
            Invariant(
                expression=_clean(m.group("expr")),
                kind=InvariantKind.ASSERT,
                file=file,
                line=_line_of(text, m.start()),
                function=_current_function(text, m.start(), _RS_FN),
            )
        )

    # Anchor constraints live in #[account(...)] attributes on the struct.
    for m in _RS_CONSTRAINT.finditer(text):
        body = m.group(1)
        for attr in _RS_CONSTRAINT_ATTR.finditer(body):
            name, value = attr.group(1), _clean(attr.group(2) or "")
            out.append(
                Invariant(
                    expression=f"{name} = {value}" if value else name,
                    kind=InvariantKind.CONSTRAINT,
                    file=file,
                    line=_line_of(text, m.start()),
                    function="",
                )
            )

    return sorted(out, key=lambda i: i.line)


def extract_from_file(path: Path, root: Path | None = None) -> list[Invariant]:
    """Extract invariants from one file, labelling it relative to root."""
    label = path.relative_to(root).as_posix() if root else path.name
    text = path.read_text(encoding="utf-8", errors="replace")
    lang = detect_language(path)
    if lang is Language.SOLIDITY:
        return extract_solidity(text, label)
    if lang is Language.RUST:
        return extract_rust(text, label)
    return []


def extract_from_scope(scope: Scope) -> list[Invariant]:
    """Extract invariants from every in-scope file."""
    out: list[Invariant] = []
    for p in scope.files():
        out.extend(extract_from_file(p, scope.root))
    return out


def summarise(invariants: Sequence[Invariant]) -> dict[str, int]:
    """Count invariants by kind, most common first."""
    counts: dict[str, int] = {}
    for i in invariants:
        counts[i.kind.value] = counts.get(i.kind.value, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: -kv[1]))
