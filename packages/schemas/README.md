# Schemas

Structured schema definitions shared across the system.

Empty at TASK 01. Populated by:

- **TASK 06** — Intent schema v1 (`Intent` / `ExecutionContext` / `Decision`),
  explicitly versioned.
- **TASK 11** — memory object schema.
- **TASK 16** — knowledge result envelope and typed domain payloads
  (for example `sports_match_statistic`: match, player, minutes played, date,
  competition).
- **TASK 18** — tool definition schema: `tool_id`, `version`, `input_schema`,
  `output_schema`, `permission_requirements`, `risk_level`, `side_effects`,
  `timeout`, `supported_environment`.

Security-sensitive fields in any model-produced structure are validated
server-side. Model output is never trusted as authorization.
