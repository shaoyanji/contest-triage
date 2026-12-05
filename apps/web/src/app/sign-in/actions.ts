"use server";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import { API_KEY_COOKIE, apiUrl, clerkEnabled } from "@/lib/config";

/** Local mode only: validate an API key against /v1/me and keep it in an httpOnly cookie. */
export async function signInWithKey(_: string | null, form: FormData): Promise<string | null> {
  if (clerkEnabled) return "API-key sign-in is disabled when Clerk is configured.";
  const key = String(form.get("key") || "").trim();
  const res = await fetch(`${apiUrl}/v1/me`, { headers: { Authorization: `Bearer ${key}` }, cache: "no-store" });
  if (!res.ok) return "That key was not accepted.";
  (await cookies()).set(API_KEY_COOKIE, key, {
    httpOnly: true,
    sameSite: "lax",
    secure: process.env.NODE_ENV === "production",
    path: "/",
  });
  redirect("/scans");
}

export async function signOut() {
  (await cookies()).delete(API_KEY_COOKIE);
  redirect("/sign-in");
}
