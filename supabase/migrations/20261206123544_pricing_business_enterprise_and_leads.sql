-- Expand paid plan authorization and persist enterprise quote requests.
alter table public.autoclip_accounts drop constraint autoclip_accounts_tier_check;
alter table public.autoclip_accounts add constraint autoclip_accounts_tier_check
check (tier in ('free','regular','pro','business',
'enterprise_launch','enterprise_agency','enterprise_network'));

create table public.autoclip_enterprise_inquiries (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  company_name text not null check(length(trim(company_name)) between 2 and 140),
  contact_email text not null check(length(trim(contact_email)) between 5 and 250),
  contact_name text not null check(length(trim(contact_name)) between 2 and 140),
  estimate_plan text not null check(estimate_plan in
    ('enterprise_launch','enterprise_agency','enterprise_network','custom')),
  estimated_monthly_usd integer not null check(estimated_monthly_usd>=0),
  estimated_credits bigint not null check(estimated_credits>=0),
  request_details jsonb not null default '{}'::jsonb,
  status text not null default 'new' check(status in ('new','reviewing','contacted','closed')),
  created_at timestamptz not null default now()
);
create index autoclip_enterprise_inquiries_owner on public.autoclip_enterprise_inquiries(user_id,created_at desc);
alter table public.autoclip_enterprise_inquiries enable row level security;
revoke all on public.autoclip_enterprise_inquiries from public,anon,authenticated;
grant select,insert(user_id,company_name,contact_email,contact_name,estimate_plan,
estimated_monthly_usd,estimated_credits,request_details)
on public.autoclip_enterprise_inquiries to authenticated;
create policy autoclip_enterprise_inquiries_select on public.autoclip_enterprise_inquiries
for select to authenticated using(user_id=(select auth.uid()));
create policy autoclip_enterprise_inquiries_insert on public.autoclip_enterprise_inquiries
for insert to authenticated with check(user_id=(select auth.uid()));
grant select,insert,update,delete on public.autoclip_enterprise_inquiries to autoclip_backend;
create policy autoclip_enterprise_inquiries_backend on public.autoclip_enterprise_inquiries
for all to autoclip_backend using(true) with check(true);

-- Enforce monitoring quotas in the database, not just the client.
create function autoclip_private.enforce_channel_quota()
returns trigger language plpgsql security definer set search_path=''
as $$
declare tier_name text; end_date timestamptz; allowance integer; current_count bigint;
begin
  select a.tier,a.paid_until into tier_name,end_date
  from public.autoclip_accounts a where a.user_id=new.user_id for update;
  if tier_name is null or end_date is null or end_date<=now() then
    tier_name:='free';
  end if;
  allowance:=case tier_name
    when 'regular' then 10
    when 'pro' then 30
    when 'business' then 100
    when 'enterprise_launch' then 250
    when 'enterprise_agency' then 500
    when 'enterprise_network' then 1000
    else 3 end;
  select count(*) into current_count from public.autoclip_channels
    where user_id=new.user_id;
  if current_count>=allowance then
    raise exception 'Channel monitoring limit reached for the current plan'
      using errcode='23514';
  end if;
  return new;
end;
$$;
revoke all on function autoclip_private.enforce_channel_quota() from public,anon,authenticated;
create trigger autoclip_channels_plan_quota
before insert on public.autoclip_channels
for each row execute function autoclip_private.enforce_channel_quota();
