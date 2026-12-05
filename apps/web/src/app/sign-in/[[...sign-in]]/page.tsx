import { Card } from "@/components/ui";
import { clerkEnabled } from "@/lib/config";
import { KeyForm } from "../key-form";

export default async function SignInPage() {
  if (clerkEnabled) {
    const { SignIn } = await import("@clerk/nextjs");
    return (
      <div className="flex justify-center">
        <SignIn />
      </div>
    );
  }
  return (
    <div className="mx-auto max-w-md">
      <Card title="Sign in (local mode)">
        <p className="mb-4 text-sm text-zinc-600">
          Clerk is not configured, so this deployment accepts an org API key instead. Create one with{" "}
          <code className="font-mono text-xs">python -m ct_api.manage create-org --name you</code>. Set{" "}
          <code className="font-mono text-xs">NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY</code> to enable sign-up.
        </p>
        <KeyForm />
      </Card>
    </div>
  );
}
