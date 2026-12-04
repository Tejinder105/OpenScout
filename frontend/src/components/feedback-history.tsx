"use client";

import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { FeedbackControls } from "@/components/feedback-controls";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { explicitFeedback, type FeedbackType } from "@/lib/api-types";
import { githubIssueUrl } from "@/lib/links";

export function FeedbackHistory({ bookmarks = false }: { bookmarks?: boolean }) {
  const [filter, setFilter] = useState<FeedbackType | "">("");
  const queryClient = useQueryClient();
  const type = bookmarks ? "bookmarked" : filter || undefined;
  const history = useInfiniteQuery({
    queryKey: ["feedback", "history", type], initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => api.feedback(pageParam, undefined, signal, type),
    getNextPageParam: (page) => page.has_more ? page.offset + page.limit : undefined,
  });
  const remove = useMutation({
    mutationFn: api.deleteFeedback,
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ["feedback"] }),
  });
  const items = history.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <main id="main-content" className="mx-auto w-full max-w-4xl space-y-5 px-4 py-8 sm:px-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-3xl font-semibold tracking-tight">{bookmarks ? "Bookmarks" : "Feedback history"}</h1>
        <Link className="text-sm underline" href={bookmarks ? "/feedback" : "/bookmarks"}>{bookmarks ? "Feedback history" : "Bookmarks"}</Link>
      </header>
      {!bookmarks && <label className="flex flex-wrap items-center gap-2 text-sm">Filter feedback
        <select value={filter} onChange={(event) => setFilter(event.target.value as FeedbackType | "")} className="rounded-md border bg-card p-2">
          <option value="">All activity</option>
          {explicitFeedback.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          <option value="bookmarked">Bookmarked</option>
        </select>
      </label>}
      {history.isPending && <p role="status" className="text-sm text-muted-foreground">Loading…</p>}
      {history.error && <div role="alert" className="flex flex-wrap items-center gap-2 text-sm">{history.error.message}<Button size="sm" variant="outline" onClick={() => void history.refetch()}>Try again</Button></div>}
      {remove.error && <p role="alert" className="text-sm text-destructive">{remove.error.message}</p>}
      {history.isSuccess && items.length === 0 && <p className="text-sm text-muted-foreground">{bookmarks ? "You haven’t bookmarked any issues yet." : "There’s no activity matching this filter."}</p>}
      {items.length > 0 && <ul className="space-y-3">
        {items.map((item) => {
          const issueUrl = item.issue_url ? githubIssueUrl(item.issue_url) : undefined;
          const selected = explicitFeedback.find(([value]) => value === item.feedback_type);
          return <li className="space-y-2 rounded-xl border bg-card p-4" key={item.id}>
            <h2 className="font-semibold">{issueUrl
              ? <a className="underline underline-offset-2" href={issueUrl} target="_blank" rel="noreferrer">{item.issue_title || "Open GitHub issue"}</a>
              : item.issue_title || "Saved recommendation"}</h2>
            <p className="text-xs text-muted-foreground">{selected?.[1] ?? item.feedback_type.replaceAll("_", " ")} · <time dateTime={item.updated_at}>{new Date(item.updated_at).toLocaleDateString()}</time></p>
            {item.comment && <p className="whitespace-pre-wrap break-words text-sm">{item.comment}</p>}
            {selected ? <FeedbackControls itemId={item.recommendation_item_id} initial={item} /> : (
              <Button variant="outline" size="sm" disabled={remove.isPending} onClick={() => {
                if (window.confirm("Remove this activity from your account?")) remove.mutate(item.id);
              }}>{item.feedback_type === "bookmarked" ? "Remove bookmark" : "Remove activity"}</Button>
            )}
          </li>;
        })}
      </ul>}
      {history.hasNextPage && <Button variant="outline" disabled={history.isFetchingNextPage} onClick={() => void history.fetchNextPage()}>Load more</Button>}
    </main>
  );
}
