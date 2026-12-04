import { timingSafeEqual } from "node:crypto";
import { NextResponse, type NextRequest } from "next/server";
import { appOrigin, backendFetch, cookieOptions, oauthCookieName, setSession } from "@/lib/server/session";
import type { Session } from "@/lib/api-types";

export async function GET(request: NextRequest) {
  const [expected, verifier] = (request.cookies.get(oauthCookieName())?.value ?? "").split(".");
  const state = request.nextUrl.searchParams.get("state");
  const code = request.nextUrl.searchParams.get("code");

  function finish(path: string) {
    const response = NextResponse.redirect(new URL(path, appOrigin()), 303);
    response.headers.set("Cache-Control", "no-store");
    response.cookies.set(oauthCookieName(), "", { ...cookieOptions(), maxAge: 0 });
    return response;
  }

  if (!expected || !verifier || !code || !state ||
      Buffer.byteLength(expected) !== Buffer.byteLength(state) ||
      !timingSafeEqual(Buffer.from(expected), Buffer.from(state))) {
    return finish("/login?error=github");
  }
  try {
    const response = await backendFetch("/api/auth/github", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code, code_verifier: verifier }),
    }, 20_000);
    if (!response.ok) return finish(response.status === 403 ? "/login?error=invitation" : "/login?error=github");
    return setSession(finish("/chat"), await response.json() as Session);
  } catch {
    return finish("/login?error=unavailable");
  }
}
