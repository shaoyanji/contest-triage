// Clerk is on when its publishable key is set. Without it the app runs in a
// local-only mode where you sign in by pasting an API key (see .env.example).
export const clerkEnabled = Boolean(process.env.NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY);

// Server-side base URL of the API (inside compose: http://api:8000).
export const apiUrl = (process.env.API_URL || process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(
  /\/$/,
  "",
);

export const API_KEY_COOKIE = "ct_api_key";
