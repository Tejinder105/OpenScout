"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import { explicitFeedback, type ExplicitFeedback, type Feedback, type FeedbackType } from "@/lib/api-types";

export function FeedbackControls({ itemId, initial }: { itemId: string; initial?: Feedback }) {
  const client = useQueryClient();
  const key = ["feedback", "item", itemId];
  const query = useQuery({ queryKey: key, queryFn: ({ signal }) => api.feedback(0, itemId, signal) });
  const record = query.data?.items.find((row) => explicitFeedback.some(([type]) => type === row.feedback_type)) ?? (query.data ? undefined : initial);
  const bookmark = query.data?.items.find((row) => row.feedback_type === "bookmarked");
  const [editor, setEditor] = useState(false);
  const [type, setType] = useState<ExplicitFeedback>("helpful");
  const [comment, setComment] = useState("");
  const [notice, setNotice] = useState("");
  const action = useMutation({
    mutationFn: async (operation: { type?: FeedbackType; remove?: string; comment?: string | null }) => {
      if (operation.remove) return api.deleteFeedback(operation.remove);
      if (operation.type === "bookmarked") return api.addFeedback(itemId, "bookmarked");
      if (!operation.type) return;
      return record
        ? api.editFeedback(record.id, operation.type as ExplicitFeedback, operation.comment)
        : api.addFeedback(itemId, operation.type, operation.comment);
    },
    onSuccess: async (_, operation) => {
      await client.invalidateQueries({ queryKey: ["feedback"] });
      setNotice(operation.remove ? "Removed." : "Saved.");
      setEditor(false);
    },
  });

  function vote(value: ExplicitFeedback) {
    setNotice("");
    action.mutate({ type: value, comment: record?.comment ?? null });
  }

  return (
    <div className="mt-4 border-t pt-3">
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant={record?.feedback_type === "helpful" ? "secondary" : "outline"} disabled={action.isPending || query.isPending} onClick={() => vote("helpful")}>Helpful</Button>
        <Button size="sm" variant={record?.feedback_type === "not_helpful" ? "secondary" : "outline"} disabled={action.isPending || query.isPending} onClick={() => vote("not_helpful")}>Not helpful</Button>
        <Button size="sm" variant="ghost" disabled={action.isPending || query.isPending} onClick={() => {
          setType((record?.feedback_type as ExplicitFeedback | undefined) ?? "helpful");
          setComment(record?.comment ?? "");
          setEditor(!editor);
        }}>{record ? "Edit feedback" : "More feedback"}</Button>
        <Button size="sm" variant="ghost" disabled={action.isPending || query.isPending} onClick={() => {
          setNotice("");
          action.mutate(bookmark ? { remove: bookmark.id } : { type: "bookmarked" });
        }}>{bookmark ? "Remove bookmark" : "Bookmark"}</Button>
      </div>
      {record ? <p className="mt-2 text-xs text-muted-foreground">Feedback: {explicitFeedback.find(([value]) => value === record.feedback_type)?.[1]}</p> : null}
      {editor ? (
        <form className="mt-3 grid gap-2" onSubmit={(event) => {
          event.preventDefault();
          setNotice("");
          action.mutate({ type, comment: comment.trim() || null });
        }}>
          <label className="grid gap-1 text-sm">Feedback
            <select value={type} onChange={(event) => setType(event.target.value as ExplicitFeedback)} className="rounded-md border bg-card p-2">
              {explicitFeedback.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <label className="grid gap-1 text-sm">Comment (optional)
            <textarea value={comment} onChange={(event) => setComment(event.target.value)} maxLength={500} rows={2} className="rounded-md border bg-card p-2" />
          </label>
          <div className="flex gap-2">
            <Button size="sm" disabled={action.isPending}>Save feedback</Button>
            {record ? <Button size="sm" variant="ghost" type="button" disabled={action.isPending} onClick={() => action.mutate({ remove: record.id })}>Remove</Button> : null}
          </div>
        </form>
      ) : null}
      <p role="status" className="mt-2 text-xs text-muted-foreground">{action.isPending ? "Saving…" : notice}</p>
      {action.error || query.error ? <p role="alert" className="mt-1 text-xs text-destructive">{(action.error ?? query.error)?.message}</p> : null}
    </div>
  );
}
