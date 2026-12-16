"use client";

import { Suspense, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { api, ApiError } from "@/lib/api";
import { clearCompany, getCompany, startCompanySession } from "@/lib/company";
import type { AuthTokens, Me } from "@/lib/types";
import { safeNext } from "@/lib/next";

export default function LoginPage() {
  return (
    <Suspense>
      <LoginForm />
    </Suspense>
  );
}

function LoginForm() {
  const router = useRouter();
  const next = safeNext(useSearchParams().get("next"));
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  // Accounts with two-factor authentication: the authenticator app's code, after the password.
  const [needCode, setNeedCode] = useState(false);
  const [code, setCode] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setLoading(true);
    try {
      const data = await api.post<AuthTokens>("/api/auth/login", {
        email,
        password,
        ...(needCode ? { otp: code } : {}),
      });
      localStorage.setItem("access_token", data.access_token);
      if (data.refresh_token) {
        localStorage.setItem("refresh_token", data.refresh_token);
      }
      const me = await api.get<Me>("/api/auth/me");
      // A company chosen by whoever used this browser before (in any tab) is not ours.
      startCompanySession(me.id);
      // Our own earlier choice may be gone (removed from it, or it was deactivated).
      const stored = getCompany();
      if (stored && !me.companies.some((c) => c.code === stored)) {
        clearCompany();
      }
      // Back where you were: approving an `acct login` (/device) needs no company; any other
      // page does, so with several companies choose one first (Settings).
      if (next && (next.startsWith("/device") || me.companies.length === 1)) {
        router.push(next);
        return;
      }
      // One company: nothing to choose. Several: pick one first. None: Settings explains.
      router.push(me.companies.length === 1 ? "/" : "/settings");
    } catch (err) {
      if (err instanceof ApiError && err.status === 401 && /two-factor/i.test(err.detail)) {
        // The password was right: ask for the code (or say it was wrong).
        setError(needCode ? err.detail : "");
        setNeedCode(true);
        setCode("");
      } else {
        setError(err instanceof ApiError ? err.detail : err instanceof Error ? err.message : "Login failed");
      }
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-gray-50">
      <div className="w-full max-w-sm space-y-6 rounded-lg bg-white p-8 text-gray-900 shadow">
        <h1 className="text-center text-2xl font-bold">Backoffice Login</h1>
        {error && (
          <p className="rounded bg-red-50 p-3 text-sm text-red-600">{error}</p>
        )}
        <form onSubmit={handleSubmit} className="space-y-4">
          <div>
            <label className="block text-sm font-medium text-gray-700">
              Email
            </label>
            <input
              type="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
              className="mt-1 block w-full rounded border border-gray-300 bg-white px-3 py-2 text-gray-900 focus:border-blue-500 focus:outline-none"
            />
          </div>
          <div>
            <label className="block text-sm font-medium text-gray-700">
              Password
            </label>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              className="mt-1 block w-full rounded border border-gray-300 bg-white px-3 py-2 text-gray-900 focus:border-blue-500 focus:outline-none"
            />
          </div>
          {needCode && (
            <div>
              <label className="block text-sm font-medium text-gray-700">
                Code from your authenticator app
              </label>
              <input
                value={code}
                onChange={(e) => setCode(e.target.value)}
                required
                autoFocus
                inputMode="numeric"
                autoComplete="one-time-code"
                placeholder="123456"
                className="mt-1 block w-full rounded border border-gray-300 bg-white px-3 py-2 text-center font-mono text-lg tracking-widest text-gray-900 focus:border-blue-500 focus:outline-none"
              />
              <p className="mt-1 text-xs text-gray-500">Lost your phone? Enter one of your recovery codes instead.</p>
            </div>
          )}
          <button
            type="submit"
            disabled={loading}
            className="w-full rounded bg-blue-600 px-4 py-2 text-white hover:bg-blue-700 disabled:opacity-50"
          >
            {loading ? "Logging in..." : "Login"}
          </button>
        </form>
      </div>
    </div>
  );
}
