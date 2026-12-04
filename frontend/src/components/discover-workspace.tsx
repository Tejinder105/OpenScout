"use client";

import { zodResolver } from "@hookform/resolvers/zod";
import { useInfiniteQuery } from "@tanstack/react-query";
import { Search } from "lucide-react";
import { useState } from "react";
import { useForm } from "react-hook-form";
import { IssueRow } from "@/components/issue-row";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { ApiFailure } from "@/lib/api";
import { catalogSearchSchema, fetchCatalog, type CatalogSearch } from "@/lib/catalog-api";

const initial: CatalogSearch = {
  query: "", language: "", label: "", repository: "", beginner: false, mode: "hybrid",
};
const fields = [
  ["language", "Language", "Python"],
  ["label", "Issue label", "documentation"],
  ["repository", "Repository", "owner/repository"],
] as const;

export function DiscoverWorkspace() {
  const [filters, setFilters] = useState(initial);
  const { register, handleSubmit, reset, formState: { errors } } = useForm<CatalogSearch>({
    resolver: zodResolver(catalogSearchSchema), defaultValues: initial,
  });
  const result = useInfiniteQuery({
    queryKey: ["catalog", filters], initialPageParam: 0,
    queryFn: ({ pageParam, signal }) => fetchCatalog(filters, pageParam, signal),
    getNextPageParam: (page) => page.nextOffset ?? undefined,
  });
  const issues = [...new Map(result.data?.pages.flatMap(({ issues }) => issues.map((issue) => [issue.id, issue] as const))).values()];
  const partial = result.data?.pages[0]?.partialReason;
  const error = result.error;

  return (
    <main id="main-content" className="mx-auto w-full max-w-6xl space-y-6 px-4 py-8 sm:px-6">
      <header>
        <h1 className="text-3xl font-semibold tracking-tight">Discover issues</h1>
        <p className="mt-2 text-sm text-muted-foreground">Search the GitHub issue catalog. Use chat for personalized recommendations and availability checks.</p>
      </header>
      <form role="search" className="space-y-4 rounded-xl border bg-card p-4" onSubmit={handleSubmit((values) => {
        if (JSON.stringify(values) === JSON.stringify(filters)) void result.refetch();
        else setFilters(values);
      })}>
        <label className="grid gap-1.5 text-sm font-medium">Search issues
          <Input {...register("query")} type="search" placeholder="Describe a topic, library, or contribution" aria-invalid={!!errors.query} />
          {errors.query && <span role="alert" className="text-destructive">{errors.query.message}</span>}
        </label>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {fields.map(([field, label, placeholder]) => (
            <label key={field} className="grid gap-1.5 text-sm font-medium">{label}
              <Input {...register(field)} placeholder={placeholder} aria-invalid={!!errors[field]} />
              {errors[field] && <span role="alert" className="text-destructive">{errors[field]?.message}</span>}
            </label>
          ))}
          <label className="grid content-start gap-1.5 text-sm font-medium">Retrieval mode
            <select {...register("mode")} className="h-9 rounded-md border bg-background px-2">
              <option value="hybrid">Hybrid</option><option value="keyword">Keyword</option><option value="semantic">Semantic</option>
            </select>
          </label>
        </div>
        <label className="flex items-center gap-2 text-sm"><input {...register("beginner")} type="checkbox" className="size-4 accent-primary" /> Good first issue</label>
        <div className="flex flex-wrap gap-2">
          <Button type="submit"><Search aria-hidden /> Search</Button>
          <Button type="button" variant="ghost" onClick={() => { reset(initial); setFilters(initial); }}>Reset</Button>
        </div>
      </form>
      <section aria-label="Issue results" aria-busy={result.isFetching}>
        <p role="status" className="mb-3 text-sm text-muted-foreground">
          {result.isPending ? "Loading issues…" : issues.length ? `${issues.length} issues shown` : !error ? "No issues found. Try changing your search or filters." : null}
        </p>
        {partial && <p role="status" className="mb-3 rounded-md border p-3 text-sm">Search coverage is incomplete. Showing the matches available now.</p>}
        {error && <div role="alert" className="mb-3 space-y-2 rounded-md border p-3 text-sm">
          <p>{error instanceof ApiFailure ? error.message : "The issue catalog could not be loaded."}</p>
          {error instanceof ApiFailure && error.requestId && <p className="break-all text-muted-foreground">Request {error.requestId}</p>}
          <Button size="sm" variant="outline" onClick={() => void (result.isFetchNextPageError ? result.fetchNextPage() : result.refetch())}>Try again</Button>
        </div>}
        {result.isPending && <div aria-hidden className="space-y-4 rounded-xl border p-5">
          {[0, 1, 2].map((row) => <div key={row} className="h-5 w-2/3 rounded bg-muted" />)}
        </div>}
        {issues.length > 0 && <ul className="divide-y overflow-hidden rounded-xl border bg-card">{issues.map((issue) => <IssueRow key={issue.id} issue={issue} />)}</ul>}
        {result.hasNextPage && <Button className="mt-4" variant="outline" disabled={result.isFetchingNextPage} onClick={() => void result.fetchNextPage()}>
          {result.isFetchingNextPage ? "Loading more…" : "Load more"}
        </Button>}
      </section>
    </main>
  );
}
