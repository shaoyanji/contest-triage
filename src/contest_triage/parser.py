"""Tree-sitter parsing layer.

v0.1.0 replaces the regexes with real grammars. The regexes were a deliberate
trade in v0.0.1: they work on any Solidity or Rust version with no toolchain.
They also miss constraints split across unusual formatting, and they cannot see
that a guard lives in a modifier rather than the function body.

This module keeps that trade honest. If the tree-sitter grammars are installed
it parses; if they are not, it degrades to the regex extractor and says so on
every ``ParsedFile``. Nothing downstream has to care which path ran, except the
report, which prints the backend so you know how much to trust the output.

The parse tree also gives us structure the regexes could never recover:

* which contract or struct a guard belongs to
* which modifiers a function carries (so ``onlyOwner`` counts as a guard even
  though the ``require`` is not in the function body)
* the inheritance list, so a guard defined in a base contract is still found
* storage variable declarations, for the layout diff

Everything here is pure: it takes source text and returns dataclasses.
"""

from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, field
from pathlib import Path

from .invariants import Invariant, InvariantKind, Language, classify

# --- Optional grammar imports -------------------------------------------
#
# tree-sitter is an optional dependency. Import failure is not an error: the
# caller falls back to regex. We record which grammars loaded so the report can
# say "parsed with tree-sitter" or "regex fallback" per language.

_TS_AVAILABLE = False
_TS_ERROR = ""

try:  # pragma: no cover - exercised by the environment, not by tests
    from tree_sitter import Language as _TSLanguage
    from tree_sitter import Parser as _TSParser

    _TS_AVAILABLE = True
except Exception as exc:  # noqa: BLE001 - an optional dep can fail any way
    _TS_ERROR = f"tree-sitter unavailable: {exc}"


def _load_grammar(module_name: str):
    """Load a tree-sitter grammar module, returning a Language or None."""
    if not _TS_AVAILABLE:
        return None
    try:
        mod = __import__(module_name, fromlist=["language"])
        # Grammar wheels still hand back a raw pointer; tree-sitter 0.22+ warns
        # about it but accepts it. The warning is noise for our users.
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            return _TSLanguage(mod.language())
    except Exception:  # noqa: BLE001 - a missing or broken grammar is not fatal
        return None


_SOL_LANG = _load_grammar("tree_sitter_solidity")
_RS_LANG = _load_grammar("tree_sitter_rust")


def backend_for(language: Language) -> str:
    """Which parser will actually run for this language."""
    if language is Language.SOLIDITY:
        return "tree-sitter" if _SOL_LANG is not None else "regex"
    if language is Language.RUST:
        return "tree-sitter" if _RS_LANG is not None else "regex"
    return "none"


def tree_sitter_available() -> bool:
    return _SOL_LANG is not None or _RS_LANG is not None


# --- Structure -----------------------------------------------------------


@dataclass(frozen=True)
class StateVar:
    """A storage variable declaration, for the layout diff."""

    name: str
    type_name: str
    contract: str
    file: str
    line: int
    visibility: str = ""

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "type": self.type_name,
            "contract": self.contract,
            "file": self.file,
            "line": self.line,
            "visibility": self.visibility,
        }


@dataclass(frozen=True)
class FunctionInfo:
    """A function or modifier, with the guards and modifiers it carries."""

    name: str
    contract: str
    file: str
    line: int
    kind: str = "function"  # "function" or "modifier"
    visibility: str = ""
    modifiers: tuple[str, ...] = ()
    params: tuple[str, ...] = ()
    body_guards: tuple[str, ...] = ()
    # Bare modifier calls inside a modifier body: `modifier both() { onlyOwner; _; }`
    body_modifiers: tuple[str, ...] = ()

    @property
    def qualified(self) -> str:
        return f"{self.contract}.{self.name}" if self.contract else self.name

    def to_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "contract": self.contract,
            "file": self.file,
            "line": self.line,
            "kind": self.kind,
            "visibility": self.visibility,
            "modifiers": list(self.modifiers),
            "params": list(self.params),
            "body_guards": list(self.body_guards),
            "body_modifiers": list(self.body_modifiers),
            "qualified": self.qualified,
        }


