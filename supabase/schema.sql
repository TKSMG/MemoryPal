-- MemoryPal cloud sync: run this once in the Supabase SQL editor.
--
-- Every synced item (a card, a capture, a set's details, the profile settings, one device's
-- review counts) is one row. Row Level Security means each person can only
-- ever read or change their own rows, whatever the apps do.

create table if not exists public.sync_records (
  user_id    uuid        not null default auth.uid() references auth.users (id) on delete cascade,
  key        text        not null check (char_length(key) between 3 and 200),
  kind       text        not null check (kind in ('card', 'capture', 'deck', 'settings', 'activity', 'practiced')),
  data       jsonb,
  deleted    boolean     not null default false,
  updated_at timestamptz not null default now(),
  primary key (user_id, key),
  -- One card or note is small; refuse oversized rows outright.
  constraint sync_records_size check (data is null or pg_column_size(data) < 262144)
);

-- Every record is a JSON object (or null once deleted); the apps skip anything else.
do $$
begin
  if not exists (select 1 from pg_constraint where conname = 'sync_records_data_object') then
    alter table public.sync_records
      add constraint sync_records_data_object check (data is null or jsonb_typeof(data) = 'object') not valid;
  end if;
end;
$$;

-- A key always starts with its kind ("card:...", "settings:profile"), the
-- same rule the apps use; a row breaking it could otherwise sit in a device's
-- sync state and be refused on every later upload. Added NOT VALID, then
-- checked against existing rows; if an old row breaks the rule, the check
-- still applies to every new write and a notice says so.
do $$
begin
  if not exists (select 1 from pg_constraint where conname = 'sync_records_key_kind') then
    alter table public.sync_records
      add constraint sync_records_key_kind
      check (key ~ '^(card|capture|deck|settings|activity|practiced):' and split_part(key, ':', 1) = kind) not valid;
  end if;
  begin
    alter table public.sync_records validate constraint sync_records_key_kind;
  exception when check_violation then
    raise notice 'sync_records has older rows whose key does not match their kind; new writes are checked.';
  end;
end;
$$;

create index if not exists sync_records_user_updated on public.sync_records (user_id, updated_at);

-- The server's clock decides updated_at, never the device's, so pulling
-- "everything changed since X" can't be fooled by a wrong phone clock.
create or replace function public.sync_records_touch()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  -- clock_timestamp(): the time of this write, not of the transaction start.
  new.updated_at := clock_timestamp();
  if tg_op = 'INSERT' then
    new.user_id := auth.uid();
  else
    new.user_id := old.user_id;
  end if;
  return new;
end;
$$;

drop trigger if exists sync_records_touch on public.sync_records;
create trigger sync_records_touch
  before insert or update on public.sync_records
  for each row execute function public.sync_records_touch();

-- A storage allowance per person, so one account (or a stolen one) can't
-- fill the database. Far above real use: thousands of cards are a few MB.
-- Checked once per write statement (an upload batch), not once per row.
-- Sizes are the JSON as sent (pg_column_size counts it compressed, so text
-- that compresses well could go far past the limit). The lock makes one
-- person's uploads take turns, so two at once can't both pass the check.
create or replace function public.sync_records_quota()
returns trigger
language plpgsql
set search_path = ''
as $$
begin
  perform pg_advisory_xact_lock(hashtextextended(auth.uid()::text, 0));
  if exists (
    select 1
    from (select distinct user_id from changed) as who
    -- Deleted cards stay as small tombstones; they count only toward a
    -- looser cap, so years of tidying never lock an account out.
    where (select count(*) filter (where not s.deleted) from public.sync_records s where s.user_id = who.user_id) > 20000
       or (select count(*) from public.sync_records s where s.user_id = who.user_id) > 100000
       or (select coalesce(sum(octet_length(s.data::text)), 0) from public.sync_records s where s.user_id = who.user_id) > 25 * 1024 * 1024
  ) then
    raise exception 'MemoryPal storage limit reached' using errcode = 'P0001', hint = 'storage_limit';
  end if;
  return null;
end;
$$;

drop trigger if exists sync_records_quota_insert on public.sync_records;
create trigger sync_records_quota_insert
  after insert on public.sync_records
  referencing new table as changed
  for each statement execute function public.sync_records_quota();

drop trigger if exists sync_records_quota_update on public.sync_records;
create trigger sync_records_quota_update
  after update on public.sync_records
  referencing new table as changed
  for each statement execute function public.sync_records_quota();

alter table public.sync_records enable row level security;

