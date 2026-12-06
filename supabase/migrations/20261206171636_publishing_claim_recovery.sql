-- Track when the scheduler claimed an upload. A killed uploader may have
-- already created the YouTube video, so stale work MUST enter manual review,
-- never an automatic retry. Non-destructive: no existing rows are updated.
begin;
set local lock_timeout = '5s';
set local statement_timeout = '30s';

alter table public.autoclip_upload_queue
  add column claimed_at timestamptz;

create index autoclip_publishing_stale_claims
  on public.autoclip_upload_queue(claimed_at)
  where status='publishing' and claimed_at is not null;

commit;

-- Do not remove this timestamp during recovery. Keep it for auditing
-- duplicate-upload prevention and manual YouTube Studio reconciliation.
