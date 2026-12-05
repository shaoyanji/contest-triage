import { Card, PageTitle, when } from "@/components/ui";
import { apiJson } from "@/lib/api";
import type { Suppression } from "@/lib/types";
import { deleteSuppression } from "./actions";
import { AddForm, ImportForm } from "./forms";

export default async function SuppressionsPage() {
  const rows = await apiJson<Suppression[]>("/v1/suppressions");
  return (
    <>
      <PageTitle sub="Applied to every scan in your org. Marking a candidate “known” adds it here.">Suppressions</PageTitle>
      <div className="grid gap-6 lg:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
        <Card title={`${rows.length} suppressions`}>
          {rows.length === 0 ? (
            <p className="text-sm text-zinc-500">None yet.</p>
          ) : (
            <ul className="divide-y divide-zinc-100">
              {rows.map((s) => (
                <li key={s.id} className="flex items-start gap-4 py-3">
                  <div className="flex-1">
                    <p className="text-sm">{s.text}</p>
                    <p className="mt-0.5 text-xs text-zinc-500">
                      {s.kind === "submission" ? "submission" : "known issue"}
                      {s.location && <> · <span className="font-mono">{s.location}</span></>} · {s.source} · {when(s.created_at)}
                    </p>
                  </div>
                  <form action={deleteSuppression}>
                    <input type="hidden" name="id" value={s.id} />
                    <button className="text-xs text-zinc-400 hover:text-red-600">Delete</button>
                  </form>
                </li>
              ))}
            </ul>
          )}
        </Card>
        <div className="space-y-6">
          <Card title="Add one"><AddForm /></Card>
          <Card title="Import a README"><ImportForm /></Card>
        </div>
      </div>
    </>
  );
}