@dataclass
class ParsedFile:
    """Everything one source file gave us."""

    file: str
    language: Language
    backend: str
    invariants: list[Invariant] = field(default_factory=list)
    functions: list[FunctionInfo] = field(default_factory=list)
    state_vars: list[StateVar] = field(default_factory=list)
    contracts: list[str] = field(default_factory=list)
    inheritance: dict[str, tuple[str, ...]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "file": self.file,
            "language": self.language.value,
            "backend": self.backend,
            "contracts": self.contracts,
            "inheritance": {k: list(v) for k, v in self.inheritance.items()},
            "invariants": [i.to_dict() for i in self.invariants],
            "functions": [f.to_dict() for f in self.functions],
            "state_vars": [s.to_dict() for s in self.state_vars],
        }


# --- Helpers -------------------------------------------------------------


def _text(node, src: bytes) -> str:
    return src[node.start_byte : node.end_byte].decode("utf-8", errors="replace")


def _clean(expr: str) -> str:
    return re.sub(r"\s+", " ", expr).strip()


def _split_top_level(text: str, sep: str = ",") -> list[str]:
    """Split on ``sep`` at nesting depth zero.

    Anchor attributes and macro arguments nest parentheses, brackets and angle
    brackets, so a naive ``str.split`` cuts ``constraint = a.b()`` in half.

    Angle brackets are only tracked when they plausibly open a generic. In
    ``require!(amount <= vault.total, Error::Insufficient)`` the ``<=`` is a
    comparison, not a generic, and counting it as one swallows the error
    variant into the expression. So ``<`` opens a depth only when it is not
    part of ``<=``, ``<<`` or ``<`` followed by whitespace, and ``>`` closes
    only when it is not part of ``>=`` or ``>>``.
    """
    out: list[str] = []
    depth = 0
    current: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""

        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth = max(0, depth - 1)
        elif ch == "<" and nxt not in "=<" and nxt not in " \t\n":
            depth += 1
        elif ch == ">" and nxt != "=" and (i == 0 or text[i - 1] != ">"):
            depth = max(0, depth - 1)

        if ch == sep and depth == 0:
            out.append("".join(current))
            current = []
        else:
            current.append(ch)
        i += 1

    if current:
        out.append("".join(current))
    return [p.strip() for p in out if p.strip()]


def _strip_string_literal(text: str) -> str:
    t = text.strip()
    if len(t) >= 2 and t[0] == t[-1] and t[0] in "\"'":
        return t[1:-1]
    return t


def _walk(node):
    """Depth-first walk over every node, parents before children."""
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(current.children))


# --- Solidity ------------------------------------------------------------

_SOL_CONTRACT_NODES = ("contract_declaration", "interface_declaration", "library_declaration")


