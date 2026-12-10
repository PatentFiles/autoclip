-- Device identities and renewable work leases are server managed. Desktop
-- clients authenticate through the existing account; no DB credentials ship.
create table autoclip_private.compute_devices (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.autoclip_accounts(user_id) on delete cascade,
  name text not null check(char_length(name) between 1 and 100),
  platform text not null check(char_length(platform) between 1 and 40),
  hardware jsonb not null default '{}' check(octet_length(hardware::text)<=20000),
  worker_token_hash text check(worker_token_hash is null or worker_token_hash ~ '^[a-f0-9]{64}$'),
  worker_token_expires_at timestamptz,
  last_seen_at timestamptz not null default now(),
  revoked_at timestamptz,
  created_at timestamptz not null default now()
);
create index compute_device_owner on autoclip_private.compute_devices(user_id);
alter table autoclip_private.compute_devices enable row level security;
revoke all on autoclip_private.compute_devices from public,anon,authenticated,service_role;
grant select,insert,update,delete on autoclip_private.compute_devices to autoclip_backend;
create policy backend_only on autoclip_private.compute_devices to autoclip_backend
  using(true) with check(true);
alter table public.autoclip_jobs add column compute_lease_hash text
  check(compute_lease_hash is null or compute_lease_hash ~ '^[a-f0-9]{64}$');
alter table public.autoclip_jobs add column compute_lease_until timestamptz;
create index autoclip_editing_work on public.autoclip_jobs((payload->>'compute_target'),(payload->>'device_id'),created_at)
  where status in ('queued','running') and capability in ('runpod-clip','runpod-podcast','runpod-music');
