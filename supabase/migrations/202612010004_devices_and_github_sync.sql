-- Device registration, per-device local project roots, and GitHub commit/PR sync tables.
begin;

create table if not exists public.learning_devices (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    id text not null,
    name text not null,
    platform text not null,
    last_seen_at timestamptz not null default now(),
    primary key (owner_id, id)
);

create table if not exists public.learning_device_project_roots (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    device_id text not null,
    project_id text not null,
    local_path text not null,
    obsidian_vault text,
    path_exists boolean not null default true,
    checked_at timestamptz not null default now(),
    primary key (owner_id, device_id, project_id),
    foreign key (owner_id, device_id) references public.learning_devices(owner_id, id) on delete cascade,
    foreign key (owner_id, project_id) references public.learning_projects(owner_id, id) on delete cascade
);

create table if not exists public.learning_github_activities (
    owner_id uuid not null default auth.uid() references auth.users(id) on delete cascade,
    project_id text not null,
    kind text not null check (kind in ('commit', 'pull_request')),
    external_id text not null,
    title text not null,
    author text,
    html_url text not null,
    occurred_at timestamptz not null,
    synced_at timestamptz not null default now(),
    primary key (owner_id, project_id, kind, external_id),
    foreign key (owner_id, project_id) references public.learning_projects(owner_id, id) on delete cascade
);

alter table public.learning_devices enable row level security;
alter table public.learning_device_project_roots enable row level security;
alter table public.learning_github_activities enable row level security;

grant select, insert, update, delete on public.learning_devices to authenticated;
grant select, insert, update, delete on public.learning_device_project_roots to authenticated;
grant select, insert, update, delete on public.learning_github_activities to authenticated;

create policy learning_devices_owner_all
    on public.learning_devices
    for all to authenticated
    using ((select auth.uid()) = owner_id)
    with check ((select auth.uid()) = owner_id);

create policy learning_device_project_roots_owner_all
    on public.learning_device_project_roots
    for all to authenticated
    using ((select auth.uid()) = owner_id)
    with check ((select auth.uid()) = owner_id);

create policy learning_github_activities_owner_all
    on public.learning_github_activities
    for all to authenticated
    using ((select auth.uid()) = owner_id)
    with check ((select auth.uid()) = owner_id);

commit;
