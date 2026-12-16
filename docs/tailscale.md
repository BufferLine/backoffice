# Private network with Tailscale

Run the backoffice so that only devices in your [Tailscale](https://tailscale.com) network
(tailnet) can reach it, over HTTPS, with no public address, no open port and no domain to
buy. This is the simplest safe setup for one company on one Mac mini or Linux box.

```
your laptop (in the tailnet)
  → https://<machine>.<tailnet>.ts.net      tailscale serve (HTTPS, certificate from Tailscale)
  → http://127.0.0.1:8080                   nginx container (docker-compose.production.yml)
      /api/, /health, /docs, /openapi.json  → backend:8000
      everything else                       → frontend:3000 (the web app)
```

The web app calls the API on its own origin (`/api/...`): `frontend/src/lib/api.ts` uses
`NEXT_PUBLIC_API_URL` as a prefix, which is unset when the image is built, and nginx sends
`/api/` to the backend. So one `tailscale serve` of the nginx port serves both, and there is no separate
API address to configure.

## 1. Run the stack on localhost only

Set up the server with the Docker stack first: [Server setup](server-setup.md) sections
3 and 6, with your [database](database.md) and [storage](storage.md) choice (its sections
1 and 2 cover Supabase and R2). Skip the Cloudflare Tunnel (sections 5 and 7) and leave
out the `cloudflared` container:

```bash
docker compose --env-file .env.production -f docker-compose.production.yml \
  up -d backend frontend nginx
```

(Add `-f docker-compose.selfhost.yml` after the production file if you added Postgres or
MinIO there.)

`docker-compose.production.yml` already publishes only nginx, and only on
`127.0.0.1:${BACKOFFICE_PORT:-8080}`; the backend and frontend are reachable only inside the
Docker network. Keep it that way:

- Give any service you add (Postgres, MinIO) no `ports:`, or bind it to `127.0.0.1`. On
  Linux, ports Docker publishes on all interfaces bypass `ufw`/`iptables` rules you set
  on the host.
- Never run `docker-compose.yml` (the development stack) on this server: it publishes
  Postgres, MinIO and the API on every interface with development passwords.

Check from the server: `curl http://127.0.0.1:8080/health` answers `{"status":"ok"}`.

## 2. Install Tailscale and turn on HTTPS

1. Install Tailscale on the server and sign in: [tailscale.com/download](https://tailscale.com/download)
   (Linux: then `sudo tailscale up`).
2. Give the server a neutral machine name (e.g. `ops-1`), in the admin console's
   **Machines** page. With HTTPS on, the full name `<machine>.<tailnet>.ts.net` is
   published in the public Certificate Transparency logs, so it must not say what the
   machine is or whose books it holds.
3. Admin console → **DNS**: enable **MagicDNS**, then under **HTTPS Certificates** select
   **Enable HTTPS**.

Your address is `https://<machine>.<tailnet>.ts.net` (shown by `tailscale status` and in
the admin console). Below, `<host>` stands for `<machine>.<tailnet>.ts.net`.

## 3. Point the settings at the tailnet address

In `.env.production`:

```bash
API_BASE_URL=https://<host>
CORS_ORIGINS=https://<host>
ENVIRONMENT=production
```

- `API_BASE_URL` is the address people open: the setup link `acct init` prints is
  `API_BASE_URL/setup?token=...`, a page of the web app.
- `CORS_ORIGINS` lists the origins a browser may call the API from. The web app is on
  the same origin, so this is the same address.
- The frontend needs nothing. Its only setting, `NEXT_PUBLIC_API_URL`, is fixed when the
  image is built, and the image is built without it, which means "same origin": what this
  setup wants. (The `NEXT_PUBLIC_API_URL: ""` under `environment:` in
  `docker-compose.production.yml` has no effect: it reaches the container only at run time.)

Apply the change: `docker compose --env-file .env.production -f docker-compose.production.yml up -d --force-recreate backend`.

## 4. Serve it on the tailnet

```bash
tailscale serve --bg 8080          # Linux: sudo tailscale serve --bg 8080
tailscale serve status
```

`tailscale serve --bg 8080` proxies `https://<host>` (port 443) to `http://127.0.0.1:8080`
and keeps doing so after reboots and Tailscale restarts. Tailscale obtains and renews the
certificate. If you set `BACKOFFICE_PORT`, serve that port instead.

To stop serving: `tailscale serve --https=443 off` (or `tailscale serve reset` to remove
every serve rule on the machine).

## 5. Use it from your devices

From any device in the tailnet:

```bash
curl https://<host>/health        # {"status":"ok"}

acct init --api-url https://<host>          # first time only, see Onboarding
acct login --email you@example.com --api-url https://<host>
```

and open `https://<host>` in a browser. Devices outside the tailnet get no answer: the name
does not resolve for them and the machine accepts no connection from the internet.

Then continue with [Onboarding](onboarding.md).

## 6. Decide who in the tailnet can reach it

A new tailnet's policy lets every device reach every other. If people or machines in your
tailnet should not see the books, tag the server and allow only a group to reach port 443,
in the tailnet policy file (admin console → **Access controls**):

```json
{
  "groups": {
    "group:finance": ["you@example.com", "accountant@example.com"]
  },
  "tagOwners": {
    "tag:backoffice": ["autogroup:admin"]
  },
  "grants": [
    { "src": ["group:finance"], "dst": ["tag:backoffice"], "ip": ["tcp:443"] }
  ]
}
```

Merge this with the rules you already have (removing the allow-all rule if you rely on
it), then apply the tag to the server (**Machines → … → Edit ACL tags**). The tailnet only
decides who can reach the page; each person still signs in with their own backoffice
account and role.

## Without Docker (API only)

The launchd service from [Server setup](server-setup.md) section 4 runs only the backend,
on `127.0.0.1:8000`, without the web app. Serve that port instead:

```bash
tailscale serve --bg 8000
```

and use the CLI (`acct ... --api-url https://<host>`). The setup link `acct init` prints
points at a web page that is not running, so create the admin directly:
`acct init --api-url https://<host> --admin-email ... --admin-password ... --admin-name ...`.

## Why not Tailscale Funnel

`tailscale funnel` publishes the same address on the public internet. For an accounting
system that is the opposite of the point: the login page, the API and the one-time setup
endpoint (open to anyone until the first admin account exists) become reachable by anyone, and you rely on
passwords and the app's rate limits alone. If you need people outside your tailnet to
reach it, use the Cloudflare Tunnel setup and put Cloudflare Access in front of it.

## Tailscale or Cloudflare Tunnel

Use one or the other, not both:

| | Tailscale (this page) | Cloudflare Tunnel ([Server setup](server-setup.md)) |
|---|---|---|
| Who can reach it | devices in your tailnet | anyone on the internet (unless you add Cloudflare Access) |
| You need | a Tailscale account; the Tailscale app on every device | a domain on Cloudflare |
| Address | `https://<machine>.<tailnet>.ts.net` | `https://backoffice.yourdomain.com` |
| Containers | `backend frontend nginx` | the same plus `cloudflared` (or `cloudflared` on the host) |

Both send traffic to the same nginx on `127.0.0.1:8080`, so moving from one to the other
means changing `API_BASE_URL` and `CORS_ORIGINS`, recreating the backend, and turning the
other one off (`tailscale serve --https=443 off`, or stopping `cloudflared`). Running both
leaves a public entrance to a system you meant to keep private.