def _parse_solidity(text: str, file: str) -> ParsedFile:
    parsed = ParsedFile(file=file, language=Language.SOLIDITY, backend="tree-sitter")
    if _SOL_LANG is None:
        return parsed

    src = text.encode("utf-8")
    tree = _TSParser(_SOL_LANG).parse(src)

    for node in _walk(tree.root_node):
        if node.type in _SOL_CONTRACT_NODES:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = _text(name_node, src)
                if name not in parsed.contracts:
                    parsed.contracts.append(name)
                bases: list[str] = []
                for child in node.children:
                    if child.type == "inheritance_specifier":
                        bases.append(_clean(_text(child, src)))
                if bases:
                    parsed.inheritance[name] = tuple(bases)

    # Second pass: attribute each guard to its enclosing contract and function.
    stack: list[tuple[object, str, str]] = [(tree.root_node, "", "")]
    while stack:
        node, contract, func = stack.pop()

        if node.type in _SOL_CONTRACT_NODES:
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                contract = _text(name_node, src)

        elif node.type == "modifier_definition":
            name_node = node.child_by_field_name("name")
            mname = _text(name_node, src) if name_node is not None else ""
            parsed.functions.append(
                FunctionInfo(
                    name=mname,
                    contract=contract,
                    file=file,
                    line=node.start_point[0] + 1,
                    kind="modifier",
                    body_guards=tuple(_solidity_guards(node, src)),
                    body_modifiers=tuple(_solidity_body_modifiers(node, src)),
                )
            )

        elif node.type in ("function_definition", "fallback_receive_definition"):
            # `receive()` and `fallback()` are their own grammar node. They are
            # externally callable and are a classic place to find an empty
            # payable handler or a removed guard, so they must be recorded like
            # any other function.
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                fname = _text(name_node, src)
            elif node.type == "fallback_receive_definition":
                fname = _fallback_receive_name(node, src)
            else:
                fname = ""
            mods: list[str] = []
            vis = ""
            params: list[str] = []
            for child in node.children:
                if child.type == "modifier_invocation":
                    mods.append(_clean(_text(child, src)))
                elif child.type == "visibility":
                    vis = _clean(_text(child, src))
                elif child.type == "parameter":
                    params.append(_clean(_text(child, src)))

            # A prototype in an interface or abstract contract has no body. It
            # is a declaration, not an entry point, so it must not be reported
            # as an unguarded external function.
            if _is_declaration_only(node, src):
                func = fname
                continue

            parsed.functions.append(
                FunctionInfo(
                    name=fname,
                    contract=contract,
                    file=file,
                    line=node.start_point[0] + 1,
                    kind="function",
                    # receive() and fallback() are implicitly external.
                    visibility=vis or ("external" if node.type == "fallback_receive_definition" else ""),
                    modifiers=tuple(mods),
                    params=tuple(params),
                    body_guards=tuple(_solidity_guards(node, src)),
                )
            )
            func = fname

        elif node.type == "state_variable_declaration":
            ident = next((c for c in node.named_children if c.type == "identifier"), None)
            type_node = next((c for c in node.named_children if c.type == "type_name"), None)
            vis_node = next((c for c in node.named_children if c.type == "visibility"), None)
            if ident is not None:
                parsed.state_vars.append(
                    StateVar(
                        name=_text(ident, src),
                        type_name=_clean(_text(type_node, src)) if type_node is not None else "",
                        contract=contract,
                        file=file,
                        line=node.start_point[0] + 1,
                        visibility=_clean(_text(vis_node, src)) if vis_node is not None else "",
                    )
                )

        elif node.type == "call_expression":
            inv = _solidity_call_invariant(node, src, file, contract, func)
            if inv is not None:
                parsed.invariants.append(inv)

        elif node.type == "revert_statement":
            parsed.invariants.append(_solidity_revert(node, src, file, contract, func))

        for child in reversed(node.children):
            stack.append((child, contract, func))

    parsed.invariants.sort(key=lambda i: (i.line, i.column))
    return parsed


def _solidity_guards(func_node, src: bytes) -> list[str]:
    """Guard expressions inside a function or modifier body."""
    out: list[str] = []
    for node in _walk(func_node):
        if node.type == "call_expression":
            fn = node.named_children[0] if node.named_children else None
            if fn is not None and _text(fn, src) in ("require", "assert"):
                args = [c for c in node.named_children if c.type == "call_argument"]
                if args:
                    out.append(_clean(_text(args[0], src)))
        elif node.type == "revert_statement":
            out.append("revert")
    return out


def _solidity_body_modifiers(func_node, src: bytes) -> list[str]:
    """Bare modifier calls in a modifier body.

    ``modifier both() { onlyOwner; onlyAdmin; _; }`` invokes two other
    modifiers as plain statements. The grammar renders those as an
    ``expression_statement`` wrapping a bare ``identifier``, so we collect
    identifiers that are not the placeholder ``_``.
    """
    out: list[str] = []
    for node in _walk(func_node):
        if node.type != "expression_statement":
            continue
        kids = node.named_children
        if len(kids) != 1:
            continue
        expr = kids[0]
        if expr.type != "expression":
            continue
        inner = expr.named_children
        if len(inner) != 1 or inner[0].type != "identifier":
            continue
        name = _text(inner[0], src)
        if name != "_" and name not in out:
            out.append(name)
    return out


