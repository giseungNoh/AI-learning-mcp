-- Initial cloud schema. Apply once through Supabase migrations.
-- Legacy IDs are scoped to the authenticated owner; local runtime state is not imported.
begin;

create table public.learning_projects (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    id text not null,
    name text not null,
    repository_key text,
    git_remote text,
    created_at timestamptz not null,
    updated_at timestamptz not null,
    primary key (owner_id, id)
);

create table public.learning_features (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    id text not null,
    project_name text not null,
    project_slug text not null,
    project_root text not null,
    title text not null,
    goal text not null,
    success_conditions_json jsonb not null,
    user_owned_scope_json jsonb not null,
    ai_allowed_scope_json jsonb not null,
    status text not null default 'active',
    baseline_commit text,
    branch text,
    started_at timestamptz not null,
    finished_at timestamptz,
    project_id text,
    end_commit text,
    snapshot_at timestamptz,
    review_state text not null default 'unreviewed',
    primary key (owner_id, id)
);

create table public.learning_decisions (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    id bigint not null,
    feature_id text not null,
    question text not null,
    chosen_option text not null,
    reason text not null,
    alternatives_json jsonb not null,
    decided_by text not null,
    created_at timestamptz not null,
    primary key (owner_id, id)
);

create table public.learning_debug_attempts (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    id bigint not null,
    feature_id text not null,
    symptom text not null,
    hypotheses_json jsonb not null,
    verification text not null,
    outcome text not null,
    status text not null,
    created_at timestamptz not null,
    primary key (owner_id, id)
);

create table public.learning_reviews (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    id bigint not null,
    feature_id text not null,
    summary text not null,
    code_flow text not null,
    ownership_json jsonb not null,
    alternatives_json jsonb not null,
    weaknesses_json jsonb not null,
    next_topics_json jsonb not null,
    verified bigint not null default 0,
    obsidian_path text,
    official_sources_json jsonb not null default '[]'::jsonb,
    created_at timestamptz not null,
    verification_ref text,
    primary key (owner_id, id)
);

create table public.learning_concepts (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    id text not null,
    canonical_name text not null,
    concept_type text not null,
    category text,
    parent_concept_id text,
    obsidian_path text,
    status text not null default 'discovered',
    first_seen_at timestamptz not null,
    last_seen_at timestamptz not null,
    primary key (owner_id, id)
);

create table public.learning_concept_occurrences (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    id bigint not null,
    concept_id text not null,
    project_id text not null,
    feature_id text,
    evidence_ref text,
    role text not null,
    created_at timestamptz not null,
    primary key (owner_id, id)
);

create table public.learning_daily_reviews (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    id bigint not null,
    project_id text not null,
    review_date text not null,
    result_json jsonb not null,
    obsidian_path text,
    created_at timestamptz not null,
    primary key (owner_id, id)
);

create table public.learning_pending_questions (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    id bigint not null,
    project_id text not null,
    feature_id text,
    question text not null,
    reason text not null,
    importance bigint not null,
    concept_id text,
    status text not null default 'pending',
    answer text,
    created_at timestamptz not null,
    answered_at timestamptz,
    primary key (owner_id, id)
);

create table public.learning_evidence (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    id bigint not null,
    feature_id text not null,
    kind text not null,
    summary text not null,
    content text not null,
    source_ref text,
    created_at timestamptz not null,
    primary key (owner_id, id)
);

create table public.learning_events (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    id bigint not null,
    project_id text not null,
    feature_id text,
    event_type text not null,
    source text not null,
    payload_json jsonb not null,
    fingerprint text,
    created_at timestamptz not null,
    primary key (owner_id, id)
);

alter table public.learning_projects enable row level security;
revoke all on public.learning_projects from anon, public;
revoke all on public.learning_projects from authenticated;
grant select, insert on public.learning_projects to authenticated;
create policy owner_read on public.learning_projects for select to authenticated using ((select auth.uid()) = owner_id);
create policy owner_insert on public.learning_projects for insert to authenticated with check ((select auth.uid()) = owner_id);

alter table public.learning_features add foreign key (owner_id, project_id) references public.learning_projects(owner_id, id);

alter table public.learning_features enable row level security;
revoke all on public.learning_features from anon, public;
revoke all on public.learning_features from authenticated;
grant select, insert on public.learning_features to authenticated;
create policy owner_read on public.learning_features for select to authenticated using ((select auth.uid()) = owner_id);
create policy owner_insert on public.learning_features for insert to authenticated with check ((select auth.uid()) = owner_id);

alter table public.learning_decisions add foreign key (owner_id, feature_id) references public.learning_features(owner_id, id);

alter table public.learning_decisions enable row level security;
revoke all on public.learning_decisions from anon, public;
revoke all on public.learning_decisions from authenticated;
grant select, insert on public.learning_decisions to authenticated;
create policy owner_read on public.learning_decisions for select to authenticated using ((select auth.uid()) = owner_id);
create policy owner_insert on public.learning_decisions for insert to authenticated with check ((select auth.uid()) = owner_id);

alter table public.learning_debug_attempts add foreign key (owner_id, feature_id) references public.learning_features(owner_id, id);

alter table public.learning_debug_attempts enable row level security;
revoke all on public.learning_debug_attempts from anon, public;
revoke all on public.learning_debug_attempts from authenticated;
grant select, insert on public.learning_debug_attempts to authenticated;
create policy owner_read on public.learning_debug_attempts for select to authenticated using ((select auth.uid()) = owner_id);
create policy owner_insert on public.learning_debug_attempts for insert to authenticated with check ((select auth.uid()) = owner_id);

