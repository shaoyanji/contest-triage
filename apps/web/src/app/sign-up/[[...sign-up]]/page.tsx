import { redirect } from "next/navigation";

import { clerkEnabled } from "@/lib/config";

export default async function SignUpPage() {
  if (!clerkEnabled) redirect("/sign-in");
  const { SignUp } = await import("@clerk/nextjs");
  return (
    <div className="flex justify-center">
      <SignUp forceRedirectUrl="/onboarding" />
    </div>
  );
}
