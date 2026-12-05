# contest-triage Cloud — product spec

The CLI is the engine. This document specifies the SaaS built around it.

## What we are building

A web product where an auditor connects a contest repo, gets the triage report
in under a minute, works the ranked list in a browser, and shares a read-only
report with a teammate. The CLI stays the power-user surface and talks to the
same API.

The core insight that makes this a business rather than a script: **the
suppression layer compounds.** Every contest an auditor runs through the tool
teaches it what was already known. By the fifth contest the tool is suppressing
most of the noise before the auditor reads it. That is a data moat a one-off
script cannot have, and it is why this belongs in a SaaS rather than a pip
package.

## Why the backend is Python

The extraction engine is already Python (`contest_triage`). A Node or Go backend
would mean reimplementing tree-sitter parsing, modifier resolution, and the
scoring model, then keeping two implementations in sync forever. Instead the API
imports the library directly:

```python
from contest_triage import Scope, ScanOptions, scan
```

This is the single biggest architectural decision in the spec. It means the CLI
and the cloud product can never disagree about what a finding is, and every
engine improvement ships to both at once.

## Repository layout

A monorepo. The existing package stays where it is.

```
contest-triage/
  src/contest_triage/        # the engine — unchanged, published to PyPI
  tests/                     # engine tests — unchanged
  apps/
    api/                     # FastAPI service
    web/                     # Next.js frontend
    worker/                  # scan worker
  packages/
    shared/                  # generated API types shared by api and web
  infra/
    docker-compose.yml       # local dev: postgres, redis, api, worker, web
    migrations/              # alembic
  docs/
    SAAS.md                  # this file
```

## Data model

Postgres. Multi-tenant from the first migration — retrofitting tenancy is the
single most expensive mistake available here.

```
orgs            id, name, slug, stripe_customer_id, plan, created_at
users           id, org_id, email, name, role, created_at
memberships     (users are 1:1 with orgs in v1; the table exists for teams)
repos           id, org_id, provider, full_name, default_branch, private
scans           id, org_id, repo_id, base_scan_id, status, backend, created_at,
                started_at, finished_at, error, invariant_count, candidate_count
candidates      id, scan_id, title, severity, status, score, confidence,
                difficulty, privileged, conditional, regression, unguarded,
                documented, invariant_id, notes, poc_path
invariants      id, scan_id, kind, file, line, column, function, contract,
                expression, message, source
suppressions    id, org_id, kind, text, location, keywords, source, created_at
                -- org-scoped: this is the compounding asset
usage_events    id, org_id, kind, quantity, scan_id, created_at
api_keys        id, org_id, name, hashed_key, last_used_at, created_at
```

`suppressions` is org-scoped and is the moat. A suppression learned in one
contest applies to the next. It must never leak across orgs.

## API surface

FastAPI, versioned under `/v1`, JSON. Bearer auth: session cookie for the web
app, `Authorization: Bearer ct_live_...` for the CLI and CI.

```
POST   /v1/scans                 start a scan (repo_url or multipart upload)
GET    /v1/scans                 list, filterable by repo and status
GET    /v1/scans/{id}            status + summary
GET    /v1/scans/{id}/report     markdown report
GET    /v1/scans/{id}/report.json
GET    /v1/scans/{id}/candidates
PATCH  /v1/candidates/{id}       set status, notes, severity
POST   /v1/scans/{id}/poc        generate a PoC for one candidate
GET    /v1/scans/{id}/diff       diff against base_scan_id

POST   /v1/suppressions          add one by hand
POST   /v1/suppressions/import   import a README or submissions JSON
GET    /v1/suppressions
DELETE /v1/suppressions/{id}

GET    /v1/orgs/{id}/usage       scans this period, seats, ACU spend
POST   /v1/api-keys              mint a key
DELETE /v1/api-keys/{id}

POST   /v1/webhooks/github        GitHub App callback
POST   /v1/webhooks/stripe        billing events
```

