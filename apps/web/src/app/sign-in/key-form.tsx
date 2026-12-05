"use client";

import { useActionState } from "react";

import { button, ErrorNote, input } from "@/components/ui";
import { signInWithKey } from "./actions";

export function KeyForm() {
  const [error, action, pending] = useActionState(signInWithKey, null);
  return (
    <form action={action} className="space-y-3">
      <input name="key" placeholder="ct_live_…" className={input} autoComplete="off" required />
      {error && <ErrorNote>{error}</ErrorNote>}
      <button className={button} disabled={pending}>
        {pending ? "Checking…" : "Sign in"}
      </button>
    </form>
  );
}