alter table public.learning_reviews add foreign key (owner_id, feature_id) references public.learning_features(owner_id, id);

alter table public.learning_reviews enable row level security;
revoke all on public.learning_reviews from anon, public;
revoke all on public.learning_reviews from authenticated;
grant select, insert on public.learning_reviews to authenticated;
create policy owner_read on public.learning_reviews for select to authenticated using ((select auth.uid()) = owner_id);
create policy owner_insert on public.learning_reviews for insert to authenticated with check ((select auth.uid()) = owner_id);

alter table public.learning_concepts enable row level security;
revoke all on public.learning_concepts from anon, public;
revoke all on public.learning_concepts from authenticated;
grant select, insert on public.learning_concepts to authenticated;
create policy owner_read on public.learning_concepts for select to authenticated using ((select auth.uid()) = owner_id);
create policy owner_insert on public.learning_concepts for insert to authenticated with check ((select auth.uid()) = owner_id);

alter table public.learning_concept_occurrences add foreign key (owner_id, project_id) references public.learning_projects(owner_id, id);

alter table public.learning_concept_occurrences add foreign key (owner_id, concept_id) references public.learning_concepts(owner_id, id);

alter table public.learning_concept_occurrences enable row level security;
revoke all on public.learning_concept_occurrences from anon, public;
revoke all on public.learning_concept_occurrences from authenticated;
grant select, insert on public.learning_concept_occurrences to authenticated;
create policy owner_read on public.learning_concept_occurrences for select to authenticated using ((select auth.uid()) = owner_id);
create policy owner_insert on public.learning_concept_occurrences for insert to authenticated with check ((select auth.uid()) = owner_id);

alter table public.learning_daily_reviews add foreign key (owner_id, project_id) references public.learning_projects(owner_id, id);

alter table public.learning_daily_reviews enable row level security;
revoke all on public.learning_daily_reviews from anon, public;
revoke all on public.learning_daily_reviews from authenticated;
grant select, insert on public.learning_daily_reviews to authenticated;
create policy owner_read on public.learning_daily_reviews for select to authenticated using ((select auth.uid()) = owner_id);
create policy owner_insert on public.learning_daily_reviews for insert to authenticated with check ((select auth.uid()) = owner_id);

alter table public.learning_pending_questions add foreign key (owner_id, feature_id) references public.learning_features(owner_id, id);

alter table public.learning_pending_questions add foreign key (owner_id, project_id) references public.learning_projects(owner_id, id);

alter table public.learning_pending_questions enable row level security;
revoke all on public.learning_pending_questions from anon, public;
revoke all on public.learning_pending_questions from authenticated;
grant select, insert on public.learning_pending_questions to authenticated;
create policy owner_read on public.learning_pending_questions for select to authenticated using ((select auth.uid()) = owner_id);
create policy owner_insert on public.learning_pending_questions for insert to authenticated with check ((select auth.uid()) = owner_id);

alter table public.learning_evidence add foreign key (owner_id, feature_id) references public.learning_features(owner_id, id);

alter table public.learning_evidence enable row level security;
revoke all on public.learning_evidence from anon, public;
revoke all on public.learning_evidence from authenticated;
grant select, insert on public.learning_evidence to authenticated;
create policy owner_read on public.learning_evidence for select to authenticated using ((select auth.uid()) = owner_id);
create policy owner_insert on public.learning_evidence for insert to authenticated with check ((select auth.uid()) = owner_id);

alter table public.learning_events add foreign key (owner_id, project_id) references public.learning_projects(owner_id, id);

alter table public.learning_events add foreign key (owner_id, feature_id) references public.learning_features(owner_id, id);

alter table public.learning_events enable row level security;
revoke all on public.learning_events from anon, public;
revoke all on public.learning_events from authenticated;
grant select, insert on public.learning_events to authenticated;
create policy owner_read on public.learning_events for select to authenticated using ((select auth.uid()) = owner_id);
create policy owner_insert on public.learning_events for insert to authenticated with check ((select auth.uid()) = owner_id);

create unique index learning_project_repository on public.learning_projects(owner_id, repository_key) where repository_key is not null;
create index learning_feature_project on public.learning_features(owner_id, project_id, started_at desc);
create index learning_evidence_feature on public.learning_evidence(owner_id, feature_id, kind);
create index learning_review_feature on public.learning_reviews(owner_id, feature_id);

create index learning_decisions_feature on public.learning_decisions(owner_id, feature_id);

create index learning_debug_attempts_feature on public.learning_debug_attempts(owner_id, feature_id);

create index learning_concept_occurrences_feature on public.learning_concept_occurrences(owner_id, feature_id);

create index learning_pending_questions_feature on public.learning_pending_questions(owner_id, feature_id);

create index learning_events_feature on public.learning_events(owner_id, feature_id);

-- Import is an immutable, atomic migration snapshot, not a live sync protocol.
-- A retry is safe only when existing records match exactly; conflicts roll back all writes.
create function public.learning_import_snapshot(p_tables jsonb)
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
    v_existing jsonb;
    v_record jsonb;
    v_counts jsonb := '{}'::jsonb;
    v_count integer;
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
            execute format('insert into public.%I select * from jsonb_populate_record(null::public.%I, $1) on conflict (owner_id, id) do nothing',
                'learning_' || v_name, 'learning_' || v_name) using v_row;
            execute format('select to_jsonb(t) from public.%I t where owner_id=$1 and id::text=$2', 'learning_' || v_name)
                into v_existing using v_owner, v_row ->> 'id';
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
revoke all on function public.learning_import_snapshot(jsonb) from public, anon;
grant execute on function public.learning_import_snapshot(jsonb) to authenticated;
commit;
