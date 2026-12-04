import { NextResponse } from "next/server";
import { backendFetch, clearSession, readToken, sameOrigin } from "@/lib/server/session";

export async function POST(request: Request) {
  if (!sameOrigin(request)) return new Response(null, { status: 403 });
  const token = await readToken();
  if (token) {
    try {
      const revoked = await backendFetch("/api/auth/session", {
        method: "DELETE", headers: { Authorization: `Bearer ${token}` },
      });
      if (!revoked.ok && revoked.status !== 401) return new Response(null, { status: 503 });
    } catch {
      return new Response(null, { status: 503 });
    }
  }
  return clearSession(new NextResponse(null, { status: 204 }));
}
