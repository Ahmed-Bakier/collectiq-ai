# Data Model

PayPal is the source of truth for invoices. The database only stores what CollectIQ
proposed, what the user decided, and what was executed and verified.

## Tables
| Table        | Purpose                                                                 |
|--------------|-------------------------------------------------------------------------|
| agent_runs   | User request, agent summary, model, tool-call trace                     |
| actions      | Proposed actions with exact PayPal parameters and their SHA-256 hash    |
| audit_events | Append-only timeline: who (user/agent/system) did what, when, on what   |

## Action lifecycle (tracked separately)
- approval_status: pending -> approved | rejected | expired | superseded
- execution_status: not_started -> executing -> succeeded | failed | outcome_unknown
- verification_status: not_verified -> verified | mismatch

Rules:
- Approval window: 24 hours after the proposal; then `expired` (applied on read).
- A new proposal for the same invoice and action type supersedes the pending one.
- Approval binds to `parameters_hash`; execution must match the approved hash.

## Decisions
- SQLite locally (`sqlite:///./collectiq.db`, async via aiosqlite); PostgreSQL URLs are
  mapped to asyncpg for deployment.
- Schema changes are Alembic migrations (`backend/migrations/`), applied on startup.
- All timestamps are stored and returned as UTC.

## Workspaces (multi-tenancy)
- `workspaces`: one row per customer business (`id`, `name`, `clerk_org_id`,
  `uses_platform_paypal`, `created_at`).
- `agent_runs`, `actions`, `audit_events` and `autopilot_settings` carry `workspace_id`
  (`WorkspaceScoped` in `app/db/tenancy.py`). `autopilot_settings` has one row per workspace.
- `webhook_events` is global: PayPal event IDs are unique across workspaces.
- Isolation is automatic: each session carries its workspace (`session.info`); every
  SELECT/UPDATE/DELETE on a scoped table is filtered to it and every new row is stamped
  with it. A session without a workspace raises `WorkspaceScopeError` (fail closed).
- Data created before workspaces existed belongs to the `default` workspace, which is
  the only one allowed to use the PayPal app configured in the environment.
