"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

/** Re-render the server component every few seconds while work is pending. */
export function AutoRefresh({ active, ms = 2500 }: { active: boolean; ms?: number }) {
  const router = useRouter();
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => router.refresh(), ms);
    return () => clearInterval(t);
  }, [active, ms, router]);
  return null;
}
