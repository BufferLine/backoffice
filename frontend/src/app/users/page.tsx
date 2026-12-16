"use client";

// Users of the company this tab acts for: who they are, their roles, invite, deactivate.
// The same API as `acct user ...` (admin:manage_users; giving and removing roles needs
// admin:manage_roles). Accounts shared with other companies are changed by a group administrator.
import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "@/lib/api";
import type { Me, Role, User } from "@/lib/types";

type Member = Omit<User, "permissions">;

function errorText(err: unknown): string {
  return err instanceof ApiError ? err.detail : err instanceof Error ? err.message : String(err);
}

function newPassword(): string {
  // 16 characters from a 56-symbol alphabet (no 0/O, 1/l/I): about 93 bits.
  const alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnpqrstuvwxyz23456789";
  const bytes = crypto.getRandomValues(new Uint32Array(16));
  return Array.from(bytes, (b) => alphabet[b % alphabet.length]).join("");
}

export default function UsersPage() {
  const [me, setMe] = useState<Me | null>(null);
  const [members, setMembers] = useState<Member[]>([]);
  const [roles, setRoles] = useState<Role[]>([]);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [loaded, setLoaded] = useState(false);

  const load = useCallback(async () => {
    try {
      const who = await api.get<Me>("/api/auth/me");
      setMe(who);
      if (who.company && who.permissions.includes("admin:manage_users")) {
        const [users, allRoles] = await Promise.all([
          api.get<Member[]>("/api/users"),
          api.get<Role[]>("/api/users/roles"),
        ]);
        setMembers(users);
        setRoles(allRoles);
      }
    } catch (err) {
      setError(errorText(err));
    } finally {
      setLoaded(true);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function run(action: () => Promise<unknown>, done: string) {
    setError("");
    setNotice("");
    try {
      await action();
      setNotice(done);
      await load();
    } catch (err) {
      setError(errorText(err));
    }
  }

  const canManageRoles = me?.permissions.includes("admin:manage_roles") ?? false;

  if (!loaded) return <main className="p-8 text-sm text-gray-500">Loading…</main>;
  if (!me?.company) {
    return (
      <main className="p-8 text-sm">
        Choose the company to work in first: <Link className="underline" href="/settings">Settings</Link>.
      </main>
    );
  }
  if (!me.permissions.includes("admin:manage_users")) {
    return (
      <main className="p-8 text-sm">
        Managing users of {me.company.name} needs the admin:manage_users permission. Ask an administrator.
      </main>
    );
  }

  return (
    <main className="mx-auto max-w-5xl space-y-8 p-8">
      <div className="flex items-baseline justify-between">
        <h1 className="text-2xl font-bold">Users of {me.company.name}</h1>
        <Link href="/settings" className="text-sm underline">Settings</Link>
      </div>
      {error && <p className="rounded bg-red-50 p-3 text-sm text-red-600">{error}</p>}
      {notice && <p className="rounded bg-green-50 p-3 text-sm text-green-800">{notice}</p>}

      <table className="w-full text-left text-sm">
        <thead className="border-b text-gray-500">
          <tr>
            <th className="py-2">Name</th>
            <th>Email</th>
            <th>Roles</th>
            <th>2FA</th>
            <th>Status</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {members.map((u) => (
            <MemberRow
              key={u.id}
              user={u}
              isMe={u.id === me.id}
              roles={roles}
              canManageRoles={canManageRoles}
              run={run}
            />
          ))}
        </tbody>
      </table>

      {canManageRoles || me.is_group_admin ? (
        <InviteForm roles={roles} canManageRoles={canManageRoles} run={run} />
      ) : (
        <p className="text-sm text-gray-500">
          Adding a user gives them a role, which needs the admin:manage_roles permission. Ask an administrator.
        </p>
      )}
    </main>
  );
}

function MemberRow({
  user,
  isMe,
  roles,
  canManageRoles,
  run,
}: {
  user: Member;
  isMe: boolean;
  roles: Role[];
  canManageRoles: boolean;
  run: (action: () => Promise<unknown>, done: string) => Promise<void>;
}) {
  const [adding, setAdding] = useState("");
  const missing = roles.filter((r) => !user.roles.some((held) => held.id === r.id));
  return (
    <tr className="border-b align-top">
      <td className="py-3">
        {user.name}
        {isMe && <span className="ml-1 text-xs text-gray-500">(you)</span>}
      </td>
      <td className="py-3">{user.email}</td>
      <td className="py-3">
        <div className="flex flex-wrap items-center gap-1">
          {user.roles.map((r) => (
            <span key={r.id} className="inline-flex items-center gap-1 rounded-full bg-gray-100 px-2 py-0.5 text-xs text-gray-800">
              {r.name}
              {canManageRoles && !isMe && (
                <button
                  title={`Remove ${r.name}`}
                  className="text-gray-500 hover:text-red-600"
                  onClick={() => {
                    if (confirm(`Remove the ${r.name} role from ${user.email}?`))
                      void run(() => api.delete(`/api/users/${user.id}/roles/${r.id}`), `Removed ${r.name} from ${user.email}.`);
                  }}
                >
                  ×
                </button>
              )}
            </span>
          ))}
          {canManageRoles && missing.length > 0 && (
            <select
              value={adding}
              className="rounded border px-1 py-0.5 text-xs"
              onChange={(e) => {
                const role = roles.find((r) => r.id === e.target.value);
                setAdding("");
                if (role && confirm(`Give ${user.email} the ${role.name} role?`))
                  void run(() => api.post(`/api/users/${user.id}/roles`, { role_id: role.id }), `Gave ${user.email} the ${role.name} role.`);
              }}
            >
              <option value="">+ role</option>
              {missing.map((r) => (
                <option key={r.id} value={r.id}>{r.name}</option>
              ))}
            </select>
          )}
        </div>
      </td>
      <td className="py-3">
        {user.two_factor_enabled ? (
          <span className="inline-flex items-center gap-1">
            On
            {!isMe && (
              <button
                title="They lost their phone and recovery codes: they sign in with the password alone until they turn it on again"
                className="rounded border border-gray-300 bg-white px-1.5 py-0.5 text-xs text-gray-800 hover:bg-gray-100"
                onClick={() => {
                  if (confirm(`Turn off two-factor authentication for ${user.email}? Do this only after checking it is really them asking.`))
                    void run(() => api.post(`/api/users/${user.id}/2fa/reset`), `Two-factor authentication turned off for ${user.email}.`);
                }}
              >
                Reset
              </button>
            )}
          </span>
        ) : (
          <span className="text-gray-500">Off</span>
        )}
      </td>
      <td className="py-3">{user.is_active ? "Active" : <span className="text-gray-500">Deactivated</span>}</td>
      <td className="py-3 text-right">
        {!isMe && (
          <button
            className="rounded border border-gray-300 bg-white px-2 py-1 text-xs text-gray-800 hover:bg-gray-100"
            onClick={() => {
              const verb = user.is_active ? "Deactivate" : "Reactivate";
              const what = user.is_active ? " They are signed out everywhere and can't sign in." : "";
              if (confirm(`${verb} ${user.email}?${what}`))
                void run(() => api.patch(`/api/users/${user.id}`, { is_active: !user.is_active }), `${verb}d ${user.email}.`);
            }}
          >
            {user.is_active ? "Deactivate" : "Reactivate"}
          </button>
        )}
      </td>
    </tr>
  );
}

function InviteForm({
  roles,
  canManageRoles,
  run,
}: {
  roles: Role[];
  canManageRoles: boolean;
  run: (action: () => Promise<unknown>, done: string) => Promise<void>;
}) {
  const [email, setEmail] = useState("");
  const [name, setName] = useState("");
  const [password, setPassword] = useState("");
  const [roleId, setRoleId] = useState("");
  const [created, setCreated] = useState<{ email: string; password: string } | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    const pw = password;
    await run(async () => {
      await api.post("/api/users/invite", { email, name, password: pw, role_id: roleId || undefined });
      setCreated({ email, password: pw });
      setEmail("");
      setName("");
      setPassword("");
      setRoleId("");
    }, `Added ${email}.`);
  }

  return (
    <section className="space-y-3 rounded-lg border p-6">
      <h2 className="text-lg font-semibold">Add a user</h2>
      <p className="text-sm text-gray-600">
        Creates their account with a first password; give it to them privately. They change it after signing
        in (<code>acct auth change-password</code>). Someone who already has an account (in another company) is
        added by a group administrator: <code>acct company add-member</code>.
      </p>
      {created && (
        <p className="rounded bg-amber-50 p-3 text-sm text-amber-900">
          First password for {created.email}: <code className="font-mono">{created.password}</code> (shown once;
          not stored in this browser).
        </p>
      )}
      <form onSubmit={(e) => void submit(e)} className="grid gap-3 sm:grid-cols-2">
        <input required type="email" placeholder="Email" value={email} onChange={(e) => setEmail(e.target.value)} className="rounded border px-3 py-2" />
        <input required placeholder="Name" value={name} onChange={(e) => setName(e.target.value)} className="rounded border px-3 py-2" />
        <div className="flex gap-2">
          <input required minLength={8} placeholder="First password" value={password} onChange={(e) => setPassword(e.target.value)} className="flex-1 rounded border px-3 py-2 font-mono" />
          <button type="button" onClick={() => setPassword(newPassword())} className="rounded border border-gray-300 bg-white px-3 text-sm text-gray-800 hover:bg-gray-100">
            Generate
          </button>
        </div>
        <select
          required={canManageRoles}
          disabled={!canManageRoles}
          value={roleId}
          onChange={(e) => setRoleId(e.target.value)}
          className="rounded border px-3 py-2"
          title={canManageRoles ? "" : "Giving a role needs admin:manage_roles"}
        >
          <option value="">{canManageRoles ? "Role…" : "Role (needs admin:manage_roles)"}</option>
          {roles.map((r) => (
            <option key={r.id} value={r.id}>{r.name}{r.description ? ` — ${r.description}` : ""}</option>
          ))}
        </select>
        <button type="submit" className="rounded bg-blue-600 px-4 py-2 text-white hover:bg-blue-700 sm:col-span-2">
          Add user
        </button>
      </form>
    </section>
  );
}
