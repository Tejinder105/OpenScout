"use client";

import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";
import Markdown from "react-markdown";
import { ConversationSidebar } from "@/components/conversation-sidebar";
import { RecommendationResults, UnverifiedCandidates } from "@/components/recommendation-card";
import { Button } from "@/components/ui/button";
import { api, ApiFailure } from "@/lib/api";
import type { ChatResponse, Message } from "@/lib/api-types";

const starters = [
  "Find beginner-friendly Python backend issues.",
  "Recommend AI agent projects based on my skills.",
  "I want to learn Rust through open-source contributions.",
  "Find unassigned database optimization issues.",
];

function messageMarkup(message: string) {
  return <Markdown skipHtml allowedElements={["p", "strong", "em", "code", "pre", "ul", "ol", "li", "br", "blockquote", "h2", "h3"]}>{message}</Markdown>;
}

function MessageBubble({ message }: { message: Message }) {
  return message.role === "user" ? (
    <div className="ml-auto max-w-[90%] rounded-xl bg-secondary px-4 py-3 text-sm whitespace-pre-wrap">{message.content}</div>
  ) : (
    <div>
      <div className="space-y-2 wrap-anywhere text-sm leading-relaxed [&_li]:ml-4 [&_ul]:list-disc [&_ol]:list-decimal [&_pre]:overflow-auto [&_pre]:rounded [&_pre]:bg-muted [&_pre]:p-3">{messageMarkup(message.content.split("\nPrevious result references:\n", 1)[0])}</div>
      {message.recommendation ? <RecommendationResults result={message.recommendation} /> : null}
      {message.clarification_question && !message.content.includes(message.clarification_question) ? <p className="mt-2 text-sm font-medium">{message.clarification_question}</p> : null}
      {message.warnings?.length ? <p className="mt-2 text-xs text-muted-foreground">{message.warnings.join(" ")}</p> : null}
      {!message.recommendation && message.candidates?.length ? <UnverifiedCandidates candidates={message.candidates} /> : null}
    </div>
  );
}

type Attempt = { message: string; key: string; conversation?: string };

