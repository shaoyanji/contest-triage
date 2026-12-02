"""Tests for the tree-sitter parsing layer."""

from __future__ import annotations

from conftest import requires_tree_sitter

from contest_triage.invariants import InvariantKind, Language, Scope
from contest_triage.parser import (
    backend_for,
    parse_text,
    tree_sitter_available,
)
from contest_triage.project import build_project


def write(tmp_path, files: dict[str, str]) -> None:
    for name, content in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)

SOL = """
// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

contract Vault is Base, Ownable {
    address public owner;
    mapping(address => uint256) public balances;
    uint256 internal total;

    modifier onlyOwner() {
        require(msg.sender == owner, "not owner");
        _;
    }

    function withdraw(uint256 amount) external onlyOwner nonReentrant {
        require(amount <= balances[msg.sender], "insufficient balance");
        assert(totalAssets() >= totalSupply());
        revert("nope");
    }
}
"""

RUST = """
use anchor_lang::prelude::*;

#[derive(Accounts)]
pub struct Migrate<'info> {
    #[account(mut, constraint = vault.authority == authority.key())]
    pub vault: Account<'info, Vault>,
    #[account(has_one = owner)]
    pub config: Account<'info, Config>,
    pub authority: Signer<'info>,
}

pub fn migrate(ctx: Context<Migrate>, amount: u64) -> Result<()> {
    require!(amount > 0, VaultError::ZeroAmount);
    assert!(amount <= ctx.accounts.vault.total);
    Ok(())
}
"""


class TestBackendReporting:
    def test_reports_a_backend_for_each_language(self):
        assert backend_for(Language.SOLIDITY) in ("tree-sitter", "regex")
        assert backend_for(Language.RUST) in ("tree-sitter", "regex")

    def test_unknown_language_has_no_backend(self):
        assert backend_for(Language.UNKNOWN) == "none"

    def test_tree_sitter_availability_is_a_bool(self):
        assert isinstance(tree_sitter_available(), bool)


@requires_tree_sitter
class TestSolidityStructure:
    def test_records_contracts(self):
        parsed = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        assert "Vault" in parsed.contracts

    def test_records_inheritance(self):
        parsed = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        assert parsed.inheritance["Vault"] == ("Base", "Ownable")

    def test_records_state_variables_with_types(self):
        parsed = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        names = {v.name: v for v in parsed.state_vars}
        assert "owner" in names
        assert names["owner"].type_name == "address"
        assert "balances" in names
        assert "mapping" in names["balances"].type_name

    def test_records_function_visibility(self):
        parsed = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        withdraw = next(f for f in parsed.functions if f.name == "withdraw")
        assert withdraw.visibility == "external"

    def test_records_modifier_invocations(self):
        parsed = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        withdraw = next(f for f in parsed.functions if f.name == "withdraw")
        assert "onlyOwner" in withdraw.modifiers
        assert "nonReentrant" in withdraw.modifiers

    def test_records_modifier_definitions(self):
        parsed = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        mods = [f for f in parsed.functions if f.kind == "modifier"]
        assert any(m.name == "onlyOwner" for m in mods)

    def test_attributes_guards_to_the_enclosing_function(self):
        parsed = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        withdraw_guards = [i for i in parsed.invariants if i.function == "withdraw"]
        assert len(withdraw_guards) == 3

    def test_attributes_guards_to_the_enclosing_contract(self):
        parsed = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        assert all(i.contract == "Vault" for i in parsed.invariants)

    def test_records_columns_so_same_line_guards_differ(self):
        src = 'contract A { function f() external { require(a > 0); require(b > 0); } }'
        parsed = parse_text(src, "A.sol", Language.SOLIDITY)
        cols = [i.column for i in parsed.invariants]
        assert len(set(cols)) == len(cols)


@requires_tree_sitter
class TestSolidityInvariants:
    def test_finds_require_assert_and_revert(self):
        parsed = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        kinds = {i.kind for i in parsed.invariants}
        assert InvariantKind.ACCESS in kinds
        assert InvariantKind.BOUND in kinds
        assert InvariantKind.ASSERT in kinds
        assert InvariantKind.REVERT in kinds

    def test_captures_revert_message(self):
        parsed = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        revert = next(i for i in parsed.invariants if i.kind is InvariantKind.REVERT)
        assert revert.message == "nope"

    def test_captures_custom_error_name(self):
        src = 'contract A { function f() external { revert Unauthorized(); } }'
        parsed = parse_text(src, "A.sol", Language.SOLIDITY)
        revert = next(i for i in parsed.invariants if i.kind is InvariantKind.REVERT)
        assert revert.message == "Unauthorized"

    def test_marks_source_as_tree_sitter(self):
        parsed = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        if parsed.backend == "tree-sitter":
            assert all(i.source == "tree-sitter" for i in parsed.invariants)

    def test_keeps_raw_source_text(self):
        parsed = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        assert any("require(" in i.raw for i in parsed.invariants)

    def test_handles_multiline_require(self):
        src = """
contract A {
    function f(uint a) external {
        require(
            a > 0,
            "zero"
        );
    }
}
"""
        parsed = parse_text(src, "A.sol", Language.SOLIDITY)
        assert any("a > 0" in i.expression for i in parsed.invariants)

    def test_handles_nested_parens_in_expression(self):
        src = "contract A { function f() external { require(g(h(1)) > 0, \"x\"); } }"
        parsed = parse_text(src, "A.sol", Language.SOLIDITY)
        assert any("g(h(1)) > 0" in i.expression for i in parsed.invariants)


