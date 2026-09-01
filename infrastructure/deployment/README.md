# Deployment

The Pulse API deploys to **Railway** with three separate services:
development, staging and production.

`railway.json` defines the build and deploy configuration:

- Build: `pip install -e .`
- Start: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Health check: `/health`, 60s timeout
- Restart: on failure, up to 3 retries

## Environment variables

Set per-service in Railway, never in a committed file. Use the matching
template in `../environments/` as the checklist:

| Railway service | Template | `APP_ENV` |
| --- | --- | --- |
| pulse-api-staging | `staging.env.example` | `staging` |
| pulse-api-production | `production.env.example` | `production` |

Production will not start without `SUPABASE_URL`, `SUPABASE_ANON_KEY`,
`SUPABASE_SERVICE_ROLE_KEY` and `DATABASE_URL`. It also rejects
`LOG_LEVEL=DEBUG` and non-https endpoints.

Set `PRODUCTION_PROJECT_REFS` on the **staging** service so a
misconfiguration pointing staging at the production project fails at startup.

## Requirements carried forward

- Deployments must be reversible.
- Database migrations are versioned and applied in a controlled order:
  development, then staging, then production. Never directly to production.
- Configuration is separated from code; secrets are injected through secure
  environment management (MVP Technical Master Specification §25–26).

Migrations are introduced in TASK 03; no deployment pipeline runs them yet.
