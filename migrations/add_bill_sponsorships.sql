-- Bills a state legislator sponsored or co-sponsored, from Open States. Shown on their profile as legislation
-- they are proposing (pending items are labelled as proposed, not as law).
-- Run in the Supabase SQL editor before the Sync legislator sponsorships workflow and the website section.

create table if not exists bill_sponsorships (
  id                  uuid    primary key default gen_random_uuid(),
  official_id         uuid    not null references officials (id) on delete cascade,
  bill_name           text    not null,                 -- e.g. HB 1234
  bill_title          text,
  session             text    not null,                 -- e.g. 2025-2026
  sponsorship         text    not null check (sponsorship in ('primary', 'cosponsor')),
  introduced_date     date,
  latest_action       text,
  latest_action_date  date,
  source_url          text,
  updated_at          timestamptz not null default now(),
  unique (official_id, bill_name, session)
);

create index if not exists idx_bill_sponsorships_official on bill_sponsorships (official_id);

alter table bill_sponsorships enable row level security;
create policy public_read on bill_sponsorships for select using (true);

comment on table bill_sponsorships is 'State bills sponsored or co-sponsored by a legislator, from Open States.';
