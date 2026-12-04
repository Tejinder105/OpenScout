import { createHash, randomBytes } from "node:crypto";
import { NextResponse } from "next/server";
import { appOrigin, cookieOptions, oauthCookieName } from "@/lib/server/session";

export function GET() {
  const clientId = process.env.GITHUB_OAUTH_CLIENT_ID;
  if (!clientId) return NextResponse.redirect(new URL("/login?error=unavailable", appOrigin()));
  const state = randomBytes(32).toString("base64url");
  const verifier = randomBytes(48).toString("base64url");
  const target = new URL("https://github.com/login/oauth/authorize");
  target.search = new URLSearchParams({
    client_id: clientId,
    redirect_uri: appOrigin() + "/api/session/github/callback",
    state,
    code_challenge: createHash("sha256").update(verifier).digest("base64url"),
    code_challenge_method: "S256",
  }).toString();
  const response = NextResponse.redirect(target);
  response.headers.set("Cache-Control", "no-store");
  response.cookies.set(oauthCookieName(), state + "." + verifier, { ...cookieOptions(), maxAge: 600 });
  return response;
}
