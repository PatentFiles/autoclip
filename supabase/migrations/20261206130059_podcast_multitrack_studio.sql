-- Shared media studio: 64-track podcast inputs, profile-owned production media,
-- versioned edit decisions, and job links. All media stays in private Storage.
alter table autoclip_private.production_assets
  add column if not exists profile_id uuid,
  add constraint autoclip_production_asset_profile_owner
  foreign key (profile_id,user_id) references public.autoclip_profiles(id,user_id)
  on delete set null (profile_id);
create index if not exists autoclip_production_profile
  on autoclip_private.production_assets(user_id,profile_id,kind);

create table public.autoclip_project_recordings (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null references auth.users(id) on delete cascade,
 project_id uuid not null,
 name text not null check(length(trim(name)) between 1 and 250),
 storage_path text not null unique,
 media_type text not null check(media_type in ('audio','video')),
 size_bytes bigint not null check(size_bytes>0 and size_bytes<=1073741824),
 duration_seconds numeric(12,3) not null check(duration_seconds>0 and duration_seconds<=21600),
 width integer not null default 0 check(width between 0 and 8192),
 height integer not null default 0 check(height between 0 and 8192),
 audio_stream integer not null default 0 check(audio_stream between 0 and 31),
 role text not null default 'shared' check(role in ('off','shared','linked')),
 linked_camera_id uuid,
 offset_seconds numeric(12,3) check(offset_seconds between -21600 and 21600),
 source_status text not null default 'uploaded' check(source_status in ('uploaded','failed')),
 waveform jsonb not null default '[]'::jsonb,
 created_at timestamptz not null default now(),
 foreign key(project_id,user_id) references public.autoclip_projects(id,user_id) on delete cascade,
 unique(id,user_id)
);
alter table public.autoclip_project_recordings
  add constraint autoclip_recording_camera_fk
  foreign key(linked_camera_id,user_id) references public.autoclip_project_recordings(id,user_id)
  on delete set null (linked_camera_id);
create index autoclip_recordings_project
  on public.autoclip_project_recordings(user_id,project_id,created_at);
alter table public.autoclip_project_recordings enable row level security;
revoke all on public.autoclip_project_recordings from public,anon,authenticated;
grant select, update(role,linked_camera_id,offset_seconds,audio_stream),delete
  on public.autoclip_project_recordings to authenticated;
create policy recording_owner_read on public.autoclip_project_recordings
  for select to authenticated using(user_id=(select auth.uid()));
create policy recording_owner_update on public.autoclip_project_recordings
  for update to authenticated using(user_id=(select auth.uid()))
  with check(user_id=(select auth.uid()));
create policy recording_owner_delete on public.autoclip_project_recordings
  for delete to authenticated using(user_id=(select auth.uid()));
grant select,insert,update,delete on public.autoclip_project_recordings to autoclip_backend;
create policy recording_backend on public.autoclip_project_recordings
  for all to autoclip_backend using(true) with check(true);

-- Edits are Pro-only even when clients call Supabase REST directly.
create table public.autoclip_project_timelines (
  project_id uuid primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  document jsonb not null default '{"version":1,"tracks":[],"captions":[]}'::jsonb
    check(jsonb_typeof(document)='object' and pg_column_size(document)<1048576),
  revision integer not null default 1 check(revision>=1),
  updated_at timestamptz not null default now(),
  foreign key(project_id,user_id) references public.autoclip_projects(id,user_id) on delete cascade
);
create index autoclip_timelines_owner on public.autoclip_project_timelines(user_id);
alter table public.autoclip_project_timelines enable row level security;
revoke all on public.autoclip_project_timelines from public,anon,authenticated;
grant select,insert(user_id,project_id,document,revision),
update(document,revision,updated_at) on public.autoclip_project_timelines to authenticated;
create policy timeline_pro_read on public.autoclip_project_timelines
for select to authenticated using(
 user_id=(select auth.uid()) and exists (
  select 1 from public.autoclip_accounts a where a.user_id=(select auth.uid())
  and a.tier in ('pro','business','enterprise_launch',
    'enterprise_agency','enterprise_network')
  and a.paid_until>now()
 ));
create policy timeline_pro_insert on public.autoclip_project_timelines
for insert to authenticated with check(
 user_id=(select auth.uid()) and exists (
  select 1 from public.autoclip_accounts a where a.user_id=(select auth.uid())
  and a.tier in ('pro','business','enterprise_launch',
    'enterprise_agency','enterprise_network')
  and a.paid_until>now()
 ));
create policy timeline_pro_update on public.autoclip_project_timelines
for update to authenticated using(
 user_id=(select auth.uid()) and exists (
  select 1 from public.autoclip_accounts a where a.user_id=(select auth.uid())
  and a.tier in ('pro','business','enterprise_launch',
    'enterprise_agency','enterprise_network')
  and a.paid_until>now()
 )) with check(
 user_id=(select auth.uid()) and exists (
  select 1 from public.autoclip_accounts a where a.user_id=(select auth.uid())
  and a.tier in ('pro','business','enterprise_launch',
    'enterprise_agency','enterprise_network')
  and a.paid_until>now()
 ));
grant select,insert,update,delete on public.autoclip_project_timelines to autoclip_backend;
create policy timeline_backend on public.autoclip_project_timelines
  for all to autoclip_backend using(true) with check(true);

create table public.autoclip_project_render_links (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  project_id uuid not null,
  job_id uuid not null unique references public.autoclip_jobs(id) on delete cascade,
  created_at timestamptz not null default now(),
  foreign key(project_id,user_id) references public.autoclip_projects(id,user_id) on delete cascade
);
create index autoclip_project_render_links_owner on
  public.autoclip_project_render_links(user_id,project_id,created_at desc);
alter table public.autoclip_project_render_links enable row level security;
revoke all on public.autoclip_project_render_links from public,anon,authenticated;
grant select on public.autoclip_project_render_links to authenticated;
create policy render_link_owner on public.autoclip_project_render_links
  for select to authenticated using(user_id=(select auth.uid()));
grant select,insert,update,delete on public.autoclip_project_render_links to autoclip_backend;
create policy render_link_backend on public.autoclip_project_render_links
  for all to autoclip_backend using(true) with check(true);

-- Backend can complete the linked web editor projects and source exports.
grant select,update on public.autoclip_projects to autoclip_backend;
create policy project_backend_update on public.autoclip_projects
  for update to autoclip_backend using(true) with check(true);
grant select,insert,update,delete on public.autoclip_podcast_episodes to autoclip_backend;
create policy episode_backend on public.autoclip_podcast_episodes
  for all to autoclip_backend using(true) with check(true);
grant select,insert,update,delete on public.autoclip_exports to autoclip_backend;
create policy export_backend_write on public.autoclip_exports
  for all to autoclip_backend using(true) with check(true);

-- Protect project processing status and generated exports from browser writes.
revoke all on public.autoclip_projects from authenticated;
grant select,insert(user_id,profile_id,kind,title,status,settings,archived),
update(title,settings,archived),delete on public.autoclip_projects to authenticated;
create policy project_draft_only on public.autoclip_projects as restrictive
  for insert to authenticated with check(status='draft');
revoke all on public.autoclip_podcast_episodes from authenticated;
grant select,insert(user_id,project_id,title,settings,status),
update(title,settings) on public.autoclip_podcast_episodes to authenticated;
create policy episode_draft_only on public.autoclip_podcast_episodes as restrictive
  for insert to authenticated with check(status='draft');
revoke all on public.autoclip_exports from authenticated;
grant select on public.autoclip_exports to authenticated;
