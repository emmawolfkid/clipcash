import hashlib
from datetime import timedelta
from uuid import uuid4
from importlib import import_module
from django.apps import apps
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, Client
from django.urls import reverse
from django.utils import timezone
from apps.accounts.models import User, AuthenticatedSession
from apps.accounts.tests.helpers import make_user
from apps.advertising.tests import test_delivery
from apps.videos.tests.helpers import BUNNY
from apps.wallets.tests.helpers import LedgerFixtures, postings_enabled
from apps.audit.services import record_security_event, SUCCESS


@BUNNY
class SecurityMigrationTests(TransactionTestCase):
    def test_digest_migration_backfills_existing_session_references(self):
        user=make_user("migration-digest@example.com")
        executor=MigrationExecutor(connection)
        leaves=executor.loader.graph.leaf_nodes()
        try:
            executor.migrate([("accounts","0009_security_session_monitoring")])
            state=MigrationExecutor(connection).loader.project_state([("accounts","0009_security_session_monitoring")])
            Session=state.apps.get_model("sessions","Session")
            Tracked=state.apps.get_model("accounts","AuthenticatedSession")
            key=uuid4().hex
            expiry=timezone.now()+timedelta(hours=1)
            Session.objects.create(session_key=key,session_data="",expire_date=expiry)
            reference=uuid4()
            Tracked.objects.create(id=reference,user_id=user.pk,account_reference=user.pk,
                account_label=user.sign_in_identifier,session_id=key,credential_epoch=user.security_epoch,
                expires_at=expiry,first_observed_at=timezone.now(),created_at=None)
            MigrationExecutor(connection).migrate(leaves)
            tracked=AuthenticatedSession.objects.get(pk=reference)
            self.assertEqual(tracked.session_key_digest,hashlib.sha256(key.encode("utf-8")).hexdigest())
        finally:
            MigrationExecutor(connection).migrate(leaves)

    def test_existing_identity_sessions_business_audit_and_finance_survive(self):
        import_module("apps.wallets.migrations.0003_platform_accounts").create_platform_accounts(apps,None)
        fixture=test_delivery.DeliveryTests();fixture.setUp();self.addCleanup(fixture.doCleanups)
        fixture.ad();fixture.select()  # Representative campaign, ad and durable ADS-03 history.
        ledger=LedgerFixtures();ledger.root=fixture.root;ledger.verifier=fixture.root;ledger.make_accounts()
        with postings_enabled(): ledger.receive(1000)
        c=Client();c.force_login(fixture.member)
        record_security_event("auth.login.succeeded",outcome=SUCCESS,actor=fixture.member,target=fixture.member,metadata={"interface":"web"})
        models=[model for label in ("accounts","auth","sessions","audit","memberships","advertising","videos","wallets","earnings","rewards","withdrawals","core")
                for model in apps.get_app_config(label).get_models(include_auto_created=True) if model is not AuthenticatedSession]
        def snapshot():
            output={}
            with connection.cursor() as cursor:
                for model in models:
                    fields=[field.column for field in model._meta.local_fields if field.name!="security_epoch"]
                    columns=",".join(connection.ops.quote_name(field) for field in fields)
                    cursor.execute(f"SELECT {columns} FROM {connection.ops.quote_name(model._meta.db_table)} ORDER BY {connection.ops.quote_name(model._meta.pk.column)}")
                    rows=cursor.fetchall();output[model._meta.label]=(len(rows),hashlib.sha256(repr(rows).encode()).hexdigest())
            return output
        before=snapshot();executor=MigrationExecutor(connection);leaves=executor.loader.graph.leaf_nodes()
        try:
            executor.migrate([("accounts","0008_preferred_language")])
            MigrationExecutor(connection).migrate(leaves)
            self.assertEqual(snapshot(),before)
            self.assertEqual(c.get(reverse("accounts:profile")).status_code,200)
            row=AuthenticatedSession.objects.get(user=fixture.member)
            self.assertIsNone(row.created_at)
            from apps.core.mariadb_guards import guard_findings, expected_guard_triggers
            self.assertEqual(guard_findings(connection),[])
            self.assertEqual(len(expected_guard_triggers()),154)
        finally: MigrationExecutor(connection).migrate(leaves)
