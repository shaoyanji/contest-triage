"use server";

import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";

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

export async function startCheckout(form: FormData) {
  const r = await apiTry<{ url: string }>("/v1/billing/checkout", {
    method: "POST",
    body: JSON.stringify({ plan: String(form.get("plan")) }),
  });
  redirect(r.data ? r.data.url : `/settings?billing=${r.status === 503 ? "unavailable" : "error"}`);
}

export async function openPortal() {
  const r = await apiTry<{ url: string }>("/v1/billing/portal", { method: "POST" });
  const outcome = r.status === 503 ? "unavailable" : r.status === 409 ? "no_subscription" : "error";
  redirect(r.data ? r.data.url : `/settings?billing=${outcome}`);
}
