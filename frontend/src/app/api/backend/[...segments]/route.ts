import { NextResponse, type NextRequest } from "next/server";
import { backendFetch, clearSession, readToken, sameOrigin } from "@/lib/server/session";

export const maxDuration = 75;

const routes: [RegExp, string[]][] = [
  [/^auth\/(me|account)$/, ["GET", "DELETE"]],
  [/^profile$/, ["GET", "PATCH"]],
  [/^profile\/preferences$/, ["DELETE"]],
  [/^conversations$/, ["GET", "POST", "DELETE"]],
  [/^conversations\/[a-f0-9-]{36}$/i, ["GET", "PATCH", "DELETE"]],
  [/^conversations\/[a-f0-9-]{36}\/messages$/i, ["GET"]],
  [/^agent\/chat$/, ["POST"]],
  [/^recommendations$/, ["POST"]],
  [/^search\/retrieve$/, ["POST"]],
  [/^issues$/, ["GET"]],
  [/^feedback$/, ["GET", "POST"]],
  [/^feedback\/[a-f0-9-]{36}$/i, ["PATCH", "DELETE"]],
];

function error(status: number, code: string, message: string) {
  return NextResponse.json(
    { error: { code, message, request_id: crypto.randomUUID(), retryable: status >= 500 } },
    { status, headers: { "Cache-Control": "no-store" } },
  );
}

async function forward(request: NextRequest, context: { params: Promise<{ segments: string[] }> }) {
  const { segments } = await context.params;
  const path = segments.join("/");
  if (!routes.some(([pattern, methods]) => pattern.test(path) && methods.includes(request.method)) ||
      (path === "auth/me" && request.method !== "GET") ||
      (path === "auth/account" && request.method !== "DELETE")) {
    return error(404, "not_found", "This endpoint is unavailable.");
  }
  if (request.method !== "GET" && !sameOrigin(request)) {
    return error(403, "invalid_origin", "This request came from an unrecognized origin.");
  }
  const token = await readToken();
  if (!token) return error(401, "authentication_required", "Please sign in again.");

  const headers = new Headers({ Accept: "application/json", Authorization: `Bearer ${token}` });
  const key = request.headers.get("Idempotency-Key");
  if (path === "agent/chat" && key) headers.set("Idempotency-Key", key);

  try {
    let body: string | undefined;
    if (request.body && (request.method === "POST" || request.method === "PATCH")) {
      if (request.headers.get("content-type")?.split(";")[0] !== "application/json") {
        return error(415, "invalid_content_type", "Send requests as JSON.");
      }
      const reader = request.body.getReader();
      const chunks: Uint8Array[] = [];
      let size = 0;
      while (true) {
        const part = await reader.read();
        if (part.done) break;
        size += part.value.byteLength;
        if (size > 64 * 1024) {
          await reader.cancel();
          return error(413, "body_too_large", "The request is too large.");
        }
        chunks.push(part.value);
      }
      body = Buffer.concat(chunks).toString("utf8");
      headers.set("Content-Type", "application/json");
    }
    const upstream = await backendFetch("/api/" + path + request.nextUrl.search,
      { method: request.method, headers, body, signal: request.signal },
      path === "agent/chat" || path === "recommendations" ? 65_000 : 25_000,
    );
    const responseHeaders = new Headers({ "Cache-Control": "no-store" });
    for (const name of ["Content-Type", "X-Request-ID", "Retry-After"]) {
      const value = upstream.headers.get(name);
      if (value) responseHeaders.set(name, value);
    }
    const response = new NextResponse(upstream.body, { status: upstream.status, headers: responseHeaders });
    return upstream.status === 401 || (path === "auth/account" && upstream.ok) ? clearSession(response) : response;
  } catch (failure) {
    return failure instanceof Error && failure.name === "TimeoutError"
      ? error(504, "timeout", "The request took too long. Try again.")
      : error(502, "backend_unavailable", "OpenScout is temporarily unavailable.");
  }
}

export { forward as GET, forward as POST, forward as PATCH, forward as DELETE };
