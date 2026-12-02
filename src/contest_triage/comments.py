"""Invariants declared in comments and NatSpec.

Not every constraint is a ``require``. Protocols document invariants in prose:

    /// @invariant totalAssets() >= totalSupply()
    /// @audit the owner can drain the vault via emergencyWithdraw()
    // @invariant balances never exceed the cap

Those are the constraints the author *believes* hold. A documented invariant
that the code does not enforce is a finding, and it is one of the highest-value
shapes in a contest because the protocol itself told you what to break.

This module scans comments for tagged declarations and emits them as invariants
with ``source="comment"`` so the report can distinguish them from code-enforced
guards, and so the scoring can give them the "documented invariant" bonus.

Recognised tags, case-insensitive, with or without the ``@``:

* ``@invariant`` / ``@audit`` — a claimed invariant
* ``@dev`` lines containing "must", "never", "always" — a softer claim
* ``INVARIANT:`` in a plain comment — the informal spelling
"""

from __future__ import annotations

import re

from .invariants import Invariant, InvariantKind

# A tagged declaration on its own line.
_TAGGED = re.compile(
    r"^\s*(?://[/!]?|#|--|\*)\s*@?(?P<tag>invariant|audit)\b\s*[:\-]?\s*(?P<body>.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)

# The informal spelling: "INVARIANT: x >= y" inside any comment. Only the
# word INVARIANT counts here — a NOTE or a WARNING is commentary, not a claim
# about state, and treating it as one would flood the checklist with prose.
_INFORMAL = re.compile(
    r"^\s*(?://[/!]?|#|--|\*)\s*(?P<tag>INVARIANT)\s*[:\-]\s*(?P<body>.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)

# A @dev line that makes a claim rather than describing the function.
_DEV_CLAIM = re.compile(
    r"^\s*(?://[/!]?|\*)\s*@dev\b(?P<body>.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_CLAIM_WORDS = re.compile(r"\b(must|never|always|should not|cannot|may not)\b", re.IGNORECASE)


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _clean(body: str) -> str:
    body = re.sub(r"\s+", " ", body).strip()
    return body.rstrip("*").strip()


def _enclosing_function(text: str, index: int) -> str:
    """Best-effort: the nearest function declared after this comment.

    A NatSpec block sits *above* the function it documents, so we look forward
    rather than backward.
    """
    m = re.search(r"\bfunction\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", text[index:])
    if m:
        return m.group(1)
    m = re.search(r"\bfn\s+([A-Za-z_][A-Za-z0-9_]*)", text[index:])
    return m.group(1) if m else ""


def _enclosing_contract(text: str, index: int) -> str:
    """The contract a comment actually sits inside.

    Only ``contract``/``library``/``interface`` count. A ``struct`` declared
    inside a contract is a type, not the enclosing scope, and treating it as one
    attributes a comment to ``Position.liquidate`` instead of
    ``LendingPool.liquidate``.

    Picking the last declaration *before* the comment is not enough: in a file
    with several top-level contracts, an invariant comment above the second
    contract's declaration would be attributed to the first one. So the brace
    depth is tracked from the start of the file, and a declaration only counts
    if its body is still open at the comment's position.
    """
    depth = 0
    current = ""
    # Walk declarations and braces together, in source order.
    for m in re.finditer(
        r"\b(?:contract|library|interface)\s+([A-Za-z_][A-Za-z0-9_]*)|[{}]", text[:index]
    ):
        token = m.group(0)
        if token == "{":
            depth += 1
        elif token == "}":
            depth = max(0, depth - 1)
            if depth == 0:
                # The enclosing contract's body closed; nothing encloses us now.
                current = ""
        else:
            # A declaration at depth 0 opens a new top-level scope.
            if depth == 0:
                current = m.group(1)
    return current


def _norm(expr: str) -> str:
    """Normalise an expression for comparison: no whitespace, no call parens.

    ``totalAssets() >= totalSupply()`` and ``totalAssets >= totalSupply`` are
    the same claim, and a comment that restates a guard should not double-count.
    """
    e = re.sub(r"\s+", "", expr)
    e = e.replace("()", "")
    return e.lower()


def extract_comment_invariants(text: str, file: str) -> list[Invariant]:
    """Pull tagged invariant claims out of a file's comments."""
    out: list[Invariant] = []
    seen: set[tuple[int, str]] = set()

    def add(match: re.Match[str], tag: str, body: str) -> None:
        body = _clean(body)
        if not body:
            return
        line = _line_of(text, match.start())
        key = (line, body)
        if key in seen:
            return
        seen.add(key)
        # A documented invariant is a claim about state, so it is an ASSERT
        # unless it reads as an access rule. It is never a plain "require":
        # nobody documents a guard in prose.
        kind = InvariantKind.ACCESS if _reads_as_access(body) else InvariantKind.ASSERT
        out.append(
            Invariant(
                expression=body,
                kind=kind,
                file=file,
                line=line,
                function=_enclosing_function(text, match.end()),
                contract=_enclosing_contract(text, match.start()),
                message=f"documented @{tag.lower()}",
                source="comment",
                raw=_clean(match.group(0)),
            )
        )

    for m in _TAGGED.finditer(text):
        add(m, m.group("tag"), m.group("body"))

    for m in _INFORMAL.finditer(text):
        add(m, m.group("tag"), m.group("body"))

    for m in _DEV_CLAIM.finditer(text):
        body = m.group("body")
        if _CLAIM_WORDS.search(body):
            add(m, "dev", body)

    return sorted(out, key=lambda i: (i.line, i.column))


def _reads_as_access(body: str) -> bool:
    """Does this prose claim describe an access rule?"""
    return bool(
        re.search(
            r"\b(only|caller|sender|owner|admin|authority|signer|permission|role)\b",
            body,
            re.IGNORECASE,
        )
    ) and bool(re.search(r"[<>=!]|==|is\b", body))


def merge_comment_invariants(
    code_invariants: list[Invariant],
    comment_invariants: list[Invariant],
) -> list[Invariant]:
    """Combine both sources, dropping a comment that merely restates code.

    If a ``require`` already enforces ``x >= y`` and a comment claims the same
    thing, the comment adds nothing. If the comment claims something no guard
    enforces, that is exactly the interesting case, so it stays.
    """
    enforced = {_norm(i.expression) for i in code_invariants}
    out = list(code_invariants)
    for inv in comment_invariants:
        if _norm(inv.expression) in enforced:
            continue
        out.append(inv)
    return sorted(out, key=lambda i: (i.file, i.line, i.column))