def _solidity_call_invariant(node, src: bytes, file: str, contract: str, func: str) -> Invariant | None:
    if not node.named_children:
        return None
    fn = node.named_children[0]
    fname = _text(fn, src)
    if fname not in ("require", "assert"):
        return None

    args = [c for c in node.named_children if c.type == "call_argument"]
    if not args:
        return None

    expr = _clean(_text(args[0], src))
    message = _strip_string_literal(_text(args[1], src)) if len(args) > 1 else ""

    kind = InvariantKind.ASSERT if fname == "assert" else classify(expr)
    return Invariant(
        expression=expr,
        kind=kind,
        file=file,
        line=node.start_point[0] + 1,
        column=node.start_point[1],
        function=func,
        message=message,
        contract=contract,
        source="tree-sitter",
        raw=_clean(_text(node, src)),
    )


def _solidity_revert(node, src: bytes, file: str, contract: str, func: str) -> Invariant:
    raw = _clean(_text(node, src))
    message = ""
    inner = raw[len("revert") :].strip().rstrip(";").strip()
    if inner.startswith("(") and inner.endswith(")"):
        inner = inner[1:-1].strip()
        message = _strip_string_literal(inner) if inner else ""
    elif inner:
        # revert CustomError(...) — keep the error name as the message.
        message = inner.split("(")[0].strip()
    return Invariant(
        expression="revert",
        kind=InvariantKind.REVERT,
        file=file,
        line=node.start_point[0] + 1,
        column=node.start_point[1],
        function=func,
        message=message,
        contract=contract,
        source="tree-sitter",
        raw=raw,
    )


# --- Rust / Anchor -------------------------------------------------------

_RS_MACROS = {
    "require": InvariantKind.REQUIRE,
    "assert": InvariantKind.ASSERT,
    "assert_eq": InvariantKind.ASSERT,
    "assert_ne": InvariantKind.ASSERT,
    "debug_assert": InvariantKind.ASSERT,
    "debug_assert_eq": InvariantKind.ASSERT,
    "debug_assert_ne": InvariantKind.ASSERT,
}

_ANCHOR_CONSTRAINT_KEYS = (
    "constraint",
    "has_one",
    "owner",
    "signer",
    "mut",
    "init",
    "close",
    "seeds",
    "bump",
    "payer",
    "space",
    "realloc",
    "token",
    "mint",
    "associated_token",
    "address",
    "executable",
    "zero",
    "rent_exempt",
)


def _parse_rust(text: str, file: str) -> ParsedFile:
    parsed = ParsedFile(file=file, language=Language.RUST, backend="tree-sitter")
    if _RS_LANG is None:
        return parsed

    src = text.encode("utf-8")
    tree = _TSParser(_RS_LANG).parse(src)

    for node in _walk(tree.root_node):
        if node.type == "struct_item":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                name = _text(name_node, src)
                if name not in parsed.contracts:
                    parsed.contracts.append(name)

    stack: list[tuple[object, str, str]] = [(tree.root_node, "", "")]
    while stack:
        node, struct, func = stack.pop()

        if node.type == "struct_item":
            name_node = node.child_by_field_name("name")
            if name_node is not None:
                struct = _text(name_node, src)

        elif node.type == "function_item":
            name_node = node.child_by_field_name("name")
            fname = _text(name_node, src) if name_node is not None else ""
            parsed.functions.append(
                FunctionInfo(
                    name=fname,
                    contract=struct,
                    file=file,
                    line=node.start_point[0] + 1,
                    kind="function",
                    body_guards=tuple(_rust_guards(node, src)),
                )
            )
            func = fname

        elif node.type == "macro_invocation":
            inv = _rust_macro_invariant(node, src, file, struct, func)
            if inv is not None:
                parsed.invariants.append(inv)

        elif node.type == "attribute_item":
            parsed.invariants.extend(_rust_account_constraints(node, src, file, struct))

        for child in reversed(node.children):
            stack.append((child, struct, func))

    parsed.invariants.sort(key=lambda i: (i.line, i.column))
    return parsed


def _rust_macro_parts(node, src: bytes) -> tuple[str, str]:
    """Return (macro name, raw argument text inside the token tree)."""
    name = ""
    args = ""
    for child in node.named_children:
        if child.type == "identifier" and not name:
            name = _text(child, src)
        elif child.type == "token_tree":
            raw = _text(child, src)
            if raw and raw[0] in "([{" and raw[-1] in ")]}":
                args = raw[1:-1]
            else:
                args = raw
    return name, args


