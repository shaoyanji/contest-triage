import "server-only";

import { cookies } from "next/headers";
import { redirect } from "next/navigation";

import { API_KEY_COOKIE, apiUrl, clerkEnabled } from "./config";

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
  ) {
    super(detail);
  }
}

async function token(): Promise<string | null> {
  if (clerkEnabled) {
    const { auth } = await import("@clerk/nextjs/server");
    return (await auth()).getToken();
  }
  return (await cookies()).get(API_KEY_COOKIE)?.value ?? null;
}

/** Call the API as the signed-in org. 401 sends the user to sign in. */
export async function api(path: string, init: RequestInit = {}): Promise<Response> {
  const t = await token();
  if (!t) redirect("/sign-in");
  const headers = new Headers(init.headers);
  headers.set("Authorization", `Bearer ${t}`);
  if (init.body && typeof init.body === "string" && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  const res = await fetch(`${apiUrl}${path}`, { ...init, headers, cache: "no-store" });
  if (res.status === 401) redirect("/sign-in");
  return res;
}

async function detail(res: Response): Promise<string> {
  try {
    const body = await res.json();
    return typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
  } catch {
    return res.statusText;
  }
}

export async function apiJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const res = await api(path, init);
  if (!res.ok) throw new ApiError(res.status, await detail(res));
  return (await res.json()) as T;
}

/** Like apiJson, but returns the error instead of throwing (for forms). */
export async function apiTry<T>(path: string, init: RequestInit = {}): Promise<{ data?: T; error?: string; status: number }> {
  const res = await api(path, init);
  if (!res.ok) return { error: await detail(res), status: res.status };
  return { data: res.status === 204 ? undefined : ((await res.json()) as T), status: res.status };
}
