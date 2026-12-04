import { z } from "zod";
import { send } from "@/lib/api";

const githubIssueUrl = z.string().regex(
  /^https:\/\/github\.com\/[A-Za-z0-9-]+\/[A-Za-z0-9_.-]+\/issues\/[1-9][0-9]*$/,
);

const issueSchema = z.object({
  id: z.number().int().positive(),
  number: z.number().int().positive(),
  title: z.string(),
  state: z.string(),
  labels: z.array(z.string()),
  comments: z.number().int().nonnegative(),
  html_url: githubIssueUrl,
  updated_at: z.iso.datetime({ offset: true }),
  locked: z.boolean().default(false),
});

const searchResponseSchema = z.object({
  partial: z.boolean(),
  diagnostics: z.object({ partial_reason: z.string().nullable() }),
  results: z.array(z.object({ issue: issueSchema })),
});

export const catalogSearchSchema = z.object({
  query: z.string().trim().max(200, "Use 200 characters or fewer.").refine(
    (query) => !query.includes("\0"),
    "Remove invalid characters from your search.",
  ),
  language: z.string().trim().max(40),
  label: z.string().trim().max(80),
  repository: z.string().trim().max(140).refine(
    (value) => !value || /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/[A-Za-z0-9_.-]{1,100}$/.test(value),
    "Use the owner/repository format.",
  ),
  beginner: z.boolean(),
  mode: z.enum(["hybrid", "keyword", "semantic"]),
});

export type Issue = z.infer<typeof issueSchema>;
export type CatalogSearch = z.infer<typeof catalogSearchSchema>;

export type CatalogPage = {
  issues: Issue[];
  nextOffset: number | null;
  partialReason: string | null;
};

const pageSize = 12;

export async function fetchCatalog(
  filters: CatalogSearch,
  offset: number,
  signal: AbortSignal,
): Promise<CatalogPage> {
  if (filters.query) {
    const payload = await send<unknown>("/api/backend/search/retrieve", {
      method: "POST",
      signal,
      deadline: 30_000,
      data: {
        query: filters.query,
        ...(filters.language ? { language: filters.language } : {}),
        ...(filters.repository ? { repository: filters.repository } : {}),
        required_labels: [filters.label, filters.beginner ? "good first issue" : ""].filter(Boolean),
        limit: 20,
        mode: filters.mode,
        allow_github_discovery: false,
      },
    });
    const result = searchResponseSchema.parse(payload);
    return {
      issues: result.results.map(({ issue }) => issue),
      nextOffset: null,
      partialReason: result.partial ? (result.diagnostics.partial_reason ?? "incomplete") : null,
    };
  }

  const params = new URLSearchParams({
    unassigned: "true",
    limit: String(pageSize),
    offset: String(offset),
  });

  if (filters.language) params.set("language", filters.language);
  if (filters.label) params.set("label", filters.label);
  if (filters.repository) params.set("repository", filters.repository);
  if (filters.beginner) params.set("good_first_issue", "true");

  const issues = z.array(issueSchema).parse(await send<unknown>(`/api/backend/issues?${params}`, { signal }));
  const nextOffset = offset + pageSize;

  return {
    issues,
    nextOffset: issues.length === pageSize && nextOffset <= 10000 ? nextOffset : null,
    partialReason: null,
  };
}
