-- Run only in a disposable PostgreSQL database, never in a real Supabase project.
\set ON_ERROR_STOP on
create role anon nologin;
create role authenticated nologin;
create schema auth;
create table auth.users(id uuid primary key);
create function auth.uid() returns uuid language sql stable as
$$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
grant usage on schema auth to authenticated;
grant execute on function auth.uid() to authenticated;
insert into auth.users values ('00000000-0000-0000-0000-000000000001'), ('00000000-0000-0000-0000-000000000002');
\i /tmp/learning-cloud.sql
set role authenticated;
set request.jwt.claim.sub = '00000000-0000-0000-0000-000000000001';
select public.learning_import_snapshot('{"projects":[{"id":"P-one","name":"Sample","repository_key":"repo:one","git_remote":null,"created_at":"2026-12-01","updated_at":"2026-12-01"}]}');
-- Identical retry succeeds.
select public.learning_import_snapshot('{"projects":[{"id":"P-one","name":"Sample","repository_key":"repo:one","git_remote":null,"created_at":"2026-12-01","updated_at":"2026-12-01"}]}');
do $$
begin
    begin
        perform public.learning_import_snapshot('{"projects":[{"id":"P-new","name":"New","created_at":"2026-12-01","updated_at":"2026-12-01"},{"id":"P-one","name":"Conflict","created_at":"2026-12-01","updated_at":"2026-12-01"}]}');
        raise exception sqlstate 'ZX001' using message = 'conflict was not rejected';
    exception when raise_exception then null;
    end;
    if exists(select 1 from public.learning_projects where id='P-new') then
        raise exception 'partial import was not rolled back';
    end if;
    begin
        insert into public.learning_projects(owner_id,id,name,created_at,updated_at)
        values ('00000000-0000-0000-0000-000000000002','P-forged','Forged',now(),now());
        raise exception 'forged owner was accepted';
    exception when insufficient_privilege then null;
    end;
    begin
        perform public.learning_import_snapshot('{"projects":[{"owner_id":"00000000-0000-0000-0000-000000000002"}]}');
        raise exception sqlstate 'ZX001' using message = 'RPC owner override was accepted';
    exception when raise_exception then null;
    end;
    begin
        perform public.learning_import_snapshot('{"projects":[{"id":"P-unknown","unknown":"lost"}]}');
        raise exception sqlstate 'ZX001' using message = 'unknown column was accepted';
    exception when raise_exception then null;
    end;
end $$;
set request.jwt.claim.sub = '00000000-0000-0000-0000-000000000002';
do $$ begin
    if exists(select 1 from public.learning_projects) then raise exception 'cross-user read'; end if;
end $$;
-- Same legacy ID is valid for a different owner.
select public.learning_import_snapshot('{"projects":[{"id":"P-one","name":"Second user","created_at":"2026-12-01","updated_at":"2026-12-01"}]}');
-- Cross-owner foreign keys cannot point to a project owned only by user 1.
set request.jwt.claim.sub = '00000000-0000-0000-0000-000000000001';
select public.learning_import_snapshot('{"projects":[{"id":"P-private","name":"Private","created_at":"2026-12-01","updated_at":"2026-12-01"}]}');
set request.jwt.claim.sub = '00000000-0000-0000-0000-000000000002';
do $$ begin
    begin
        insert into public.learning_daily_reviews(id,project_id,review_date,result_json,created_at)
        values (1,'P-private','2026-12-01','{}',now());
        raise exception 'cross-owner reference was accepted';
    exception when foreign_key_violation then null;
    end;
end $$;
reset role;
set role anon;
do $$ begin
    begin
        perform * from public.learning_projects;
        raise exception 'anonymous read was accepted';
    exception when insufficient_privilege then null;
    end;
    begin
        perform public.learning_import_snapshot('{}');
        raise exception 'anonymous import was accepted';
    exception when insufficient_privilege then null;
    end;
end $$;
reset role;
select 'cloud isolation and atomic migration: PASS' as result;
