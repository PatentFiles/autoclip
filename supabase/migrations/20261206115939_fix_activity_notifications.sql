-- Avoid accessing project-only "title" fields on job or upload row types.
create or replace function autoclip_private.notify_activity()
returns trigger language plpgsql security definer set search_path=''
as $$
declare
  kind_name text;
  heading text;
  target text;
  summary text;
begin
  if TG_OP='UPDATE' and new.status is not distinct from old.status then return new; end if;
  if TG_TABLE_NAME='autoclip_projects' then
    kind_name:='project'; heading:='Project '||new.status; target:='/projects';
    summary:=left(new.title,180);
  elsif TG_TABLE_NAME='autoclip_upload_queue' then
    kind_name:='upload'; heading:='Upload '||new.status; target:='/upload';
    summary:='Your publishing queue was updated.';
  else
    kind_name:='job'; heading:='Render '||new.status; target:='/projects';
    summary:='Your processing job was updated.';
  end if;
  insert into public.autoclip_notifications(user_id,kind,title,body,href)
  values(new.user_id,kind_name,heading,summary,target);
  return new;
end;
$$;
revoke all on function autoclip_private.notify_activity() from public,anon,authenticated;
