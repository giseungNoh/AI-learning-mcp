-- Scope per-device sequence IDs by device so two machines never overwrite each other's rows.
--
-- Local SQLite assigns INTEGER AUTOINCREMENT ids and F-YYYYMMDD-NNN feature ids per machine,
-- so the same id means different records on different devices. These tables now use
-- (owner_id, device_id, id) as their key. projects (repository hash ids) and concepts
-- (canonical name ids) stay shared across devices so they merge into one row.
--
-- Existing rows get device_id = 'legacy'. Reassign them to the device that produced them
-- before that device syncs again, or they will appear twice (once as legacy, once as the device).
begin;

do $$
declare
    v_name text;
    v_table text;
    v_pkey text;
    v_scoped text[] := array['features','decisions','debug_attempts','reviews','concept_occurrences',
        'daily_reviews','pending_questions','evidence','events'];
    v_fk record;
begin
    -- Foreign keys into learning_features(owner_id, id) block dropping its primary key.
    -- They are recreated below against (owner_id, device_id, id): a child row always comes
    -- from the same device as the feature it points to.
    for v_fk in
        select conrelid::regclass as tbl, conname from pg_constraint
        where contype = 'f' and confrelid = 'public.learning_features'::regclass
    loop
        execute format('alter table %s drop constraint %I', v_fk.tbl, v_fk.conname);
    end loop;

    foreach v_name in array v_scoped loop
        v_table := 'learning_' || v_name;
        execute format('alter table public.%I add column if not exists device_id text not null default %L',
                       v_table, 'legacy');
        select conname into v_pkey from pg_constraint
        where conrelid = format('public.%I', v_table)::regclass and contype = 'p';
        if v_pkey is not null then
            execute format('alter table public.%I drop constraint %I', v_table, v_pkey);
        end if;
        execute format('alter table public.%I add constraint %I primary key (owner_id, device_id, id)',
                       v_table, v_table || '_pkey');
    end loop;

    foreach v_name in array array['decisions','debug_attempts','reviews','pending_questions','evidence','events'] loop
        execute format(
            'alter table public.%I add constraint %I foreign key (owner_id, device_id, feature_id) '
            'references public.learning_features(owner_id, device_id, id)',
            'learning_' || v_name, 'learning_' || v_name || '_feature_fkey');
    end loop;
end $$;

create index if not exists learning_decisions_device_feature on public.learning_decisions(owner_id, device_id, feature_id);
create index if not exists learning_debug_attempts_device_feature on public.learning_debug_attempts(owner_id, device_id, feature_id);
create index if not exists learning_reviews_device_feature on public.learning_reviews(owner_id, device_id, feature_id);
create index if not exists learning_evidence_device_feature on public.learning_evidence(owner_id, device_id, feature_id, kind);
create index if not exists learning_events_device_feature on public.learning_events(owner_id, device_id, feature_id);
create index if not exists learning_concept_occurrences_device_feature on public.learning_concept_occurrences(owner_id, device_id, feature_id);

-- Local reviews gained study_meta_json; without it every sync was rejected as an unknown column.
alter table public.learning_reviews add column if not exists study_meta_json jsonb not null default '{}'::jsonb;

-- Old single-argument RPCs used on conflict (owner_id, id), which no longer exists. Drop them so
-- outdated clients fail loudly instead of writing into the wrong device scope.
drop function if exists public.learning_sync_snapshot(jsonb);
drop function if exists public.learning_import_snapshot(jsonb);

create function public.learning_sync_snapshot(p_tables jsonb, p_device_id text)
returns jsonb
language plpgsql
security invoker
set search_path = ''
as $$
declare
    v_owner uuid := auth.uid();
    v_name text;
    v_tables text[] := array['projects','features','decisions','debug_attempts','reviews',
        'concepts','concept_occurrences','daily_reviews','pending_questions','evidence','events'];
    v_scoped text[] := array['features','decisions','debug_attempts','reviews','concept_occurrences',
        'daily_reviews','pending_questions','evidence','events'];
    v_is_scoped boolean;
    v_conflict text;
    v_row jsonb;
    v_record jsonb;
    v_counts jsonb := '{}'::jsonb;
    v_count integer;
    v_set_clause text;
