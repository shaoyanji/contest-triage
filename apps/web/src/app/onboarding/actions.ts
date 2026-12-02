"use server";

import { redirect } from "next/navigation";

import { apiTry } from "@/lib/api";

export async function startScan(_: string | null, form: FormData): Promise<string | null> {
  const repo = String(form.get("repo_url") || "").trim();
  if (!repo) return "Enter a GitHub repository.";
  const r = await apiTry<{ id: string }>("/v1/scans", {
    method: "POST",
    // One key per rendered form, so a double submit or retry is the same scan.
    headers: { "Idempotency-Key": String(form.get("idempotency_key") || crypto.randomUUID()) },
    body: JSON.stringify({
      repo_url: repo,
      ref: String(form.get("ref") || "").trim(),
      llm: form.get("llm") === "on",
    }),
  });
  if (r.error || !r.data) return r.error ?? "Could not start the scan.";
  redirect(`/scans/${r.data.id}`);
}

export async function startUpload(_: string | null, form: FormData): Promise<string | null> {
  const file = form.get("file");
  if (!(file instanceof File) || file.size === 0) return "Choose a .zip or .tar.gz file.";
  const body = new FormData();
  body.set("file", file);
  const r = await apiTry<{ id: string }>("/v1/scans", {
    method: "POST",
    headers: { "Idempotency-Key": String(form.get("idempotency_key") || crypto.randomUUID()) },
    body,
  });
  if (r.error || !r.data) return r.error ?? "Upload failed.";
  redirect(`/scans/${r.data.id}`);
}

export async function connectGithub() {
  const r = await apiTry<{ url: string }>("/v1/github/install");
  if (!r.data) redirect("/onboarding?github=unavailable");
  redirect(r.data.url);
}
