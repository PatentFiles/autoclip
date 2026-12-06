-- Shared web-studio persistence. Processing/billing remain in server-owned tables.
-- All editor records are scoped to the signed-in Supabase auth user.
create table public.autoclip_profiles (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null references auth.users(id) on delete cascade,
 name text not null check (length(trim(name)) between 1 and 100),
 handles jsonb not null default '{}'::jsonb,
 hashtags text not null default '',
 active boolean not null default false,
 created_at timestamptz not null default now(),
 unique(id,user_id)
);
create index autoclip_profiles_owner on public.autoclip_profiles(user_id);
create unique index autoclip_profiles_one_active on public.autoclip_profiles(user_id) where active;

create table public.autoclip_projects (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null references auth.users(id) on delete cascade,
 profile_id uuid,
 kind text not null default 'clips' check (kind in ('clips','podcast','video','music','thumbnail')),
 title text not null check (length(trim(title)) between 1 and 250),
 status text not null default 'draft' check(status in ('draft','queued','processing','review','completed','failed')),
 settings jsonb not null default '{}'::jsonb,
 archived boolean not null default false,
 created_at timestamptz not null default now(),
 updated_at timestamptz not null default now(),
 foreign key(profile_id,user_id) references public.autoclip_profiles(id,user_id) on delete set null (profile_id),
 unique(id,user_id)
);
create index autoclip_projects_owner on public.autoclip_projects(user_id,created_at desc);

create table public.autoclip_sources (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null references auth.users(id) on delete cascade,
 project_id uuid not null,
 source_type text not null check(source_type in ('upload','youtube','drive','dropbox','audio','other')),
 title text not null default '',
 storage_path text,
 source_url text,
 metadata jsonb not null default '{}'::jsonb,
 created_at timestamptz not null default now(),
 foreign key(project_id,user_id) references public.autoclip_projects(id,user_id) on delete cascade,
 unique(id,user_id)
);
create index autoclip_sources_project on public.autoclip_sources(user_id,project_id);

create table public.autoclip_podcast_episodes (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null references auth.users(id) on delete cascade,
 project_id uuid not null,
 title text not null check(length(trim(title)) between 1 and 250),
 settings jsonb not null default '{}'::jsonb,
 status text not null default 'draft' check(status in ('draft','queued','processing','completed','failed')),
 created_at timestamptz not null default now(),
 foreign key(project_id,user_id) references public.autoclip_projects(id,user_id) on delete cascade,
 unique(id,user_id)
);
create index autoclip_podcast_project on public.autoclip_podcast_episodes(user_id,project_id);

create table public.autoclip_clips (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null references auth.users(id) on delete cascade,
 project_id uuid not null,
 source_id uuid,
 title text not null default '',
 start_seconds numeric(12,3) not null default 0 check(start_seconds>=0),
 end_seconds numeric(12,3) check(end_seconds is null or end_seconds>=start_seconds),
 settings jsonb not null default '{}'::jsonb,
 status text not null default 'candidate' check(status in ('candidate','kept','discarded','exported')),
 created_at timestamptz not null default now(),
 foreign key(project_id,user_id) references public.autoclip_projects(id,user_id) on delete cascade,
 foreign key(source_id,user_id) references public.autoclip_sources(id,user_id) on delete set null (source_id),
 unique(id,user_id)
);
create index autoclip_clips_owner on public.autoclip_clips(user_id,project_id);

create table public.autoclip_exports (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null references auth.users(id) on delete cascade,
 project_id uuid not null,
 clip_id uuid,
 aspect_ratio text not null default '9:16',
 storage_path text,
 metadata jsonb not null default '{}'::jsonb,
 created_at timestamptz not null default now(),
 foreign key(project_id,user_id) references public.autoclip_projects(id,user_id) on delete cascade,
 foreign key(clip_id,user_id) references public.autoclip_clips(id,user_id) on delete set null (clip_id)
);
create unique index autoclip_exports_owner_key on public.autoclip_exports(id,user_id);
create index autoclip_exports_owner on public.autoclip_exports(user_id,project_id);

create table public.autoclip_upload_queue (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null references auth.users(id) on delete cascade,
 export_id uuid,
 platform text not null,
 status text not null default 'draft' check(status in ('draft','scheduled','publishing','published','failed')),
 scheduled_at timestamptz,
 caption text not null default '',
 created_at timestamptz not null default now(),
 foreign key(export_id,user_id) references public.autoclip_exports(id,user_id) on delete cascade
);
create index autoclip_upload_queue_owner on public.autoclip_upload_queue(user_id,scheduled_at);

create table public.autoclip_connections (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null references auth.users(id) on delete cascade,
 profile_id uuid,
 provider text not null,
 account_label text not null default '',
 connection_status text not null default 'disconnected',
 metadata jsonb not null default '{}'::jsonb,
 created_at timestamptz not null default now(),
 foreign key(profile_id,user_id) references public.autoclip_profiles(id,user_id) on delete cascade
);
create index autoclip_connections_owner on public.autoclip_connections(user_id,provider);
-- Provider tokens/refresh tokens are never stored in this browser-editable table.

create table public.autoclip_channels (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null references auth.users(id) on delete cascade,
 platform text not null,
 handle text not null,
 enabled boolean not null default false,
 settings jsonb not null default '{}'::jsonb,
 created_at timestamptz not null default now()
);
create index autoclip_channels_owner on public.autoclip_channels(user_id);

create table public.autoclip_campaigns (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null references auth.users(id) on delete cascade,
 title text not null,
 url text,
 status text not null default 'saved',
 details jsonb not null default '{}'::jsonb,
 created_at timestamptz not null default now()
);
create index autoclip_campaigns_owner on public.autoclip_campaigns(user_id);

create table public.autoclip_preferences (
 user_id uuid primary key references auth.users(id) on delete cascade,
 settings jsonb not null default '{}'::jsonb,
 updated_at timestamptz not null default now()
);

-- Each browser-exposed table is owner-scoped; no anonymous access and no client editing of billing data.
do $$
declare t text;
begin
 foreach t in array array[
  'autoclip_profiles','autoclip_projects','autoclip_sources','autoclip_podcast_episodes',
  'autoclip_clips','autoclip_exports','autoclip_upload_queue','autoclip_connections',
  'autoclip_channels','autoclip_campaigns','autoclip_preferences'
 ] loop
  execute format('alter table public.%I enable row level security',t);
  execute format('revoke all on public.%I from anon, authenticated',t);
  execute format('grant select, insert, update, delete on public.%I to authenticated',t);
  execute format(
    'create policy %I on public.%I for all to authenticated using (user_id=(select auth.uid())) with check (user_id=(select auth.uid()))',
    t || '_owner',t
  );
 end loop;
end $$;
