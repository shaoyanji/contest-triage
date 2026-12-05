"use client";

import { useMemo, useState, useTransition } from "react";

import { button, buttonGhost, ErrorNote } from "@/components/ui";
import type { Candidate, CandidateStatus } from "@/lib/types";
import { generatePoc, saveNotes, setCandidateStatus } from "./actions";

const MARKS: { status: CandidateStatus; label: string; style: string }[] = [
  { status: "confirmed", label: "Confirmed", style: "border-emerald-300 text-emerald-800 hover:bg-emerald-50" },
  { status: "rejected", label: "Rejected", style: "border-zinc-300 text-zinc-700 hover:bg-zinc-100" },
  { status: "known", label: "Known", style: "border-amber-300 text-amber-800 hover:bg-amber-50" },
  { status: "new", label: "Reset", style: "border-zinc-200 text-zinc-500 hover:bg-zinc-50" },
];

const statusChip: Record<CandidateStatus, string> = {
  new: "text-zinc-500",
  investigating: "text-blue-700",
  confirmed: "text-emerald-700 font-medium",
  rejected: "text-zinc-400 line-through",
  known: "text-amber-700",
};

type Filter = "actionable" | "all" | CandidateStatus;

const cmp = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

// Mirrors the API's list order (score desc, title, id; codepoint order) so a rescore re-ranks without a reload.
function rerank(rows: Candidate[]): Candidate[] {
  return [...rows]
    .sort((a, b) => b.score - a.score || cmp(a.title, b.title) || cmp(a.id, b.id))
    .map((c, i) => ({ ...c, rank: i + 1 }));
}

