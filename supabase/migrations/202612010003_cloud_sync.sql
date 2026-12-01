-- Continuous cloud sync RPC and owner update policies for learning_* tables.
begin;

do $$
declare
    v_name text;
    v_tables text[] := array['projects','features','decisions','debug_attempts','reviews',
        'concepts','concept_occurrences','daily_reviews','pending_questions','evidence','events'];
begin
    foreach v_name in array v_tables loop
        execute format('grant select, insert, update on public.%I to authenticated', 'learning_' || v_name);
        if not exists (
            select 1 from pg_policies
            where schemaname = 'public' and tablename = 'learning_' || v_name and policyname = 'owner_update'
        ) and not exists (
            select 1 from pg_policies
            where schemaname = 'public' and tablename = 'learning_' || v_name and policyname = 'learning_projects_owner_update'
        ) then
            execute format(
                'create policy owner_update on public.%I for update to authenticated using ((select auth.uid()) = owner_id) with check ((select auth.uid()) = owner_id)',
                'learning_' || v_name
            );
        end if;
    end loop;
end $$;

create or replace function public.learning_sync_snapshot(p_tables jsonb)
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
    v_row jsonb;
    v_record jsonb;
    v_counts jsonb := '{}'::jsonb;
    v_count integer;
    v_set_clause text;
begin
    if v_owner is null then raise exception 'authentication required'; end if;
    if jsonb_typeof(p_tables) is distinct from 'object' then raise exception 'tables must be an object'; end if;
    if exists (select 1 from jsonb_object_keys(p_tables) as t(k) where not (k = any(v_tables))) then
        raise exception 'unsupported table';
    end if;
    foreach v_name in array v_tables loop
        if not (p_tables ? v_name) then continue; end if;
        if jsonb_typeof(p_tables -> v_name) is distinct from 'array' then raise exception 'rows must be arrays'; end if;
        v_count := 0;
        for v_row in select value from jsonb_array_elements(p_tables -> v_name) loop
            if jsonb_typeof(v_row) is distinct from 'object' or v_row ? 'owner_id' then
                raise exception 'invalid row';
            end if;
            v_row := v_row || jsonb_build_object('owner_id', v_owner);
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
            where k not in ('owner_id', 'id');

            if v_set_clause is null then
                execute format(
                    'insert into public.%I select * from jsonb_populate_record(null::public.%I, $1) on conflict (owner_id, id) do nothing',
                    'learning_' || v_name, 'learning_' || v_name
                ) using v_row;
            else
                execute format(
                    'insert into public.%I select * from jsonb_populate_record(null::public.%I, $1) on conflict (owner_id, id) do update set %s',
                    'learning_' || v_name, 'learning_' || v_name, v_set_clause
                ) using v_row;
            end if;
            v_count := v_count + 1;
        end loop;
        v_counts := v_counts || jsonb_build_object(v_name, v_count);
    end loop;
    return v_counts;
end;
$$;

revoke all on function public.learning_sync_snapshot(jsonb) from public, anon;
grant execute on function public.learning_sync_snapshot(jsonb) to authenticated;

commit;
