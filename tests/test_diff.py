"""Tests for differential analysis."""

from __future__ import annotations

from conftest import requires_tree_sitter

from contest_triage.diff import ChangeKind, diff_projects
from contest_triage.invariants import Scope
from contest_triage.project import build_project

BASE = """
abstract contract Ownable {
    address public owner;
    modifier onlyOwner() { require(msg.sender == owner, "no"); _; }
}
"""

V1 = """
import "./Ownable.sol";
contract Vault is Ownable {
    mapping(address => uint256) public balances;
    uint256 public totalSupply;
    uint256 public cap = 1000;

    function withdraw(uint256 amount) external onlyOwner {
        require(amount <= balances[msg.sender], "insufficient");
    }

    function deposit(uint256 amount) external {
        require(totalSupply + amount <= cap, "cap");
    }
}
"""

V2 = """
import "./Ownable.sol";
contract Vault is Ownable {
    uint256 public totalSupply;
    mapping(address => uint256) public balances;
    uint256 public cap = 1000;

    function withdraw(uint256 amount) external onlyOwner {
        balances[msg.sender] -= amount;
    }

    function deposit(uint256 amount) external {
        totalSupply += amount;
    }
}
"""


def write(tmp_path, files: dict[str, str]):
    for name, content in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return tmp_path


def project(tmp_path, files):
    write(tmp_path, files)
    return build_project(Scope(root=tmp_path))


@requires_tree_sitter
class TestGuardShrinkage:
    def test_detects_a_removed_guard(self, tmp_path):
        base = project(tmp_path / "a", {"src/Ownable.sol": BASE, "src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Ownable.sol": BASE, "src/Vault.sol": V2})
        report = diff_projects(base, head)
        shrunk = report.by_kind(ChangeKind.GUARD_SHRANK)
        assert any(c.subject == "Vault.withdraw" for c in shrunk)

    def test_names_the_lost_expression(self, tmp_path):
        base = project(tmp_path / "a", {"src/Ownable.sol": BASE, "src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Ownable.sol": BASE, "src/Vault.sol": V2})
        report = diff_projects(base, head)
        withdraw = next(c for c in report.by_kind(ChangeKind.GUARD_SHRANK) if c.subject == "Vault.withdraw")
        assert "balances" in withdraw.detail

    def test_shrinkage_is_high_severity(self, tmp_path):
        base = project(tmp_path / "a", {"src/Ownable.sol": BASE, "src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Ownable.sol": BASE, "src/Vault.sol": V2})
        report = diff_projects(base, head)
        assert all(c.severity == "high" for c in report.by_kind(ChangeKind.GUARD_SHRANK))

    def test_identical_scopes_produce_no_guard_changes(self, tmp_path):
        base = project(tmp_path / "a", {"src/Ownable.sol": BASE, "src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Ownable.sol": BASE, "src/Vault.sol": V1})
        report = diff_projects(base, head)
        assert report.by_kind(ChangeKind.GUARD_SHRANK) == []

    def test_whitespace_difference_is_not_a_change(self, tmp_path):
        base = project(tmp_path / "a", {"src/Vault.sol": "contract A { function f() external { require(a>=b); } }"})
        head = project(tmp_path / "b", {"src/Vault.sol": "contract A { function f() external { require( a >= b ); } }"})
        report = diff_projects(base, head)
        assert report.by_kind(ChangeKind.GUARD_SHRANK) == []


@requires_tree_sitter
class TestGuardGrowth:
    def test_detects_a_new_guard(self, tmp_path):
        base = project(tmp_path / "a", {"src/Vault.sol": "contract A { function f() external {} }"})
        head = project(tmp_path / "b", {"src/Vault.sol": "contract A { function f() external { require(a > 0); } }"})
        report = diff_projects(base, head)
        assert report.by_kind(ChangeKind.GUARD_GREW)

    def test_growth_is_informational(self, tmp_path):
        base = project(tmp_path / "a", {"src/Vault.sol": "contract A { function f() external {} }"})
        head = project(tmp_path / "b", {"src/Vault.sol": "contract A { function f() external { require(a > 0); } }"})
        report = diff_projects(base, head)
        assert all(c.severity == "info" for c in report.by_kind(ChangeKind.GUARD_GREW))


