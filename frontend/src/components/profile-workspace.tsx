"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { z } from "zod";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { api, ApiFailure } from "@/lib/api";
import { preferenceLists, type Account, type ListField, type PreferenceField, type PreferenceUpdate, type Profile } from "@/lib/api-types";
import { listValues, preferenceFields, preferenceGroups } from "@/lib/preferences";

const schema = z.record(z.string(), z.string()).superRefine((values, context) => {
  for (const [field] of preferenceFields) {
    const input = values[field]?.trim() ?? "";
    const valuesForField = listValues(input);
    const limit = field.endsWith("languages") ? 40 : field.endsWith("labels") ? 80 : 120;
    let message: string | undefined;
    if (field === "min_stars") {
      if (input && (!/^\d+$/.test(input) || Number(input) > 2147483647)) message = "Enter a whole number from 0 to 2,147,483,647.";
    } else if (field === "experience_level" || field === "preferred_difficulty") {
      if (input.length > 120) message = "Use 120 characters or fewer.";
    } else if (valuesForField.length > 30 || valuesForField.some((value) => value.length > limit)) {
      message = `Use up to 30 entries of ${limit} characters each.`;
    } else if (field.endsWith("repositories") && valuesForField.some((value) => !/^[a-z0-9][a-z0-9-]{0,38}\/[a-z0-9_.-]{1,100}$/i.test(value))) {
      message = "Use owner/repository for each entry.";
    }
    if (message) context.addIssue({ code: "custom", path: [field], message });
  }
});

const isListField = (field: PreferenceField): field is ListField => preferenceLists.some((item) => item === field);

function ProfileForm({ profile, onConflict, onSave }: {
  profile: Profile; onConflict: () => void; onSave: (profile: Profile) => void;
}) {
  const defaults = Object.fromEntries(preferenceFields.map(([key]) => {
    const value = profile[key];
    return [key, Array.isArray(value) ? value.join("\n") : value?.toString() ?? ""];
  }));
  const { register, handleSubmit, formState: { errors, isDirty } } = useForm<Record<string, string>>({
    defaultValues: defaults, resolver: zodResolver(schema),
  });
  const save = useMutation({
    mutationFn: (updates: PreferenceUpdate[]) => api.editProfile(profile.profile_version, updates),
    onSuccess: onSave,
    onError: (error) => {
      if (error instanceof ApiFailure && error.status === 409) onConflict();
    },
  });

  return (
    <form className="space-y-5" onSubmit={handleSubmit((values) => {
      const updates = preferenceFields.flatMap<PreferenceUpdate>(([field]) => {
        const raw = values[field]?.trim() ?? "";
        const value = isListField(field) ? listValues(raw) : field === "min_stars" && raw ? Number(raw) : raw;
        if (JSON.stringify(value) === JSON.stringify(profile[field] ?? "")) return [];
        if (!raw && profile[field] === null) return [];
        return raw ? [{ field, operation: "REPLACE", value }] : [{ field, operation: "CLEAR" }];
      });
      if (updates.length) save.mutate(updates);
    })}>
      {preferenceGroups.map(({ title, fields }) => (
        <fieldset className="grid gap-4 rounded-xl border bg-card p-4 sm:grid-cols-2" key={title}>
          <legend className="px-2 text-base font-semibold">{title}</legend>
          {fields.map(([field, label]) => (
            <label key={field} className="grid content-start gap-1.5 text-sm font-medium">{label}
              {isListField(field) ? (
                <textarea {...register(field)} rows={2} aria-invalid={!!errors[field]} aria-describedby={errors[field] ? `${field}-error` : undefined} className="rounded-md border bg-background px-3 py-2 font-normal" />
              ) : (
                <Input {...register(field)} inputMode={field === "min_stars" ? "numeric" : "text"} aria-invalid={!!errors[field]} aria-describedby={errors[field] ? `${field}-error` : undefined} />
              )}
              {errors[field] && <span role="alert" id={`${field}-error`} className="text-destructive">{errors[field]?.message}</span>}
            </label>
          ))}
        </fieldset>
      ))}
      {save.error && <p role="alert" className="text-sm text-destructive">{save.error.message}</p>}
      <Button type="submit" disabled={!isDirty || save.isPending}>{save.isPending ? "Saving…" : "Save preferences"}</Button>
    </form>
  );
}

export function ProfileWorkspace({ account }: { account: Account }) {
  const client = useQueryClient();
  const [notice, setNotice] = useState("");
  const profile = useQuery({ queryKey: ["profile"], queryFn: ({ signal }) => api.profile(signal) });
  return (
    <main id="main-content" className="mx-auto w-full max-w-4xl space-y-5 px-4 py-8 sm:px-6">
      <header>
        <h1 className="text-3xl font-semibold tracking-tight">Developer profile</h1>
        <p className="mt-2 text-sm text-muted-foreground">Your preferences shape recommendations in new and existing conversations. Separate list entries with a comma or a new line.</p>
      </header>
      <section aria-label="GitHub identity" className="rounded-xl border bg-card p-4">
        <h2 className="text-sm font-semibold">GitHub username</h2>
        <p className="mt-1 text-sm text-muted-foreground">{account.github_username ? `@${account.github_username}${account.github_verified ? " · verified through GitHub" : " · development identity"}` : "No GitHub identity connected."}</p>
      </section>
      {profile.isPending && <p role="status" className="text-sm text-muted-foreground">Loading your profile…</p>}
      {profile.error && <div role="alert" className="flex flex-wrap items-center gap-2 text-sm">{profile.error.message}<Button size="sm" variant="outline" onClick={() => void profile.refetch()}>Try again</Button></div>}
      <p role="status" className="text-sm text-muted-foreground">{notice}</p>
      {profile.data && <ProfileForm key={profile.data.profile_version} profile={profile.data} onSave={(data) => {
        client.setQueryData(["profile"], data);
        setNotice("Preferences saved.");
      }} onConflict={() => {
        setNotice("Your profile changed in another request. Reloading the latest preferences. Review your changes before saving again.");
        void profile.refetch();
      }} />}
    </main>
  );
}
