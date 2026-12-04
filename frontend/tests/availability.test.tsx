import assert from "node:assert/strict";
import test from "node:test";
import { renderToStaticMarkup } from "react-dom/server";
import { AvailabilityIndicator } from "../src/components/availability-indicator";

test("renders the timestamp and identifies a cached GitHub check", () => {
  const checkedAt = "2026-01-01T12:00:00Z";
  const text = renderToStaticMarkup(<AvailabilityIndicator availability={{
    source: "cache", status: "verified_open_unassigned", checked_at: checkedAt,
  }} />);
  assert.match(text, /Recently verified · cached/);
  assert.match(text, /datetime="2026-01-01T12:00:00Z"/i);
});

test("renders a stored open issue as unverified", () => {
  const text = renderToStaticMarkup(<AvailabilityIndicator availability={{
    source: "stored", status: "stored_open_unassigned", checked_at: null,
  }} />);
  assert.match(text, /Unverified/);
  assert.doesNotMatch(text, /<time/);
});
