-- Website collaboration, referrals, notifications and OAuth/polling storage.
-- Tokens, email hashes, referral attribution and rewards stay in the private schema.
-- Production processing/billing continue to run only through autoclip_backend.

-- Every registered user gets a free, zero-credit account so the header balance is real.
create function autoclip_private.provision_account()
returns trigger language plpgsql security definer set search_path = ''
as $$
begin
  insert into public.autoclip_accounts (user_id) values (new.id) on conflict do nothing;
  return new;
end;
$$;
revoke all on function autoclip_private.provision_account() from public, anon, authenticated;
create trigger autoclip_provision_account after insert on auth.users
for each row execute function autoclip_private.provision_account();
insert into public.autoclip_accounts(user_id)
select id from auth.users on conflict do nothing;

create table public.autoclip_referral_codes (
  user_id uuid primary key references auth.users(id) on delete cascade,
  code text not null unique default substr(replace(gen_random_uuid()::text,'-',''),1,16),
  created_at timestamptz not null default now(),
  check(code ~ '^[a-f0-9]{16}$')
);
alter table public.autoclip_referral_codes enable row level security;
revoke all on public.autoclip_referral_codes from anon, authenticated;
grant select, insert(user_id) on public.autoclip_referral_codes to authenticated;
create policy referral_code_owner on public.autoclip_referral_codes
for all to authenticated using(user_id=(select auth.uid()))
with check(user_id=(select auth.uid()));
grant select, insert on public.autoclip_referral_codes to autoclip_backend;
create policy referral_code_backend on public.autoclip_referral_codes
for all to autoclip_backend using(true) with check(true);

create table autoclip_private.referral_attributions (
  referred_user_id uuid primary key references auth.users(id) on delete cascade,
  referrer_user_id uuid not null references auth.users(id) on delete cascade,
  referred_at timestamptz not null default now(),
  first_paid_at timestamptz,
  check(referred_user_id <> referrer_user_id)
);
create index referral_attributions_referrer on autoclip_private.referral_attributions(referrer_user_id);
create table autoclip_private.referral_rewards (
  source_id text primary key,
  referred_user_id uuid not null references auth.users(id) on delete cascade,
  rewarded_user_id uuid not null references auth.users(id) on delete cascade,
  credits bigint not null check(credits > 0),
  granted_at timestamptz not null default now(),
  unique(referred_user_id,rewarded_user_id)
);
create table autoclip_private.referral_invites (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  recipient_hash text not null,
  created_at timestamptz not null default now()
);
create index referral_invite_limit on autoclip_private.referral_invites(user_id,created_at desc);

-- Attribution cannot be supplied with an arbitrary user id; it is derived from
-- the signed-in user and limited to a recently registered, confirmed account.
create function public.autoclip_claim_referral(p_code text)
returns text language plpgsql security definer set search_path = ''
as $$
declare
  caller uuid := (select auth.uid());
  owner_id uuid;
  joined_at timestamptz;
  verified_at timestamptz;
begin
  if caller is null then return 'sign_in_required'; end if;
  select u.created_at,u.email_confirmed_at into joined_at,verified_at
  from auth.users u where u.id=caller;
  if joined_at is null or joined_at < now()-interval '7 days' or verified_at is null
    then return 'ineligible'; end if;
  if exists(select 1 from autoclip_private.referral_attributions where referred_user_id=caller)
    then return 'already_claimed'; end if;
  if p_code is null or p_code !~ '^[a-f0-9]{16}$' then return 'invalid'; end if;
  select user_id into owner_id from public.autoclip_referral_codes where code=p_code;
  if owner_id is null then return 'invalid'; end if;
  if owner_id=caller then return 'self'; end if;
  insert into autoclip_private.referral_attributions(referred_user_id,referrer_user_id)
  values(caller,owner_id)
  on conflict do nothing;
  return 'claimed';
end;
$$;
revoke all on function public.autoclip_claim_referral(text) from public,anon;
grant execute on function public.autoclip_claim_referral(text) to authenticated;

