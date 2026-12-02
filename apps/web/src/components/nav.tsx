import Link from "next/link";

import { clerkEnabled } from "@/lib/config";
import { signOut } from "@/app/sign-in/actions";

const links = [
  { href: "/scans", label: "Scans" },
  { href: "/onboarding", label: "New scan" },
  { href: "/suppressions", label: "Suppressions" },
  { href: "/settings", label: "Settings" },
];

async function Account() {
  if (clerkEnabled) {
    const { UserButton, OrganizationSwitcher } = await import("@clerk/nextjs");
    return (
      <div className="flex items-center gap-3">
        <OrganizationSwitcher />
        <UserButton />
      </div>
    );
  }
  return (
    <form action={signOut}>
      <button className="text-sm text-zinc-500 hover:text-zinc-900">Sign out</button>
    </form>
  );
}

export function Nav() {
  return (
    <header className="border-b border-zinc-200 bg-white">
      <div className="mx-auto flex max-w-7xl items-center gap-8 px-6 py-3">
        <Link href="/scans" className="font-mono text-sm font-semibold">
          contest-triage
        </Link>
        <nav className="flex flex-1 gap-5 text-sm">
          {links.map((l) => (
            <Link key={l.href} href={l.href} className="text-zinc-600 hover:text-zinc-900">
              {l.label}
            </Link>
          ))}
        </nav>
        <Account />
      </div>
    </header>
  );
}