begin
    if v_owner is null then raise exception 'authentication required'; end if;
    if p_device_id is null or p_device_id !~ '^[A-Za-z0-9._-]{1,120}$' or p_device_id = 'legacy' then
        raise exception 'invalid device id';
    end if;
    if jsonb_typeof(p_tables) is distinct from 'object' then raise exception 'tables must be an object'; end if;
    if exists (select 1 from jsonb_object_keys(p_tables) as t(k) where not (k = any(v_tables))) then
        raise exception 'unsupported table';
    end if;
    foreach v_name in array v_tables loop
        if not (p_tables ? v_name) then continue; end if;
        if jsonb_typeof(p_tables -> v_name) is distinct from 'array' then raise exception 'rows must be arrays'; end if;
        v_is_scoped := v_name = any(v_scoped);
        v_conflict := case when v_is_scoped then 'owner_id, device_id, id' else 'owner_id, id' end;
        v_count := 0;
        for v_row in select value from jsonb_array_elements(p_tables -> v_name) loop
            if jsonb_typeof(v_row) is distinct from 'object' or v_row ? 'owner_id' or v_row ? 'device_id' then
                raise exception 'invalid row';
            end if;
            v_row := v_row || jsonb_build_object('owner_id', v_owner);
            if v_is_scoped then
                v_row := v_row || jsonb_build_object('device_id', p_device_id);
            end if;
            execute format('select to_jsonb(r) from jsonb_populate_record(null::public.%I, $1) r', 'learning_' || v_name)
                into v_record using v_row;
            if exists (select 1 from jsonb_object_keys(v_row) as t(k) where not (v_record ? k)) then
                raise exception 'unknown column in table %', v_name;
            end if;
            select string_agg(
                case
                    when v_name = 'projects' and k in ('git_remote', 'repository_key') then
                        format('%I = coalesce(excluded.%I, public.learning_projects.%I)', k, k, k)
                    else
                        format('%I = excluded.%I', k, k)
                end,
                ', '
            )
            into v_set_clause
            from jsonb_object_keys(v_row) as t(k)
            where k not in ('owner_id', 'device_id', 'id');

            if v_set_clause is null then
                execute format(
                    'insert into public.%I select * from jsonb_populate_record(null::public.%I, $1) on conflict (%s) do nothing',
                    'learning_' || v_name, 'learning_' || v_name, v_conflict
                ) using v_row;
            else
                execute format(
                    'insert into public.%I select * from jsonb_populate_record(null::public.%I, $1) on conflict (%s) do update set %s',
                    'learning_' || v_name, 'learning_' || v_name, v_conflict, v_set_clause
                ) using v_row;
            end if;
            v_count := v_count + 1;
        end loop;
        v_counts := v_counts || jsonb_build_object(v_name, v_count);
    end loop;
    return v_counts;
end;
$$;

-- Import is an immutable, atomic migration snapshot, not a live sync protocol.
-- A retry is safe only when existing records match exactly; conflicts roll back all writes.
create function public.learning_import_snapshot(p_tables jsonb, p_device_id text)
returns jsonb
language plpgsql
security invoker
set search_path = ''
as $$
declare
    v_owner uuid := auth.uid();
    v_name text;
    v_tables text[] := array['projects','features','decisions','debug_attempts','reviews',
        'concepts','concept_occurrences','daily_reviews','pending_questions','evidence','events'];
    v_scoped text[] := array['features','decisions','debug_attempts','reviews','concept_occurrences',
        'daily_reviews','pending_questions','evidence','events'];
    v_is_scoped boolean;
    v_row jsonb;
    v_existing jsonb;
    v_record jsonb;
    v_counts jsonb := '{}'::jsonb;
    v_count integer;
begin
    if v_owner is null then raise exception 'authentication required'; end if;
    if p_device_id is null or p_device_id !~ '^[A-Za-z0-9._-]{1,120}$' or p_device_id = 'legacy' then
        raise exception 'invalid device id';
    end if;
    if jsonb_typeof(p_tables) is distinct from 'object' then raise exception 'tables must be an object'; end if;
    if exists (select 1 from jsonb_object_keys(p_tables) as t(k) where not (k = any(v_tables))) then
        raise exception 'unsupported table';
    end if;
    foreach v_name in array v_tables loop
        if not (p_tables ? v_name) then continue; end if;
        if jsonb_typeof(p_tables -> v_name) is distinct from 'array' then raise exception 'rows must be arrays'; end if;
        v_is_scoped := v_name = any(v_scoped);
        v_count := 0;
        for v_row in select value from jsonb_array_elements(p_tables -> v_name) loop
            if jsonb_typeof(v_row) is distinct from 'object' or v_row ? 'owner_id' or v_row ? 'device_id' then
                raise exception 'invalid row';
            end if;
            v_row := v_row || jsonb_build_object('owner_id', v_owner);
            if v_is_scoped then
                v_row := v_row || jsonb_build_object('device_id', p_device_id);
            end if;
            execute format('select to_jsonb(r) from jsonb_populate_record(null::public.%I, $1) r', 'learning_' || v_name)
                into v_record using v_row;
            if exists (select 1 from jsonb_object_keys(v_row) as t(k) where not (v_record ? k)) then
                raise exception 'unknown column in table %', v_name;
            end if;
            if v_is_scoped then
                execute format('insert into public.%I select * from jsonb_populate_record(null::public.%I, $1) on conflict (owner_id, device_id, id) do nothing',
                    'learning_' || v_name, 'learning_' || v_name) using v_row;
                execute format('select to_jsonb(t) from public.%I t where owner_id=$1 and device_id=$2 and id::text=$3', 'learning_' || v_name)
                    into v_existing using v_owner, p_device_id, v_row ->> 'id';
            else
                execute format('insert into public.%I select * from jsonb_populate_record(null::public.%I, $1) on conflict (owner_id, id) do nothing',
                    'learning_' || v_name, 'learning_' || v_name) using v_row;
                execute format('select to_jsonb(t) from public.%I t where owner_id=$1 and id::text=$2', 'learning_' || v_name)
                    into v_existing using v_owner, v_row ->> 'id';
            end if;
            if v_existing is distinct from v_record then
                raise exception 'migration conflict in table %; existing record was preserved', v_name;
            end if;
            v_count := v_count + 1;
        end loop;
        v_counts := v_counts || jsonb_build_object(v_name, v_count);
    end loop;
    return v_counts;
end;
$$;

revoke all on function public.learning_sync_snapshot(jsonb, text) from public, anon;
grant execute on function public.learning_sync_snapshot(jsonb, text) to authenticated;
revoke all on function public.learning_import_snapshot(jsonb, text) from public, anon;
grant execute on function public.learning_import_snapshot(jsonb, text) to authenticated;

commit;