def _rust_macro_invariant(node, src: bytes, file: str, struct: str, func: str) -> Invariant | None:
    name, args = _rust_macro_parts(node, src)
    if name not in _RS_MACROS:
        return None

    parts = _split_top_level(args)
    if not parts:
        return None

    expr = _clean(parts[0])
    message = _clean(parts[1]) if len(parts) > 1 else ""
    kind = classify(expr) if name == "require" else InvariantKind.ASSERT

    return Invariant(
        expression=expr,
        kind=kind,
        file=file,
        line=node.start_point[0] + 1,
        column=node.start_point[1],
        function=func,
        message=message,
        contract=struct,
        source="tree-sitter",
        raw=_clean(_text(node, src)),
    )


def _rust_account_constraints(node, src: bytes, file: str, struct: str) -> list[Invariant]:
    """Turn one ``#[account(...)]`` attribute into one invariant per argument."""
    out: list[Invariant] = []
    for child in node.named_children:
        if child.type != "attribute":
            continue
        attr_name = ""
        args = ""
        for sub in child.named_children:
            if sub.type == "identifier" and not attr_name:
                attr_name = _text(sub, src)
            elif sub.type == "token_tree":
                raw = _text(sub, src)
                args = raw[1:-1] if raw and raw[0] == "(" and raw[-1] == ")" else raw
        if attr_name != "account":
            continue

        for part in _split_top_level(args):
            key = part.split("=")[0].strip()
            if key not in _ANCHOR_CONSTRAINT_KEYS:
                continue
            out.append(
                Invariant(
                    expression=_clean(part),
                    kind=InvariantKind.CONSTRAINT,
                    file=file,
                    line=node.start_point[0] + 1,
                    column=node.start_point[1],
                    function="",
                    contract=struct,
                    source="tree-sitter",
                    raw=_clean(part),
                )
            )
    return out


def _rust_guards(func_node, src: bytes) -> list[str]:
    out: list[str] = []
    for node in _walk(func_node):
        if node.type == "macro_invocation":
            name, args = _rust_macro_parts(node, src)
            if name in _RS_MACROS:
                parts = _split_top_level(args)
                if parts:
                    out.append(_clean(parts[0]))
    return out


# --- Public entry point --------------------------------------------------


def parse_text(text: str, file: str, language: Language) -> ParsedFile:
    """Parse one file's text into structure plus invariants.

    Falls back to the regex extractor when the grammar for this language is not
    installed, so the tool still works on a machine without tree-sitter.
    """
    if language is Language.SOLIDITY:
        if _SOL_LANG is not None:
            return _parse_solidity(text, file)
        from .invariants import extract_solidity

        return ParsedFile(
            file=file,
            language=language,
            backend="regex",
            invariants=extract_solidity(text, file),
        )

    if language is Language.RUST:
        if _RS_LANG is not None:
            return _parse_rust(text, file)
        from .invariants import extract_rust

        return ParsedFile(
            file=file,
            language=language,
            backend="regex",
            invariants=extract_rust(text, file),
        )

    return ParsedFile(file=file, language=language, backend="none")


def parse_file(path: Path, root: Path | None = None) -> ParsedFile:
    """Parse one file from disk, labelling it relative to root."""
    from .invariants import detect_language

    label = path.relative_to(root).as_posix() if root else path.name
    text = path.read_text(encoding="utf-8", errors="replace")
    return parse_text(text, label, detect_language(path))

def _fallback_receive_name(node: object, src: bytes) -> str:
    """``receive`` or ``fallback`` for a fallback_receive_definition node."""
    text = _clean(_text(node, src))
    return "receive" if text.startswith("receive") else "fallback"


def _is_declaration_only(node: object, src: bytes) -> bool:
    """True when a function node is a prototype with no body.

    Interfaces and abstract contracts declare functions ending in a semicolon
    instead of a block. Those have no implementation, so counting them as
    unguarded entry points is noise.
    """
    body = node.child_by_field_name("body")
    if body is not None:
        return False
    return _clean(_text(node, src)).rstrip().endswith(";")
