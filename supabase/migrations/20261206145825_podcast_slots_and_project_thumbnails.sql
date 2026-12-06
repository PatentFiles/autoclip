-- Flexible pre-upload camera/microphone slots, and optional per-project covers.
-- All editable slots are owner-scoped; media metadata and cover paths stay server-only.
alter table public.autoclip_project_recordings
  add column audio_count smallint not null default 0 check(audio_count between 0 and 32);

create table public.autoclip_podcast_inputs (
 id uuid primary key default gen_random_uuid(),
 user_id uuid not null references auth.users(id) on delete cascade,
 project_id uuid not null,
 kind text not null check(kind in ('camera','microphone')),
 label text not null check(length(trim(label)) between 1 and 100),
 position integer not null default 0 check(position between 0 and 100000),
 recording_id uuid unique,
 target_camera_id uuid,
 mix_role text not null default 'off' check(mix_role in ('off','shared','linked','voice')),
 created_at timestamptz not null default now(),
 foreign key(project_id,user_id) references public.autoclip_projects(id,user_id) on delete cascade,
 foreign key(recording_id,user_id) references public.autoclip_project_recordings(id,user_id) on delete set null (recording_id),
 unique(id,user_id)
);
alter table public.autoclip_podcast_inputs
 add constraint autoclip_input_camera_fk
 foreign key(target_camera_id,user_id) references public.autoclip_podcast_inputs(id,user_id)
 on delete set null (target_camera_id);
create index autoclip_podcast_input_project
  on public.autoclip_podcast_inputs(user_id,project_id,position,created_at);
alter table public.autoclip_podcast_inputs enable row level security;
revoke all on public.autoclip_podcast_inputs from public,anon,authenticated;
grant select,insert(user_id,project_id,kind,label,position,mix_role,target_camera_id),
 update(label,position,mix_role,target_camera_id),delete
  on public.autoclip_podcast_inputs to authenticated;
create policy podcast_input_owner_select on public.autoclip_podcast_inputs
 for select to authenticated using(user_id=(select auth.uid()));
create policy podcast_input_owner_insert on public.autoclip_podcast_inputs
 for insert to authenticated with check(user_id=(select auth.uid()));
create policy podcast_input_owner_update on public.autoclip_podcast_inputs
 for update to authenticated using(user_id=(select auth.uid()))
 with check(user_id=(select auth.uid()));
create policy podcast_input_owner_delete on public.autoclip_podcast_inputs
 for delete to authenticated using(user_id=(select auth.uid()));
grant select,insert,update,delete on public.autoclip_podcast_inputs to autoclip_backend;
create policy podcast_input_backend on public.autoclip_podcast_inputs
 for all to autoclip_backend using(true) with check(true);

-- Reject cross-project microphone assignments and wrong media types
-- even if somebody calls the Supabase REST API directly.
create function autoclip_private.validate_podcast_input()
returns trigger language plpgsql security definer set search_path=''
as $$
declare
  linked_project uuid;
  linked_kind text;
  linked_media text;
  count_slots integer;
begin
 if TG_OP='INSERT' then
   perform 1 from public.autoclip_accounts where user_id=new.user_id for update;
   select count(*) into count_slots from public.autoclip_podcast_inputs
     where user_id=new.user_id and project_id=new.project_id;
   if count_slots>=64 then
     raise exception 'An episode supports at most 64 recording inputs' using errcode='23514';
   end if;
 end if;
 if new.target_camera_id is not null then
   select project_id,kind into linked_project,linked_kind
     from public.autoclip_podcast_inputs
     where id=new.target_camera_id and user_id=new.user_id;
   if linked_project is distinct from new.project_id or linked_kind is distinct from 'camera'
     then raise exception 'The linked camera must be in the same episode'
       using errcode='23514'; end if;
 end if;
 if new.recording_id is not null then
   select project_id,media_type into linked_project,linked_media
     from public.autoclip_project_recordings
     where id=new.recording_id and user_id=new.user_id;
   if linked_project is distinct from new.project_id then
     raise exception 'Recording belongs to another episode' using errcode='23514';
   end if;
   if ((new.kind='camera' and linked_media<>'video')
       or (new.kind='microphone' and linked_media<>'audio')) then
     raise exception 'Camera slots need video and microphone slots need audio'
       using errcode='23514';
   end if;
 end if;
 return new;
end;
$$;
revoke all on function autoclip_private.validate_podcast_input() from public,anon,authenticated;
create trigger autoclip_validate_podcast_input before insert or update
 on public.autoclip_podcast_inputs for each row
 execute function autoclip_private.validate_podcast_input();

-- A thumbnail is optional and associated with its containing project,
-- never an independent project type or a public file.
create table public.autoclip_project_thumbnails (
 project_id uuid primary key,
 user_id uuid not null references auth.users(id) on delete cascade,
 storage_path text not null,
 mime_type text not null check(mime_type in ('image/png','image/jpeg','image/webp')),
 size_bytes bigint not null check(size_bytes between 1 and 2097152),
 origin text not null check(origin in ('uploaded','frame','generated')),
 updated_at timestamptz not null default now(),
 foreign key(project_id,user_id) references public.autoclip_projects(id,user_id) on delete cascade
);
create index autoclip_project_thumbnails_owner
 on public.autoclip_project_thumbnails(user_id,updated_at desc);
alter table public.autoclip_project_thumbnails enable row level security;
revoke all on public.autoclip_project_thumbnails from public,anon,authenticated;
grant select on public.autoclip_project_thumbnails to authenticated;
create policy project_thumbnail_owner_read on public.autoclip_project_thumbnails
 for select to authenticated using(user_id=(select auth.uid()));
grant select,insert,update,delete on public.autoclip_project_thumbnails to autoclip_backend;
create policy project_thumbnail_backend on public.autoclip_project_thumbnails
 for all to autoclip_backend using(true) with check(true);

alter table public.autoclip_upload_queue
 add column thumbnail_path text,
 add column thumbnail_status text not null default 'not_requested'
 check(thumbnail_status in ('not_requested','pending','applied','failed','skipped'));

-- Generated covers only become project covers after the server receives and
-- validates a completed, paid image result. Browser users cannot write links.
create table public.autoclip_thumbnail_jobs (
 job_id uuid primary key references public.autoclip_jobs(id) on delete cascade,
 project_id uuid not null,
 user_id uuid not null references auth.users(id) on delete cascade,
 created_at timestamptz not null default now(),
 foreign key(project_id,user_id) references public.autoclip_projects(id,user_id) on delete cascade
);
create index autoclip_thumbnail_jobs_owner on public.autoclip_thumbnail_jobs(user_id,project_id);
alter table public.autoclip_thumbnail_jobs enable row level security;
revoke all on public.autoclip_thumbnail_jobs from public,anon,authenticated;
grant select on public.autoclip_thumbnail_jobs to authenticated;
create policy autoclip_thumbnail_jobs_owner on public.autoclip_thumbnail_jobs
for select to authenticated using(user_id=(select auth.uid()));
grant select,insert,update,delete on public.autoclip_thumbnail_jobs to autoclip_backend;
create policy autoclip_thumbnail_jobs_backend on public.autoclip_thumbnail_jobs
for all to autoclip_backend using(true) with check(true);
