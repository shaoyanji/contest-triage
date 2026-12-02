"""Regression tests for bugs found while building out v0.1.0.

Each test here corresponds to a real defect that shipped into a working build
and was caught by running the tool on a realistic fixture rather than by a unit
test. They are kept separate so the reason they exist is obvious.
"""

from __future__ import annotations

from conftest import requires_tree_sitter

from contest_triage.comments import extract_comment_invariants
from contest_triage.invariants import InvariantKind, Language, Scope
from contest_triage.parser import _split_top_level, parse_text
from contest_triage.project import build_project


class TestTopLevelNodeModulesExcluded:
    """A repo whose dependencies sit at the root was scanned in full.

    ``**/node_modules/**`` does not match ``node_modules/x.sol`` because there
    is no leading directory for the ``**`` to consume, so glob matching alone
    let every dependency file through.
    """

    def test_excludes_top_level_node_modules(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "node_modules" / "dep").mkdir(parents=True)
        (tmp_path / "src" / "A.sol").write_text("contract A {}")
        (tmp_path / "node_modules" / "dep" / "B.sol").write_text("contract B {}")
        names = [p.name for p in Scope(root=tmp_path).files()]
        assert "A.sol" in names
        assert "B.sol" not in names

    def test_excludes_top_level_test_directory(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "test").mkdir()
        (tmp_path / "src" / "A.sol").write_text("contract A {}")
        (tmp_path / "test" / "A.t.sol").write_text("contract T {}")
        names = [p.name for p in Scope(root=tmp_path).files()]
        assert names == ["A.sol"]

    def test_excludes_nested_node_modules(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "node_modules").mkdir()
        (tmp_path / "src" / "A.sol").write_text("contract A {}")
        (tmp_path / "src" / "node_modules" / "B.sol").write_text("contract B {}")
        assert [p.name for p in Scope(root=tmp_path).files()] == ["A.sol"]

    def test_still_includes_a_normal_source_tree(self, tmp_path):
        (tmp_path / "src" / "deep").mkdir(parents=True)
        (tmp_path / "src" / "deep" / "A.sol").write_text("contract A {}")
        assert len(Scope(root=tmp_path).files()) == 1


@requires_tree_sitter
class TestAngleBracketSplitting:
    """``require!(amount <= total, Error::X)`` lost its error variant.

    The depth tracker treated the ``<`` in ``<=`` as opening a generic, so the
    comma after the expression never counted as top level and the whole macro
    body became one expression.
    """

    def test_less_than_or_equal_does_not_open_a_generic(self):
        parts = _split_top_level("amount <= vault.total, StakeError::Insufficient")
        assert parts == ["amount <= vault.total", "StakeError::Insufficient"]

    def test_greater_than_or_equal_does_not_close_a_generic(self):
        parts = _split_top_level("a >= b, c")
        assert parts == ["a >= b", "c"]

    def test_shift_operators_are_not_generics(self):
        parts = _split_top_level("a << 2, b >> 1, c")
        assert parts == ["a << 2", "b >> 1", "c"]

    def test_a_real_generic_still_nests(self):
        parts = _split_top_level("Vec<u64>, b")
        assert parts == ["Vec<u64>", "b"]

    def test_require_macro_keeps_the_error_variant(self):
        src = """
fn f(ctx: Context<C>, amount: u64) -> Result<()> {
    require!(amount <= ctx.accounts.vault.total, StakeError::Insufficient);
    Ok(())
}
"""
        parsed = parse_text(src, "lib.rs", Language.RUST)
        inv = next(i for i in parsed.invariants if "amount <=" in i.expression)
        assert inv.expression == "amount <= ctx.accounts.vault.total"
        assert "Insufficient" in inv.message


class TestCommentContractAttribution:
    """A comment above a function was attributed to a struct.

    ``_enclosing_contract`` matched ``struct`` as well as ``contract``, so a
    ``struct Position`` declared earlier in the file became the enclosing scope
    and the candidate read ``Position.liquidate`` instead of
    ``LendingPool.liquidate``.
    """

    SRC = """
contract LendingPool {
    struct Position {
        uint256 collateral;
        uint256 debt;
    }

    /// @audit liquidate does not check the position is underwater
    function liquidate(address borrower) external {
        require(positions[borrower].debt > 0, "no debt");
    }
}
"""

    def test_attributes_to_the_contract_not_the_struct(self):
        invs = extract_comment_invariants(self.SRC, "Pool.sol")
        assert invs
        assert invs[0].contract == "LendingPool"

    def test_attributes_to_the_function_below(self):
        invs = extract_comment_invariants(self.SRC, "Pool.sol")
        assert invs[0].function == "liquidate"

    def test_qualified_name_is_correct(self):
        invs = extract_comment_invariants(self.SRC, "Pool.sol")
        assert invs[0].qualified_function == "LendingPool.liquidate"


