from __future__ import annotations

import pytest

from contest_triage.invariants import (
    Invariant,
    InvariantKind,
    Language,
    Scope,
    classify,
    detect_language,
    extract_from_file,
    extract_from_scope,
    extract_rust,
    extract_solidity,
    summarise,
)

SOL = """
// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

contract Vault {
    address public owner;
    mapping(address => uint256) public balances;

    modifier onlyOwner() {
        require(msg.sender == owner, "not owner");
        _;
    }

    function withdraw(uint256 amount) external {
        require(amount <= balances[msg.sender], "insufficient balance");
        require(amount > 0, "zero");
        balances[msg.sender] -= amount;
    }

    function emergencyWithdraw() external onlyOwner {
        uint256 bal = address(this).balance;
        require(bal > 0);
        payable(owner).transfer(bal);
    }

    function report() external {
        assert(totalAssets() >= totalSupply());
    }

    function fail() external pure {
        revert("nope");
    }

    function totalAssets() internal view returns (uint256) { return 0; }
    function totalSupply() internal view returns (uint256) { return 0; }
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

pub fn guarded(ctx: Context<Migrate>) -> Result<()> {
    require!(ctx.accounts.authority.key() == ctx.accounts.vault.authority, VaultError::Unauthorized);
    Ok(())
}
"""


class TestDetectLanguage:
    def test_solidity(self):
        from pathlib import Path

        assert detect_language(Path("a.sol")) is Language.SOLIDITY

    def test_rust(self):
        from pathlib import Path

        assert detect_language(Path("a.rs")) is Language.RUST

    def test_unknown(self):
        from pathlib import Path

        assert detect_language(Path("a.py")) is Language.UNKNOWN


class TestClassify:
    def test_identity_vs_identity_is_access(self):
        assert classify("msg.sender == owner") is InvariantKind.ACCESS

    def test_identity_vs_value_is_bound(self):
        assert classify("amount <= balances[msg.sender]") is InvariantKind.BOUND

    def test_numeric_comparison_is_bound(self):
        assert classify("amount > 0") is InvariantKind.BOUND

    def test_bare_identity_call_is_access(self):
        assert classify("hasRole(ADMIN, msg.sender)") is InvariantKind.ACCESS

    def test_no_comparison_no_identity_is_require(self):
        assert classify("isOpen") is InvariantKind.REQUIRE


class TestSolidityExtraction:
    def test_finds_all_requires(self):
        invs = extract_solidity(SOL, "Vault.sol")
        exprs = {i.expression for i in invs}
        assert "amount > 0" in exprs
        assert "amount <= balances[msg.sender]" in exprs
        assert "msg.sender == owner" in exprs

    def test_classifies_access_control(self):
        invs = extract_solidity(SOL, "Vault.sol")
        access = [i for i in invs if i.kind is InvariantKind.ACCESS]
        assert any("msg.sender == owner" in i.expression for i in access)

    def test_classifies_bounds(self):
        invs = extract_solidity(SOL, "Vault.sol")
        bounds = [i for i in invs if i.kind is InvariantKind.BOUND]
        assert any("amount <= balances" in i.expression for i in bounds)

    def test_captures_revert_messages(self):
        invs = extract_solidity(SOL, "Vault.sol")
        msgs = {i.message for i in invs}
        assert "not owner" in msgs
        assert "insufficient balance" in msgs

    def test_finds_assert(self):
        invs = extract_solidity(SOL, "Vault.sol")
        asserts = [i for i in invs if i.kind is InvariantKind.ASSERT]
        assert any("totalAssets" in i.expression for i in asserts)

    def test_finds_revert(self):
        invs = extract_solidity(SOL, "Vault.sol")
        reverts = [i for i in invs if i.kind is InvariantKind.REVERT]
        assert len(reverts) == 1
        assert reverts[0].message == "nope"

    def test_attributes_function(self):
        invs = extract_solidity(SOL, "Vault.sol")
        withdraw = [i for i in invs if i.function == "withdraw"]
        assert len(withdraw) == 2

    def test_sorted_by_line(self):
        invs = extract_solidity(SOL, "Vault.sol")
        assert [i.line for i in invs] == sorted(i.line for i in invs)

    def test_location_format(self):
        invs = extract_solidity(SOL, "src/Vault.sol")
        assert invs[0].location.startswith("src/Vault.sol:")


class TestRustExtraction:
    def test_finds_require_macro(self):
        invs = extract_rust(RUST, "lib.rs")
        assert any("amount > 0" in i.expression for i in invs)

    def test_finds_assert_macro(self):
        invs = extract_rust(RUST, "lib.rs")
        asserts = [i for i in invs if i.kind is InvariantKind.ASSERT]
        assert any("amount <= ctx.accounts.vault.total" in i.expression for i in asserts)

    def test_finds_anchor_constraints(self):
        invs = extract_rust(RUST, "lib.rs")
        constraints = [i for i in invs if i.kind is InvariantKind.CONSTRAINT]
        assert any("constraint" in i.expression for i in constraints)
        assert any("has_one" in i.expression for i in constraints)

    def test_attributes_function(self):
        invs = extract_rust(RUST, "lib.rs")
        migrate = [i for i in invs if i.function == "migrate"]
        assert migrate

    def test_authority_comparison_is_access(self):
        invs = extract_rust(RUST, "lib.rs")
        access = [i for i in invs if i.kind is InvariantKind.ACCESS]
        assert any("authority" in i.expression for i in access)


class TestScope:
    def test_finds_sol_and_rs(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "A.sol").write_text(SOL)
        (tmp_path / "src" / "b.rs").write_text(RUST)
        names = [p.name for p in Scope(root=tmp_path).files()]
        assert "A.sol" in names and "b.rs" in names

    def test_excludes_tests(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "test").mkdir()
        (tmp_path / "src" / "A.sol").write_text(SOL)
        (tmp_path / "test" / "A.t.sol").write_text(SOL)
        names = [p.name for p in Scope(root=tmp_path).files()]
        assert "A.sol" in names
        assert "A.t.sol" not in names

    def test_excludes_lib(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "lib").mkdir()
        (tmp_path / "src" / "A.sol").write_text(SOL)
        (tmp_path / "lib" / "Dep.sol").write_text(SOL)
        assert [p.name for p in Scope(root=tmp_path).files()] == ["A.sol"]

    def test_extract_from_scope_labels_relative(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "A.sol").write_text(SOL)
        invs = extract_from_scope(Scope(root=tmp_path))
        assert all(i.file == "src/A.sol" for i in invs)

    def test_extract_from_file_without_root_uses_name(self, tmp_path):
        p = tmp_path / "A.sol"
        p.write_text(SOL)
        assert extract_from_file(p)[0].file == "A.sol"


class TestSummarise:
    def test_counts_by_kind(self):
        invs = [
            Invariant("a", InvariantKind.REQUIRE, "f", 1),
            Invariant("b", InvariantKind.REQUIRE, "f", 2),
            Invariant("c", InvariantKind.ASSERT, "f", 3),
        ]
        assert summarise(invs) == {"require": 2, "assert": 1}

    def test_empty(self):
        assert summarise([]) == {}
