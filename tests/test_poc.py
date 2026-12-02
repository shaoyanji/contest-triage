from __future__ import annotations

import pytest

from contest_triage.invariants import Invariant, InvariantKind, Language
from contest_triage.poc import anchor_poc, foundry_poc, generate
from contest_triage.triage import Candidate, Severity


def cand(kind: InvariantKind = InvariantKind.REQUIRE) -> Candidate:
    return Candidate(
        title="missing access check on withdraw",
        invariant=Invariant("msg.sender == owner", kind, "src/Vault.sol", 42, "withdraw"),
        severity=Severity.HIGH,
        confidence=0.8,
    )


class TestFoundryPoC:
    def test_filename_is_a_test_file(self):
        assert foundry_poc(cand()).filename.endswith(".t.sol")

    def test_has_pragma_and_forge_import(self):
        content = foundry_poc(cand()).content
        assert "pragma solidity" in content
        assert 'import "forge-std/Test.sol";' in content

    def test_has_setup_and_test_function(self):
        content = foundry_poc(cand()).content
        assert "function setUp() public" in content
        assert "function test_" in content

    def test_embeds_the_invariant_location(self):
        content = foundry_poc(cand()).content
        assert "src/Vault.sol:42" in content

    def test_access_invariant_mentions_prank(self):
        content = foundry_poc(cand(InvariantKind.ACCESS)).content
        assert "vm.prank" in content

    def test_bound_invariant_mentions_the_bound(self):
        content = foundry_poc(cand(InvariantKind.BOUND)).content
        assert "bound" in content.lower()

    def test_contract_name_is_derived_from_title(self):
        content = foundry_poc(cand()).content
        assert "MissingAccessCheckOnWithdrawTest" in content

    def test_no_invariant_still_produces_a_stub(self):
        c = Candidate("bare finding")
        content = foundry_poc(c).content
        assert "TODO" in content


class TestAnchorPoC:
    def test_filename_is_rust(self):
        assert anchor_poc(cand()).filename.endswith(".rs")

    def test_has_tokio_test(self):
        content = anchor_poc(cand()).content
        assert "#[tokio::test]" in content
        assert "async fn" in content

    def test_embeds_the_invariant(self):
        assert "src/Vault.sol:42" in anchor_poc(cand()).content


class TestGenerate:
    def test_dispatch_solidity(self):
        assert generate(cand(), Language.SOLIDITY).language is Language.SOLIDITY

    def test_dispatch_rust(self):
        assert generate(cand(), Language.RUST).language is Language.RUST

    def test_unknown_language_raises(self):
        with pytest.raises(ValueError):
            generate(cand(), Language.UNKNOWN)


class TestPoCWrite:
    def test_writes_to_disk(self, tmp_path):
        poc = foundry_poc(cand())
        path = poc.write(tmp_path / "pocs")
        assert path.exists()
        assert path.read_text().startswith("// SPDX-License-Identifier")

    def test_creates_missing_directories(self, tmp_path):
        path = foundry_poc(cand()).write(tmp_path / "a" / "b" / "c")
        assert path.exists()
