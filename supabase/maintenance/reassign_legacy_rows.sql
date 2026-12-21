-- Reassign rows left as device_id = 'legacy' by migration 202612010005 to the device that wrote them.
-- NOT a migration: run by hand in the Supabase SQL Editor, once per owner, after applying 0005.
--
-- Assumes every legacy row came from ONE device (the only device that synced before 0005).
-- If several devices synced before 0005 their rows already overwrote each other and cannot be
-- told apart; pick the device that synced most recently.
--
-- If the device has already synced again after 0005, its own row wins and the legacy duplicate
-- is deleted. Everything runs in one transaction: any error rolls the whole thing back.
--
-- 1) Set v_device below. The owner is looked up from public.learning_devices.
--    List devices:  select owner_id, id, name, last_seen_at from public.learning_devices order by last_seen_at desc;
--
-- 2) Preview (optional):
--      select 'features' t, count(*) from public.learning_features where device_id = 'legacy'
--      union all select 'decisions', count(*) from public.learning_decisions where device_id = 'legacy'
--      union all select 'reviews', count(*) from public.learning_reviews where device_id = 'legacy';

begin;

do $$
declare
    v_device text := 'dev-xxxxxxxxxxxxxxxx';   -- <-- device_id (~/.config/learning-mcp/device_id)
    v_owner  uuid;                             -- looked up from learning_devices
    v_name text;
    v_table text;
    v_deleted integer;
    v_moved integer;
begin
    if not exists (select 1 from information_schema.columns where table_schema = 'public'
                   and table_name = 'learning_features' and column_name = 'device_id') then
        raise exception 'apply migration 202612010005_device_scoped_ids.sql first';
    end if;
    if v_device !~ '^[A-Za-z0-9._-]{1,120}$' or v_device = 'legacy' then
        raise exception 'fill in v_device first';
    end if;
    if (select count(*) from public.learning_devices where id = v_device) <> 1 then
        raise exception 'device % is not registered to exactly one owner; sync from it once first', v_device;
    end if;
    select owner_id into v_owner from public.learning_devices where id = v_device;
    raise notice 'owner %, device %', v_owner, v_device;

    -- Features first. Child foreign keys point at (owner_id, device_id, id) and do not cascade,
    -- so copy each legacy feature to the device scope, move the children, then drop the legacy copy.
    insert into public.learning_features
    select (jsonb_populate_record(null::public.learning_features,
                                  to_jsonb(f) || jsonb_build_object('device_id', v_device))).*
    from public.learning_features f
    where f.owner_id = v_owner and f.device_id = 'legacy'
    on conflict (owner_id, device_id, id) do nothing;   -- the device's own synced row wins
    get diagnostics v_moved = row_count;
    raise notice 'features: % copied to %', v_moved, v_device;

    foreach v_name in array array['decisions','debug_attempts','reviews','concept_occurrences',
        'daily_reviews','pending_questions','evidence','events'] loop
        v_table := 'learning_' || v_name;
        execute format(
            'delete from public.%I l where l.owner_id = $1 and l.device_id = ''legacy''
               and exists (select 1 from public.%I d where d.owner_id = $1 and d.device_id = $2 and d.id = l.id)',
            v_table, v_table) using v_owner, v_device;
        get diagnostics v_deleted = row_count;
        execute format('update public.%I set device_id = $2 where owner_id = $1 and device_id = ''legacy''',
                       v_table) using v_owner, v_device;
        get diagnostics v_moved = row_count;
        raise notice '%: % moved, % duplicates dropped', v_name, v_moved, v_deleted;
    end loop;

    delete from public.learning_features where owner_id = v_owner and device_id = 'legacy';
    get diagnostics v_deleted = row_count;
    raise notice 'features: % legacy rows removed', v_deleted;
end $$;

commit;
