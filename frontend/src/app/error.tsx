"use client";

import Link from "next/link";
import { Button } from "@/components/ui/button";

export default function RouteError({ reset }: { reset: () => void }) {
  return (
    <main id="main-content" className="mx-auto max-w-xl space-y-4 px-4 py-12">
      <h1 className="text-2xl font-semibold">OpenScout couldn’t load this page</h1>
      <p role="alert" className="text-sm text-muted-foreground">The service may be starting up or temporarily unavailable.</p>
      <div className="flex items-center gap-4">
        <Button onClick={reset}>Try again</Button>
        <Link href="/" className="text-sm underline">Go to home</Link>
      </div>
    </main>
  );
}
