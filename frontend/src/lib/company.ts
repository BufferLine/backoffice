// The company this tab acts for (users of several companies only; one company needs no
// choice). Kept per tab, so switching company in one tab never sends another tab's open
// form to a different company; a new tab starts from the last choice.
//
// A choice belongs to the user who made it: when another user signs in (in any tab), a
// tab whose stored choice was made by someone else drops it, so a tab left open never
// acts for the previous user's company. The same user signing in again keeps every tab's.
const KEY = "company";
const OWNER = "company-owner";
const EVENT = "company-change";

function currentOwner(): string {
  return localStorage.getItem(OWNER) ?? "";
}

export function getCompany(): string | null {
  if (typeof window === "undefined") return null;
  const owner = currentOwner();
  if (sessionStorage.getItem(OWNER) !== owner) {
    sessionStorage.removeItem(KEY);
    sessionStorage.setItem(OWNER, owner);
  }
  const tab = sessionStorage.getItem(KEY);
  if (tab) return tab;
  const last = localStorage.getItem(KEY);
  if (last) sessionStorage.setItem(KEY, last);
  return last;
}

export function setCompany(code: string): void {
  sessionStorage.setItem(OWNER, currentOwner());
  sessionStorage.setItem(KEY, code);
  localStorage.setItem(KEY, code);
  window.dispatchEvent(new Event(EVENT));
}

export function clearCompany(): void {
  sessionStorage.removeItem(KEY);
  localStorage.removeItem(KEY);
  window.dispatchEvent(new Event(EVENT));
}

/** After signing in as userId: forget every tab's choice made by another user. */
export function startCompanySession(userId: string): void {
  if (localStorage.getItem(OWNER) === userId) return;
  localStorage.setItem(OWNER, userId);
  clearCompany();
}

export function subscribeCompany(onChange: () => void): () => void {
  // "storage" fires when another tab signs in or changes the shared choice.
  window.addEventListener(EVENT, onChange);
  window.addEventListener("storage", onChange);
  return () => {
    window.removeEventListener(EVENT, onChange);
    window.removeEventListener("storage", onChange);
  };
}
