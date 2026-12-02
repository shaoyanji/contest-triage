"use client";

import { useActionState } from "react";

import { button, ErrorNote, input } from "@/components/ui";
import { createKey } from "./actions";

export function NewKeyForm() {
  const [state, action, pending] = useActionState(createKey, null);
  return (
    <form action={action} className="flex flex-col gap-2">
      <div className="flex gap-2">
        <input name="name" placeholder="key name, e.g. ci" className={input} />
        <button className={button} disabled={pending}>Create</button>
      </div>
      {state?.key && (
        <p className="rounded border border-amber-200 bg-amber-50 p-2 text-xs">
          Copy it now; it is not shown again: <code className="break-all font-mono">{state.key}</code>
        </p>
      )}
      {state?.error && <ErrorNote>{state.error}</ErrorNote>}
    </form>
  );
}
