-- All writes go through the hosted service. Desktop installations never connect here.
create schema if not exists autoclip_private;
revoke all on schema autoclip_private from public, anon, authenticated;
do $$ begin
  if not exists (select from pg_roles where rolname='autoclip_backend') then
    create role autoclip_backend nologin nosuperuser nocreatedb nocreaterole nobypassrls;
  end if;
end $$;
grant usage on schema autoclip_private, public to autoclip_backend;

create table public.autoclip_accounts (
  user_id uuid primary key references auth.users(id) on delete cascade,
  tier text not null default 'free' check(tier in ('free','regular','pro')),
  paid_until timestamptz,
  credits_available bigint not null default 0 check(credits_available>=0),
  credits_reserved bigint not null default 0 check(credits_reserved>=0),
  credit_debt bigint not null default 0 check(credit_debt>=0),
  entitlement_source text,
  stripe_customer text unique,
  created_at timestamptz not null default now()
);
create table public.autoclip_jobs (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.autoclip_accounts(user_id) on delete cascade,
  request_id uuid not null,
  signature text not null,
  capability text not null,
  funding text not null check(funding in ('company','byok')),
  payload jsonb not null,
  status text not null default 'queued' check(status in ('queued','submitting','running','review','completed','failed')),
  reserved_credits bigint not null check(reserved_credits>=0),
  charged_credits bigint not null default 0 check(charged_credits between 0 and reserved_credits),
  provider_id text,
  poll_lease_until timestamptz,
  result jsonb,
  error text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique(user_id,request_id)
);
create index autoclip_job_history on public.autoclip_jobs(user_id,created_at desc);
create index autoclip_job_workers on public.autoclip_jobs(status,updated_at)
  where status in ('queued','submitting','running');
create table autoclip_private.credentials (
  user_id uuid not null references public.autoclip_accounts(user_id) on delete cascade,
  provider text not null,
  ciphertext bytea not null,
  primary key(user_id,provider)
);
-- Never grants spendable credit from a checkout success redirect or a client-supplied price.
create table autoclip_private.grants (
  source_id text primary key, user_id uuid not null references public.autoclip_accounts(user_id) on delete cascade,
  credits bigint not null check(credits>=0), payment_id text unique, amount_paid bigint not null default 0,
  reversed bigint not null default 0 check(reversed>=0 and reversed<=credits), product text not null,
  entitlement_end timestamptz, created_at timestamptz not null default now()
);
create table autoclip_private.payment_adjustments (
  payment_id text primary key, user_id uuid not null references public.autoclip_accounts(user_id) on delete cascade,
  refunded bigint not null default 0, disputed bigint not null default 0, restored boolean not null default false,
  refund_time bigint not null default -1, dispute_time bigint not null default -1
);
create index autoclip_adjustment_owner on autoclip_private.payment_adjustments(user_id);
create index autoclip_grant_owner on autoclip_private.grants(user_id);
create table autoclip_private.checkouts (
  user_id uuid primary key references public.autoclip_accounts(user_id) on delete cascade,
  product text not null, request_id uuid not null, url text, expires_at timestamptz not null, session_id text not null
);
do $$ declare t text; begin
  foreach t in array array['public.autoclip_accounts','public.autoclip_jobs','autoclip_private.credentials',
                            'autoclip_private.grants','autoclip_private.payment_adjustments','autoclip_private.checkouts'] loop
    execute format('alter table %s enable row level security',t);
    execute format('revoke all on %s from public, anon, authenticated, service_role',t);
    execute format('grant select, insert, update, delete on %s to autoclip_backend',t);
    execute format('create policy backend_only on %s to autoclip_backend using (true) with check(true)',t);
  end loop;
end $$;
grant select(user_id,tier,paid_until,credits_available,credits_reserved,created_at) on public.autoclip_accounts to authenticated;
grant select(id,user_id,request_id,capability,funding,status,reserved_credits,charged_credits,result,error,created_at,updated_at)
  on public.autoclip_jobs to authenticated;
create policy account_owner_read on public.autoclip_accounts for select to authenticated using(user_id=(select auth.uid()));
create policy job_owner_read on public.autoclip_jobs for select to authenticated using(user_id=(select auth.uid()));

-- Clients receive time-limited upload tickets from the authenticated control plane.
insert into storage.buckets(id,name,public,file_size_limit)
values ('autoclip-media','autoclip-media',false,1073741824)
on conflict(id) do nothing;
create policy autoclip_media_owner_read on storage.objects for select to authenticated
using (bucket_id='autoclip-media' and split_part(name,'/',1)=(select auth.uid())::text);
create table autoclip_private.upload_tickets (
  path text primary key, user_id uuid not null references public.autoclip_accounts(user_id) on delete cascade,
  expires_at timestamptz not null
);
create index autoclip_uploads_by_owner on autoclip_private.upload_tickets(user_id,expires_at);
alter table autoclip_private.upload_tickets enable row level security;
revoke all on autoclip_private.upload_tickets from public,anon,authenticated,service_role;
grant select, insert, update, delete on autoclip_private.upload_tickets to autoclip_backend;
create policy backend_only on autoclip_private.upload_tickets to autoclip_backend using(true) with check(true);
grant usage on schema storage to autoclip_backend;
grant select(bucket_id,name,metadata) on storage.objects to autoclip_backend;
create policy autoclip_backend_media_read on storage.objects for select to autoclip_backend using(bucket_id='autoclip-media');
