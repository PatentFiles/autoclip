-- Service-only media labels. Browser access to a shared track always uses a short-lived ticket.
create table autoclip_private.production_assets (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.autoclip_accounts(user_id) on delete cascade,
  kind text not null check (kind in ('intro','outro','music')),
  name text not null check (length(name) between 1 and 140),
  path text not null unique,
  size_bytes bigint not null check (size_bytes > 0),
  shared boolean not null default false check (not shared or kind='music'),
  created_at timestamptz not null default now()
);
create index autoclip_production_owner on autoclip_private.production_assets(user_id,kind);
create index autoclip_production_shared on autoclip_private.production_assets(kind,name) where shared;

create table autoclip_private.production_presets (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.autoclip_accounts(user_id) on delete cascade,
  signature text not null,
  mix jsonb not null,
  is_default boolean not null default false,
  unique(user_id,signature)
);
create unique index autoclip_production_default on autoclip_private.production_presets(user_id) where is_default;
do $$
declare t text;
begin
  foreach t in array array['production_assets','production_presets'] loop
    execute format('alter table autoclip_private.%I enable row level security', t);
    execute format('revoke all on autoclip_private.%I from public, anon, authenticated, service_role', t);
    execute format('grant select, insert, update, delete on autoclip_private.%I to autoclip_backend', t);
    execute format('create policy backend_only on autoclip_private.%I to autoclip_backend using(true) with check(true)', t);
  end loop;
end $$;
