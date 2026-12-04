import type {
  Account, ChatResponse, Conversation, ExplicitFeedback, Feedback, FeedbackPage,
  FeedbackType, Message, PreferenceField, PreferenceUpdate, Profile, RecommendationResponse,
} from "@/lib/api-types";

export class ApiFailure extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly code?: string,
    readonly requestId?: string,
    readonly retryAfter?: string,
  ) {
    super(message);
  }
}

export async function send<T>(
  route: string,
  { method = "GET", data, signal, key, deadline = 25_000 }: {
    method?: string; data?: unknown; signal?: AbortSignal; key?: string; deadline?: number;
  } = {},
): Promise<T> {
  const timeout = AbortSignal.timeout(deadline);
  let response: Response;
  try {
    response = await fetch(route, {
      method, cache: "no-store",
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      headers: {
        Accept: "application/json",
        ...(data === undefined ? {} : { "Content-Type": "application/json" }),
        ...(key ? { "Idempotency-Key": key } : {}),
      },
      body: data === undefined ? undefined : JSON.stringify(data),
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiFailure(timeout.aborted ? "The request timed out. Please try again." : "Could not connect to OpenScout.", 0);
  }
  if (response.status === 204) return undefined as T;
  const payload = await response.json().catch(() => null);
  if (!response.ok) {
    if (response.status === 401 && typeof window !== "undefined") window.location.replace("/login?error=expired");
    const retryAfter = response.headers.get("Retry-After") ?? undefined;
    const message = payload?.error?.message ?? payload?.message ?? "The request could not be completed.";
    throw new ApiFailure(
      response.status === 429 && retryAfter && /^\d+$/.test(retryAfter)
        ? `${message} Try again in ${retryAfter} seconds.`
        : message,
      response.status, payload?.error?.code,
      payload?.error?.request_id ?? response.headers.get("X-Request-ID") ?? undefined,
      retryAfter,
    );
  }
  return payload as T;
}

const backend = "/api/backend";
const itemPath = (resource: string, id: string) => `${backend}/${resource}/${encodeURIComponent(id)}`;

export const api = {
  account: (signal?: AbortSignal) => send<Account>(backend + "/auth/me", { signal }),
  logout: () => send<void>("/api/session/logout", { method: "POST" }),
  deleteAccount: () => send<void>(backend + "/auth/account", { method: "DELETE" }),
  profile: (signal?: AbortSignal) => send<Profile>(backend + "/profile", { signal }),
  editProfile: (version: number, updates: PreferenceUpdate[]) =>
    send<Profile>(backend + "/profile", { method: "PATCH", data: { profile_version: version, updates } }),
  clearPreferences: (version: number, field?: PreferenceField) =>
    send<Profile>(backend + "/profile/preferences?" + new URLSearchParams({
      profile_version: String(version), ...(field ? { field } : {}),
    }), { method: "DELETE" }),
  conversations: (offset: number, archived = false, signal?: AbortSignal) =>
    send<Conversation[]>(`${backend}/conversations?limit=20&offset=${offset}&archived=${archived}`, { signal }),
  conversation: (id: string, signal?: AbortSignal) => send<Conversation>(itemPath("conversations", id), { signal }),
  createConversation: (title: string) => send<Conversation>(backend + "/conversations", { method: "POST", data: { title } }),
  editConversation: (id: string, data: { title?: string; is_archived?: boolean }) =>
    send<Conversation>(itemPath("conversations", id), { method: "PATCH", data }),
  deleteConversation: (id: string) => send<void>(itemPath("conversations", id), { method: "DELETE" }),
  clearConversations: () => send<void>(backend + "/conversations", { method: "DELETE" }),
  messages: (id: string, after: number, signal?: AbortSignal) =>
    send<Message[]>(itemPath("conversations", id) + `/messages?limit=50&after_sequence=${after}`, { signal }),
  chat: (conversationId: string, message: string, key: string, signal?: AbortSignal) =>
    send<ChatResponse>(backend + "/agent/chat", {
      method: "POST", data: { conversation_id: conversationId, message }, deadline: 70_000, key, signal,
    }),
  recommend: (query: string, signal?: AbortSignal) =>
    send<RecommendationResponse>(backend + "/recommendations", { method: "POST", data: { query }, deadline: 70_000, signal }),
  feedback: (offset = 0, item?: string, signal?: AbortSignal, type?: FeedbackType) =>
    send<FeedbackPage>(backend + "/feedback?" + new URLSearchParams({
      limit: "20", offset: String(offset), ...(item ? { recommendation_item_id: item } : {}),
      ...(type ? { feedback_type: type } : {}),
    }), { signal }),
  addFeedback: (item: string, type: FeedbackType, comment?: string | null) =>
    send<Feedback>(backend + "/feedback", { method: "POST", data: { recommendation_item_id: item, feedback_type: type, comment } }),
  editFeedback: (id: string, type: ExplicitFeedback, comment?: string | null) =>
    send<Feedback>(itemPath("feedback", id), { method: "PATCH", data: { feedback_type: type, comment } }),
  deleteFeedback: (id: string) => send<void>(itemPath("feedback", id), { method: "DELETE" }),
};