create table public.autoclip_notifications (
  id bigint generated always as identity primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  kind text not null check(kind in ('project','upload','job','channel','referral','account')),
  title text not null check(length(title) between 1 and 180),
  body text not null default '',
  href text not null default '/projects',
  created_at timestamptz not null default now(),
  read_at timestamptz
);
create index autoclip_notifications_feed on public.autoclip_notifications(user_id,created_at desc);
alter table public.autoclip_notifications enable row level security;
revoke all on public.autoclip_notifications from anon,authenticated;
grant select, update(read_at) on public.autoclip_notifications to authenticated;
create policy notification_owner_read on public.autoclip_notifications
for select to authenticated using(user_id=(select auth.uid()));
create policy notification_owner_mark_read on public.autoclip_notifications
for update to authenticated using(user_id=(select auth.uid()))
with check(user_id=(select auth.uid()));
grant select,insert,update,delete on public.autoclip_notifications to autoclip_backend;
grant usage,select on sequence public.autoclip_notifications_id_seq to autoclip_backend;
create policy notification_backend on public.autoclip_notifications
for all to autoclip_backend using(true) with check(true);

-- Website actions produce real notifications. RLS keeps each notification private.
create function autoclip_private.notify_activity()
returns trigger language plpgsql security definer set search_path=''
as $$
declare
  kind_name text;
  heading text;
  target text;
begin
  if TG_OP='UPDATE' and new.status is not distinct from old.status then return new; end if;
  if TG_TABLE_NAME='autoclip_projects' then
    kind_name:='project'; heading:='Project '||new.status; target:='/projects';
  elsif TG_TABLE_NAME='autoclip_upload_queue' then
    kind_name:='upload'; heading:='Upload '||new.status; target:='/upload';
  else
    kind_name:='job'; heading:='Render '||new.status; target:='/projects';
  end if;
  insert into public.autoclip_notifications(user_id,kind,title,body,href)
  values(new.user_id,kind_name,heading,
    case when TG_TABLE_NAME='autoclip_projects' then left(new.title,180)
         else 'Your workspace activity has been updated.' end,target);
  return new;
end;
$$;
revoke all on function autoclip_private.notify_activity() from public,anon,authenticated;
create trigger autoclip_notify_projects after insert or update of status on public.autoclip_projects
for each row execute function autoclip_private.notify_activity();
create trigger autoclip_notify_uploads after insert or update of status on public.autoclip_upload_queue
for each row execute function autoclip_private.notify_activity();
create trigger autoclip_notify_jobs after insert or update of status on public.autoclip_jobs
for each row execute function autoclip_private.notify_activity();

-- Keep the browser-visible connection row read-only. Credentials are never
-- accepted through a public table, including a fake "connected" status.
revoke all on public.autoclip_connections from authenticated;
grant select on public.autoclip_connections to authenticated;
grant select,insert,update,delete on public.autoclip_connections to autoclip_backend;
create policy connection_backend on public.autoclip_connections
for all to autoclip_backend using(true) with check(true);
create unique index autoclip_connection_one_provider
on public.autoclip_connections(user_id,provider);
alter table public.autoclip_connections add constraint autoclip_connection_status_check
check(connection_status in ('connected','expired','disconnected','error'));

-- OAuth state is short-lived and one-time; provider refresh/access tokens are
-- AES-GCM encrypted by the hosted API's CREDENTIAL_KEK.
create table autoclip_private.oauth_states (
  state_hash text primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  provider text not null check(provider in ('drive','youtube','dropbox')),
  code_verifier text not null,
  expires_at timestamptz not null,
  created_at timestamptz not null default now()
);
create index autoclip_oauth_states_expiry on autoclip_private.oauth_states(expires_at);
create table autoclip_private.oauth_tokens (
  user_id uuid not null references auth.users(id) on delete cascade,
  provider text not null check(provider in ('drive','youtube','dropbox')),
  ciphertext bytea not null,
  expires_at timestamptz,
  scopes text not null default '',
  account_id text not null default '',
  updated_at timestamptz not null default now(),
  primary key(user_id,provider)
);

