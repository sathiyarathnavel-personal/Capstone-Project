-- Row-level security for SetuForge on Supabase. Run after the tables exist (scripts/load_supabase.py does this).
-- The FastAPI backend connects with the database owner role (bypasses RLS) and enforces app roles itself.
-- Browser/anon access through Supabase's REST API is read-only for signed-in users and denied for anonymous callers.
DO $$
DECLARE t record;
BEGIN
  FOR t IN SELECT tablename FROM pg_tables WHERE schemaname='public' LOOP
    EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY', t.tablename);
    EXECUTE format('DROP POLICY IF EXISTS sf_read_authenticated ON public.%I', t.tablename);
    EXECUTE format('CREATE POLICY sf_read_authenticated ON public.%I FOR SELECT TO authenticated USING (true)', t.tablename);
    EXECUTE format('REVOKE ALL ON public.%I FROM anon', t.tablename);
    EXECUTE format('REVOKE INSERT, UPDATE, DELETE ON public.%I FROM authenticated', t.tablename);
  END LOOP;
END $$;
-- Views must not bypass RLS:
ALTER VIEW IF EXISTS public.v_open_component_demand SET (security_invoker = true);
ALTER VIEW IF EXISTS public.v_available_inventory SET (security_invoker = true);
-- Roles: set app_metadata.role to analyst | approver | viewer for each user (Auth > Users, or the admin API).
-- Never use user_metadata for roles: users can edit it. Missing role => viewer.