@requires_tree_sitter
class TestUnguardedExternal:
    def test_flags_a_function_that_lost_every_guard(self, tmp_path):
        base = project(tmp_path / "a", {"src/Ownable.sol": BASE, "src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Ownable.sol": BASE, "src/Vault.sol": V2})
        report = diff_projects(base, head)
        assert report.by_kind(ChangeKind.UNGUARDED_EXTERNAL)

    def test_does_not_flag_a_function_that_kept_one(self, tmp_path):
        base = project(tmp_path / "a", {"src/Vault.sol": "contract A { function f() external { require(a>0); require(b>0); } }"})
        head = project(tmp_path / "b", {"src/Vault.sol": "contract A { function f() external { require(a>0); } }"})
        report = diff_projects(base, head)
        assert report.by_kind(ChangeKind.UNGUARDED_EXTERNAL) == []


@requires_tree_sitter
class TestLayoutDrift:
    def test_detects_a_moved_slot(self, tmp_path):
        base = project(tmp_path / "a", {"src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Vault.sol": V2})
        report = diff_projects(base, head)
        assert report.by_kind(ChangeKind.LAYOUT_DRIFT)

    def test_reports_the_slot_numbers(self, tmp_path):
        base = project(tmp_path / "a", {"src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Vault.sol": V2})
        report = diff_projects(base, head)
        drift = report.by_kind(ChangeKind.LAYOUT_DRIFT)[0]
        assert "slot" in drift.before
        assert "slot" in drift.after

    def test_layout_drift_is_high_severity(self, tmp_path):
        base = project(tmp_path / "a", {"src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Vault.sol": V2})
        report = diff_projects(base, head)
        assert all(c.severity == "high" for c in report.by_kind(ChangeKind.LAYOUT_DRIFT))


class TestInvariantRemoval:
    def test_detects_a_removed_comment_invariant(self, tmp_path):
        base = project(tmp_path / "a", {"src/V.sol": "contract A {\n/// @invariant a >= b\nfunction f() external {}\n}"})
        head = project(tmp_path / "b", {"src/V.sol": "contract A {\nfunction f() external {}\n}"})
        report = diff_projects(base, head)
        assert report.by_kind(ChangeKind.INVARIANT_REMOVED)

    def test_does_not_double_report_a_guard_loss(self, tmp_path):
        """A lost guard shows up once, not twice."""
        base = project(tmp_path / "a", {"src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Vault.sol": V2})
        report = diff_projects(base, head)
        removed = report.by_kind(ChangeKind.INVARIANT_REMOVED)
        shrunk = report.by_kind(ChangeKind.GUARD_SHRANK)
        # Every removed invariant should be about something the guard pass
        # did not already cover.
        shrunk_subjects = {c.subject for c in shrunk}
        for change in removed:
            assert change.subject.split("|")[0] not in shrunk_subjects


@requires_tree_sitter
class TestFunctionAddRemove:
    def test_detects_a_removed_function(self, tmp_path):
        base = project(tmp_path / "a", {"src/A.sol": "contract A { function f() external {} }"})
        head = project(tmp_path / "b", {"src/A.sol": "contract A {}"})
        report = diff_projects(base, head)
        assert report.by_kind(ChangeKind.FUNCTION_REMOVED)

    def test_detects_an_added_function(self, tmp_path):
        base = project(tmp_path / "a", {"src/A.sol": "contract A {}"})
        head = project(tmp_path / "b", {"src/A.sol": "contract A { function f() external {} }"})
        report = diff_projects(base, head)
        assert report.by_kind(ChangeKind.FUNCTION_ADDED)