Every mutating endpoint is idempotent where a retry is plausible. `POST
/v1/scans` takes an `Idempotency-Key` header.

## The scan pipeline in the cloud

A scan is a job, not a request. The API enqueues and returns `202` with a scan
id; the client polls or subscribes.

```
POST /v1/scans
  -> create scan row (status=queued)
  -> enqueue job
  -> 202 {id, status_url}

worker:
  -> clone repo at the requested ref into a scratch dir
  -> build_project(Scope(root=...))
  -> apply org suppressions from the database
  -> optional LLM pass, capped by plan
  -> persist invariants, candidates, suppressions
  -> status=complete
```

Constraints that matter:

- **Clone into a temp dir, never a shared one.** Two concurrent scans of the
  same repo must not see each other.
- **Cap repo size and file count** before cloning. A 2GB monorepo must fail
  fast with a clear error, not OOM the worker.
- **Timeout every scan.** 10 minutes hard. A hung scan must not hold a worker.
- **The worker imports the engine, it does not shell out to the CLI.** Same
  code path, structured errors.

## Auth and tenancy

Clerk for auth in v1 — it handles SSO, magic links, and org invites without us
building any of it. Every request resolves to an `org_id`; every query filters
on it. A single missing filter is a cross-tenant leak, so the data access layer
takes `org_id` as a required first argument rather than reading it from a
context var.

GitHub access is a **GitHub App**, not OAuth. An App gives per-repo
installation, short-lived tokens, and webhooks. OAuth scopes are too broad for
a tool that only needs to read source.

## Billing

Stripe subscriptions plus metered usage.

| Plan | Price | Scans/mo | Private repos | LLM pass | Seats |
| --- | --- | --- | --- | --- | --- |
| Free | $0 | 3 | no | no | 1 |
| Pro | $49/mo | unlimited | yes | 100 invariants/scan | 1 |
| Team | $199/mo | unlimited | yes | 500 invariants/scan | 5 |
| Enterprise | custom | unlimited | yes | uncapped | custom |

Metered overage on the LLM pass, because that is the only line with real
marginal cost. Everything else is compute we control.

Free tier exists to seed the suppression corpus. A free user who runs three
contests is a Pro user who has not paid yet.

## Frontend

Next.js App Router, Tailwind, deployed on Vercel. Five screens for v1:

1. **Onboarding** — connect GitHub, pick a repo, run the first scan.
2. **Scan list** — every scan, its repo, status, and how many candidates are
   still actionable.
3. **Scan detail** — the ranked table from the CLI report, but interactive.
   Click a candidate to see the invariant, the source excerpt, and the score
   breakdown. Mark it confirmed / rejected / known.
4. **Suppressions** — the org's learned suppression list, editable.
5. **Settings** — plan, usage, API keys, GitHub installation.

The scan detail screen is the product. Everything else is plumbing around it.

## CLI integration

Three new commands, no change to existing behaviour:

```
contest-triage cloud login          # device-code flow, stores a token
contest-triage cloud scan --repo .  # uploads and prints the report URL
contest-triage cloud push           # uploads local suppressions to the org
```

`--upload` on the existing `scan` command is an alias for `cloud scan`.

## Non-goals for v1

- Team collaboration beyond seats (no comments, no assignments)
- Self-hosted deployment
- Contest platform APIs (Code4rena, Cantina) — the JSON import covers it
- Automatic submission
- A mobile app

## Milestones

**M1 — the API works end to end.** Postgres schema, FastAPI, one worker, scan a
public repo via `curl`, get a report. No auth, no billing, no UI.

**M2 — tenancy and auth.** Clerk, orgs, GitHub App, private repos, API keys.

**M3 — the web app.** The five screens. A user can sign up and get a report
without touching a terminal.

**M4 — billing.** Stripe, plans, metered LLM usage, the paywall.

**M5 — the compounding loop.** Suppressions persist per org and apply to every
subsequent scan. This is the milestone that makes it a business rather than a
hosted script.

Ship M1 through M5 in that order. Each is independently demoable.
