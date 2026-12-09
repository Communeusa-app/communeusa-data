-- Which congressional and state legislative districts overlap each county, so a county click can list only the
-- officials who actually represent part of it. Source: Census Bureau relationship files (119th Congress, 2024 SLD).
-- Run in the Supabase SQL editor before the Sync county districts workflow.

create table if not exists county_districts (
  id                 uuid     primary key default gen_random_uuid(),
  county_id          uuid     not null references counties (id) on delete cascade,
  chamber            text     not null check (chamber in ('congress', 'state_senate', 'state_house')),
  district           integer  not null,
  share_of_county    numeric,          -- share of the county's land area inside this district (0 to 1)
  share_of_district  numeric,          -- share of the district's land area inside this county (0 to 1)
  unique (county_id, chamber, district)
);

create index if not exists idx_county_districts_county on county_districts (county_id);

alter table county_districts enable row level security;
create policy public_read on county_districts for select using (true);

comment on table county_districts is
  'District-to-county overlaps from Census relationship files. Shares are by land area and are for context only.';
