/**
 * Where to go after signing in: a path on this site only. Parsed the way the router will parse
 * it, so "/\t/evil.com", "//evil.com" or "/\\evil.com" can't send anyone to another site.
 */
export function safeNext(next: string | null): string | null {
  if (!next || !next.startsWith("/") || /[\u0000-\u001f\u007f\\]/.test(next)) return null;
  try {
    const url = new URL(next, window.location.origin);
    if (url.origin !== window.location.origin) return null;
    return url.pathname + url.search + url.hash;
  } catch {
    return null;
  }
}

/** The login page, coming back to the current page afterwards. */
export function loginUrlBack(): string {
  return `/login?next=${encodeURIComponent(window.location.pathname + window.location.search)}`;
}
