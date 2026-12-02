// Mirrors apps/api/ct_api/schemas.py (packages/shared/openapi.json is the
// generated source of truth).

export type ScanStatus = "queued" | "running" | "complete" | "failed";
export type CandidateStatus = "new" | "investigating" | "confirmed" | "rejected" | "known";

export interface Scan {
  id: string;
  status: ScanStatus;
  backend: string;
  source_kind: string;
  source_name: string;
  repo_url: string;
  ref: string;
  commit_sha: string;
  options: Record<string, boolean>;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  error: string | null;
  error_code: string | null;
  invariant_count: number;
  candidate_count: number;
  actionable_count: number;
  file_count: number;
  report_url: string;
  base_scan_id: string | null;
}

export interface Invariant {
  id: string;
  kind: string;
  file: string;
  line: number;
  column: number;
  function: string;
  contract: string;
  expression: string;
  message: string;
  source: string;
  raw: string;
  excerpt: string;
  excerpt_start_line: number;
}

export interface ScorePart {
  reason: string;
  points: number;
}

export interface Candidate {
  id: string;
  scan_id: string;
  rank: number;
  title: string;
  severity: string;
  status: CandidateStatus;
  score: number;
  score_breakdown: ScorePart[];
  confidence: number;
  difficulty: number;
  privileged: boolean;
  conditional: boolean;
  regression: boolean;
  unguarded: boolean;
  documented: boolean;
  notes: string;
  has_poc: boolean;
  location: string;
  invariant: Invariant | null;
}

export interface Suppression {
  id: string;
  kind: "known_issue" | "submission";
  text: string;
  location: string;
  keywords: string[];
  source: string;
  created_at: string;
}

export interface ApiKey {
  id: string;
  name: string;
  prefix: string;
  last_used_at: string | null;
  created_at: string;
}

export interface Me {
  org: { id: string; name: string; slug: string; plan: string };
  via: "api_key" | "clerk";
  user_id: string | null;
}

export interface Usage {
  org_id: string;
  plan: string;
  period_start: string;
  scans_this_period: number;
  scan_limit: number | null;
  llm_invariants_this_period: number;
  llm_invariants_per_scan: number | null;
  seats_used: number;
  seat_limit: number | null;
  private_repos: boolean;
}

export interface Installation {
  installation_id: number;
  account_login: string;
  account_type: string;
  suspended: boolean;
}
