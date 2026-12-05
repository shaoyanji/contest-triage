import { clerkMiddleware, createRouteMatcher } from "@clerk/nextjs/server";
import { NextResponse, type NextRequest } from "next/server";

import { API_KEY_COOKIE, clerkEnabled } from "@/lib/config";

const isPublic = createRouteMatcher(["/sign-in(.*)", "/sign-up(.*)"]);

const withClerk = clerkMiddleware(async (auth, req) => {
  if (!isPublic(req)) await auth.protect();
});

function withApiKey(req: NextRequest) {
  if (isPublic(req) || req.cookies.has(API_KEY_COOKIE)) return NextResponse.next();
  return NextResponse.redirect(new URL("/sign-in", req.url));
}

export default clerkEnabled ? withClerk : withApiKey;

export const config = {
  matcher: [
    "/((?!_next|[^?]*\\.(?:html?|css|js(?!on)|jpe?g|webp|png|gif|svg|ttf|woff2?|ico|csv|docx?|xlsx?|zip|webmanifest)).*)",
  ],
};
