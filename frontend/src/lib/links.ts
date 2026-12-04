export function githubIssueUrl(value: string): string | undefined {
  try {
    const url = new URL(value);
    if (url.origin === "https://github.com" && !url.username && !url.password && !url.search && !url.hash &&
        /^\/[A-Za-z0-9-]+\/[A-Za-z0-9_.-]+\/issues\/[1-9]\d*$/.test(url.pathname)) return url.href;
  } catch {}
  return undefined;
}