drop policy if exists "read own records" on public.sync_records;
create policy "read own records" on public.sync_records
  for select to authenticated using ((select auth.uid()) = user_id);

drop policy if exists "add own records" on public.sync_records;
create policy "add own records" on public.sync_records
  for insert to authenticated with check ((select auth.uid()) = user_id);

drop policy if exists "change own records" on public.sync_records;
create policy "change own records" on public.sync_records
  for update to authenticated using ((select auth.uid()) = user_id) with check ((select auth.uid()) = user_id);

-- Two-step sign-in, enforced by the database: once someone has added an
-- authenticator app, their data can only be reached with a session that
-- passed that second step (aal2). A stolen password alone is not enough.
-- Signed-in users can't read auth.mfa_factors themselves (querying it from
-- the policy failed every sync with "permission denied"), so a definer
-- function in the unexposed "private" schema answers for them.
create schema if not exists private;
revoke all on schema private from public;
grant usage on schema private to authenticated;

create or replace function private.has_verified_second_step()
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1 from auth.mfa_factors
    where user_id = (select auth.uid()) and status = 'verified'
  );
$$;
revoke all on function private.has_verified_second_step() from public, anon;
grant execute on function private.has_verified_second_step() to authenticated;

drop policy if exists "two-step accounts need the second step" on public.sync_records;
create policy "two-step accounts need the second step" on public.sync_records
  as restrictive
  to authenticated
  using (((select auth.jwt())->>'aal') = 'aal2' or not (select private.has_verified_second_step()))
  with check (((select auth.jwt())->>'aal') = 'aal2' or not (select private.has_verified_second_step()));

-- No delete policy: deletions travel as rows with deleted = true, so every
-- device learns about them. Whole accounts are removed with the function below.
-- Supabase's default grants include DELETE and TRUNCATE (which skips Row Level
-- Security), so start from nothing and grant only what the apps use.
revoke all on public.sync_records from anon, authenticated;
grant select, insert, update on public.sync_records to authenticated;

-- "Delete my account" in the apps (required by the App Store and Google Play
-- for apps with sign-up). Removing the auth user cascades to all their rows.
create or replace function public.delete_my_account()
returns void
language plpgsql
security definer
set search_path = ''
as $$
begin
  if auth.uid() is null then
    raise exception 'not signed in';
  end if;
  -- An account with an authenticator app can only be deleted after its code.
  if coalesce(auth.jwt()->>'aal', 'aal1') <> 'aal2' and private.has_verified_second_step() then
    raise exception 'second step required' using errcode = '42501';
  end if;
  delete from auth.users where id = auth.uid();
end;
$$;

revoke all on function public.delete_my_account() from public, anon;
grant execute on function public.delete_my_account() to authenticated;

-- Moving to Google Drive: once a profile's records are in the person's own
-- drive, the apps remove them from here. Only the caller's own rows, and
-- for an account with an authenticator app only after its code.
create or replace function public.delete_my_sync_records()
returns void
language plpgsql
security definer
set search_path = ''
as $$
begin
  if auth.uid() is null then
    raise exception 'not signed in';
  end if;
  if coalesce(auth.jwt()->>'aal', 'aal1') <> 'aal2' and private.has_verified_second_step() then
    raise exception 'second step required' using errcode = '42501';
  end if;
  delete from public.sync_records where user_id = auth.uid();
end;
$$;

revoke all on function public.delete_my_sync_records() from public, anon;
grant execute on function public.delete_my_sync_records() to authenticated;

-- AI notes and questions: a daily allowance per person (also in
-- supabase/migrations/2026-10-18-ai-usage.sql). Only the "ai" Edge Function
-- writes it, with the service role; Row Level Security is on with no policies.
create table if not exists public.ai_usage (
  user_id uuid    not null references auth.users (id) on delete cascade,
  day     date    not null,
  count   integer not null default 0 check (count >= 0),
  minute_start timestamptz,
  minute_count integer not null default 0,
  primary key (user_id, day)
);

alter table public.ai_usage enable row level security;
revoke all on public.ai_usage from anon, authenticated;

