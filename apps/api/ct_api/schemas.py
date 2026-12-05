"""Request and response bodies."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ScanCreate(BaseModel):
    repo_url: str = Field(description="github.com URL or owner/name")
    ref: str = Field(default="", description="branch, tag or commit; default branch if empty")
    base_scan_id: uuid.UUID | None = None
    llm: bool = False
    comments: bool = True
    unguarded: bool = True


class ScanAccepted(BaseModel):
    id: uuid.UUID
    status: str
    status_url: str


class ScanOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    org_id: uuid.UUID
    repo_id: uuid.UUID | None
    base_scan_id: uuid.UUID | None
    status: str
    backend: str
    source_kind: str
    source_name: str
    repo_url: str
    ref: str
    commit_sha: str
    options: dict
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    error: str | None
    error_code: str | None
    invariant_count: int
    candidate_count: int
    actionable_count: int
    file_count: int
    backends: dict
    report_url: str = ""


class InvariantOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    file: str
    line: int
    column: int
    function: str
    contract: str
    expression: str
    message: str
    source: str
    raw: str
    excerpt: str
    excerpt_start_line: int


class ScorePart(BaseModel):
    reason: str
    points: float


class CandidateOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    scan_id: uuid.UUID
    rank: int = 0
    title: str
    severity: str
    status: str
    score: float
    score_breakdown: list[ScorePart]
    confidence: float
    difficulty: float
    privileged: bool
    conditional: bool
    regression: bool
    unguarded: bool
    documented: bool
    notes: str
    poc_path: str
    has_poc: bool = False
    location: str = ""
    invariant: InvariantOut | None = None


Status = Literal["new", "investigating", "confirmed", "rejected", "known"]
SeverityT = Literal["critical", "high", "medium", "low", "info"]


class CandidatePatch(BaseModel):
    status: Status | None = None
    notes: str | None = Field(default=None, max_length=20_000)
    severity: SeverityT | None = None


class PocRequest(BaseModel):
    candidate_id: uuid.UUID
    language: Literal["solidity", "rust"] | None = None
    contract: str = Field(default="Target", max_length=100, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")


class PocOut(BaseModel):
    candidate_id: uuid.UUID
    filename: str
    language: str
    content: str
    candidate: CandidateOut


class SuppressionCreate(BaseModel):
    kind: Literal["known_issue", "submission"] = "known_issue"
    text: str = Field(min_length=3, max_length=5_000)
    location: str = Field(default="", max_length=500)
    source: str = Field(default="manual", max_length=300)


class SuppressionImport(BaseModel):
    readme: str | None = Field(default=None, max_length=2_000_000)
    submissions: object | None = None
    source: str = Field(default="import", max_length=300)


class SuppressionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    text: str
    location: str
    keywords: list[str]
    source: str
    created_at: datetime


class SuppressionImportResult(BaseModel):
    parsed: int
    created: int
    suppressions: list[SuppressionOut]


class ApiKeyCreate(BaseModel):
    name: str = Field(default="", max_length=200)


class ApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    prefix: str
    last_used_at: datetime | None
    created_at: datetime


class ApiKeyCreated(ApiKeyOut):
    key: str = Field(description="shown once; store it now")


class UsageOut(BaseModel):
    org_id: uuid.UUID
    plan: str
    period_start: datetime
    scans_this_period: int
    scan_limit: int | None
    llm_invariants_this_period: int
    llm_invariants_per_scan: int | None
    seats_used: int
    seat_limit: int | None
    private_repos: bool