@requires_tree_sitter
class TestModifierChainThroughBodyCalls:
    """``modifier both() { onlyOwner; _; }`` did not pull in ``onlyOwner``.

    Bare modifier calls in a modifier body parse as an ``expression_statement``
    wrapping a bare identifier, not as a ``modifier_invocation``, so the chain
    walk missed them.
    """

    SRC = """
contract Base {
    modifier onlyOwner() { require(msg.sender == owner, "no"); _; }
    modifier onlyAdmin() { require(msg.sender == admin, "no"); _; }
}

contract Child is Base {
    modifier both() { onlyOwner; onlyAdmin; _; }
    function f() external both {}
}
"""

    def test_resolves_through_a_body_call(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "X.sol").write_text(self.SRC)
        project = build_project(Scope(root=tmp_path))
        f = next(fn for fn in project.functions if fn.name == "f")
        exprs = [e for e, _, _ in project.effective_guards(f)]
        assert any("owner" in e for e in exprs)
        assert any("admin" in e for e in exprs)

    def test_does_not_treat_the_placeholder_as_a_modifier(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "X.sol").write_text(self.SRC)
        project = build_project(Scope(root=tmp_path))
        both = next(fn for fn in project.functions if fn.name == "both")
        assert "_" not in both.body_modifiers


@requires_tree_sitter
class TestAncestorsExcludesSelf:
    """A cyclic inheritance graph put the contract in its own ancestor list."""

    def test_cycle_does_not_include_the_start_contract(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "X.sol").write_text("contract A is B {}\ncontract B is A {}\n")
        project = build_project(Scope(root=tmp_path))
        assert "A" not in project.ancestors("A")

    def test_cycle_terminates(self, tmp_path):
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "X.sol").write_text("contract A is B {}\ncontract B is A {}\n")
        project = build_project(Scope(root=tmp_path))
        assert set(project.ancestors("A")) == {"B"}


class TestSuppressionVocabulary:
    """The keyword matcher suppressed five of six candidates on boilerplate.

    Every candidate shared "src", "vault" and "sol" with the known issue, and
    the matcher counted those as two shared keywords.
    """

    def test_path_fragments_are_not_keywords(self):
        from contest_triage.known import _keywords

        kws = _keywords("`src/Vault.sol:42` gas griefing")
        assert "src" not in kws
        assert "vault" not in kws
        assert "sol" not in kws

    def test_audit_boilerplate_is_not_keywords(self):
        from contest_triage.known import _keywords

        kws = _keywords("possible violation of access control in function withdraw")
        assert "possible" not in kws
        assert "violation" not in kws

    def test_a_distinctive_mechanism_survives(self):
        from contest_triage.known import _keywords

        kws = _keywords("reentrancy in the deposit path allows draining")
        assert "reentrancy" in kws
        assert "draining" in kws

    def test_boilerplate_overlap_does_not_suppress(self):
        from contest_triage.invariants import Invariant
        from contest_triage.known import KnownIssue, match_known_issues
        from contest_triage.triage import Candidate

        issue = KnownIssue(text="src/Vault.sol:20 gas griefing", keywords=("griefing",))
        inv = Invariant("amount > 0", InvariantKind.BOUND, "src/Vault.sol", 15)
        cand = Candidate("Possible violation of bound at src/Vault.sol:15", invariant=inv)
        assert match_known_issues([cand], [issue]) == []


class TestNoteIsNotAClaim:
    """``// NOTE: ...`` was extracted as an invariant, flooding the checklist."""

    def test_note_is_ignored(self):
        src = "contract A {\n// NOTE: this is just a note\nfunction f() external {}\n}"
        assert extract_comment_invariants(src, "A.sol") == []

    def test_invariant_colon_is_kept(self):
        src = "contract A {\n// INVARIANT: a >= b\nfunction f() external {}\n}"
        assert len(extract_comment_invariants(src, "A.sol")) == 1