@requires_tree_sitter
class TestRustStructure:
    def test_records_structs(self):
        parsed = parse_text(RUST, "lib.rs", Language.RUST)
        assert "Migrate" in parsed.contracts

    def test_records_functions(self):
        parsed = parse_text(RUST, "lib.rs", Language.RUST)
        assert any(f.name == "migrate" for f in parsed.functions)

    def test_attributes_macro_guards_to_function(self):
        parsed = parse_text(RUST, "lib.rs", Language.RUST)
        migrate = [i for i in parsed.invariants if i.function == "migrate"]
        assert len(migrate) == 2

    def test_attributes_constraints_to_struct(self):
        parsed = parse_text(RUST, "lib.rs", Language.RUST)
        constraints = [i for i in parsed.invariants if i.kind is InvariantKind.CONSTRAINT]
        assert all(c.contract == "Migrate" for c in constraints)


@requires_tree_sitter
class TestRustInvariants:
    def test_finds_require_macro(self):
        parsed = parse_text(RUST, "lib.rs", Language.RUST)
        assert any("amount > 0" in i.expression for i in parsed.invariants)

    def test_finds_assert_macro(self):
        parsed = parse_text(RUST, "lib.rs", Language.RUST)
        asserts = [i for i in parsed.invariants if i.kind is InvariantKind.ASSERT]
        assert any("amount <= ctx.accounts.vault.total" in i.expression for i in asserts)

    def test_splits_anchor_constraints_per_argument(self):
        parsed = parse_text(RUST, "lib.rs", Language.RUST)
        constraints = [i for i in parsed.invariants if i.kind is InvariantKind.CONSTRAINT]
        exprs = {c.expression for c in constraints}
        assert any("constraint" in e for e in exprs)
        assert any("has_one" in e for e in exprs)
        assert any(e == "mut" for e in exprs)

    def test_captures_require_error_variant_as_message(self):
        parsed = parse_text(RUST, "lib.rs", Language.RUST)
        req = next(i for i in parsed.invariants if "amount > 0" in i.expression)
        assert "ZeroAmount" in req.message

    def test_handles_nested_parens_in_constraint(self):
        src = """
#[derive(Accounts)]
pub struct S<'info> {
    #[account(constraint = a.b(c.d()) == e)]
    pub x: Account<'info, X>,
}
"""
        parsed = parse_text(src, "lib.rs", Language.RUST)
        constraints = [i for i in parsed.invariants if i.kind is InvariantKind.CONSTRAINT]
        assert any("a.b(c.d()) == e" in c.expression for c in constraints)

    def test_assert_eq_is_an_assert(self):
        src = "fn f() { assert_eq!(a, b); }"
        parsed = parse_text(src, "lib.rs", Language.RUST)
        assert any(i.kind is InvariantKind.ASSERT for i in parsed.invariants)


class TestFallback:
    def test_unknown_language_returns_no_invariants(self):
        parsed = parse_text("print(1)", "a.py", Language.UNKNOWN)
        assert parsed.invariants == []
        assert parsed.backend == "none"

    def test_parse_is_deterministic(self):
        a = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        b = parse_text(SOL, "Vault.sol", Language.SOLIDITY)
        assert [i.to_dict() for i in a.invariants] == [i.to_dict() for i in b.invariants]


# --- Regression tests for the review findings -----------------------------


@requires_tree_sitter
class TestFallbackAndReceive:
    """receive() and fallback() are externally callable entry points."""

    SRC = """
contract Vault {
    address public owner;
    receive() external payable {}
    fallback() external payable {}
}
"""

    def test_receive_is_recorded(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": self.SRC})
        p = build_project(Scope(root=tmp_path))
        names = {f.name for f in p.functions}
        assert "receive" in names

    def test_fallback_is_recorded(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": self.SRC})
        p = build_project(Scope(root=tmp_path))
        names = {f.name for f in p.functions}
        assert "fallback" in names

    def test_an_empty_payable_handler_is_an_unguarded_entry_point(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": self.SRC})
        p = build_project(Scope(root=tmp_path))
        unguarded = {f.name for f in p.unguarded_external_functions()}
        assert "receive" in unguarded


@requires_tree_sitter
class TestDeclarationOnlyFunctions:
    """Interface prototypes are declarations, not entry points."""

    SRC = """
interface IVault {
    function sweep() external;
}

abstract contract Base {
    function poke() external virtual;
}

contract Impl is IVault {
    function sweep() external override { }
}
"""

    def test_interface_prototypes_are_not_recorded(self, tmp_path):
        write(tmp_path, {"src/I.sol": self.SRC})
        p = build_project(Scope(root=tmp_path))
        sweeps = [f for f in p.functions if f.name == "sweep"]
        # Only the implementation should survive.
        assert len(sweeps) == 1
        assert sweeps[0].contract == "Impl"

    def test_abstract_prototypes_are_not_unguarded_candidates(self, tmp_path):
        write(tmp_path, {"src/I.sol": self.SRC})
        p = build_project(Scope(root=tmp_path))
        unguarded = {f.name for f in p.unguarded_external_functions()}
        assert "poke" not in unguarded
