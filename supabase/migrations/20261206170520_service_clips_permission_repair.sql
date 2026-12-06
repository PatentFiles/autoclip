-- Phase 4: service-only rights to read owned source metadata and store
-- actual rendered clips. The previous browser/tenant RLS rules stay intact.
-- PostgreSQL RLS is enabled on both tables. No data is modified or removed.
--
-- The backend already checks authenticated owner UUIDs when constructing
-- signed work packets and rendering projects; this role is never exposed to
-- the browser. Grant only the operations needed by hosted clipping.
begin;
set local lock_timeout = '5s';
set local statement_timeout = '30s';

grant select on table public.autoclip_sources to autoclip_backend;
create policy autoclip_sources_backend_read
    on public.autoclip_sources for select to autoclip_backend using (true);

grant select, insert on table public.autoclip_clips to autoclip_backend;
create policy autoclip_clips_backend_read
    on public.autoclip_clips for select to autoclip_backend using (true);
create policy autoclip_clips_backend_insert
    on public.autoclip_clips for insert to autoclip_backend with check (true);

commit;

-- This is an access-grant-only additive migration. A later compensating
-- migration can revoke only these two grants and policies after alternate
-- service access has been deployed, without touching any customer rows.
