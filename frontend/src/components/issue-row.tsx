import { ArrowUpRight, CircleDot, LockKeyhole, MessageSquare } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { AvailabilityIndicator } from "@/components/availability-indicator";
import type { Issue } from "@/lib/catalog-api";

const dateFormat = new Intl.DateTimeFormat("en", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });

export function IssueRow({ issue }: { issue: Issue }) {
  const repository = new URL(issue.html_url).pathname.split("/").slice(1, 3).join("/");
  const labels = issue.labels.slice(0, 3);
  const StateIcon = issue.locked ? LockKeyhole : CircleDot;

  return (
    <li className="grid grid-cols-[auto_minmax(0,1fr)] gap-2.5 px-4 py-4 hover:bg-muted/40 sm:gap-3.5 sm:px-5">
      <StateIcon
        className="mt-0.5 size-[17px] text-primary"
        strokeWidth={1.75}
        aria-hidden
      />
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-muted-foreground">
          <p className="min-w-0 break-all font-mono">
            {repository}<span className="ml-2">#{issue.number}</span>
          </p>
          <span aria-hidden className="hidden sm:inline">·</span>
          <time dateTime={issue.updated_at} className="whitespace-nowrap">
            Updated {dateFormat.format(new Date(issue.updated_at))}
          </time>
        </div>
        <div className="mt-2">
          <AvailabilityIndicator availability={{ status: issue.locked ? "locked" : issue.state === "closed" ? "closed" : "unverified", source: "stored", checked_at: null }} />
        </div>

        <div className="mt-1.5 flex items-start justify-between gap-3">
          <a
            href={issue.html_url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-baseline gap-1.5 rounded-sm text-[15px] leading-snug font-semibold wrap-anywhere hover:text-primary hover:underline underline-offset-3"
          >
            {issue.title || "Untitled GitHub issue"}
            <ArrowUpRight className="inline size-3.5 shrink-0 self-center text-muted-foreground" aria-hidden />
            <span className="sr-only">(opens GitHub in a new tab)</span>
          </a>
          <span className="mt-0.5 flex shrink-0 items-center gap-1 text-xs text-muted-foreground">
            <MessageSquare className="size-3.5" aria-hidden />
            {issue.comments}<span className="sr-only"> comments</span>
          </span>
        </div>

        {labels.length ? (
          <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
            {labels.map((label) => (
              <Badge
                key={label}
                variant={label.toLowerCase() === "good first issue" ? "secondary" : "outline"}
                className="max-w-full truncate rounded-md px-2 font-normal"
                title={label}
              >
                {label}
              </Badge>
            ))}
            {issue.labels.length > labels.length ? (
              <span className="text-xs text-muted-foreground">+{issue.labels.length - labels.length}</span>
            ) : null}
          </div>
        ) : null}
      </div>
    </li>
  );
}
