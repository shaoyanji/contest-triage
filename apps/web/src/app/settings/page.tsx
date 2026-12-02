import { buttonGhost, Card, PageTitle, when } from "@/components/ui";
import { apiJson } from "@/lib/api";
import type { ApiKey, Installation, Me, Usage } from "@/lib/types";
import { connectGithub } from "../onboarding/actions";
import { revokeKey } from "./actions";
import { NewKeyForm } from "./key-form";

function limit(n: number | null) {
  return n === null ? "unlimited" : String(n);
}

export default async function SettingsPage({ searchParams }: PageProps<"/settings">) {
  const { github } = await searchParams;
  const me = await apiJson<Me>("/v1/me");
  const [usage, keys, installs] = await Promise.all([
    apiJson<Usage>(`/v1/orgs/${me.org.id}/usage`),
    apiJson<ApiKey[]>("/v1/api-keys"),
    apiJson<Installation[]>("/v1/github/installations"),
  ]);
  return (
    <>
      <PageTitle sub={me.org.name}>Settings</PageTitle>
      <div className="grid gap-6 lg:grid-cols-2">
        <Card title="Plan and usage">
          <dl className="grid grid-cols-2 gap-y-2 text-sm">
            <dt className="text-zinc-500">Plan</dt>
            <dd className="font-medium capitalize" data-testid="plan">{usage.plan}</dd>
            <dt className="text-zinc-500">Scans this period</dt>
            <dd>{usage.scans_this_period} / {limit(usage.scan_limit)}</dd>
            <dt className="text-zinc-500">LLM invariants this period</dt>
            <dd>{usage.llm_invariants_this_period} (cap {limit(usage.llm_invariants_per_scan)} per scan)</dd>
            <dt className="text-zinc-500">Seats</dt>
            <dd>{usage.seats_used} / {limit(usage.seat_limit)}</dd>
            <dt className="text-zinc-500">Private repositories</dt>
            <dd>{usage.private_repos ? "yes" : "no"}</dd>
            <dt className="text-zinc-500">Period started</dt>
            <dd>{when(usage.period_start)}</dd>
          </dl>
          <div id="billing" />
        </Card>
        <Card title="GitHub">
          {github === "connected" && <p className="mb-3 text-sm text-emerald-700">GitHub App connected.</p>}
          {installs.length === 0 ? (
            <p className="text-sm text-zinc-500">No installations.</p>
          ) : (
            <ul className="space-y-1 text-sm">
              {installs.map((i) => (
                <li key={i.installation_id}>
                  <span className="font-mono">{i.account_login}</span> <span className="text-zinc-500">({i.account_type})</span>
                </li>
              ))}
            </ul>
          )}
          <form action={connectGithub} className="mt-4">
            <button className={buttonGhost}>Install the GitHub App</button>
          </form>
        </Card>
        <Card title="API keys">
          <p className="mb-3 text-sm text-zinc-600">
            For the CLI and CI: <code className="font-mono text-xs">Authorization: Bearer ct_live_…</code>
          </p>
          <NewKeyForm />
          <ul className="mt-4 divide-y divide-zinc-100">
            {keys.map((k) => (
              <li key={k.id} className="flex items-center justify-between py-2 text-sm">
                <span>
                  <span className="font-mono text-xs">{k.prefix}…</span> {k.name}
                  <span className="ml-2 text-xs text-zinc-400">last used {when(k.last_used_at)}</span>
                </span>
                <form action={revokeKey}>
                  <input type="hidden" name="id" value={k.id} />
                  <button className="text-xs text-zinc-400 hover:text-red-600">Revoke</button>
                </form>
              </li>
            ))}
          </ul>
        </Card>
      </div>
    </>
  );
}
