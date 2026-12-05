"use client";

import { useActionState } from "react";

import { button, input } from "@/components/ui";
import { addSuppression, importReadme } from "./actions";

export function AddForm() {
  const [msg, action, pending] = useActionState(addSuppression, null);
  return (
    <form action={action} className="space-y-2">
      <select name="kind" className={input}>
        <option value="known_issue">Known issue</option>
        <option value="submission">Prior submission</option>
      </select>
      <textarea name="text" rows={3} placeholder="e.g. Owner can drain the vault via sweep()" className={input} required minLength={3} />
      <input name="location" placeholder="src/Vault.sol:48 (optional)" className={input} />
      {msg && <p className="text-sm text-red-600">{msg}</p>}
      <button className={button} disabled={pending}>Add</button>
    </form>
  );
}

export function ImportForm() {
  const [msg, action, pending] = useActionState(importReadme, null);
  return (
    <form action={action} className="space-y-2">
      <input name="source" placeholder="contest name (optional)" className={input} />
      <textarea name="readme" rows={5} placeholder="Paste the contest README's known-issues section" className={input} required />
      {msg && <p className="text-sm text-zinc-600">{msg}</p>}
      <button className={button} disabled={pending}>Import</button>
    </form>
  );
}
