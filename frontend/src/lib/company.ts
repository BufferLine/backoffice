// The company this tab acts for (users of several companies only; one company needs no
// choice). Kept per tab, so switching company in one tab never sends another tab's open
// form to a different company; a new tab starts from the last choice.
const KEY = "company";
const EVENT = "company-change";

export function getCompany(): string | null {
  if (typeof window === "undefined") return null;
  const tab = sessionStorage.getItem(KEY);
  if (tab) return tab;
  const last = localStorage.getItem(KEY);
  if (last) sessionStorage.setItem(KEY, last);
  return last;
}

export function setCompany(code: string): void {
  sessionStorage.setItem(KEY, code);
  localStorage.setItem(KEY, code);
  window.dispatchEvent(new Event(EVENT));
}

export function clearCompany(): void {
  sessionStorage.removeItem(KEY);
  localStorage.removeItem(KEY);
  window.dispatchEvent(new Event(EVENT));
}

export function subscribeCompany(onChange: () => void): () => void {
  window.addEventListener(EVENT, onChange);
  return () => window.removeEventListener(EVENT, onChange);
}