-- Count one request and say whether it fits in today's allowance, in one
-- atomic statement (two requests at once can't both take the last one).
-- Returns the new count, or null when the person has used `p_limit` today.
create or replace function public.ai_usage_take(p_user uuid, p_limit integer)
returns integer
language plpgsql
security definer
set search_path = ''
as $$
declare
  used integer;
begin
  if p_user is null or p_limit is null or p_limit < 1 then
    return null;
  end if;
  insert into public.ai_usage as u (user_id, day, count)
  values (p_user, (now() at time zone 'utc')::date, 1)
  on conflict (user_id, day) do update
    set count = u.count + 1
    where u.count < p_limit
  returning u.count into used;
  return used;
end;
$$;

revoke all on function public.ai_usage_take(uuid, integer) from public, anon, authenticated;
grant execute on function public.ai_usage_take(uuid, integer) to service_role;

-- AI rate limits per minute and for everyone together (also in
-- supabase/migrations/2026-10-20-ai-rate-limits.sql).
create table if not exists public.ai_usage_total (
  day          date        primary key,
  count        integer     not null default 0 check (count >= 0),
  minute_start timestamptz,
  minute_count integer     not null default 0
);

alter table public.ai_usage_total enable row level security;
revoke all on public.ai_usage_total from anon, authenticated;

-- Count one request if it fits every limit. A limit of 0 or less is off,
-- except p_daily, which must be at least 1. Returns {"used": <the person's
-- count today>} or {"refused": "daily" | "minute" | "total_daily" |
-- "total_minute"}. The person's row is locked first, then everyone's, so two
-- requests at once can't both take the last place.
create or replace function public.ai_usage_take_limited(
  p_user uuid,
  p_daily integer,
  p_per_minute integer,
  p_total_daily integer,
  p_total_per_minute integer
)
returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  today date := (now() at time zone 'utc')::date;
  gemini_day date := (now() at time zone 'America/Los_Angeles')::date;
  this_minute timestamptz := date_trunc('minute', now());
  mine public.ai_usage;
  everyone public.ai_usage_total;
  used integer;
begin
  if p_user is null or p_daily is null or p_daily < 1 then
    return jsonb_build_object('refused', 'daily');
  end if;

  insert into public.ai_usage (user_id, day, count) values (p_user, today, 0)
  on conflict (user_id, day) do nothing;
  select * into mine from public.ai_usage where user_id = p_user and day = today for update;
  if mine.count >= p_daily then
    return jsonb_build_object('refused', 'daily');
  end if;
  if coalesce(p_per_minute, 0) > 0 and mine.minute_start = this_minute and mine.minute_count >= p_per_minute then
    return jsonb_build_object('refused', 'minute');
  end if;

  insert into public.ai_usage_total (day, count) values (gemini_day, 0)
  on conflict (day) do nothing;
  select * into everyone from public.ai_usage_total where day = gemini_day for update;
  if coalesce(p_total_daily, 0) > 0 and everyone.count >= p_total_daily then
    return jsonb_build_object('refused', 'total_daily');
  end if;
  if coalesce(p_total_per_minute, 0) > 0 and everyone.minute_start = this_minute and everyone.minute_count >= p_total_per_minute then
    return jsonb_build_object('refused', 'total_minute');
  end if;

  update public.ai_usage_total
  set count = count + 1,
      minute_count = case when minute_start = this_minute then minute_count + 1 else 1 end,
      minute_start = this_minute
  where day = gemini_day;

  update public.ai_usage
  set count = count + 1,
      minute_count = case when minute_start = this_minute then minute_count + 1 else 1 end,
      minute_start = this_minute
  where user_id = p_user and day = today
  returning count into used;
  return jsonb_build_object('used', used);
end;
$$;

-- Give one back when the request failed on the AI provider's side (busy or
-- an error), so people aren't charged for answers they never got. The
-- per-minute counts stay, so failed requests can't be retried in a tight loop.
create or replace function public.ai_usage_refund(p_user uuid)
returns void
language sql
security definer
set search_path = ''
as $$
  update public.ai_usage
  set count = greatest(count - 1, 0)
  where user_id = p_user and day = (now() at time zone 'utc')::date;
  update public.ai_usage_total
  set count = greatest(count - 1, 0)
  where day = (now() at time zone 'America/Los_Angeles')::date;
$$;

revoke all on function public.ai_usage_take_limited(uuid, integer, integer, integer, integer) from public, anon, authenticated;
revoke all on function public.ai_usage_refund(uuid) from public, anon, authenticated;
grant execute on function public.ai_usage_take_limited(uuid, integer, integer, integer, integer) to service_role;
grant execute on function public.ai_usage_refund(uuid) to service_role;

-- Keep-alive (2026-11-21): one harmless query the public key may run, so the
-- GitHub keep-alive ping counts as database activity on the free plan.
create or replace function public.keepalive()
returns timestamptz
language sql
stable
security invoker
set search_path = ''
as $$ select now() $$;

revoke all on function public.keepalive() from public;
grant execute on function public.keepalive() to anon, authenticated;
