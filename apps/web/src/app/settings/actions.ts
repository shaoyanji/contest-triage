"use server";

import { revalidatePath } from "next/cache";

import { apiTry } from "@/lib/api";

export async function createKey(_: { key?: string; error?: string } | null, form: FormData) {
  const r = await apiTry<{ key: string }>("/v1/api-keys", {
    method: "POST",
    body: JSON.stringify({ name: String(form.get("name") || "") }),
  });
  revalidatePath("/settings");
  return r.error ? { error: r.error } : { key: r.data!.key };
}

export async function revokeKey(form: FormData) {
  await apiTry(`/v1/api-keys/${String(form.get("id"))}`, { method: "DELETE" });
  revalidatePath("/settings");
}
