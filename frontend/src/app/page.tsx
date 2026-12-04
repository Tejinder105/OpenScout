import Link from "next/link";
import { ArrowRight, CheckCircle2, GitBranch, SlidersHorizontal } from "lucide-react";
import { SiteHeader } from "@/components/site-header";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";

export default function Landing() {
  return (
    <>
      <SiteHeader />
      <main id="main-content" className="mx-auto max-w-[1280px] px-5 py-12 sm:px-10 sm:py-20">
        <section className="grid items-center gap-10 lg:grid-cols-[1.1fr_0.9fr]">
          <div>
            <h1 className="max-w-xl text-5xl font-semibold leading-[1.05] tracking-[-0.06em] sm:text-6xl">Find your next open-source contribution.</h1>
            <p className="mt-5 max-w-lg text-lg text-muted-foreground">OpenScout matches developers with GitHub issues based on what they know and what they want to learn.</p>
            <Button asChild className="mt-7"><Link href="/discover">Start discovering <ArrowRight aria-hidden /></Link></Button>
          </div>
          <aside aria-label="Example recommendation" className="rounded-xl border bg-card p-6">
            <Badge variant="outline">Illustrative example</Badge>
            <p className="mt-4 font-mono text-xs text-muted-foreground">example/python-toolkit · #42</p>
            <h2 className="mt-2 text-xl font-semibold">Improve async API examples</h2>
            <p className="mt-3 text-sm text-muted-foreground">A documentation issue can use existing Python skills and offer practice with async request handling.</p>
            <div className="mt-5 flex flex-wrap gap-2"><Badge variant="secondary">Python</Badge><Badge variant="outline">Documentation</Badge></div>
          </aside>
        </section>
        <section aria-label="How it works" className="mt-16 grid gap-6 border-t pt-8 sm:grid-cols-3">
          <div><SlidersHorizontal className="mb-3 size-5 text-primary" aria-hidden /><h2 className="font-semibold">Matches with context</h2><p className="mt-2 text-sm text-muted-foreground">See which skills fit the issue, what you could learn, and the evidence behind each match.</p></div>
          <div><GitBranch className="mb-3 size-5 text-primary" aria-hidden /><h2 className="font-semibold">Preferences you control</h2><p className="mt-2 text-sm text-muted-foreground">Save skills, goals, and exclusions. Edit or clear them in your workspace.</p></div>
          <div><CheckCircle2 className="mb-3 size-5 text-primary" aria-hidden /><h2 className="font-semibold">GitHub availability</h2><p className="mt-2 text-sm text-muted-foreground">Recommendations show when GitHub availability was checked and whether a recent check was reused.</p></div>
        </section>
        <footer className="mt-12 flex flex-wrap justify-between gap-4 border-t pt-5 text-sm text-muted-foreground">
          <p className="max-w-xl">Relevant preferences and conversation context may be sent to the configured AI provider. Manage stored data in Settings.</p>
          <a className="text-primary underline-offset-4 hover:underline" href="https://github.com/Tejinder105/OpenScout" target="_blank" rel="noreferrer">GitHub source</a>
        </footer>
      </main>
    </>
  );
}
