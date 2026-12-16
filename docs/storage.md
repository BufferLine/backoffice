# File storage

Uploaded and generated files (receipts, bank statements, logos and stamps, invoice,
payslip and loan PDFs, month-end export ZIPs) live in an S3-compatible bucket. The database
holds each file's key and SHA-256 hash. This page covers Cloudflare R2, AWS S3 and MinIO.
For which fits your setup, see [Choosing a setup](self-hosting.md).

## Settings

| Setting | Default | Meaning |
|---------|---------|---------|
| `S3_ENDPOINT` | `http://localhost:9000` | S3 API endpoint, as the backend reaches it |
| `S3_ACCESS_KEY` | `minioadmin` | access key ID |
| `S3_SECRET_KEY` | `minioadmin` | secret access key |
| `S3_BUCKET` | `backoffice` | bucket name |
| `S3_REGION` | `auto` | signing region: `auto` for R2, the bucket's region for AWS (MinIO accepts either) |
| `FILE_MAX_SIZE_BYTES` | `10485760` (10 MB) | largest upload; nginx (`nginx/production.conf`) also caps request bodies at 10 MB |

Set them in `.env.production` (production) or `.env` (development). The defaults only suit
the development MinIO; always set all five `S3_*` values in production.

What the backend does with the bucket (`backend/app/services/file_storage.py`): it puts,
gets and deletes objects, using boto3 with signature v4, path-style URLs
(`<S3_ENDPOINT>/<bucket>/<key>`) for a custom endpoint. It does not create the bucket or
list it. So:

- **Create the bucket before the first upload.**
- **Give the backend a key limited to that bucket**, with object read, write and delete
  only. Never use an account-wide or admin key.
- **Keep the bucket private.** Files reach users through the API, which checks
  permissions; nothing needs public access.

Presigned links (`GET /api/files/{id}/url`, the company logo and stamp URLs, a month-end
export's download link) are
signed for `S3_ENDPOINT`, so they open only where that address resolves: fine for R2 and
S3, not for a MinIO the backend reaches as `http://minio:9000`.
`GET /api/files/{id}/download` streams the file through the API and works everywhere.

## Backups go elsewhere

Database backups need their **own bucket and their own key**, not this bucket and not this
key: whoever steals the app's key must not be able to delete the backups, and a mistake in
the files bucket must not touch them. Ideally they are stored with a different provider or
location from the server. See [Backups](backup.md).

The database backup does not include this bucket's files. Protect them where they live:
object versioning on AWS S3, and on R2 a key that only the app uses. A MinIO on the same
disk as the server holds your files; it is not a backup of anything, so copy its volume
(or the bucket, with `mc mirror`) somewhere else too.

## Cloudflare R2

1. **Cloudflare dashboard → R2 → Create bucket**, e.g. `backoffice`. Choose a location
   (jurisdiction) if you need one; it changes the endpoint (below).
2. **R2 → Manage API tokens → Create API token**, with permission **Object Read & Write**,
   applied to **specific buckets only**: `backoffice`.
3. Copy the **Access Key ID** and **Secret Access Key** (the secret is shown once) and your
   account ID.

```bash
S3_ENDPOINT=https://<ACCOUNT_ID>.r2.cloudflarestorage.com
S3_ACCESS_KEY=<access key id>
S3_SECRET_KEY=<secret access key>
S3_BUCKET=backoffice
S3_REGION=auto
```

A bucket in a jurisdiction is reached only through that jurisdiction's endpoint:
`https://<ACCOUNT_ID>.eu.r2.cloudflarestorage.com` (EU),
`https://<ACCOUNT_ID>.fedramp.r2.cloudflarestorage.com` (FedRAMP).

## AWS S3

1. Create a bucket in your region (e.g. `ap-southeast-1`), with **Block all public
   access** on (the default).
2. Create an IAM user (or role) for the backend with only this policy:

   ```json
   {
     "Version": "2012-10-17",
     "Statement": [
       {
         "Effect": "Allow",
         "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
         "Resource": "arn:aws:s3:::<bucket>/*"
       }
     ]
   }
   ```

3. Create an access key for it.

```bash
S3_ENDPOINT=https://s3.<region>.amazonaws.com
S3_ACCESS_KEY=<access key id>
S3_SECRET_KEY=<secret access key>
S3_BUCKET=<bucket>
S3_REGION=<region>
```

`S3_REGION` must be the bucket's region; `auto` is an R2 value and AWS rejects the
signature. Bucket names are global on AWS, so `backoffice` is probably taken.

## MinIO (no cloud)

MinIO is an S3-compatible server you run yourself. Upstream MinIO no longer publishes
container images or binaries; this repository uses the community rebuilds `pgsty/minio`
and `pgsty/mc` ([Development](development.md) has the background). Use the same tags as
`docker-compose.yml`.

### In the production Docker stack

Extend the compose file from [Database, Docker](database.md#docker-in-the-production-stack)
(`docker-compose.selfhost.yml` next to `docker-compose.production.yml`). The complete file
with Postgres and MinIO:

```yaml
# docker-compose.selfhost.yml
services:
  db:
    image: postgres:16-alpine
    environment:
      POSTGRES_DB: backoffice
      POSTGRES_USER: backoffice
      POSTGRES_PASSWORD: ${DB_PASSWORD:?set DB_PASSWORD in .env.production}
    volumes:
      - pgdata:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U backoffice"]
      interval: 5s
      timeout: 5s
      retries: 5
    restart: always

  minio:
    image: pgsty/minio:RELEASE.2026-08-04T00-00-00Z
    command: server /data
    environment:
      MINIO_ROOT_USER: ${MINIO_ROOT_USER:?set MINIO_ROOT_USER in .env.production}
      MINIO_ROOT_PASSWORD: ${MINIO_ROOT_PASSWORD:?set MINIO_ROOT_PASSWORD in .env.production}
    volumes:
      - minio_data:/data
    healthcheck:
      test: ["CMD", "mc", "ready", "local"]
      interval: 5s
      timeout: 5s
      retries: 5
    restart: always

  backend:
    environment:
      DATABASE_URL: postgresql+asyncpg://backoffice:${DB_PASSWORD}@db:5432/backoffice
      S3_ENDPOINT: http://minio:9000
    depends_on:
      db:
        condition: service_healthy
      minio:
        condition: service_healthy

volumes:
  pgdata:
  minio_data:
```

MinIO publishes no port: only the backend reaches it. In `.env.production`:

```bash
DB_PASSWORD=<openssl rand -hex 24>
MINIO_ROOT_USER=backoffice-root
MINIO_ROOT_PASSWORD=<openssl rand -hex 24>
S3_ACCESS_KEY=backoffice-app
S3_SECRET_KEY=<openssl rand -hex 24>
S3_BUCKET=backoffice
S3_REGION=auto
```

`S3_ENDPOINT` comes from `docker-compose.selfhost.yml`: delete the R2 placeholder line
(`S3_ENDPOINT=https://<ACCOUNT_ID>...`) from `.env.production`, because bash cannot
`source` a file containing `<...>`. Start MinIO, then create the bucket and the
backend's bucket-scoped user with `mc` inside the MinIO container. Save this policy as
`backoffice-app.json`:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"],
      "Resource": ["arn:aws:s3:::backoffice/*"]
    }
  ]
}
```

```bash
dc() { docker compose --env-file .env.production \
  -f docker-compose.production.yml -f docker-compose.selfhost.yml "$@"; }

