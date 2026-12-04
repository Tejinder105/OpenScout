import type { Availability } from "@/lib/api-types";

const labels: Record<Availability["status"], string> = {
  verified_open_unassigned: "Verified open and unassigned",
  stored_open_unassigned: "Unverified",
  unverified: "Unverified",
  assigned: "Assigned",
  closed: "Closed",
  locked: "Locked",
  not_found_or_inaccessible: "Inaccessible",
  ineligible: "Ineligible",
  verification_failed: "Verification unavailable",
};

export function AvailabilityIndicator({ availability }: { availability: Availability }) {
  const verified = availability.status === "verified_open_unassigned";
  const label = verified && availability.source === "cache" ? "Recently verified · cached" : labels[availability.status];
  return (
    <div className="flex flex-wrap items-baseline gap-x-2 text-xs">
      <span className={verified ? "font-medium text-primary" : "font-medium text-muted-foreground"}>{label}</span>
      {availability.checked_at ? (
        <time dateTime={availability.checked_at} className="text-muted-foreground">
          {new Date(availability.checked_at).toLocaleString()}
        </time>
      ) : null}
    </div>
  );
}
