"""Tests for the end-to-end scan pipeline."""

from __future__ import annotations

import json

from conftest import requires_tree_sitter

from contest_triage.invariants import Scope
from contest_triage.known import KnownIssue, Submission
from contest_triage.scan import ScanOptions, build_candidates, scan
from contest_triage.triage import Status

V1 = """
abstract contract Ownable {
    address public owner;
    modifier onlyOwner() { require(msg.sender == owner, "no"); _; }
}
"""

VAULT = """
import "./Ownable.sol";

/// @invariant totalAssets() >= totalSupply()
contract Vault is Ownable {
    mapping(address => uint256) public balances;

    function withdraw(uint256 amount) external onlyOwner {
        require(amount <= balances[msg.sender], "insufficient");
    }

    function open() external {}
}
"""


def write(tmp_path, files: dict[str, str]):
    for name, content in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return tmp_path


class TestBasicScan:
    def test_produces_a_report(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": V1, "src/Vault.sol": VAULT})
        result = scan(Scope(root=tmp_path))
        assert result.report.invariants

    def test_one_candidate_per_invariant(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": V1, "src/Vault.sol": VAULT})
        result = scan(Scope(root=tmp_path), ScanOptions(unguarded=False))
        assert len(result.report.candidates) == len(result.report.invariants)

    def test_records_the_parser_backend(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        result = scan(Scope(root=tmp_path))
        assert "solidity" in result.report.backends

    def test_report_renders_markdown(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": V1, "src/Vault.sol": VAULT})
        md = scan(Scope(root=tmp_path)).report.to_markdown()
        assert "# Triage report" in md
        assert "## Ranked candidates" in md

    def test_report_renders_json(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": V1, "src/Vault.sol": VAULT})
        parsed = json.loads(json.dumps(scan(Scope(root=tmp_path)).to_dict()))
        assert parsed["summary"]["invariants"] >= 1


@requires_tree_sitter
class TestOptions:
    def test_unguarded_off_skips_that_candidate(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        result = scan(Scope(root=tmp_path), ScanOptions(unguarded=False))
        assert not any(c.unguarded for c in result.report.candidates)

    def test_unguarded_on_emits_that_candidate(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        result = scan(Scope(root=tmp_path), ScanOptions(unguarded=True))
        assert any(c.unguarded for c in result.report.candidates)

    def test_comments_off_skips_documented_invariants(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        result = scan(Scope(root=tmp_path), ScanOptions(comments=False))
        assert not any(i.source == "comment" for i in result.report.invariants)

    def test_comments_on_includes_them(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        result = scan(Scope(root=tmp_path), ScanOptions(comments=True))
        assert any(i.source == "comment" for i in result.report.invariants)


class TestSuppression:
    def test_known_issues_suppress_candidates(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        issues = [KnownIssue(text="x", location="src/Vault.sol:9")]
        result = scan(Scope(root=tmp_path), ScanOptions(known_issues=issues))
        assert result.suppressions

    def test_suppressed_candidates_are_known(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        issues = [KnownIssue(text="x", location="src/Vault.sol:9")]
        result = scan(Scope(root=tmp_path), ScanOptions(known_issues=issues))
        known = [c for c in result.report.candidates if c.status is Status.KNOWN]
        assert known

    def test_report_records_suppressions(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        issues = [KnownIssue(text="x", location="src/Vault.sol:9")]
        result = scan(Scope(root=tmp_path), ScanOptions(known_issues=issues))
        assert result.report.suppressions

    def test_submissions_suppress_candidates(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        subs = [Submission(title="x", location="src/Vault.sol:9")]
        result = scan(Scope(root=tmp_path), ScanOptions(submissions=subs))
        assert result.suppressions


class TestLLMIntegration:
    def test_dry_run_produces_prompts(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        result = scan(Scope(root=tmp_path), ScanOptions(dry_run=True))
        assert result.llm is not None
        assert result.llm.prompts

    def test_dry_run_adds_no_candidates(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        plain = scan(Scope(root=tmp_path), ScanOptions(unguarded=False))
        dry = scan(Scope(root=tmp_path), ScanOptions(unguarded=False, dry_run=True))
        assert len(dry.report.candidates) == len(plain.report.candidates)


@requires_tree_sitter
class TestDiffIntegration:
    def test_base_scope_adds_regression_candidates(self, tmp_path):
        base = write(tmp_path / "base", {"src/Vault.sol": "contract A { function f() external { require(a>0); } }"})
        head = write(tmp_path / "head", {"src/Vault.sol": "contract A { function f() external {} }"})
        result = scan(Scope(root=head), ScanOptions(base_root=base))
        assert result.diff is not None
        assert any(c.regression for c in result.report.candidates)

    def test_diff_appears_in_json(self, tmp_path):
        base = write(tmp_path / "base", {"src/Vault.sol": "contract A { function f() external { require(a>0); } }"})
        head = write(tmp_path / "head", {"src/Vault.sol": "contract A { function f() external {} }"})
        result = scan(Scope(root=head), ScanOptions(base_root=base))
        parsed = json.loads(json.dumps(result.to_dict()))
        assert "diff" in parsed


@requires_tree_sitter
class TestBuildCandidates:
    def test_skips_unguarded_when_asked(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        from contest_triage.project import build_project

        project = build_project(Scope(root=tmp_path))
        cands = build_candidates(project, ScanOptions(unguarded=False))
        assert not any(c.unguarded for c in cands)

    def test_candidates_start_at_info(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        from contest_triage.project import build_project

        project = build_project(Scope(root=tmp_path))
        cands = build_candidates(project, ScanOptions(unguarded=False))
        assert all(c.severity.value == "info" for c in cands)


# --- Regression test for the review finding -------------------------------


@requires_tree_sitter
class TestRegressionCandidatesAreSuppressed:
    """A regression already listed as a known issue must not stay actionable."""

    BASE = """
contract Vault {
    address public owner;
    function withdraw(uint256 amount) external {
        require(msg.sender == owner, "no");
    }
}
"""

    HEAD = """
contract Vault {
    address public owner;
    function withdraw(uint256 amount) external {
    }
}
"""

    def test_a_known_regression_is_marked_known(self, tmp_path):
        base = tmp_path / "base"
        head = tmp_path / "head"
        write(base, {"src/Vault.sol": self.BASE})
        write(head, {"src/Vault.sol": self.HEAD})

        # The regression is at the withdraw declaration in the head file.
        issues = [KnownIssue(text="withdraw lost its guard", location="src/Vault.sol:4")]
        result = scan(Scope(root=head), ScanOptions(base_root=base, known_issues=issues))

        regressions = [c for c in result.report.candidates if c.regression]
        assert regressions, "expected a regression candidate"
        assert any(c.status is Status.KNOWN for c in regressions), (
            "a regression that is a known issue must be suppressed"
        )

    def test_a_regression_candidate_carries_its_location(self, tmp_path):
        base = tmp_path / "base"
        head = tmp_path / "head"
        write(base, {"src/Vault.sol": self.BASE})
        write(head, {"src/Vault.sol": self.HEAD})
        result = scan(Scope(root=head), ScanOptions(base_root=base))

        regressions = [c for c in result.report.candidates if c.regression]
        assert regressions
        assert all(c.invariant is not None and c.invariant.file for c in regressions)
