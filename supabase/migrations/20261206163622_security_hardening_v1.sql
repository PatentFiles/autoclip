-- Phase 3: non-destructive tenant ownership and media deletion hardening.
-- This migration changes constraints and privileges only; it does NOT delete
-- media or mutate customer, billing, job, or project rows.
-- Original migration history is immutable; use forward-fix migrations for rollback.
-- Tested against a disposable PostgreSQL 17 cluster before deployment.
begin;
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Job IDs are globally unique, but project/job relations must additionally
-- validate matching user_id values. Prevent cross-tenant job associations
-- even when a future service bug supplies a foreign job UUID.
alter table public.autoclip_jobs
  add constraint autoclip_jobs_id_user_id_unique unique (id, user_id);

alter table public.autoclip_project_render_links
  add constraint autoclip_render_link_job_same_owner
  foreign key (job_id, user_id)
  references public.autoclip_jobs(id, user_id)
  on delete cascade not valid;

alter table public.autoclip_thumbnail_jobs
  add constraint autoclip_thumbnail_job_same_owner
  foreign key (job_id, user_id)
  references public.autoclip_jobs(id, user_id)
  on delete cascade not valid;

alter table public.autoclip_project_render_links
  validate constraint autoclip_render_link_job_same_owner;
alter table public.autoclip_thumbnail_jobs
  validate constraint autoclip_thumbnail_job_same_owner;

-- An empty input slot can be removed by its owner. A slot containing media
-- must be removed via the authenticated Python API so its private storage
-- object is cleaned up and processing state checked first.
alter policy podcast_input_owner_delete on public.autoclip_podcast_inputs
  using (user_id = (select auth.uid()) and recording_id is null);

-- The hosted frontend archives projects rather than hard-deleting them.
-- Removing these browser privileges prevents orphaned private media and
-- bypass of media/job cleanup. Existing SELECT and column-scoped UPDATE
-- permissions are preserved; backend RLS/permissions remain unaffected.
revoke delete on
  public.autoclip_projects,
  public.autoclip_project_recordings,
  public.autoclip_sources,
  public.autoclip_clips
from authenticated;

-- Cover vulnerable foreign-key sides on high-growth tables without changing
-- row contents. Their index types match the existing composite references.
create index if not exists autoclip_referral_rewards_recipient_idx
  on autoclip_private.referral_rewards (rewarded_user_id);

create index if not exists autoclip_clips_source_owner_idx
  on public.autoclip_clips (source_id, user_id)
  where source_id is not null;

create index if not exists autoclip_exports_clip_owner_idx
  on public.autoclip_exports (clip_id, user_id)
  where clip_id is not null;

create index if not exists autoclip_podcast_inputs_camera_owner_idx
  on public.autoclip_podcast_inputs (target_camera_id, user_id)
  where target_camera_id is not null;

create index if not exists autoclip_recordings_camera_owner_idx
  on public.autoclip_project_recordings (linked_camera_id, user_id)
  where linked_camera_id is not null;

commit;

-- Rollback policy (not automatically executed): Restore grants only after
-- introducing owner-validated media cleanup endpoints and evaluating user
-- impact. Avoid dropping the composite tenant foreign keys: removing them
-- would reduce account isolation. A compensating migration is preferred.
