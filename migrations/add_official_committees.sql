-- Committee and subcommittee assignments for federal and state officials (city committees come later).
-- Federal rows carry the role the source lists (Chair, Ranking Member, Ex Officio). State rows have no role
-- because the Legislature's member list does not give one; the role column stays empty rather than guessed.
-- Run in the Supabase SQL editor before the Sync committees workflow and the website section.

create table if not exists official_committees (
  id            uuid    primary key default gen_random_uuid(),
  official_id   uuid    not null references officials (id) on delete cascade,
  committee     text    not null,                 -- e.g. House Committee on Ways and Means
  subcommittee  text    not null default '',      -- empty when the assignment is to the full committee
  role          text,                             -- Chair, Ranking Member, Vice Chair, Ex Officio, or empty
  source        text    not null,                 -- where the assignment came from
  source_url    text,
  updated_at    timestamptz not null default now(),
  unique (official_id, committee, subcommittee, source)
);

create index if not exists idx_official_committees_official on official_committees (official_id);

alter table official_committees enable row level security;
create policy public_read on official_committees for select using (true);

comment on table official_committees is 'Committee and subcommittee assignments, from congress-legislators (federal) and the WA Legislature (state).';
