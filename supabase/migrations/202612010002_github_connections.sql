-- GitHub connection & repository linking tables. Apply through Supabase SQL Editor or migrations.
begin;

create table if not exists public.learning_github_connections (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    host text not null default 'github.com',
    account_id bigint not null,
    account_login text not null,
    auth_method text not null default 'pat',
    verified_at timestamptz not null default now(),
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    primary key (owner_id, host)
);

create table if not exists public.learning_project_repositories (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    project_id text not null,
    host text not null default 'github.com',
    repository_id text not null,
    full_name text not null,
    html_url text not null,
    default_branch text not null default 'main',
    is_private boolean not null default false,
    connected_at timestamptz not null default now(),
    primary key (owner_id, project_id),
    unique (owner_id, host, repository_id),
    foreign key (owner_id, project_id) references public.learning_projects(owner_id, id) on delete cascade
);

alter table public.learning_github_connections enable row level security;
alter table public.learning_project_repositories enable row level security;

grant select, insert, update, delete on public.learning_github_connections to authenticated;
grant select, insert, update, delete on public.learning_project_repositories to authenticated;
grant select, insert, update on public.learning_projects to authenticated;

create policy learning_github_connections_owner_all
    on public.learning_github_connections
    for all to authenticated
    using (owner_id = auth.uid())
    with check (owner_id = auth.uid());

create policy learning_project_repositories_owner_all
    on public.learning_project_repositories
    for all to authenticated
    using (owner_id = auth.uid())
    with check (owner_id = auth.uid());

-- Allow authenticated owners to insert/update their own learning_projects when linking GitHub repos.
do $$
begin
    if not exists (
        select 1 from pg_policies
        where schemaname = 'public' and tablename = 'learning_projects' and policyname = 'learning_projects_owner_insert'
    ) then
        create policy learning_projects_owner_insert
            on public.learning_projects
            for insert to authenticated
            with check (owner_id = auth.uid());
    end if;
    if not exists (
        select 1 from pg_policies
        where schemaname = 'public' and tablename = 'learning_projects' and policyname = 'learning_projects_owner_update'
    ) then
        create policy learning_projects_owner_update
            on public.learning_projects
            for update to authenticated
            using (owner_id = auth.uid())
            with check (owner_id = auth.uid());
    end if;
end $$;

commit;