dc up -d --wait db minio
set -a; source .env.production; set +a          # for $S3_SECRET_KEY below

dc exec -T minio sh -c 'cat > /tmp/backoffice-app.json' < backoffice-app.json
dc exec -T minio sh -c 'mc alias set local http://127.0.0.1:9000 "$MINIO_ROOT_USER" "$MINIO_ROOT_PASSWORD"'
dc exec -T minio mc mb local/backoffice
dc exec -T minio mc admin user add local backoffice-app "$S3_SECRET_KEY"
dc exec -T minio mc admin policy create local backoffice-app /tmp/backoffice-app.json
dc exec -T minio mc admin policy attach local backoffice-app --user backoffice-app

dc run --rm backend alembic upgrade head
dc up -d backend frontend nginx
```

The MinIO user name is its access key, so `S3_ACCESS_KEY=backoffice-app`. Files live in
the `minio_data` Docker volume.

### Next to a native backend

For the backend run by launchd or systemd, run MinIO in a container that only this
machine can reach:

```bash
docker run -d --name backoffice-minio --restart unless-stopped \
  -e MINIO_ROOT_USER=backoffice-root -e MINIO_ROOT_PASSWORD=<openssl rand -hex 24> \
  -p 127.0.0.1:9000:9000 \
  -v backoffice-minio:/data \
  pgsty/minio:RELEASE.2026-08-04T00-00-00Z server /data
```

Create the bucket and user as above, with `docker exec -i backoffice-minio ...` in place of
`dc exec -T minio ...`. Then:

```bash
S3_ENDPOINT=http://127.0.0.1:9000
S3_ACCESS_KEY=backoffice-app
S3_SECRET_KEY=<the secret you gave backoffice-app>
S3_BUCKET=backoffice
S3_REGION=auto
```

Port 9000 is also the development stack's MinIO port; use another host port
(`-p 127.0.0.1:9100:9000`, `S3_ENDPOINT=http://127.0.0.1:9100`) if both run on one machine.

## Check it

Upload something once the system is initialised ([Onboarding](onboarding.md)):

```bash
acct settings upload-logo logo.png
```

`Logo uploaded: <id>` means the backend can write to the bucket. A storage error comes back
as a 500; the backend's log has the cause (`docker compose ... logs backend`, or
`logs/backoffice.error.log` for launchd): `AccessDenied` points at the key's permissions,
`SignatureDoesNotMatch` or `AuthorizationHeaderMalformed` at the keys or `S3_REGION`,
`NoSuchBucket` at `S3_BUCKET`, a connection error at `S3_ENDPOINT`.
