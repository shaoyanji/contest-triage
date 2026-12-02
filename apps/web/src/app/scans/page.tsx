import Link from "next/link";

import { AutoRefresh } from "@/components/auto-refresh";
import { buttonGhost, Card, PageTitle, StatusBadge, when } from "@/components/ui";
import { apiJson } from "@/lib/api";
import type { Scan } from "@/lib/types";

export default async function ScansPage({ searchParams }: PageProps<"/scans">) {
  const { status } = await searchParams;
  const q = typeof status === "string" && status ? `?status=${encodeURIComponent(status)}` : "";
  const scans = await apiJson<Scan[]>(`/v1/scans${q}`);
  const pending = scans.some((s) => s.status === "queued" || s.status === "running");

  return (
    <>
      <AutoRefresh active={pending} />
      <div className="flex items-start justify-between">
        <PageTitle sub="Every scan in your org, newest first.">Scans</PageTitle>
        <Link href="/onboarding" className={buttonGhost}>
          New scan
        </Link>
      </div>
      <Card>
        {scans.length === 0 ? (
          <p className="text-sm text-zinc-500">
            No scans yet. <Link className="underline" href="/onboarding">Run your first one</Link>.
          </p>
        ) : (
          <table className="w-full text-sm">
            <thead className="text-left text-xs uppercase text-zinc-500">
              <tr>
                <th className="pb-2">Repository</th>
                <th className="pb-2">Status</th>
                <th className="pb-2 text-right">Actionable</th>
                <th className="pb-2 text-right">Invariants</th>
                <th className="pb-2 pl-6">Started</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100">
              {scans.map((s) => (
                <tr key={s.id} className="hover:bg-zinc-50">
                  <td className="py-2">
                    <Link href={`/scans/${s.id}`} className="font-mono text-xs font-medium hover:underline">
                      {s.source_name || s.repo_url || s.id}
                    </Link>
                    {s.commit_sha && <span className="ml-2 font-mono text-xs text-zinc-400">{s.commit_sha.slice(0, 7)}</span>}
                  </td>
                  <td className="py-2">
                    <StatusBadge status={s.status} />
                    {s.error_code && <span className="ml-2 text-xs text-red-600">{s.error_code}</span>}
                  </td>
                  <td className="py-2 text-right tabular-nums">{s.status === "complete" ? s.actionable_count : "—"}</td>
                  <td className="py-2 text-right tabular-nums">{s.status === "complete" ? s.invariant_count : "—"}</td>
                  <td className="py-2 pl-6 text-zinc-500">{when(s.created_at)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Card>
    </>
  );
}