export function CandidateExplorer({ scanId, candidates }: { scanId: string; candidates: Candidate[] }) {
  const [rows, setRows] = useState(candidates);
  const [selectedId, setSelectedId] = useState<string | null>(candidates[0]?.id ?? null);
  const [filter, setFilter] = useState<Filter>("actionable");
  const [error, setError] = useState<string | null>(null);
  const [poc, setPoc] = useState<{ filename: string; content: string } | null>(null);
  const [pending, start] = useTransition();

  const visible = useMemo(
    () =>
      rows.filter((c) =>
        filter === "all" ? true : filter === "actionable" ? !["rejected", "known"].includes(c.status) : c.status === filter,
      ),
    [rows, filter],
  );
  const selected = rows.find((c) => c.id === selectedId) ?? null;

  function mark(c: Candidate, status: CandidateStatus) {
    setError(null);
    start(async () => {
      const r = await setCandidateStatus(scanId, c.id, status);
      if (r.error || !r.data) return setError(r.error ?? "update failed");
      applyUpdate(r.data);
    });
  }

  function applyUpdate(updated: Candidate) {
    setRows((prev) =>
      rerank(prev.map((x) => (x.id === updated.id ? { ...x, ...updated, invariant: updated.invariant ?? x.invariant } : x))),
    );
  }

  return (
    <div className="grid grid-cols-1 gap-6 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
      <div className="rounded-lg border border-zinc-200 bg-white">
        <div className="flex gap-1 border-b border-zinc-100 px-3 py-2 text-xs">
          {(["actionable", "all", "confirmed", "known", "rejected"] as Filter[]).map((f) => (
            <button
              key={f}
              onClick={() => setFilter(f)}
              className={`rounded px-2 py-1 ${filter === f ? "bg-zinc-900 text-white" : "text-zinc-600 hover:bg-zinc-100"}`}
            >
              {f}
            </button>
          ))}
          <span className="ml-auto self-center text-zinc-400">{visible.length} shown</span>
        </div>
        <div className="max-h-[70vh] overflow-y-auto">
          <table className="w-full text-sm" data-testid="candidates">
            <thead className="sticky top-0 bg-white text-left text-xs uppercase text-zinc-500">
              <tr>
                <th className="px-3 py-2">#</th>
                <th className="py-2 text-right">Score</th>
                <th className="px-3 py-2">Candidate</th>
                <th className="px-3 py-2">Status</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100">
              {visible.map((c) => (
                <tr
                  key={c.id}
                  onClick={() => {
                    setSelectedId(c.id);
                    setPoc(null);
                  }}
                  className={`cursor-pointer ${c.id === selectedId ? "bg-zinc-100" : "hover:bg-zinc-50"}`}
                >
                  <td className="px-3 py-2 text-zinc-400 tabular-nums">{c.rank}</td>
                  <td className="py-2 text-right font-mono tabular-nums">{c.score.toFixed(1)}</td>
                  <td className="px-3 py-2">
                    <div className="font-mono text-xs">{c.location}</div>
                    <div className="text-xs text-zinc-500">
                      {c.invariant?.kind} · {c.severity}
                      {c.unguarded && " · unguarded"}
                      {c.regression && " · regression"}
                    </div>
                  </td>
                  <td className={`px-3 py-2 text-xs ${statusChip[c.status]}`}>{c.status}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {visible.length === 0 && <p className="p-4 text-sm text-zinc-500">Nothing in this view.</p>}
        </div>
      </div>

      {selected && (
        <aside className="space-y-4 lg:sticky lg:top-4 lg:self-start" data-testid="candidate-detail">
          <div className="rounded-lg border border-zinc-200 bg-white p-5">
            <h3 className="text-sm font-semibold">{selected.title}</h3>
            <p className="mt-1 font-mono text-xs text-zinc-500">{selected.location}</p>
            <div className="mt-4 flex flex-wrap gap-2">
              {MARKS.map((m) => (
                <button
                  key={m.status}
                  disabled={pending || selected.status === m.status}
                  onClick={() => mark(selected, m.status)}
                  className={`rounded-md border px-3 py-1 text-xs font-medium disabled:opacity-40 ${m.style}`}
                >
                  {m.label}
                </button>
              ))}
            </div>
            {selected.status === "known" && (
              <p className="mt-2 text-xs text-amber-700">Saved to your org&apos;s suppressions; future scans skip it.</p>
            )}
            {error && <div className="mt-3"><ErrorNote>{error}</ErrorNote></div>}
          </div>

          {selected.invariant && (
            <div className="rounded-lg border border-zinc-200 bg-white p-5">
              <h4 className="mb-2 text-xs font-semibold uppercase text-zinc-500">Invariant</h4>
              <p className="font-mono text-sm">{selected.invariant.expression || selected.invariant.raw}</p>
              <p className="mt-1 text-xs text-zinc-500">
                {selected.invariant.kind} in {selected.invariant.contract || "?"}.{selected.invariant.function || "?"}
                {selected.invariant.message && <> · “{selected.invariant.message}”</>}
              </p>
              {selected.invariant.excerpt && (
                <pre className="mt-4 overflow-x-auto rounded bg-zinc-950 p-3 text-xs leading-5 text-zinc-100">
                  {selected.invariant.excerpt.split("\n").map((line, i) => {
                    const n = selected.invariant!.excerpt_start_line + i;
                    const hit = n === selected.invariant!.line;
                    return (
                      <div key={i} className={hit ? "bg-amber-500/20" : ""}>
                        <span className="mr-3 inline-block w-8 select-none text-right text-zinc-500">{n}</span>
                        {line}
                      </div>
                    );
                  })}
                </pre>
              )}
            </div>
          )}

          <div className="rounded-lg border border-zinc-200 bg-white p-5">
            <h4 className="mb-2 text-xs font-semibold uppercase text-zinc-500">Why this score</h4>
            <table className="w-full text-sm" data-testid="score-breakdown">
              <tbody>
                {selected.score_breakdown.map((p, i) => (
                  <tr key={i}>
                    <td className="py-0.5">{p.reason}</td>
                    <td className={`py-0.5 text-right font-mono ${p.points < 0 ? "text-red-600" : ""}`}>
                      {p.points > 0 ? "+" : ""}
                      {p.points}
                    </td>
                  </tr>
                ))}
                <tr className="border-t border-zinc-200 font-semibold">
                  <td className="pt-1">Total</td>
                  <td className="pt-1 text-right font-mono">{selected.score.toFixed(1)}</td>
                </tr>
              </tbody>
            </table>
          </div>

          <div className="rounded-lg border border-zinc-200 bg-white p-5">
            <Notes key={selected.id} scanId={scanId} candidate={selected} onSaved={(notes) =>
              setRows((prev) => prev.map((x) => (x.id === selected.id ? { ...x, notes } : x)))} />
            <div className="mt-4">
              <button
                className={buttonGhost}
                disabled={pending}
                onClick={() =>
                  start(async () => {
                    const r = await generatePoc(scanId, selected.id);
                    if (r.error || !r.data) return setError(r.error ?? "PoC failed");
                    setPoc(r.data);
                    applyUpdate(r.data.candidate);
                  })
                }
              >
                Scaffold PoC
              </button>
              {poc && (
                <div className="mt-3">
                  <p className="font-mono text-xs text-zinc-500">{poc.filename}</p>
                  <pre className="mt-1 max-h-80 overflow-auto rounded bg-zinc-950 p-3 text-xs text-zinc-100">{poc.content}</pre>
                </div>
              )}
            </div>
          </div>
        </aside>
      )}
    </div>
  );
}

function Notes({ scanId, candidate, onSaved }: { scanId: string; candidate: Candidate; onSaved: (n: string) => void }) {
  const [notes, setNotes] = useState(candidate.notes);
  const [pending, start] = useTransition();
  return (
    <div>
      <h4 className="mb-2 text-xs font-semibold uppercase text-zinc-500">Notes</h4>
      <textarea
        value={notes}
        onChange={(e) => setNotes(e.target.value)}
        rows={3}
        className="w-full rounded-md border border-zinc-300 p-2 text-sm"
      />
      <button
        className={`${button} mt-2`}
        disabled={pending || notes === candidate.notes}
        onClick={() => start(async () => {
          const r = await saveNotes(scanId, candidate.id, notes);
          if (r.data) onSaved(r.data.notes);
        })}
      >
        Save notes
      </button>
    </div>
  );
}
