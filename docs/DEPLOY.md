# Deploying contest-triage

Four pieces, each on a managed service:

| Piece | Where | Image / root |
|---|---|---|
| Web (Next.js) | Vercel | `apps/web` |
| API (FastAPI) | Fly.io | `infra/docker/python.Dockerfile` |
| Worker (RQ) | Fly.io, same image | `python -m ct_worker` |
| Postgres | Neon (or Fly Postgres / RDS) | — |
| Redis | Upstash (or Fly Redis) | — |

Railway works the same way: two services from the same Dockerfile, with the
worker's start command overridden. Every variable below is documented in
`.env.example`.

## 1. Postgres and Redis

1. Create a Neon project. Copy the **pooled** connection string and rewrite
   the scheme for psycopg 3:
   `postgresql+psycopg://USER:PASS@HOST/DB?sslmode=require`.
2. Create an Upstash Redis database (same region as the API). Use the
   `rediss://` URL. RQ needs a normal Redis connection, not the REST API.

## 2. API and worker on Fly.io

```bash
fly auth login
fly apps create ct-api
fly apps create ct-worker

# Secrets, shared by both apps (repeat with -a ct-worker).
fly secrets set -a ct-api \
  ENV=production \
  APP_SECRET="$(openssl rand -hex 32)" \
  DATABASE_URL='postgresql+psycopg://…' \
  REDIS_URL='rediss://…' \
  PUBLIC_API_URL=https://ct-api.fly.dev \
  PUBLIC_WEB_URL=https://app.example.com \
  CORS_ORIGINS=https://app.example.com \
  CLERK_SECRET_KEY=sk_live_… CLERK_PUBLISHABLE_KEY=pk_live_… \
  CLERK_AUTHORIZED_PARTIES=https://app.example.com \
  GITHUB_APP_ID=… GITHUB_APP_SLUG=… GITHUB_APP_CLIENT_ID=… GITHUB_APP_CLIENT_SECRET=… \
  GITHUB_APP_PRIVATE_KEY="$(cat app.private-key.pem)" GITHUB_WEBHOOK_SECRET=… \
  STRIPE_SECRET_KEY=sk_live_… STRIPE_WEBHOOK_SECRET=whsec_… \
  STRIPE_PRICE_PRO=price_… STRIPE_PRICE_TEAM=price_… STRIPE_PRICE_LLM_METERED=price_… \
  LLM_MODEL=…   # plus the API-key env var your model provider reads; empty = heuristic pass
```

`APP_SECRET` must be identical on the API and the worker. The API refuses to
start in production without it.

Deploy both apps from the repo root. The API runs migrations before each
release:

```bash
# API
fly deploy -a ct-api --dockerfile infra/docker/python.Dockerfile \
  --release-command "alembic -c infra/alembic.ini upgrade head"

# Worker: same image, different process, no public port.
fly deploy -a ct-worker --dockerfile infra/docker/python.Dockerfile \
  --command "python -m ct_worker" --ha=false
fly scale vm shared-cpu-2x --memory 4096 -a ct-worker
```

Size the worker for the scan limits: `SCAN_MEMORY_LIMIT_MB` (default 2048) is
enforced per scan child process, and each worker runs one scan at a time.
Scale horizontally with `fly scale count N -a ct-worker`. Scans hold no shared
disk state: each one gets its own scratch directory, removed afterwards.

Check it:

```bash
curl https://ct-api.fly.dev/healthz
```

## 3. Web on Vercel

```bash
cd apps/web
vercel link              # create the project; set Root Directory = apps/web
vercel env add NEXT_PUBLIC_CLERK_PUBLISHABLE_KEY production
vercel env add CLERK_SECRET_KEY production
vercel env add API_URL production            # https://ct-api.fly.dev
vercel env add NEXT_PUBLIC_API_URL production
vercel deploy --prod
```

The web app calls the API from the server only, forwarding the Clerk session
token, so the API does not need to be reachable from browsers except for the
GitHub and Stripe redirects and webhooks.

## 4. Third-party setup

### Clerk
1. Create an application with Organizations enabled.
2. Copy the publishable and secret keys into the env vars above.
3. Set the production domain. Add the web origin to `CLERK_AUTHORIZED_PARTIES`.

The API checks Clerk session tokens against the instance JWKS. Any
verification failure returns 401.

### GitHub App
Create it at *Settings → Developer settings → GitHub Apps → New*:

- **Callback URL:** `https://ct-api.fly.dev/v1/github/callback`. Tick
  **Request user authorization (OAuth) during installation**. The callback uses
  that grant to prove the installing user can access the installation before
  attaching it to an org.
- **Setup URL:** the same callback URL.
- **Webhook URL:** `https://ct-api.fly.dev/v1/webhooks/github`, with a random
  secret stored as `GITHUB_WEBHOOK_SECRET`.
- **Permissions:** Repository contents read-only, Metadata read-only.
- **Events:** Installation, Installation repositories.

Generate a private key and set `GITHUB_APP_PRIVATE_KEY` to the PEM. Literal
`\n` escapes are accepted.

### Stripe
1. Create products and prices: Pro ($49/mo, licensed), Team ($199/mo,
   licensed). For LLM usage, create a **Billing Meter** with event name
   `llm_invariants` (sum aggregation) and a metered price attached to it.
2. Set `STRIPE_PRICE_PRO`, `STRIPE_PRICE_TEAM`, `STRIPE_PRICE_LLM_METERED`,
   and `STRIPE_METER_EVENT_NAME` if you used a different event name.
3. Add a webhook endpoint `https://ct-api.fly.dev/v1/webhooks/stripe` for
   `checkout.session.completed`, `customer.subscription.created`,
   `customer.subscription.updated`, `customer.subscription.deleted` and
   `invoice.payment_failed`. Copy its signing secret into `STRIPE_WEBHOOK_SECRET`.
4. Enable the Customer Portal (Settings → Billing → Customer portal).

To test webhooks locally:

```bash
stripe listen --forward-to localhost:8000/v1/webhooks/stripe
# Put the printed whsec_… into STRIPE_WEBHOOK_SECRET and restart the API.
stripe trigger customer.subscription.updated
```

## 5. Smoke test

```bash
KEY=ct_live_…   # Settings → API keys
curl -s -X POST https://ct-api.fly.dev/v1/scans \
  -H "Authorization: Bearer $KEY" -H "Idempotency-Key: $(uuidgen)" \
  -H "Content-Type: application/json" \
  -d '{"repo_url":"https://github.com/transmissions11/solmate","ref":"main"}'
# then poll the returned Location until status is "complete":
curl -s https://ct-api.fly.dev/v1/scans/<id>/report -H "Authorization: Bearer $KEY"
```
