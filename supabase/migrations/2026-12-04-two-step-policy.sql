-- Two-step sync policy: read the JWT once per query, 4 December 2026.
--
-- Same rule as before. auth.jwt() now sits in its own sub-select so Postgres
-- works it out once per query instead of once per row, which clears the
-- "Auth RLS Initialization Plan" warning in the Supabase advisor. Safe to run
-- again. supabase/schema.sql already has it.

alter policy "two-step accounts need the second step" on public.sync_records
  using (((select auth.jwt())->>'aal') = 'aal2' or not (select private.has_verified_second_step()))
  with check (((select auth.jwt())->>'aal') = 'aal2' or not (select private.has_verified_second_step()));
