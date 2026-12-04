export default function LoadingWorkspace() {
  return (
    <main id="main-content" aria-busy="true" className="mx-auto max-w-4xl space-y-4 px-4 py-8">
      <p role="status" className="text-sm text-muted-foreground">Loading OpenScout…</p>
      <div aria-hidden className="space-y-3 rounded-xl border p-4">
        <div className="h-5 w-2/5 rounded bg-muted" />
        <div className="h-4 w-3/5 rounded bg-muted" />
      </div>
    </main>
  );
}
