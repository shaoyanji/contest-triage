"use client";

import { useActionState } from "react";

import { button, ErrorNote, input } from "@/components/ui";
import { startScan, startUpload } from "./actions";

export function RepoForm({ idempotencyKey, repos, allowLlm }: { idempotencyKey: string; repos: string[]; allowLlm: boolean }) {
  const [error, action, pending] = useActionState(startScan, null);
  return (
    <form action={action} className="space-y-3">
      <input type="hidden" name="idempotency_key" value={idempotencyKey} />
      <div>
        <label className="mb-1 block text-xs font-medium text-zinc-600">Repository</label>
        <input name="repo_url" list="repos" placeholder="https://github.com/owner/repo" className={input} required />
        <datalist id="repos">
          {repos.map((r) => (
            <option key={r} value={`https://github.com/${r}`} />
          ))}
        </datalist>
      </div>
      <div>
        <label className="mb-1 block text-xs font-medium text-zinc-600">Branch, tag or commit (optional)</label>
        <input name="ref" placeholder="default branch" className={input} />
      </div>
      <label className="flex items-center gap-2 text-sm text-zinc-600">
        <input type="checkbox" name="llm" disabled={!allowLlm} /> LLM invariant pass {!allowLlm && "(Pro and up)"}
      </label>
      {error && <ErrorNote>{error}</ErrorNote>}
      <button className={button} disabled={pending}>
        {pending ? "Starting…" : "Run scan"}
      </button>
    </form>
  );
}

export function UploadForm({ idempotencyKey }: { idempotencyKey: string }) {
  const [error, action, pending] = useActionState(startUpload, null);
  return (
    <form action={action} className="space-y-3">
      <input type="hidden" name="idempotency_key" value={idempotencyKey} />
      <input type="file" name="file" accept=".zip,.tar.gz,.tgz" className="text-sm" required />
      {error && <ErrorNote>{error}</ErrorNote>}
      <button className={button} disabled={pending}>
        {pending ? "Uploading…" : "Upload and scan"}
      </button>
    </form>
  );
}
