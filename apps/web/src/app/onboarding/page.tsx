import { buttonGhost, Card, ErrorNote, PageTitle } from "@/components/ui";
import { apiJson, apiTry } from "@/lib/api";
import type { Installation, Me, Usage } from "@/lib/types";
import { connectGithub } from "./actions";
import { RepoForm, UploadForm } from "./forms";

export default async function OnboardingPage({ searchParams }: PageProps<"/onboarding">) {
  const { github } = await searchParams;
  const me = await apiJson<Me>("/v1/me");
  const [usage, installs, repos] = await Promise.all([
    apiJson<Usage>(`/v1/orgs/${me.org.id}/usage`),
    apiJson<Installation[]>("/v1/github/installations"),
    apiTry<{ full_name: string }[]>("/v1/github/repos"),
  ]);
  const atLimit = usage.scan_limit !== null && usage.scans_this_period >= usage.scan_limit;

  return (
    <>
      <PageTitle sub="Connect GitHub, pick a repository, and get a ranked triage report.">New scan</PageTitle>
      <div className="grid gap-6 lg:grid-cols-3">
        <Card title="1. Connect GitHub">
          {installs.length > 0 ? (
            <ul className="space-y-1 text-sm">
              {installs.map((i) => (
                <li key={i.installation_id} className="font-mono text-xs">
                  ✓ {i.account_login} {i.suspended && <span className="text-red-600">(suspended)</span>}
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-sm text-zinc-600">Public repositories work without this. Private repositories need the GitHub App{!usage.private_repos && " and a paid plan"}.</p>
          )}
          <form action={connectGithub} className="mt-4">
            <button className={buttonGhost}>{installs.length ? "Add another account" : "Install the GitHub App"}</button>
          </form>
          {github === "unavailable" && (
            <div className="mt-3"><ErrorNote>The GitHub App is not configured on this deployment yet.</ErrorNote></div>
          )}
        </Card>
        <Card title="2. Pick a repository">
          {atLimit ? (
            <ErrorNote>
              You have used {usage.scans_this_period} of {usage.scan_limit} free scans this month.{" "}
              <a className="underline" href="/settings">Upgrade</a> for unlimited scans.
            </ErrorNote>
          ) : (
            <RepoForm
              idempotencyKey={crypto.randomUUID()}
              repos={(repos.data ?? []).map((r) => r.full_name)}
              allowLlm={usage.llm_invariants_per_scan !== 0}
            />
          )}
        </Card>
        <Card title="…or upload an archive">
          <p className="mb-3 text-sm text-zinc-600">A .zip or .tar.gz of the contest repository, up to 50 MB.</p>
          {!atLimit && <UploadForm idempotencyKey={crypto.randomUUID()} />}
        </Card>
      </div>
    </>
  );
}