@requires_tree_sitter
class TestReportRendering:
    def test_ranked_puts_high_severity_first(self, tmp_path):
        base = project(tmp_path / "a", {"src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Vault.sol": V2})
        report = diff_projects(base, head)
        severities = [c.severity for c in report.ranked()]
        assert severities[0] == "high"

    def test_actionable_excludes_informational(self, tmp_path):
        base = project(tmp_path / "a", {"src/A.sol": "contract A {}"})
        head = project(tmp_path / "b", {"src/A.sol": "contract A { function f() external {} }"})
        report = diff_projects(base, head)
        assert report.actionable() == []

    def test_markdown_has_the_tables(self, tmp_path):
        base = project(tmp_path / "a", {"src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Vault.sol": V2})
        md = diff_projects(base, head).to_markdown()
        assert "## Actionable changes" in md
        assert "| Sev | Kind |" in md

    def test_summary_counts_by_kind(self, tmp_path):
        base = project(tmp_path / "a", {"src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Vault.sol": V2})
        summary = diff_projects(base, head).summary()
        assert summary.get("guard_shrank", 0) >= 1

    def test_to_dict_is_json_serialisable(self, tmp_path):
        import json

        base = project(tmp_path / "a", {"src/Vault.sol": V1})
        head = project(tmp_path / "b", {"src/Vault.sol": V2})
        parsed = json.loads(json.dumps(diff_projects(base, head).to_dict()))
        assert parsed["summary"]["total"] >= 1


# --- Regression tests for the review findings -----------------------------


@requires_tree_sitter
class TestOverloadedFunctions:
    """Overloads must not collapse onto one diff key."""

    # Both overloads are guarded in base. In head the *first* overload loses its
    # guard while the second stays guarded. A key that collapses the overloads
    # keeps only the last one, so it would compare guarded-to-guarded and report
    # nothing.
    OVERLOADED = """
contract Vault {
    address public owner;
    function withdraw(uint256 amount) external {
        require(msg.sender == owner, "no");
    }
    function withdraw(uint256 amount, address to) external {
        require(msg.sender == owner, "no");
    }
}
"""

    HEAD_LOST_ONE = """
contract Vault {
    address public owner;
    function withdraw(uint256 amount) external {
    }
    function withdraw(uint256 amount, address to) external {
        require(msg.sender == owner, "no");
    }
}
"""

    def test_a_guard_lost_on_one_overload_is_reported(self, tmp_path):
        base = project(tmp_path / "a", {"src/Vault.sol": self.OVERLOADED})
        head = project(tmp_path / "b", {"src/Vault.sol": self.HEAD_LOST_ONE})
        report = diff_projects(base, head)
        shrunk = report.by_kind(ChangeKind.GUARD_SHRANK)
        assert len(shrunk) == 1
        assert shrunk[0].subject == "Vault.withdraw"


@requires_tree_sitter
class TestLayoutDriftIsPerContract:
    """Adding a variable to one contract must not shift another's slots."""

    TWO_CONTRACTS = """
contract A {
    uint256 public a1;
    uint256 public a2;
}
contract B {
    uint256 public b1;
    uint256 public b2;
}
"""

    A_GREW = """
contract A {
    uint256 public a0;
    uint256 public a1;
    uint256 public a2;
}
contract B {
    uint256 public b1;
    uint256 public b2;
}
"""

    def test_unrelated_contract_reports_no_drift(self, tmp_path):
        base = project(tmp_path / "a", {"src/C.sol": self.TWO_CONTRACTS})
        head = project(tmp_path / "b", {"src/C.sol": self.A_GREW})
        report = diff_projects(base, head)
        drifted = {c.subject for c in report.by_kind(ChangeKind.LAYOUT_DRIFT)}
        assert not any(s.startswith("B.") for s in drifted), drifted
        assert any(s.startswith("A.") for s in drifted), drifted


@requires_tree_sitter
class TestLayoutTypeChange:
    """A type change at an unchanged index is still layout drift."""

    BEFORE = """
contract Vault {
    uint256 public total;
    address public owner;
}
"""

    AFTER = """
contract Vault {
    uint128 public total;
    address public owner;
}
"""

    def test_type_change_is_reported(self, tmp_path):
        base = project(tmp_path / "a", {"src/Vault.sol": self.BEFORE})
        head = project(tmp_path / "b", {"src/Vault.sol": self.AFTER})
        report = diff_projects(base, head)
        drifted = report.by_kind(ChangeKind.LAYOUT_DRIFT)
        assert any(c.subject == "Vault.total" for c in drifted)
        total = next(c for c in drifted if c.subject == "Vault.total")
        assert "uint256" in total.before and "uint128" in total.after
