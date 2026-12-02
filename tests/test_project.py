"""Tests for project-level resolution: modifiers, inheritance, guards."""

from __future__ import annotations

from conftest import requires_tree_sitter

from contest_triage.invariants import Scope
from contest_triage.project import build_project, resolve_modifier_invariants

BASE = """
abstract contract Ownable {
    address public owner;
    modifier onlyOwner() {
        require(msg.sender == owner, "not owner");
        _;
    }
}
"""

VAULT = """
import "./Ownable.sol";

contract Vault is Ownable {
    mapping(address => uint256) public balances;

    function withdraw(uint256 amount) external onlyOwner {
        require(amount <= balances[msg.sender], "insufficient balance");
    }

    function open() external {}
}
"""

CHAINED = """
contract Base {
    modifier onlyAdmin() { require(msg.sender == admin, "no"); _; }
    modifier onlyOwner() { require(msg.sender == owner, "no"); _; }
}

contract Child is Base {
    modifier both() { onlyOwner; onlyAdmin; _; }
    function f() external both {}
}
"""


def write(tmp_path, files: dict[str, str]):
    for name, content in files.items():
        p = tmp_path / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
    return tmp_path


@requires_tree_sitter
class TestProjectIndex:
    def test_indexes_all_files(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        assert len(project.files) == 2

    def test_collects_contracts_across_files(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        assert "Ownable" in project.contracts
        assert "Vault" in project.contracts

    def test_reports_backends(self, tmp_path):
        write(tmp_path, {"src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        assert "solidity" in project.backends()

    def test_aggregates_state_vars(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        names = {v.name for v in project.state_vars}
        assert "owner" in names
        assert "balances" in names


@requires_tree_sitter
class TestInheritance:
    def test_resolves_direct_base(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        assert project.ancestors("Vault") == ["Ownable"]

    def test_resolves_transitive_base(self, tmp_path):
        src = """
contract A {}
contract B is A {}
contract C is B {}
"""
        write(tmp_path, {"src/X.sol": src})
        project = build_project(Scope(root=tmp_path))
        assert project.ancestors("C") == ["B", "A"]

    def test_cycle_does_not_hang(self, tmp_path):
        src = """
contract A is B {}
contract B is A {}
"""
        write(tmp_path, {"src/X.sol": src})
        project = build_project(Scope(root=tmp_path))
        assert set(project.ancestors("A")) == {"B"}


@requires_tree_sitter
class TestModifierResolution:
    def test_finds_modifier_definition(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        assert "onlyOwner" in project.modifier_defs()

    def test_effective_guards_include_modifier_body(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        withdraw = next(f for f in project.functions if f.name == "withdraw")
        exprs = [e for e, _, _ in project.effective_guards(withdraw)]
        assert "msg.sender == owner" in exprs

    def test_effective_guards_include_body(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        withdraw = next(f for f in project.functions if f.name == "withdraw")
        exprs = [e for e, _, _ in project.effective_guards(withdraw)]
        assert any("amount <= balances" in e for e in exprs)

    def test_guard_origin_names_the_modifier(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        withdraw = next(f for f in project.functions if f.name == "withdraw")
        origins = {origin for _, origin, _ in project.effective_guards(withdraw)}
        assert "onlyOwner" in origins
        assert "body" in origins

    def test_chained_modifiers_resolve(self, tmp_path):
        write(tmp_path, {"src/X.sol": CHAINED})
        project = build_project(Scope(root=tmp_path))
        f = next(fn for fn in project.functions if fn.name == "f")
        exprs = [e for e, _, _ in project.effective_guards(f)]
        assert any("admin" in e for e in exprs)
        assert any("owner" in e for e in exprs)

    def test_modifier_cycle_does_not_hang(self, tmp_path):
        src = """
contract A {
    modifier m1() { m2; _; }
    modifier m2() { m1; _; }
    function f() external m1 {}
}
"""
        write(tmp_path, {"src/X.sol": src})
        project = build_project(Scope(root=tmp_path))
        f = next(fn for fn in project.functions if fn.name == "f")
        project.effective_guards(f)  # must terminate


@requires_tree_sitter
class TestUnguardedExternals:
    def test_finds_unguarded_external(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        names = {f.name for f in project.unguarded_external_functions()}
        assert "open" in names

    def test_excludes_guarded_external(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        names = {f.name for f in project.unguarded_external_functions()}
        assert "withdraw" not in names

    def test_excludes_internal_functions(self, tmp_path):
        src = "contract A { function f() internal {} }"
        write(tmp_path, {"src/X.sol": src})
        project = build_project(Scope(root=tmp_path))
        assert project.unguarded_external_functions() == []


@requires_tree_sitter
class TestModifierInvariants:
    def test_emits_invariant_for_modifier_guard(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        invs = resolve_modifier_invariants(project)
        assert any("msg.sender == owner" in i.expression for i in invs)

    def test_attributes_to_the_call_site_function(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        invs = resolve_modifier_invariants(project)
        owner_inv = next(i for i in invs if "msg.sender == owner" in i.expression)
        assert owner_inv.function == "withdraw"

    def test_records_the_modifier_in_the_message(self, tmp_path):
        write(tmp_path, {"src/Ownable.sol": BASE, "src/Vault.sol": VAULT})
        project = build_project(Scope(root=tmp_path))
        invs = resolve_modifier_invariants(project)
        owner_inv = next(i for i in invs if "msg.sender == owner" in i.expression)
        assert "onlyOwner" in owner_inv.message


# --- Regression test for the review finding -------------------------------


@requires_tree_sitter
class TestModifierResolutionIsContractScoped:
    """A no-op modifier must not be shadowed by another contract's real one."""

    TWO_CONTRACTS = """
contract Guarded {
    address public owner;
    modifier onlyOwner() { require(msg.sender == owner, "no"); _; }
}

contract Open {
    modifier onlyOwner() { _; }
    function sweep() external onlyOwner {
        payable(msg.sender).transfer(address(this).balance);
    }
}
"""

    def test_a_noop_modifier_does_not_count_as_a_guard(self, tmp_path):
        write(tmp_path, {"src/C.sol": self.TWO_CONTRACTS})
        p = build_project(Scope(root=tmp_path))
        sweep = next(f for f in p.functions if f.name == "sweep")
        assert p.effective_guards(sweep) == []
        unguarded = {f.name for f in p.unguarded_external_functions()}
        assert "sweep" in unguarded

    def test_the_real_modifier_still_guards_its_own_contract(self, tmp_path):
        src = """
contract Guarded {
    address public owner;
    modifier onlyOwner() { require(msg.sender == owner, "no"); _; }
    function sweep() external onlyOwner { }
}
"""
        write(tmp_path, {"src/C.sol": src})
        p = build_project(Scope(root=tmp_path))
        sweep = next(f for f in p.functions if f.name == "sweep")
        assert p.effective_guards(sweep)
