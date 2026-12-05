import Link from "next/link";
import { notFound } from "next/navigation";

import { AutoRefresh } from "@/components/auto-refresh";
import { buttonGhost, Card, ErrorNote, PageTitle, StatusBadge, when } from "@/components/ui";
import { ApiError, apiJson } from "@/lib/api";
import type { Candidate, Scan } from "@/lib/types";
import { CandidateExplorer } from "./explorer";

export default async function ScanPage({ params }: PageProps<"/scans/[id]">) {
  const { id } = await params;
  let scan: Scan;
  try {
    scan = await apiJson<Scan>(`/v1/scans/${id}`);
  } catch (e) {
    if (e instanceof ApiError && (e.status === 404 || e.status === 422)) notFound();
    throw e;
  }
  const pending = scan.status === "queued" || scan.status === "running";
  const candidates = scan.status === "complete" ? await apiJson<Candidate[]>(`/v1/scans/${id}/candidates`) : [];

  return (
    <>
      <AutoRefresh active={pending} />
      <div className="flex items-start justify-between gap-4">
        <PageTitle
          sub={
            <>
              {scan.commit_sha && <span className="font-mono">{scan.commit_sha.slice(0, 12)}</span>} · {scan.backend || "—"} ·
              started {when(scan.created_at)}
            </>
          }
        >
          <span className="font-mono">{scan.source_name || scan.repo_url}</span> <StatusBadge status={scan.status} />
        </PageTitle>
        {scan.status === "complete" && (
          <a href={`/scans/${id}/report`} className={buttonGhost}>
            Download report.md
          </a>
        )}
      </div>

      {pending && (
        <Card>
          <p className="text-sm text-zinc-600">
            {scan.status === "queued" ? "Waiting for a worker…" : "Cloning and extracting invariants…"} This page updates by itself.
          </p>
        </Card>
      )}
      {scan.status === "failed" && (
        <ErrorNote>
          <span className="font-mono">{scan.error_code}</span>: {scan.error}{" "}
          <Link href="/onboarding" className="underline">
            Try again
          </Link>
        </ErrorNote>
      )}
      {scan.status === "complete" && (
        <>
          <dl className="mb-6 grid grid-cols-4 gap-4">
            {[
              ["Invariants", scan.invariant_count],
              ["Candidates", scan.candidate_count],
              ["Actionable", scan.actionable_count],
              ["Files", scan.file_count],
            ].map(([k, v]) => (
              <div key={k} className="rounded-lg border border-zinc-200 bg-white px-4 py-3">
                <dt className="text-xs uppercase text-zinc-500">{k}</dt>
                <dd className="text-lg font-semibold tabular-nums">{v}</dd>
              </div>
            ))}
          </dl>
          <CandidateExplorer scanId={id} candidates={candidates} />
        </>
      )}
    </>
  );
}
