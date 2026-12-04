"use client";

import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Archive, Menu, Pencil, Plus, Trash2 } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { api } from "@/lib/api";
import type { Conversation } from "@/lib/api-types";
import { cn } from "@/lib/utils";

export function ConversationSidebar({ active }: { active?: string }) {
  const [archived, setArchived] = useState(false);
  const [showMobile, setShowMobile] = useState(false);
  const [renaming, setRenaming] = useState<string | null>(null);
  const router = useRouter();
  const cache = useQueryClient();
  const query = useInfiniteQuery({
    queryKey: ["conversations", archived], initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => api.conversations(pageParam, archived, signal),
    getNextPageParam: (page, _, offset) => page.length === 20 ? offset + 20 : undefined,
  });
  const change = useMutation({
    mutationFn: async (action: { row: Conversation; title?: string; remove?: boolean }) => {
      if (action.remove) return api.deleteConversation(action.row.id);
      return api.editConversation(action.row.id, action.title
        ? { title: action.title }
        : { is_archived: !action.row.is_archived });
    },
    onSuccess: async (_, action) => {
      setRenaming(null);
      await cache.invalidateQueries({ queryKey: ["conversations"] });
      await cache.invalidateQueries({ queryKey: ["conversation", action.row.id] });
      if (active === action.row.id && (action.remove || (!action.title && !action.row.is_archived))) router.replace("/chat");
    },
  });

  return (
    <aside className="border-b bg-card lg:border-r lg:border-b-0">
      <div className="flex items-center justify-between gap-3 p-4">
        <Button className="lg:hidden" variant="outline" size="sm" aria-expanded={showMobile} aria-controls="conversation-list" onClick={() => setShowMobile(!showMobile)}><Menu aria-hidden /> History</Button>
        <h2 className="hidden text-sm font-semibold lg:block">Conversations</h2>
        <Button variant="outline" size="sm" asChild><Link href="/chat" onClick={() => setShowMobile(false)}><Plus aria-hidden /> New chat</Link></Button>
      </div>
      <div id="conversation-list" className={cn("px-4 pb-4", showMobile ? "block" : "hidden lg:block")}>
        <label className="flex items-center gap-2 text-xs text-muted-foreground">
          <input type="checkbox" checked={archived} onChange={(event) => setArchived(event.target.checked)} /> Show archived
        </label>
        {query.isPending ? <p role="status" className="mt-3 text-sm text-muted-foreground">Loading conversations…</p> : null}
        {query.error || change.error ? <p role="alert" className="mt-3 text-sm text-destructive">{(query.error ?? change.error)?.message}</p> : null}
        <ul className="mt-3 space-y-1">
          {query.data?.pages.flat().map((row) => (
            <li className={cn("rounded-md p-2", row.id === active ? "bg-secondary" : "hover:bg-muted")} key={row.id}>
              {renaming === row.id ? (
                <form className="flex gap-1" onSubmit={(event) => {
                  event.preventDefault();
                  const title = String(new FormData(event.currentTarget).get("title") ?? "").trim();
                  if (title) change.mutate({ row, title });
                }}>
                  <input name="title" aria-label="Conversation title" className="min-w-0 flex-1 rounded border bg-card px-2 text-sm" defaultValue={row.title} maxLength={120} required />
                  <Button size="sm" disabled={change.isPending}>Save</Button>
                </form>
              ) : (
                <>
                  <Link href={`/chat/${row.id}`} aria-current={row.id === active ? "page" : undefined} className="block overflow-hidden text-sm font-medium text-ellipsis whitespace-nowrap" onClick={() => setShowMobile(false)}>{row.title}</Link>
                  <div className="mt-1 flex items-center justify-between gap-2">
                    <time dateTime={row.updated_at} className="text-xs text-muted-foreground">{new Date(row.updated_at).toLocaleDateString()}</time>
                    <div className="flex">
                      <Button variant="ghost" size="icon-xs" aria-label={`Rename ${row.title}`} onClick={() => setRenaming(row.id)}><Pencil aria-hidden /></Button>
                      <Button variant="ghost" size="icon-xs" aria-label={`${row.is_archived ? "Restore" : "Archive"} ${row.title}`} disabled={change.isPending} onClick={() => change.mutate({ row })}><Archive aria-hidden /></Button>
                      <Button variant="ghost" size="icon-xs" aria-label={`Delete ${row.title}`} disabled={change.isPending} onClick={() => { if (window.confirm("Delete this conversation? Saved profile preferences will stay.")) change.mutate({ row, remove: true }); }}><Trash2 aria-hidden /></Button>
                    </div>
                  </div>
                </>
              )}
            </li>
          ))}
        </ul>
        {query.data?.pages[0].length === 0 ? <p className="my-3 text-sm text-muted-foreground">No {archived ? "archived " : ""}conversations.</p> : null}
        {query.hasNextPage ? <Button className="mt-2" size="sm" variant="ghost" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>Load older conversations</Button> : null}
      </div>
    </aside>
  );
}