export function ChatWorkspace({ conversationId }: { conversationId?: string }) {
  const router = useRouter();
  const cache = useQueryClient();
  const [draft, setDraft] = useState("");
  const [attempt, setAttempt] = useState<Attempt>();
  const [latest, setLatest] = useState<{ message: string; response: ChatResponse }>();
  const history = useInfiniteQuery({
    queryKey: ["messages", conversationId], initialPageParam: 0, enabled: Boolean(conversationId),
    queryFn: ({ pageParam, signal }) => api.messages(conversationId!, pageParam, signal),
    getNextPageParam: (page) => page.length === 50 ? page.at(-1)?.sequence_number : undefined,
  });
  const conversation = useQuery({
    queryKey: ["conversation", conversationId], enabled: Boolean(conversationId),
    queryFn: ({ signal }) => api.conversation(conversationId!, signal),
  });

  const send = useMutation({
    mutationFn: async (current: Attempt) => {
      const id = current.conversation ?? (await api.createConversation(current.message.replace(/\s+/g, " ").slice(0, 100))).id;
      setAttempt({ ...current, conversation: id });
      return { id, message: current.message, response: await api.chat(id, current.message, current.key) };
    },
    onSuccess: async ({ id, message, response }) => {
      setDraft("");
      setAttempt(undefined);
      setLatest({ message, response });
      await Promise.all([
        cache.invalidateQueries({ queryKey: ["conversations"] }),
        cache.invalidateQueries({ queryKey: ["messages", id] }),
      ]);
      if (!conversationId) router.replace(`/chat/${id}`);
    },
    onError: (error) => {
      if (error instanceof ApiFailure && error.code === "agent_unavailable") {
        setAttempt((current) => current ? { ...current, key: crypto.randomUUID() } : current);
      }
    },
  });

  const rows = history.data?.pages.flat() ?? [];
  const latestId = latest?.response.request_id;
  const hasLatestUser = latestId && rows.some((row) => row.request_id === latestId && row.role === "user");
  const hasLatestAssistant = latestId && rows.some((row) => row.request_id === latestId && row.role === "assistant");
  const error = send.error ?? history.error ?? conversation.error;

  return (
    <main id="main-content" className="mx-auto grid min-h-[calc(100dvh-4rem)] max-w-[1320px] lg:grid-cols-[17rem_minmax(0,1fr)]">
      <ConversationSidebar active={conversationId} />
      <section className="flex min-w-0 flex-col px-4 pb-6 pt-5 sm:px-8" aria-label="Contribution chat">
        <h1 className="mb-5 text-xl font-semibold tracking-tight">{conversation.data?.title ?? "Contribution chat"}</h1>
        {conversationId && history.isPending ? (
          <div className="space-y-4" role="status"><span className="sr-only">Loading conversation</span><div className="h-16 rounded-lg bg-muted" /><div className="h-12 w-3/4 rounded-lg bg-muted" /></div>
        ) : null}
        {!conversationId && !latest && !send.isPending ? (
          <div className="mb-6 max-w-xl">
            <p className="text-muted-foreground">Describe what you want to work on, or start with a suggestion.</p>
            <div className="mt-4 grid gap-2 sm:grid-cols-2">
              {starters.map((prompt) => <Button key={prompt} variant="outline" className="h-auto justify-start whitespace-normal py-2.5 text-left" onClick={() => setDraft(prompt)}>{prompt}</Button>)}
            </div>
          </div>
        ) : null}
        <div className="mb-5 flex flex-1 flex-col gap-5" aria-live="polite" aria-busy={send.isPending}>
          {rows.map((row) => <MessageBubble key={row.id} message={row} />)}
          {history.hasNextPage ? <Button variant="outline" size="sm" className="self-start" disabled={history.isFetchingNextPage} onClick={() => void history.fetchNextPage()}>Load more messages</Button> : null}
          {latest ? (
            <>
              {!hasLatestUser ? <div className="ml-auto rounded-xl bg-secondary px-4 py-3 text-sm">{latest.message}</div> : null}
              {!hasLatestAssistant ? (
                <div>
                  <div className="space-y-2 wrap-anywhere text-sm">{messageMarkup(latest.response.message)}</div>
                  {latest.response.clarification_question && !latest.response.message.includes(latest.response.clarification_question) ? <p className="mt-2 text-sm font-medium">{latest.response.clarification_question}</p> : null}
                  {latest.response.recommendation ? <RecommendationResults result={latest.response.recommendation} /> : null}
                  {latest.response.warnings.length ? <p className="mt-2 text-xs text-muted-foreground">{latest.response.warnings.join(" ")}</p> : null}
                  {!latest.response.recommendation && latest.response.candidates.length ? <UnverifiedCandidates candidates={latest.response.candidates} /> : null}
                </div>
              ) : null}
            </>
          ) : null}
          {send.isPending ? <p role="status" className="text-sm text-muted-foreground">OpenScout is working on your request…</p> : null}
        </div>
        {error ? (
          <p role="alert" className="mb-3 text-sm text-destructive">
            {error.message}{error instanceof ApiFailure && error.requestId ? ` Request ${error.requestId}.` : ""}
          </p>
        ) : null}
        <form className="mt-auto flex flex-col gap-2 border-t pt-4 sm:flex-row sm:items-end" onSubmit={(event) => {
          event.preventDefault();
          const message = draft.trim();
          if (!message || send.isPending) return;
          const current = attempt?.message === message ? attempt : { message, key: crypto.randomUUID(), conversation: conversationId ?? attempt?.conversation };
          setAttempt(current);
          send.mutate(current);
        }}>
          <label className="min-w-0 flex-1">
            <span className="sr-only">Message</span>
            <textarea value={draft} onChange={(event) => setDraft(event.target.value)} placeholder="Ask about open-source contributions…" className="min-h-20 w-full rounded-lg border bg-card p-3 text-sm" maxLength={8000} rows={2} />
          </label>
          <Button type="submit" disabled={send.isPending || !draft.trim() || conversation.data?.is_archived === true}>
            {send.isPending ? "Sending…" : "Send"}
          </Button>
        </form>
        {conversation.data?.is_archived ? <p className="mt-2 text-xs text-muted-foreground">Restore this conversation from history to continue.</p> : null}
      </section>
    </main>
  );
}
