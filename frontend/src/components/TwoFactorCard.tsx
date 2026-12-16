"use client";

// Settings: two-factor authentication with an authenticator app (Google Authenticator, 1Password...).
// Turning it on: scan the QR code, type the app's first code, keep the recovery codes.
import { useState } from "react";
import { api, ApiError } from "@/lib/api";

interface Setup {
  secret: string;
  otpauth_uri: string;
  qr_svg: string;
  setup_token: string;
}

function errorText(err: unknown): string {
  return err instanceof ApiError ? err.detail : err instanceof Error ? err.message : String(err);
}

const input =
  "rounded border border-gray-300 bg-white px-3 py-2 text-gray-900 focus:border-blue-500 focus:outline-none";
const primary = "rounded bg-blue-600 px-4 py-2 text-sm text-white hover:bg-blue-700 disabled:opacity-50";
const secondary =
  "rounded border border-gray-300 bg-white px-4 py-2 text-sm text-gray-800 hover:bg-gray-100 disabled:opacity-50";

export default function TwoFactorCard({ enabled, onChange }: { enabled: boolean; onChange: () => void }) {
  const [setup, setSetup] = useState<Setup | null>(null);
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [recovery, setRecovery] = useState<string[] | null>(null);
  const [mode, setMode] = useState<"idle" | "disable" | "new-codes">("idle");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function act(action: () => Promise<void>) {
    setError("");
    setBusy(true);
    try {
      await action();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  const start = () =>
    act(async () => {
      setRecovery(null);
      setSetup(await api.post<Setup>("/api/auth/2fa/setup"));
      setCode("");
    });

  const confirm = () =>
    act(async () => {
      if (!setup) return;
      const res = await api.post<{ recovery_codes: string[] }>("/api/auth/2fa/enable", {
        setup_token: setup.setup_token,
        code,
        password,
      });
      setSetup(null);
      setPassword("");
      setRecovery(res.recovery_codes);
      onChange();
    });

  const disable = () =>
    act(async () => {
      await api.post("/api/auth/2fa/disable", { password, code });
      setMode("idle");
      setPassword("");
      setCode("");
      onChange();
    });

  const newCodes = () =>
    act(async () => {
      const res = await api.post<{ recovery_codes: string[] }>("/api/auth/2fa/recovery-codes", { password, code });
      setRecovery(res.recovery_codes);
      setMode("idle");
      setPassword("");
      setCode("");
    });

  return (
    <div className="space-y-4 rounded-[1.75rem] border border-[var(--card-border)] bg-white p-7 text-gray-900 shadow-[0_24px_70px_rgba(15,23,42,0.06)]">
      <div className="flex items-baseline justify-between gap-4">
        <h2 className="text-xl font-semibold">Two-factor authentication</h2>
        <span className={`rounded-full px-3 py-1 text-xs font-medium ${enabled ? "bg-green-100 text-green-800" : "bg-gray-100 text-gray-700"}`}>
          {enabled ? "On" : "Off"}
        </span>
      </div>
      <p className="text-sm text-gray-600">
        Signing in with your password also asks for a code from an authenticator app on your phone (Google
        Authenticator, Microsoft Authenticator, 1Password...). Programs you approve in the browser
        (<code>acct login</code>) and API tokens are not asked.
      </p>
      {error && <p className="rounded bg-red-50 p-3 text-sm text-red-600">{error}</p>}

      {recovery && (
        <div className="space-y-2 rounded bg-amber-50 p-4 text-sm text-amber-900">
          <p className="font-medium">
            Recovery codes: keep them somewhere safe (a password manager). Each works once instead of a code if you
            lose your phone. They are shown only now.
          </p>
          <pre className="font-mono">{recovery.join("\n")}</pre>
          <button className={secondary} onClick={() => void navigator.clipboard.writeText(recovery.join("\n"))}>
            Copy
          </button>
        </div>
      )}

      {!enabled && !setup && (
        <button className={primary} disabled={busy} onClick={() => void start()}>
          Turn on
        </button>
      )}

      {!enabled && setup && (
        <div className="space-y-3">
          <p className="text-sm">1. Scan this with your authenticator app:</p>
          {/* The server's own QR code of the otpauth:// link (no third-party service sees the secret),
              as an image: an <img> can't run scripts. A data: URI, so nothing for next/image to optimize. */}
          {/* eslint-disable-next-line @next/next/no-img-element */}
          <img
            alt="QR code for your authenticator app"
            className="h-48 w-48 bg-white"
            src={`data:image/svg+xml;base64,${btoa(setup.qr_svg)}`}
          />
          <p className="text-xs text-gray-500">
            Can&apos;t scan? Enter this key in the app: <code className="break-all font-mono">{setup.secret}</code>
          </p>
          <p className="text-sm">2. Enter the 6-digit code the app shows, and your password:</p>
          <div className="flex flex-wrap gap-2">
            <input
              value={code}
              onChange={(e) => setCode(e.target.value)}
              inputMode="numeric"
              autoComplete="one-time-code"
              placeholder="123456"
              className={`${input} w-40 text-center font-mono tracking-widest`}
            />
            <input type="password" placeholder="Password" value={password} onChange={(e) => setPassword(e.target.value)} className={input} />
            <button className={primary} disabled={busy || !code || !password} onClick={() => void confirm()}>
              Turn on
            </button>
            <button className={secondary} disabled={busy} onClick={() => setSetup(null)}>
              Cancel
            </button>
          </div>
        </div>
      )}

      {enabled && mode === "idle" && (
        <div className="flex flex-wrap gap-2">
          <button className={secondary} onClick={() => setMode("new-codes")}>New recovery codes</button>
          <button className={secondary} onClick={() => setMode("disable")}>Turn off</button>
        </div>
      )}

      {enabled && mode !== "idle" && (
        <div className="space-y-3">
          <p className="text-sm">
            {mode === "disable" ? "Turn off two-factor authentication" : "Replace your recovery codes"}: confirm with
            your password and a current code (or a recovery code).
          </p>
          <div className="flex flex-wrap gap-2">
            <input type="password" placeholder="Password" value={password} onChange={(e) => setPassword(e.target.value)} className={input} />
            <input
              placeholder="Code"
              value={code}
              onChange={(e) => setCode(e.target.value)}
              autoComplete="one-time-code"
              className={`${input} w-40 font-mono`}
            />
            <button
              className={primary}
              disabled={busy || !password || !code}
              onClick={() => void (mode === "disable" ? disable() : newCodes())}
            >
              {mode === "disable" ? "Turn off" : "Replace"}
            </button>
            <button className={secondary} onClick={() => setMode("idle")}>Cancel</button>
          </div>
        </div>
      )}
    </div>
  );
}
