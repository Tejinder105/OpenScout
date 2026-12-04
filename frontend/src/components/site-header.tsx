import Link from "next/link";
import { Compass } from "lucide-react";
import { ThemeControl } from "@/components/theme-control";

export function Brand() {
  return (
    <Link href="/" className="inline-flex items-center gap-2.5 rounded-sm text-[17px] font-semibold tracking-tight">
      <span className="grid size-8 place-items-center rounded-lg bg-primary text-primary-foreground">
        <Compass className="size-[19px]" strokeWidth={1.75} aria-hidden />
      </span>
      OpenScout
    </Link>
  );
}

export function SiteHeader() {
  return (
    <header className="border-b bg-card">
      <div className="mx-auto flex h-16 max-w-[1320px] items-center justify-between px-4 sm:px-8 lg:px-12">
        <Brand />
        <div className="flex items-center gap-3">
          <ThemeControl />
          <Link href="/login" className="rounded-sm text-sm font-medium text-primary">Sign in</Link>
        </div>
      </div>
    </header>
  );
}
