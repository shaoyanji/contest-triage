"""Tests for invariants declared in comments and NatSpec."""

from __future__ import annotations

from contest_triage.comments import (
    extract_comment_invariants,
    merge_comment_invariants,
)
from contest_triage.invariants import Invariant, InvariantKind

SOL = """
contract Vault {
    /// @invariant totalAssets() >= totalSupply()
    /// @audit the owner can drain via emergencyWithdraw
    function report() external {}

    // @invariant balances never exceed the cap
    function deposit() external {}

    /// @dev must never allow the caller to set their own balance
    function setBalance(uint256 b) external {}

    /// @dev returns the balance
    function balanceOf(address a) external view returns (uint256) {}

    // INVARIANT: totalSupply == sum(balances)
    function check() external {}

    // NOTE: this is a note, not a claim
    function other() external {}
}
"""


class TestTaggedExtraction:
    def test_finds_at_invariant(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        assert any("totalAssets() >= totalSupply()" in i.expression for i in invs)

    def test_finds_at_audit(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        assert any("emergencyWithdraw" in i.expression for i in invs)

    def test_finds_plain_slash_slash_tag(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        assert any("never exceed the cap" in i.expression for i in invs)

    def test_finds_informal_invariant_colon(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        assert any("totalSupply == sum(balances)" in i.expression for i in invs)

    def test_marks_source_as_comment(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        assert all(i.source == "comment" for i in invs)

    def test_records_the_tag_in_the_message(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        msgs = {i.message for i in invs}
        assert "documented @invariant" in msgs
        assert "documented @audit" in msgs

    def test_records_line_numbers(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        assert all(i.line > 0 for i in invs)

    def test_sorted_by_line(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        assert [i.line for i in invs] == sorted(i.line for i in invs)


class TestDevClaims:
    def test_captures_a_dev_line_that_claims(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        assert any("must never allow" in i.expression for i in invs)

    def test_ignores_a_descriptive_dev_line(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        assert not any("returns the balance" in i.expression for i in invs)


class TestClassification:
    def test_a_state_claim_is_an_assert(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        claim = next(i for i in invs if "totalAssets" in i.expression)
        assert claim.kind is InvariantKind.ASSERT

    def test_an_access_claim_is_access(self):
        src = "/// @invariant only the owner can call this\nfunction f() external {}\n"
        invs = extract_comment_invariants(src, "A.sol")
        assert invs[0].kind is InvariantKind.ACCESS

    def test_a_plain_note_is_not_extracted(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        assert not any("this is a note" in i.expression for i in invs)


class TestFunctionAttribution:
    def test_natspec_attributes_to_the_function_below(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        claim = next(i for i in invs if "totalAssets" in i.expression)
        assert claim.function == "report"

    def test_attributes_to_the_enclosing_contract(self):
        invs = extract_comment_invariants(SOL, "Vault.sol")
        assert all(i.contract == "Vault" for i in invs)


class TestMerge:
    def test_keeps_a_comment_that_code_does_not_enforce(self):
        code = [Invariant("a > 0", InvariantKind.BOUND, "A.sol", 1)]
        comment = [Invariant("b > 0", InvariantKind.ASSERT, "A.sol", 5, source="comment")]
        merged = merge_comment_invariants(code, comment)
        assert len(merged) == 2

    def test_drops_a_comment_that_restates_a_guard(self):
        code = [Invariant("a > 0", InvariantKind.BOUND, "A.sol", 1)]
        comment = [Invariant("a > 0", InvariantKind.ASSERT, "A.sol", 5, source="comment")]
        merged = merge_comment_invariants(code, comment)
        assert len(merged) == 1

    def test_drops_a_comment_that_differs_only_in_whitespace(self):
        code = [Invariant("a>=b", InvariantKind.BOUND, "A.sol", 1)]
        comment = [Invariant("a >= b", InvariantKind.ASSERT, "A.sol", 5, source="comment")]
        assert len(merge_comment_invariants(code, comment)) == 1

    def test_drops_a_comment_that_differs_only_in_call_parens(self):
        code = [Invariant("totalAssets() >= totalSupply()", InvariantKind.ASSERT, "A.sol", 1)]
        comment = [Invariant("totalAssets >= totalSupply", InvariantKind.ASSERT, "A.sol", 5, source="comment")]
        assert len(merge_comment_invariants(code, comment)) == 1

    def test_result_is_sorted_by_location(self):
        code = [Invariant("a", InvariantKind.BOUND, "A.sol", 10)]
        comment = [Invariant("b", InvariantKind.ASSERT, "A.sol", 2, source="comment")]
        merged = merge_comment_invariants(code, comment)
        assert [i.line for i in merged] == [2, 10]

    def test_empty_inputs(self):
        assert merge_comment_invariants([], []) == []


# --- Regression test for the review finding -------------------------------


class TestInvariantCommentScoping:
    """A comment must belong to the contract whose body encloses it."""

    # The comment sits *above* the second contract's declaration, which is the
    # case the old "last declaration before the comment" search got wrong: it
    # saw only `First` and attributed the claim to it.
    TWO_CONTRACTS = """
contract First {
    function a() external {}
}

/// @invariant totalAssets() >= totalSupply()
contract Second {
    function report() external {}
}
"""

    def test_comment_above_the_second_contract_is_not_attributed_to_the_first(self):
        invs = extract_comment_invariants(self.TWO_CONTRACTS, "src/C.sol")
        assert invs, "expected the tagged comment to be extracted"
        assert invs[0].contract != "First"

    def test_a_comment_after_a_contract_closes_has_no_contract(self):
        src = """
contract First {
    function a() external {}
}

/// @invariant orphaned claim
function freeFunction() {}
"""
        invs = extract_comment_invariants(src, "src/C.sol")
        assert invs
        assert invs[0].contract == ""

    def test_a_comment_inside_the_first_contract_stays_there(self):
        src = """
contract First {
    /// @invariant inside the first contract
    function a() external {}
}

contract Second {
    function b() external {}
}
"""
        invs = extract_comment_invariants(src, "src/C.sol")
        assert invs[0].contract == "First"
