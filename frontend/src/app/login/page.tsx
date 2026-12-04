import { SiteHeader } from "@/components/site-header";
import { Button } from "@/components/ui/button";

const errors: Record<string, string> = {
  expired: "Your session expired. Sign in again to continue.",
  github: "GitHub sign-in did not complete. Try again.",
  invitation: "This GitHub account is not on the invitation list.",
  unavailable: "Sign-in is temporarily unavailable.",
};

export default async function Login({ searchParams }: { searchParams: Promise<{ error?: string }> }) {
  const { error } = await searchParams;
  const notice = typeof error === "string" && Object.hasOwn(errors, error) ? errors[error] : undefined;
  return (
    <>
      <SiteHeader />
      <main id="main-content" className="mx-auto max-w-xl px-5 py-14">
        <h1 className="text-3xl font-semibold tracking-tight">Sign in to OpenScout</h1>
        <p className="mt-3 text-muted-foreground">Use GitHub to keep your developer profile and conversations together.</p>
        {notice ? <p role="alert" className="mt-5 rounded-lg border p-3 text-sm text-destructive">{notice}</p> : null}
        <Button asChild className="mt-6"><a href="/api/session/github/start">Continue with GitHub</a></Button>
        {process.env.DEV_SESSION_ENABLED === "true" ? (
          <form action="/api/session/dev" method="post" className="mt-4">
            <Button variant="outline" type="submit">Create a local development session</Button>
          </form>
        ) : null}
      </main>
    </>
  );
}
