"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import Link from "next/link";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { api, ApiFailure } from "@/lib/api";
import type { Account, PreferenceField, Profile } from "@/lib/api-types";
import { preferenceFields } from "@/lib/preferences";

type Operation =
  | { kind: "remove"; profile: Profile; field: PreferenceField; item?: string }
  | { kind: "clear"; profile: Profile }
  | { kind: "history" | "logout" | "account" };

export function SettingsWorkspace({ account }: { account: Account }) {
  const client = useQueryClient();
  const [notice, setNotice] = useState("");
  const profile = useQuery({ queryKey: ["profile"], queryFn: ({ signal }) => api.profile(signal) });
  const mutation = useMutation({
    mutationFn: async (operation: Operation) => {
      switch (operation.kind) {
        case "remove":
          return api.editProfile(operation.profile.profile_version, [operation.item
            ? { field: operation.field, operation: "REMOVE", value: [operation.item] }
            : { field: operation.field, operation: "CLEAR" }]);
        case "clear": return api.clearPreferences(operation.profile.profile_version);
        case "history": return api.clearConversations();
        case "logout": return api.logout();
        case "account": return api.deleteAccount();
      }
    },
    onSuccess: (updated, operation) => {
      if (updated) client.setQueryData(["profile"], updated);
      if (operation.kind === "logout" || operation.kind === "account") {
        client.clear();
        window.location.replace("/login");
      } else if (operation.kind === "history") {
        void client.invalidateQueries({ queryKey: ["conversations"] });
        client.removeQueries({ queryKey: ["conversation"] });
        client.removeQueries({ queryKey: ["messages"] });
        void client.invalidateQueries({ queryKey: ["feedback"] });
        setNotice("Conversation history deleted.");
      } else {
        setNotice(operation.kind === "clear" ? "Persistent preferences cleared." : "Preference removed.");
      }
    },
    onError: (error) => {
      if (error instanceof ApiFailure && error.status === 409) {
        setNotice("Your preferences changed in another request. Reloading the latest version.");
        void profile.refetch();
      }
    },
  });

  function perform(operation: Operation, confirmation?: string) {
    if (confirmation && !window.confirm(confirmation)) return;
    setNotice("");
    mutation.mutate(operation);
  }

  const data = profile.data;
  return (
    <main id="main-content" className="mx-auto w-full max-w-4xl space-y-5 px-4 py-8 sm:px-6">
      <h1 className="text-3xl font-semibold tracking-tight">Settings</h1>
      <section className="space-y-3 rounded-xl border bg-card p-4 sm:p-5">
        <h2 className="text-lg font-semibold">Account</h2>
        <p className="text-sm text-muted-foreground">{account.github_username ? `Signed in as @${account.github_username}` : "Signed in to OpenScout"}</p>
        <div className="flex flex-wrap gap-3 text-sm"><Link className="underline" href="/feedback">Feedback history</Link><Link className="underline" href="/bookmarks">Bookmarks</Link></div>
        <Button variant="outline" disabled={mutation.isPending} onClick={() => perform({ kind: "logout" })}>Log out</Button>
      </section>
      <section className="space-y-4 rounded-xl border bg-card p-4 sm:p-5">
        <h2 className="text-lg font-semibold">Persistent preferences</h2>
        <p className="text-sm text-muted-foreground">Preferences are reused across conversations. Clearing them affects future recommendations. Delete conversation history separately to remove past chats.</p>
        {profile.isPending && <p role="status" className="text-sm text-muted-foreground">Loading preferences…</p>}
        {profile.error && <p role="alert" className="text-sm text-destructive">{profile.error.message}</p>}
        {data && <dl className="space-y-3">
          {preferenceFields.map(([field, label]) => {
            const preference = data[field];
            const items = Array.isArray(preference) ? preference : preference === null ? [] : [String(preference)];
            if (!items.length) return null;
            return <div key={field} className="border-t pt-3">
              <dt className="mb-2 text-sm font-medium">{label}</dt>
              <dd className="flex flex-wrap gap-2">
                {items.map((item) => (
                  <Button key={item} variant="outline" size="sm" className="h-auto max-w-full whitespace-normal text-left" disabled={mutation.isPending} aria-label={`Remove ${item} from ${label}`} onClick={() => perform(
                    { kind: "remove", profile: data, field, ...(Array.isArray(preference) ? { item } : {}) },
                    `Remove “${item}” from your stored preferences?`,
                  )}>{item} <span aria-hidden>×</span></Button>
                ))}
              </dd>
            </div>;
          })}
        </dl>}
        {data && <Button variant="outline" disabled={mutation.isPending} onClick={() => perform({ kind: "clear", profile: data }, "Clear all persistent preferences?")}>Clear persistent preferences</Button>}
      </section>
      <section className="space-y-3 rounded-xl border bg-card p-4 sm:p-5">
        <h2 className="text-lg font-semibold">Privacy and data</h2>
        <p className="text-sm text-muted-foreground">Relevant developer preferences and conversation context may be sent to the configured language model provider to answer your requests. GitHub issue checks use GitHub’s API.</p>
        <p className="text-sm text-muted-foreground">Deleting conversation history removes every conversation, including archived chats. Deleting your account also removes its stored preferences and revokes its active sessions.</p>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" disabled={mutation.isPending} onClick={() => perform({ kind: "history" }, "Permanently delete all conversation history?")}>Delete conversation history</Button>
          <Button variant="destructive" disabled={mutation.isPending} onClick={() => perform({ kind: "account" }, "Permanently delete your OpenScout account and its data?")}>Delete account</Button>
        </div>
      </section>
      <p role="status" className="text-sm text-muted-foreground">{mutation.isPending ? "Saving changes…" : notice}</p>
      {mutation.error && <p role="alert" className="text-sm text-destructive">{mutation.error.message}</p>}
    </main>
  );
}
