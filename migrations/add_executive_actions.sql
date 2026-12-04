-- Bills a governor signed or vetoed. A governor does not vote on bills, but signing or vetoing one is how
-- they make law, so it is shown on their profile next to (or instead of) a voting record.
-- Run in the Supabase SQL editor before the Sync executive actions workflow and the website section.

create table if not exists executive_actions (
  id               uuid        primary key default gen_random_uuid(),
  official_id      uuid        not null references officials (id) on delete cascade,
  bill_name        text        not null,
  bill_description text,
  action           text        not null check (action in ('Signed', 'Vetoed', 'Partially vetoed')),
  action_date      text        not null,
  session          text,
  source_url       text,
  created_at       timestamptz not null default now(),
  unique (official_id, bill_name, action, action_date)
);

create index if not exists idx_executive_actions_official_id on executive_actions (official_id);

alter table executive_actions enable row level security;
create policy public_read on executive_actions for select using (true);

comment on table executive_actions is
  'Bills signed or vetoed by a governor, from Open States bill actions.';
