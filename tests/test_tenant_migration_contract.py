import pathlib
import unittest


MIGRATION = pathlib.Path(__file__).resolve().parents[1] / "supabase" / "migrations" / "0001_tenant_core.sql"


class TenantMigrationContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = MIGRATION.read_text(encoding="utf-8").lower()

    def test_rls_is_enabled_on_every_tenant_identity_table(self):
        self.assertIn("alter table public.organizations enable row level security", self.sql)
        self.assertIn("alter table public.organization_memberships enable row level security", self.sql)

    def test_client_roles_have_read_only_table_grants(self):
        self.assertIn("revoke all on public.organizations from anon, authenticated", self.sql)
        self.assertIn("revoke all on public.organization_memberships from anon, authenticated", self.sql)
        self.assertIn("grant select on public.organizations to authenticated", self.sql)
        self.assertIn("grant select on public.organization_memberships to authenticated", self.sql)
        self.assertNotIn("grant all on public.organizations", self.sql)
        self.assertNotIn("grant all on public.organization_memberships", self.sql)

    def test_membership_reads_are_scoped_to_self_or_admin(self):
        self.assertIn("user_id = (select auth.uid())", self.sql)
        self.assertIn("app_private.is_organization_admin(organization_id)", self.sql)
        self.assertIn("app_private.is_organization_member(id)", self.sql)

    def test_owner_membership_is_created_atomically_from_verified_identity(self):
        self.assertIn("caller_id uuid := (select auth.uid())", self.sql)
        self.assertIn("values (normalized_name, caller_id)", self.sql)
        normalized_sql = " ".join(self.sql.split())
        self.assertIn("values (new_organization_id, caller_id, 'owner', 'active')", normalized_sql)
        self.assertIn("grant execute on function app_private.create_organization(text) to authenticated", self.sql)

    def test_security_definer_functions_pin_search_path(self):
        self.assertGreaterEqual(self.sql.count("security definer"), 3)
        self.assertGreaterEqual(self.sql.count("set search_path = ''"), 3)
        self.assertIn("revoke all on function app_private.is_organization_member(uuid) from public, anon", self.sql)
        self.assertIn("revoke all on function app_private.is_organization_admin(uuid) from public, anon", self.sql)
        self.assertIn("revoke all on function app_private.create_organization(text) from public, anon", self.sql)

    def test_migration_does_not_create_customer_task_or_privileged_api(self):
        self.assertNotIn("service_role", self.sql)
        self.assertNotIn("create policy", self.sql.split("drop policy if exists organizations_select_member")[0])


if __name__ == "__main__":
    unittest.main()
