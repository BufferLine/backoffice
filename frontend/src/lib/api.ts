import { clearCompany, getCompany } from "@/lib/company";
import { loginUrlBack } from "@/lib/next";

const API_URL = process.env.NEXT_PUBLIC_API_URL ?? "";

export class ApiError extends Error {
  constructor(
    public status: number,
    public detail: string,
  ) {
    super(`API error ${status}: ${detail}`);
  }
}

function isCompanyChoiceError(status: number, detail: string): boolean {
  return (
    (status === 400 && detail.includes("several companies")) ||
    (status === 403 &&
      (detail.startsWith("No access to company") || /^Company '.*' is inactive/.test(detail)))
  );
}

// Paths whose 401 means "wrong credentials", not "session over".
const SIGN_IN_PATHS = ["/api/auth/login", "/api/auth/refresh", "/api/setup/"];

/**
 * Swap the refresh token for new tokens. "ended": the session is over (no refresh token,
 * or the server refused it). "unavailable": rate limited, restarting, offline — keep the
 * tokens and let the caller see the original error.
 */
async function refreshSession(): Promise<"refreshed" | "ended" | "unavailable"> {
  const refresh = localStorage.getItem("refresh_token");
  if (!refresh) return "ended";
  let res: Response;
  try {
    res = await fetch(`${API_URL}/api/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refresh }),
    });
  } catch {
    return "unavailable";
  }
  if (res.status === 401) return "ended";
  if (!res.ok) return "unavailable";
  const data = await res.json();
  localStorage.setItem("access_token", data.access_token);
  if (data.refresh_token) localStorage.setItem("refresh_token", data.refresh_token);
  return "refreshed";
}

/** The session ended (expired, password changed or reset, account deactivated): sign in again. */
function endSession(): void {
  localStorage.removeItem("access_token");
  localStorage.removeItem("refresh_token");
  clearCompany();
  if (window.location.pathname !== "/login") {
    window.location.assign(loginUrlBack());  // and back here afterwards
  }
}

export async function apiFetch<T>(
  path: string,
  options?: RequestInit,
  retried = false,
): Promise<T> {
  const token =
    typeof window !== "undefined" ? localStorage.getItem("access_token") : null;
  // Only set for users of several companies; one company needs no choice.
  const company = getCompany();

  const isFormData = options?.body instanceof FormData;

  const headers: Record<string, string> = {
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(company ? { "X-Company": company } : {}),
    ...(!isFormData ? { "Content-Type": "application/json" } : {}),
    ...(options?.headers as Record<string, string>),
  };

  const res = await fetch(`${API_URL}${path}`, {
    ...options,
    headers,
  });

  const signingIn = SIGN_IN_PATHS.some((p) => path.startsWith(p));
  if (res.status === 401 && !signingIn && typeof window !== "undefined") {
    // No token at all (never signed in, or another tab ended the session): sign in.
    const outcome = token && !retried ? await refreshSession() : "ended";
    if (outcome === "refreshed") {
      return apiFetch<T>(path, options, true);
    }
    if (outcome === "ended") {
      endSession();
    }
  }

  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = Array.isArray(body.detail)
        ? // FastAPI's validation errors: "email: value is not a valid email address"
          body.detail.map((d: { loc?: unknown[]; msg?: string }) => `${(d.loc ?? []).slice(1).join(".")}: ${d.msg}`).join("; ")
        : body.detail || JSON.stringify(body);
    } catch {
      // ignore parse errors
    }
    if (typeof window !== "undefined" && isCompanyChoiceError(res.status, detail)) {
      // The stored company is no longer ours, or one must be chosen: go pick one.
      clearCompany();
      if (window.location.pathname !== "/settings") {
        window.location.assign("/settings");
      }
    }
    throw new ApiError(res.status, detail);
  }

  if (res.status === 204 || res.headers.get("content-length") === "0") {
    return {} as T;
  }

  return res.json();
}

export const api = {
  get: <T>(path: string) => apiFetch<T>(path),
  post: <T>(path: string, body?: unknown) =>
    apiFetch<T>(path, {
      method: "POST",
      body: body ? JSON.stringify(body) : undefined,
    }),
  patch: <T>(path: string, body: unknown) =>
    apiFetch<T>(path, {
      method: "PATCH",
      body: JSON.stringify(body),
    }),
  delete: <T>(path: string) => apiFetch<T>(path, { method: "DELETE" }),
  upload: <T>(path: string, formData: FormData) =>
    apiFetch<T>(path, {
      method: "POST",
      body: formData,
    }),
};
