# Environments

Templates for the three Pulse environments. **Placeholder values only** — these
files are documentation of the required shape, never a source of real values.

| File | Environment |
| --- | --- |
| `development.env.example` | Local machines, dedicated Supabase dev project |
| `staging.env.example` | Railway staging, dedicated Supabase staging project |
| `production.env.example` | Railway production |

Secrets are injected by the platform (Railway variables) and are never
committed. For local development, copy `services/pulse_api/.env.example` to
`services/pulse_api/.env`, which is git-ignored.

Full reference — every variable, its scope, whether it is secret, and which
environments require it: **[`docs/environments.md`](../../docs/environments.md)**.

## Guards

- Configuration is validated at startup; missing or invalid variables stop the
  service with an error naming the variable, never its value.
- Set `PRODUCTION_PROJECT_REFS` in development and staging so a process pointing
  at a production Supabase project refuses to start.
- Production rejects `LOG_LEVEL=DEBUG` and non-https endpoints, and disables the
  API docs.
