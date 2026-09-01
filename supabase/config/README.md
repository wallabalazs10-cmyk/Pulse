# Supabase Configuration

Project configuration for the three Supabase environments (development,
staging, production). Empty at TASK 01 — created in TASK 02, populated with
schema in TASK 03.

Rules:

- Migrations in `../migrations` are the single source of truth for schema.
  Once applied to a shared environment a migration is immutable; corrections
  land as new migrations.
- Every user-owned table carries `user_id` and Row Level Security.
- The normal user-data path uses authenticated, user-scoped access. Service-role
  credentials are server-side only and restricted to explicitly privileged
  operations.