-- Channels can be saved by the user; only the server can claim a completed poll.
alter table public.autoclip_channels add column channel_id text,
  add column last_video_id text,
  add column last_checked_at timestamptz,
  add column last_error text,
  add column last_video_published_at timestamptz;
alter table public.autoclip_channels add constraint autoclip_channel_owner_id_unique unique(id,user_id);
create unique index autoclip_channel_unique_handle
on public.autoclip_channels(user_id,platform,lower(trim(handle)));
revoke all on public.autoclip_channels from authenticated;
grant select,insert(user_id,platform,handle,enabled,settings),
update(handle,enabled,settings),delete on public.autoclip_channels to authenticated;
grant select,insert,update,delete on public.autoclip_channels to autoclip_backend;
create policy channel_backend on public.autoclip_channels
for all to autoclip_backend using(true) with check(true);

create table public.autoclip_monitored_uploads (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  channel_row_id uuid not null,
  video_id text not null check(length(video_id)=11),
  title text not null default '',
  published_at timestamptz,
  created_at timestamptz not null default now(),
  foreign key(channel_row_id,user_id) references public.autoclip_channels(id,user_id) on delete cascade,
  unique(user_id,channel_row_id,video_id)
);
create index autoclip_monitor_recent on public.autoclip_monitored_uploads(user_id,created_at desc);
alter table public.autoclip_monitored_uploads enable row level security;
revoke all on public.autoclip_monitored_uploads from anon,authenticated;
grant select on public.autoclip_monitored_uploads to authenticated;
create policy monitored_owner_read on public.autoclip_monitored_uploads
for select to authenticated using(user_id=(select auth.uid()));
grant select,insert,update,delete on public.autoclip_monitored_uploads to autoclip_backend;
create policy monitored_backend on public.autoclip_monitored_uploads
for all to autoclip_backend using(true) with check(true);

create function autoclip_private.notify_channel_upload()
returns trigger language plpgsql security definer set search_path=''
as $$
begin
  insert into public.autoclip_notifications(user_id,kind,title,body,href)
  values(new.user_id,'channel','New video detected',left(new.title,180),'/monitoring');
  return new;
end;
$$;
revoke all on function autoclip_private.notify_channel_upload() from public,anon,authenticated;
create trigger autoclip_notify_channel_upload after insert on public.autoclip_monitored_uploads
for each row execute function autoclip_private.notify_channel_upload();

do $$
declare t text;
begin
  foreach t in array array[
    'referral_attributions','referral_rewards','referral_invites','oauth_states','oauth_tokens'
  ] loop
    execute format('alter table autoclip_private.%I enable row level security',t);
    execute format('revoke all on autoclip_private.%I from public,anon,authenticated,service_role',t);
    execute format('grant select,insert,update,delete on autoclip_private.%I to autoclip_backend',t);
    execute format('create policy backend_only on autoclip_private.%I to autoclip_backend using(true) with check(true)',t);
  end loop;
end $$;

-- Existing client-managed records remain owner-scoped. Do not allow anonymous Data API access.

-- Read-only aggregate totals without exposing invited users' identities.
create function public.autoclip_referral_stats()
returns jsonb language plpgsql security definer set search_path = ''
as $$
declare caller uuid := (select auth.uid());
begin
  if caller is null then return '{}'::jsonb; end if;
  return jsonb_build_object(
    'signups',(select count(*) from autoclip_private.referral_attributions where referrer_user_id=caller),
    'qualified',(select count(*) from autoclip_private.referral_attributions where referrer_user_id=caller and first_paid_at is not null),
    'bonuses',(select count(*) from autoclip_private.referral_rewards where rewarded_user_id=caller)
  );
end;
$$;
revoke all on function public.autoclip_referral_stats() from public,anon;
grant execute on function public.autoclip_referral_stats() to authenticated;
