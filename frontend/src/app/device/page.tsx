"use client";

// Approve an `acct login` started in a terminal: it showed a link and a code; the person signs in
// here and approves, and the CLI receives a login. Like `gh auth login`'s device page.
import { Suspense, useEffect, useState } from "react";
import { useSearchParams } from "next/navigation";
import { api, ApiError } from "@/lib/api";
import { loginUrlBack } from "@/lib/next";
import type { Me } from "@/lib/types";

interface DeviceLoginRequest {
  user_code: string;
  client_name: string; // what the program calls itself: not verified
  requester_ip: string | null;
  your_ip: string | null;
  created_at: string;
  expires_at: string;
}

type Step = "enter" | "confirm" | "approved" | "denied";

export default function DevicePage() {
  return (
    <Suspense>
      <DeviceApproval />
    </Suspense>
  );
}

function DeviceApproval() {
  const initial = useSearchParams().get("code") ?? "";
  const [code, setCode] = useState(initial);
  const [request, setRequest] = useState<DeviceLoginRequest | null>(null);
  const [me, setMe] = useState<Me | null>(null);
  const [step, setStep] = useState<Step>("enter");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function lookUp(value: string) {
    setError("");
    setBusy(true);
    try {
      const found = await api.get<DeviceLoginRequest>(`/api/auth/device/${encodeURIComponent(value.trim())}`);
      setRequest(found);
      setStep("confirm");
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Could not look up the code");
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    if (!localStorage.getItem("access_token")) {
      window.location.assign(loginUrlBack());
      return;
    }
    api.get<Me>("/api/auth/me").then(setMe).catch(() => {});
    if (initial) void lookUp(initial);
  }, [initial]);

  async function decide(approve: boolean) {
    if (!request) return;
    setError("");
    setBusy(true);
    try {
      await api.post(`/api/auth/device/${encodeURIComponent(request.user_code)}`, { approve });
      setStep(approve ? "approved" : "denied");
    } catch (err) {
      setError(err instanceof ApiError ? err.detail : "Could not record your answer");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-gray-50">
      <div className="w-full max-w-md space-y-5 rounded-lg bg-white p-8 text-gray-900 shadow">
        <h1 className="text-center text-2xl font-bold">Log in to acct</h1>
        {error && <p className="rounded bg-red-50 p-3 text-sm text-red-600">{error}</p>}

        {step === "enter" && (
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void lookUp(code);
            }}
            className="space-y-4"
          >
            <p className="text-sm text-gray-600">Enter the code that <code>acct login</code> shows in your terminal.</p>
            <input
              value={code}
              onChange={(e) => setCode(e.target.value)}
              placeholder="BCDF-GHJK"
              autoFocus
              required
              className="block w-full rounded border border-gray-300 px-3 py-2 text-center font-mono text-lg tracking-widest uppercase text-gray-900 focus:border-blue-500 focus:outline-none"
            />
            <button
              type="submit"
              disabled={busy}
              className="w-full rounded bg-blue-600 px-4 py-2 text-white hover:bg-blue-700 disabled:opacity-50"
            >
              Continue
            </button>
          </form>
        )}

        {step === "confirm" && request && (
          <div className="space-y-4">
            <p className="text-center font-mono text-2xl tracking-widest">{request.user_code}</p>
            <p className="text-sm text-gray-700">
              A program that calls itself <strong>&ldquo;{request.client_name}&rdquo;</strong> asks to sign in as{" "}
              <strong>{me?.email ?? "you"}</strong>, at {new Date(request.created_at).toLocaleTimeString()}
              {request.requester_ip ? <>, from <span className="font-mono">{request.requester_ip}</span></> : null}.
            </p>
            {request.requester_ip && request.your_ip && request.requester_ip !== request.your_ip && (
              <p className="rounded bg-red-50 p-3 text-sm text-red-700">
                It asked from another address than this browser&apos;s (<span className="font-mono">{request.your_ip}</span>).
                That is expected if your agent runs on another machine or in the cloud, or you approve on your
                phone. Otherwise, deny it.
              </p>
            )}
            <p className="rounded bg-amber-50 p-3 text-sm text-amber-800">
              Approve only if you (or your AI agent, at your request) just ran <code>acct login</code> and the
              terminal shows this same code. It can then do everything you can do here. If someone sent you
              this link, deny it.
            </p>
            <div className="flex gap-3">
              <button
                onClick={() => void decide(false)}
                disabled={busy}
                className="flex-1 rounded border border-gray-300 px-4 py-2 text-gray-700 hover:bg-gray-50 disabled:opacity-50"
              >
                Deny
              </button>
              <button
                onClick={() => void decide(true)}
                disabled={busy}
                className="flex-1 rounded bg-blue-600 px-4 py-2 text-white hover:bg-blue-700 disabled:opacity-50"
              >
                Approve
              </button>
            </div>
          </div>
        )}

        {step === "approved" && (
          <p className="rounded bg-green-50 p-3 text-sm text-green-800">
            Approved. <code>acct</code> is signed in as {me?.email ?? "you"}: go back to the terminal (or your
            agent). You can close this tab.
          </p>
        )}
        {step === "denied" && (
          <p className="rounded bg-gray-100 p-3 text-sm text-gray-700">
            Denied. Nothing was signed in. You can close this tab.
          </p>
        )}
      </div>
    </div>
  );
}
