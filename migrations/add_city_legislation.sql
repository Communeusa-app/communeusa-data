-- City council legislation (bills, ordinances, resolutions), who sponsored it, and how members voted.
-- First source: Seattle's Legistar. Run in the Supabase SQL editor before the Sync city legislation workflow.

create table if not exists city_legislation (
  id                uuid        primary key default gen_random_uuid(),
  municipality_id   uuid        not null references municipalities (id) on delete cascade,
  matter_id         integer     not null,           -- Legistar's id for the item
  file_number       text        not null,           -- e.g. CB 121334, Res 32225
  matter_type       text,                           -- Council Bill (CB), Ordinance (Ord), Resolution (Res)
  title             text        not null,
  status            text,                           -- e.g. Committee Agenda Ready, Passed, Did Not Pass
  body_name         text,                           -- committee or body currently holding it
  intro_date        date,
  passed_date       date,
  enactment_number  text,
  source_url        text,
  updated_at        timestamptz not null default now(),
  unique (municipality_id, matter_id)
);

create table if not exists city_legislation_sponsors (
  id              uuid    primary key default gen_random_uuid(),
  legislation_id  uuid    not null references city_legislation (id) on delete cascade,
  official_id     uuid    references officials (id) on delete set null,   -- null when no matching profile
  sponsor_name    text    not null,
  position        integer not null default 0,
  unique (legislation_id, sponsor_name)
);

create table if not exists city_votes (
  id              uuid    primary key default gen_random_uuid(),
  legislation_id  uuid    not null references city_legislation (id) on delete cascade,
  official_id     uuid    references officials (id) on delete set null,
  person_name     text    not null,
  vote            text    not null,                 -- In Favor, Opposed, Excused, ...
  motion          text,                             -- what was voted on: pass, pass as amended, postponed, ...
  body_name       text,                             -- committee or full council
  action_date     date,
  result          text,                             -- outcome of that motion: Pass / Fail
  history_id      integer not null,
  unique (legislation_id, history_id, person_name)
);

create index if not exists idx_city_leg_municipality  on city_legislation (municipality_id);
create index if not exists idx_city_sponsors_official  on city_legislation_sponsors (official_id);
create index if not exists idx_city_votes_official     on city_votes (official_id);
create index if not exists idx_city_votes_legislation  on city_votes (legislation_id);

alter table city_legislation          enable row level security;
alter table city_legislation_sponsors enable row level security;
alter table city_votes                enable row level security;
create policy public_read on city_legislation          for select using (true);
create policy public_read on city_legislation_sponsors for select using (true);
create policy public_read on city_votes                for select using (true);

comment on table city_legislation is 'City council bills, ordinances and resolutions, from the city''s Legistar API.';
comment on table city_votes is 'Individual member votes on a motion about a piece of city legislation. A vote is on the motion (e.g. postpone), not always on final passage.';
