"use server";

import { revalidatePath } from "next/cache";

import { apiTry } from "@/lib/api";

export async function addSuppression(_: string | null, form: FormData): Promise<string | null> {
  const r = await apiTry("/v1/suppressions", {
    method: "POST",
    body: JSON.stringify({
      kind: form.get("kind") === "submission" ? "submission" : "known_issue",
      text: String(form.get("text") || ""),
      location: String(form.get("location") || ""),
    }),
  });
  revalidatePath("/suppressions");
  return r.error ?? null;
}

export async function importReadme(_: string | null, form: FormData): Promise<string | null> {
  const r = await apiTry<{ parsed: number; created: number }>("/v1/suppressions/import", {
    method: "POST",
    body: JSON.stringify({ readme: String(form.get("readme") || ""), source: String(form.get("source") || "import") }),
  });
  revalidatePath("/suppressions");
  return r.error ?? `Parsed ${r.data!.parsed}, added ${r.data!.created} new.`;
}

export async function deleteSuppression(form: FormData) {
  await apiTry(`/v1/suppressions/${String(form.get("id"))}`, { method: "DELETE" });
  revalidatePath("/suppressions");
}
