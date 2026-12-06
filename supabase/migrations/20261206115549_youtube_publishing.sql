-- YouTube publishing jobs are created and settled by the trusted hosted API.
-- Browser users may READ their queue but never fake a published status.
alter table public.autoclip_upload_queue
  add column privacy text not null default 'private'
    check(privacy in ('private','unlisted','public')),
  add column published_url text,
  add column published_at timestamptz,
  add column last_error text;

alter table public.autoclip_upload_queue
  drop constraint autoclip_upload_queue_status_check;
alter table public.autoclip_upload_queue
  add constraint autoclip_upload_queue_status_check
  check(status in ('draft','scheduled','publishing','published','failed','review'));
create unique index autoclip_pending_export_once
on public.autoclip_upload_queue(user_id,export_id)
where status in ('scheduled','publishing','review') and export_id is not null;
create index autoclip_publish_due on public.autoclip_upload_queue(status,scheduled_at)
where status='scheduled';

revoke all on public.autoclip_upload_queue from authenticated;
grant select on public.autoclip_upload_queue to authenticated;
grant select,insert,update,delete on public.autoclip_upload_queue to autoclip_backend;
create policy upload_queue_backend on public.autoclip_upload_queue
for all to autoclip_backend using(true) with check(true);

-- The publishing worker needs to verify ownership, title and storage source.
grant select on public.autoclip_exports,public.autoclip_projects to autoclip_backend;
create policy exports_backend_read on public.autoclip_exports
for select to autoclip_backend using(true);
create policy projects_backend_read on public.autoclip_projects
for select to autoclip_backend using(true);
