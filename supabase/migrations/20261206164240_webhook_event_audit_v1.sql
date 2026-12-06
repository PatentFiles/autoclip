-- Phase 3: signed Stripe webhook idempotency and privacy-preserving audit log.
-- No existing rows are changed or removed. Only the backend has privileges.
create table autoclip_private.webhook_events (
  event_id text primary key check (event_id ~ '^evt_[A-Za-z0-9]{8,128}$'),
  event_type text not null check (length(event_type) between 1 and 180),
  processed_at timestamptz not null default now()
);
create index autoclip_webhook_events_processed_at
  on autoclip_private.webhook_events(processed_at desc);
alter table autoclip_private.webhook_events enable row level security;
revoke all on autoclip_private.webhook_events from public, anon, authenticated, service_role;
grant select, insert, update, delete on autoclip_private.webhook_events to autoclip_backend;
create policy webhook_events_backend
  on autoclip_private.webhook_events
  for all to autoclip_backend using (true) with check (true);

-- The unique event_id key and the Python control-plane transaction together
-- ensure a duplicated signed event does not repeat any of its side effects.
-- Do not store Stripe's payload or customer PII in the journal.
-- For rollback, add a compensating migration and migrate idempotency state
-- before changing the table. Never silently drop paid event history.
