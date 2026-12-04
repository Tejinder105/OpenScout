import { ArrowUpRight } from "lucide-react";
import { AvailabilityIndicator } from "@/components/availability-indicator";
import { FeedbackControls } from "@/components/feedback-controls";
import { Badge } from "@/components/ui/badge";
import type { AgentCandidate, Recommendation, RecommendationResponse } from "@/lib/api-types";
import { githubIssueUrl } from "@/lib/links";

export function RecommendationCard({ issue }: { issue: Recommendation }) {
  const link = githubIssueUrl(issue.url);
  return (
    <article className="min-w-0 rounded-xl border bg-card p-4 sm:p-5">
      <div className="flex flex-wrap justify-between gap-2">
        <p className="font-mono text-xs text-muted-foreground">{issue.repository.full_name} · #{issue.number}</p>
        {issue.overall_match_score != null ? <Badge variant="secondary">Match score {issue.overall_match_score} / 100</Badge> : <Badge variant="outline">Retrieval only</Badge>}
      </div>
      <h3 className="mt-2 text-lg font-semibold break-words">{issue.title}</h3>
      <div className="my-3 flex flex-wrap gap-2">
        {issue.repository.language ? <Badge variant="outline">{issue.repository.language}</Badge> : null}
        <Badge variant="outline">Difficulty: {issue.estimated_difficulty}</Badge>
        {issue.labels.map((label) => <Badge key={label} variant="outline">{label}</Badge>)}
      </div>
      <AvailabilityIndicator availability={issue.availability} />
      {issue.explanation?.reasons.length ? <ul className="mt-3 list-disc space-y-1 pl-5 text-sm">{issue.explanation.reasons.map((reason, index) => <li key={index}>{reason}</li>)}</ul> : null}
      <dl className="mt-3 space-y-2 text-sm">
        {([["Matching skills", issue.matching_skills], ["Potential gaps", issue.potential_missing_skills], ["Learning opportunities", issue.learning_opportunities]] as const).map(([label, values]) => values.length ? (
          <div key={label} className="flex flex-wrap gap-x-2"><dt className="font-medium">{label}</dt><dd className="text-muted-foreground">{values.join(", ")}</dd></div>
        ) : null)}
      </dl>
      {issue.scores || issue.explanation?.evidence.length ? (
        <details className="mt-3 text-sm">
          <summary className="cursor-pointer font-medium text-primary">Scores and supporting evidence</summary>
          {issue.scores ? (
            <dl className="my-2 grid gap-1 sm:grid-cols-2">
              {Object.entries(issue.scores).map(([name, score]) => (
                <div key={name}><dt className="inline capitalize">{name.replaceAll("_", " ")}</dt> <dd className="inline font-mono text-muted-foreground">{score}</dd></div>
              ))}
            </dl>
          ) : null}
          {issue.explanation?.evidence.map((evidence, index) => <blockquote key={index} className="mt-2 border-l-2 pl-3 text-muted-foreground">{evidence.excerpt} <span className="text-xs">({evidence.source})</span></blockquote>)}
          {issue.explanation?.uncertainties.map((item, index) => <p key={index} className="mt-2 text-xs text-muted-foreground">{item}</p>)}
        </details>
      ) : null}
      {link ? (
        <a className="mt-4 inline-flex gap-1 text-sm font-medium text-primary hover:underline" href={link} target="_blank" rel="noreferrer">
          Open on GitHub <ArrowUpRight className="size-4" aria-hidden />
        </a>
      ) : null}
      {issue.recommendation_item_id ? <FeedbackControls itemId={issue.recommendation_item_id} /> : null}
    </article>
  );
}

export function RecommendationResults({ result }: { result: RecommendationResponse }) {
  return (
    <div className="mt-4 grid gap-3" aria-label="Recommendations">
      {result.ranking_method === "hybrid_retrieval" ? <p className="text-xs text-muted-foreground">Personalized ranking was unavailable. Showing verified retrieval results.</p> : null}
      {result.partial ? <p role="status" className="rounded-md border bg-secondary px-3 py-2 text-sm">Partial results{result.limitations.length ? ". " + result.limitations.join(" ") : "."}</p> : null}
      {!result.recommendations.length ? <p className="text-sm text-muted-foreground">No verified recommendations were returned.</p> : null}
      {result.recommendations.map((issue) => <RecommendationCard key={issue.issue_id} issue={issue} />)}
    </div>
  );
}

export function UnverifiedCandidates({ candidates }: { candidates: AgentCandidate[] }) {
  if (!candidates.length) return null;
  return (
    <section className="mt-4 rounded-lg border p-3 text-sm" aria-label="Issue candidates">
      <h3 className="font-medium">Ordinary issue results</h3>
      <ul className="mt-2 space-y-2">
        {candidates.map((issue) => {
          const link = githubIssueUrl(issue.url);
          return (
            <li key={issue.issue_id}>
              {link ? <a className="font-medium text-primary hover:underline" href={link} target="_blank" rel="noreferrer">{issue.title}</a> : issue.title}
              <AvailabilityIndicator availability={{
                status: issue.availability,
                checked_at: issue.verified_at ?? null,
                source: issue.availability === "verified_open_unassigned" ? "github" : "stored",
              }} />
            </li>
          );
        })}
      </ul>
    </section>
  );
}
