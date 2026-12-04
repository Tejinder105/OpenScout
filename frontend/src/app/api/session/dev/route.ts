import { NextResponse } from "next/server";
import { appOrigin, backendFetch, sameOrigin, setSession } from "@/lib/server/session";
import type { Session } from "@/lib/api-types";

export async function POST(request: Request) {
  if (!sameOrigin(request)) return new Response(null, { status: 403 });
  if (process.env.DEV_SESSION_ENABLED !== "true") return new Response(null, { status: 404 });
  try {
    const response = await backendFetch("/api/auth/sessions", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
    });
    if (response.ok) return setSession(NextResponse.redirect(new URL("/chat", appOrigin()), 303), await response.json() as Session);
  } catch {
    // The login page presents a retryable service notice.
  }
  return NextResponse.redirect(new URL("/login?error=unavailable", appOrigin()), 303);
}
