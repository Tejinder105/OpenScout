import { cache } from "react";
import { cookies } from "next/headers";
import { redirect } from "next/navigation";
import type { NextResponse } from "next/server";
import type { Account, Session } from "@/lib/api-types";

function httpOrigin(value: string) {
  const url = new URL(value);
  if (!["http:", "https:"].includes(url.protocol) || url.username || url.password || url.pathname !== "/" || url.search || url.hash) {
    throw new Error("Expected an HTTP(S) origin.");
  }
  return url;
}

export function appOrigin() {
  const origin = httpOrigin(process.env.APP_ORIGIN ?? "http://localhost:3000");
  if (origin.protocol !== "https:" && !["localhost", "127.0.0.1", "[::1]"].includes(origin.hostname)) {
    throw new Error("APP_ORIGIN must use HTTPS outside local development.");
  }
  return origin.origin;
}

export function backendFetch(path: string, options: RequestInit = {}, timeout = 15_000) {
  const privateService = process.env.BACKEND_SERVICE;
  const backend = httpOrigin(process.env.BACKEND_API_URL ?? (privateService ? `http://${privateService}` : "http://127.0.0.1:8000"));
  const deadline = AbortSignal.timeout(timeout);
  return fetch(backend.origin + path, {
    ...options,
    redirect: "error",
    cache: "no-store",
    signal: options.signal ? AbortSignal.any([options.signal, deadline]) : deadline,
  });
}

export function cookieOptions() {
  return { httpOnly: true, secure: appOrigin().startsWith("https:"), sameSite: "lax" as const, path: "/" };
}

export function sessionName() {
  return cookieOptions().secure ? "__Host-openscout-session" : "openscout-session";
}

export function oauthCookieName() {
  return cookieOptions().secure ? "__Host-openscout-oauth" : "openscout-oauth";
}

export const readToken = cache(async () => (await cookies()).get(sessionName())?.value);

export function setSession(response: NextResponse, session: Session) {
  response.cookies.set(sessionName(), session.access_token, { ...cookieOptions(), expires: new Date(session.expires_at) });
  return response;
}

export function clearSession(response: NextResponse) {
  response.cookies.set(sessionName(), "", { ...cookieOptions(), maxAge: 0 });
  return response;
}

export function sameOrigin(request: Request) {
  return request.headers.get("origin") === appOrigin();
}

export const requireAccount = cache(async (): Promise<Account> => {
  const token = await readToken();
  if (!token) redirect("/login");
  const result = await backendFetch("/api/auth/me", { headers: { Authorization: `Bearer ${token}` } });
  if (result.status === 401) redirect("/login?error=expired");
  if (!result.ok) throw new Error("The account service is unavailable.");
  return result.json() as Promise<Account>;
});
