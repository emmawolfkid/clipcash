"""SEC-01 real Django authentication, revocation and privacy acceptance."""
from datetime import timedelta
from unittest.mock import patch
import json
from django.contrib.auth.models import Permission
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.core.cache import cache
from django.core.management import call_command
from django.db import DatabaseError, transaction, connection
from django.test import Client, TestCase, TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone, translation
from apps.accounts import session_security as security
from apps.accounts.models import AuthenticatedSession as Tracked
from apps.accounts.session_backend import SessionStore
from apps.audit.models import AuditEvent, AuditImmutableError
from apps.administration import security as centre
from .helpers import make_user, PASSWORD, NEW_PASSWORD, User


class SecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.root=make_user("sec-root@example.com",role="SUPER_ADMIN")
        self.member=make_user("sec-member@example.com")
        self.staff=make_user("sec-staff@example.com",role="CONTENT_MANAGER")

    def login(self,user=None,client=None,admin=False):
        client=client or Client();user=user or self.member
        response=client.post(reverse("admin:login" if admin else "accounts:login"),{"username":user.email,"password":PASSWORD},HTTP_USER_AGENT="Mozilla/5.0 (Windows NT 10.0) Chrome/131.0",HTTP_ACCEPT="text/html")
        self.assertEqual(response.status_code,302)
        return client

    def root_client(self): return self.login(self.root,admin=True)
    def url(self,tab): return reverse("administration:security_tab",args=[tab])
    def grant(self,user,*codes):
        user.user_permissions.add(*Permission.objects.filter(content_type__app_label="accounts",codename__in=codes))

    def test_member_login_one_canonical_event(self):
        c=self.login();row=Tracked.objects.get(user=self.member)
        self.assertEqual(AuditEvent.objects.filter(action="auth.login.succeeded",target_id=str(self.member.pk)).count(),1)
        self.assertEqual((row.browser,row.operating_system,row.device),("Chrome","Windows","Desktop"))
        self.assertEqual(row.session_id,c.session.session_key)
        self.assertEqual(row.session_key_digest,security.session_key_digest(row.session_id))
        self.assertIsNotNone(row.created_at)

    def test_staff_and_admin_login(self):
        for user in (self.staff,self.root): self.login(user,admin=True)
        self.assertEqual(Tracked.objects.count(),2)
        self.assertEqual(AuditEvent.objects.filter(action="auth.login.succeeded",metadata__interface="admin").count(),2)

    def test_member_context_can_authenticate_as_staff_through_admin(self):
        c=self.login();old=Tracked.objects.get(user=self.member)
        self.login(self.root,client=c,admin=True)
        row=Tracked.objects.get(user=self.root)
        self.assertIsNotNone(row.created_at)
        old.refresh_from_db();self.assertEqual(old.state,"INVALIDATED")
        self.assertEqual(c.get(reverse("administration:security")).status_code,200)

    def test_advertiser_login(self):
        # Authentication categories use existing organization memberships, not a new account type.
        from apps.advertising.models import Organization, AdvertiserMembership
        org=Organization.objects.create(legal_name="SEC advertiser",display_name="SEC advertiser",contact_email="sec@example.com",created_by=self.root)
        AdvertiserMembership.objects.create(organization=org,user=self.member,role="OWNER")
        self.login()
        self.assertEqual(Tracked.objects.filter(user=self.member).count(),1)

    def test_unknown_failure_never_attributes_user(self):
        Client().post(reverse("accounts:login"),{"username":"no-account@example.com","password":"SUPER-SECRET"})
        row=AuditEvent.objects.get(action="auth.login.failed")
        self.assertEqual((row.actor_id,row.target_id),(None,""))
        self.assertNotIn("no-account@example.com",json.dumps(row.metadata))
        self.assertNotIn("SUPER-SECRET",json.dumps(row.metadata))

    def test_failed_known_and_disabled_generic_response(self):
        self.member.status="DISABLED";self.member.save()
        c=Client()
        known=c.post(reverse("accounts:login"),{"username":self.member.email,"password":PASSWORD})
        unknown=c.post(reverse("accounts:login"),{"username":"unknown@example.com","password":PASSWORD})
        self.assertEqual(known.status_code,unknown.status_code)
        self.assertEqual(AuditEvent.objects.filter(action="auth.login.failed",metadata__reason="disabled").count(),1)
        self.assertNotContains(known,"disabled account")

    def test_throttled_event_deduplicated(self):
        c=Client()
        for n in range(20): c.post(reverse("accounts:login"),{"username":self.member.email,"password":"wrong"})
        self.assertEqual(AuditEvent.objects.filter(action="auth.login.failed").count(),5)
        self.assertEqual(AuditEvent.objects.filter(action="auth.login.throttled").count(),1)

    def test_global_failure_logging_cap(self):
        with patch("apps.accounts.session_security.FAILURE_VOLUME") as limiter:
            limiter.is_limited.return_value=True
            Client().post(reverse("accounts:login"),{"username":"unknown@example.com","password":"wrong"})
        self.assertFalse(AuditEvent.objects.filter(action="auth.login.failed").exists())

    def test_valid_multiple_sessions_and_recent(self):
        self.login();self.login()
        self.assertEqual(security.valid_sessions().filter(user=self.member).count(),2)
        Tracked.objects.filter(user=self.member).update(last_activity_at=timezone.now()-timedelta(minutes=10))
        rows=centre.session_query({"recent":"yes"},centre.reports.period_from())
        self.assertEqual(rows.count(),0)
        self.assertEqual(centre.session_query({"recent":"no"},centre.reports.period_from()).count(),2)

    def test_activity_throttled_and_polling_excluded(self):
        c=self.login();row=Tracked.objects.get(user=self.member)
        original=row.last_activity_at
        c.get(reverse("accounts:profile"),HTTP_ACCEPT="text/html")
        row.refresh_from_db();self.assertEqual(row.last_activity_at,original)
        old=timezone.now()-timedelta(minutes=2)
        Tracked.objects.filter(pk=row.pk).update(last_activity_at=old)
        c.get(reverse("accounts:profile"),HTTP_ACCEPT="application/json")
        row.refresh_from_db();self.assertEqual(row.last_activity_at,old)
        c.get(reverse("accounts:profile"),HTTP_ACCEPT="text/html")
        row.refresh_from_db();self.assertGreater(row.last_activity_at,old)

    def test_activity_never_extends_expiry(self):
        c=self.login();key=c.session.session_key;before=Session.objects.get(pk=key).expire_date
        c.get(reverse("accounts:profile"),HTTP_ACCEPT="text/html")
        self.assertEqual(Session.objects.get(pk=key).expire_date,before)

    def test_authenticated_html_is_not_cached(self):
        c=self.login()
        self.assertEqual(c.get(reverse("accounts:profile"))["Cache-Control"],"private, no-store")

    def test_expiration_classification(self):
        self.login();row=Tracked.objects.get(user=self.member)
        Session.objects.filter(pk=row.session_id).update(expire_date=timezone.now()-timedelta(seconds=1))
        self.assertEqual(security.valid_sessions().count(),0)
        self.assertEqual(centre.classified_sessions().get().display_state,"EXPIRED")

    def test_logout_closes_actual_session_once(self):
        c=self.login();key=c.session.session_key;c.post(reverse("accounts:logout"))
        row=Tracked.objects.get(user=self.member)
        self.assertEqual(row.state,"LOGGED_OUT");self.assertFalse(Session.objects.filter(pk=key).exists())
        self.assertEqual(AuditEvent.objects.filter(action="auth.logout").count(),1)

    def test_rotation_preserves_reference(self):
        c=self.login();session=c.session;pk=Tracked.objects.get(user=self.member).pk;old=session.session_key
        session.cycle_key();session.save()
        from django.conf import settings
        c.cookies[settings.SESSION_COOKIE_NAME]=session.session_key
        c.get(reverse("accounts:profile"),HTTP_ACCEPT="text/html")
        self.assertEqual(Tracked.objects.get(pk=pk).session_id,session.session_key)
        self.assertFalse(Session.objects.filter(pk=old).exists())
        self.assertEqual(Tracked.objects.filter(user=self.member).count(),1)

    def test_password_change_keeps_current_and_ends_other(self):
        a=self.login();b=self.login()
        response=a.post(reverse("accounts:password_change"),{"old_password":PASSWORD,"new_password1":NEW_PASSWORD,"new_password2":NEW_PASSWORD})
        self.assertEqual(response.status_code,302)
        self.assertEqual(a.get(reverse("accounts:profile")).status_code,200)
        self.assertEqual(b.get(reverse("accounts:profile")).status_code,302)
        self.assertEqual(security.valid_sessions().filter(user=self.member).count(),1)

    def test_password_reset_hash_invalidates_sessions(self):
        c=self.login();self.member.set_password(NEW_PASSWORD);self.member.save(update_fields=["password"])
        self.assertFalse(security.valid_sessions().filter(user=self.member).exists())
        self.assertEqual(c.get(reverse("accounts:profile")).status_code,302)

    def test_suspension_and_reactivation_do_not_restore_old_sessions(self):
        c=self.login();self.member.status="SUSPENDED";self.member.save()
        self.assertEqual(security.valid_sessions().count(),0)
        self.member.status="ACTIVE";self.member.save()
        self.assertEqual(c.get(reverse("accounts:profile")).status_code,302)

    def test_deactivation_backend_refuses(self):
        c=self.login();self.member.status="DISABLED";self.member.save()
        self.assertEqual(c.get(reverse("accounts:profile")).status_code,302)

    def test_selected_revocation_and_other_session_continues(self):
        a=self.login();b=self.login();row=Tracked.objects.get(session_id=a.session.session_key)
        n=security.revoke(self.root,account=self.member,current_reference=None,selected=row.pk,reason="Owner requested sign out")
        self.assertEqual(n,1)
        self.assertEqual(a.get(reverse("accounts:profile")).status_code,302)
        self.assertEqual(b.get(reverse("accounts:profile")).status_code,200)
        event=AuditEvent.objects.get(action="auth.session.revoked")
        self.assertEqual((event.actor_id,event.target_id),(self.root.pk,str(self.member.pk)))
        self.assertNotIn(row.session_id,json.dumps(event.metadata))

    def test_revocation_audit_failure_rolls_back(self):
        c=self.login();row=Tracked.objects.get(user=self.member)
        with patch("apps.accounts.session_security.record_business_event",side_effect=DatabaseError("fixture outage")):
            with self.assertRaises(DatabaseError): security.revoke(self.root,account=self.member,current_reference=None,selected=row.pk,reason="Requested sign out")
        row.refresh_from_db();self.assertEqual(row.state,"VALID")
        self.assertTrue(Session.objects.filter(pk=c.session.session_key).exists())

    def test_bulk_excludes_current_session(self):
        a=self.login(self.root);self.login(self.root)
        current=Tracked.objects.get(session_id=a.session.session_key)
        self.assertEqual(security.revoke(self.root,account=self.root,current_reference=current.pk,reason="End other sessions"),1)
        self.assertEqual(a.get(reverse("accounts:profile")).status_code,200)

    def test_deliberate_self_signout_uses_existing_logout(self):
        c=self.login(self.root);row=Tracked.objects.get(user=self.root)
        with self.assertRaises(ValueError): security.revoke(self.root,account=self.root,current_reference=row.pk,selected=row.pk,reason="Requested sign out")
        self.assertEqual(c.post(reverse("accounts:logout")).status_code,302)

    def test_restricted_staff_cannot_revoke_privileged_account(self):
        self.grant(self.staff,"view_authenticatedsession","revoke_authenticatedsession")
        with self.assertRaises(PermissionDenied): security.revoke(self.staff,account=self.root,current_reference=None,reason="Requested sign out")

    def test_revoked_store_cannot_resurrect_session(self):
        c=self.login();store=SessionStore(session_key=c.session.session_key);dict(store.items())
        row=Tracked.objects.get(user=self.member)
        security.revoke(self.root,account=self.member,current_reference=None,selected=row.pk,reason="Requested sign out")
        from django.contrib.sessions.backends.base import UpdateError
        store["ordinary"]=True
        with self.assertRaises(UpdateError): store.save()
        with self.assertRaises(UpdateError): store.cycle_key()
        self.assertEqual(security.valid_sessions().count(),0)

    def test_unreferenced_stale_store_cannot_resurrect_revoked_session(self):
        c=self.login();store=SessionStore(session_key=c.session.session_key);dict(store.items())
        del store[security.REFERENCE]
        row=Tracked.objects.get(user=self.member)
        security.revoke(self.root,account=self.member,current_reference=None,selected=row.pk,reason="Requested sign out")
        from django.contrib.sessions.backends.base import UpdateError
        store["ordinary"]=True
        with self.assertRaises(UpdateError): store.save()
        self.assertFalse(Session.objects.filter(pk=row.session_id).exists())
        self.assertEqual(security.valid_sessions().count(),0)

    def test_expired_stale_store_cannot_extend_session(self):
        c=self.login();store=SessionStore(session_key=c.session.session_key);dict(store.items())
        row=Tracked.objects.get(user=self.member);past=timezone.now()-timedelta(seconds=1)
        Tracked.objects.filter(pk=row.pk).update(expires_at=past)
        Session.objects.filter(pk=row.session_id).update(expire_date=past)
        from django.contrib.sessions.backends.base import UpdateError
        store["ordinary"]=True
        with self.assertRaises(UpdateError): store.save()

    def test_password_reset_stale_store_cannot_be_saved(self):
        c=self.login();store=SessionStore(session_key=c.session.session_key);dict(store.items())
        self.member.set_password(NEW_PASSWORD);self.member.save(update_fields=["password"])
        from django.contrib.sessions.backends.base import UpdateError
        store["ordinary"]=True
        with self.assertRaises(UpdateError): store.save()

    def test_legacy_session_discovery_has_unknown_history_and_preserves_expiry(self):
        c=Client();c.force_login(self.member);key=c.session.session_key
        expiry=Session.objects.get(pk=key).expire_date
        c.get(reverse("accounts:profile"),HTTP_ACCEPT="text/html")
        row=Tracked.objects.get(user=self.member)
        self.assertIsNone(row.created_at);self.assertEqual(row.browser,"")
        self.assertEqual(Session.objects.get(pk=key).expire_date,expiry)
        self.assertFalse(AuditEvent.objects.filter(action="auth.login.succeeded").exists())

    def test_bounded_import_and_cleanup_preserve_login_and_audit_history(self):
        c=self.login();key=c.session.session_key
        Session.objects.filter(pk=key).update(expire_date=timezone.now()-timedelta(days=1))
        count=AuditEvent.objects.count();call_command("reconcile_security_sessions",limit=1)
        self.assertEqual(Tracked.objects.get(user=self.member).state,"EXPIRED")
        call_command("clearsessions")
        self.assertEqual(AuditEvent.objects.count(),count)
        self.assertEqual(Tracked.objects.count(),1)

    def test_import_existing_does_not_fabricate_login(self):
        c=Client();c.force_login(self.member)
        self.assertEqual(security.import_existing(1),1)
        self.assertIsNone(Tracked.objects.get().created_at)
        self.assertFalse(AuditEvent.objects.exists())

    def test_session_credentials_not_in_pages_or_exports(self):
        member=self.login();key=member.session.session_key;root=self.root_client()
        for tab in ("overview","sessions","logins","events","audit"):
            url=reverse("administration:security") if tab=="overview" else self.url(tab)
            response=root.get(url);self.assertEqual(response.status_code,200)
            self.assertNotIn(key,response.content.decode())
        response=root.get(reverse("administration:security_export",args=["logins"]))
        self.assertEqual(response.status_code,200);self.assertNotIn(key,response.content.decode())

    def test_member_and_advertiser_global_routes_refused(self):
        c=self.login()
        for tab in ("sessions","logins","events","audit"):
            self.assertEqual(c.get(self.url(tab)).status_code,302)

    def test_restricted_staff_no_security_privileges(self):
        c=self.login(self.staff)
        for tab in ("sessions","logins","events","audit"):
            self.assertEqual(c.get(self.url(tab)).status_code,403)

    def test_summary_permission_does_not_reveal_other_metrics(self):
        self.grant(self.staff,"view_security_summary");c=self.login(self.staff)
        response=c.get(reverse("administration:security"));self.assertEqual(response.status_code,200)
        self.assertNotIn("successful_today",response.context)
        self.assertNotIn("valid_count",response.context)

    def test_view_permission_not_export_permission(self):
        self.grant(self.staff,"view_login_history");c=self.login(self.staff)
        self.assertEqual(c.get(self.url("logins")).status_code,200)
        self.assertEqual(c.get(reverse("administration:security_export",args=["logins"])).status_code,403)

    def test_masked_ip_and_spoofed_forwarded_header(self):
        self.grant(self.staff,"view_login_history");c=self.login(self.staff)
        self.login()
        response=c.get(self.url("logins"));self.assertContains(response,"127.0.0.0/24")
        self.assertNotContains(response,"127.0.0.1</")
        self.assertEqual(security.display_ip("2001:db8:abcd:1234::1"),"2001:db8:abcd::/48")
        from django.test import RequestFactory
        request=RequestFactory().get("/",REMOTE_ADDR="198.51.100.2",HTTP_X_FORWARDED_FOR="203.0.113.9")
        with override_settings(ACCOUNTS_TRUSTED_PROXY_COUNT=0): self.assertEqual(security.client_ip(request),"198.51.100.2")

    def test_user_agent_bounded_and_html_safe(self):
        self.assertEqual(security.reported_device("<script>"*1000)["browser"],"Other")
        self.assertEqual(security.reported_device(None)["device"],"Unknown")

    def test_filters_and_timezone_dates(self):
        self.login();c=self.root_client()
        response=c.get(self.url("logins"),{"outcome":"FAILURE"});self.assertEqual(response.context["page"].paginator.count,0)
        self.assertContains(response,"No matching records.")
        response=c.get(self.url("audit"),{"actor":str(self.member.pk)});self.assertEqual(response.context["page"].paginator.count,1)
        self.assertEqual(c.get(self.url("audit"),{"first":"2020-01-01","last":"2026-12-10"}).status_code,400)
        self.assertEqual(c.get(self.url("audit"),{"actor":"invalid"}).status_code,400)

    def test_csv_formula_and_secret_exclusion(self):
        for value in ("=1"," +SUM(1)","\t@bad","\r-1","\n=1"):
            self.assertTrue(centre.safe_cell(value).startswith("'"))
        c=self.root_client();response=c.get(reverse("administration:security_export",args=["audit"]))
        self.assertEqual(response.status_code,200)
        self.assertTrue(AuditEvent.objects.filter(action="audit.exported",actor_id=self.root.pk).exists())
        self.assertNotIn("identifier_hash",response.content.decode())

    def test_confirmation_and_get_do_not_mutate(self):
        self.login();row=Tracked.objects.get(user=self.member);c=self.root_client()
        url=reverse("administration:security_revoke",args=[row.pk])
        self.assertEqual(c.get(url).status_code,200)
        self.assertEqual(c.post(url,{"reason":"Requested sign out"}).status_code,400)
        row.refresh_from_db();self.assertEqual(row.state,"VALID")
        self.assertEqual(c.post(url,{"reason":"Requested sign out","confirm":"on"}).status_code,302)

    def test_csrf_required(self):
        self.login();row=Tracked.objects.get(user=self.member)
        c=Client(enforce_csrf_checks=True);c.force_login(self.root)
        self.assertEqual(c.post(reverse("administration:security_revoke",args=[row.pk]),{"reason":"Requested sign out","confirm":"on"}).status_code,403)

    def test_audit_immutable(self):
        self.login();row=AuditEvent.objects.get(action="auth.login.succeeded")
        with self.assertRaises(AuditImmutableError): AuditEvent.objects.filter(pk=row.pk).update(actor_id=self.root.pk)
        with self.assertRaises(AuditImmutableError): row.delete()

    def test_actual_group_permission_change_audited_transactionally(self):
        c=self.root_client()
        response=c.post(reverse("admin:auth_group_add"),{"name":"SEC reviewers","permissions":[],"_save":"Save"})
        self.assertEqual(response.status_code,302)
        row=AuditEvent.objects.get(action="authorization.permissions.changed")
        self.assertEqual(row.actor_id,self.root.pk)
        self.assertEqual(row.target_model,"group")

    def test_actual_admin_password_change_audited(self):
        c=self.root_client()
        response=c.post(reverse("admin:auth_user_password_change",args=[self.member.pk]),{"password1":NEW_PASSWORD,"password2":NEW_PASSWORD,"usable_password":"true"})
        self.assertEqual(response.status_code,302)
        self.assertEqual(AuditEvent.objects.get(action="auth.password.changed").target_id,str(self.member.pk))

    def test_export_throttle_and_row_limit(self):
        c=self.root_client()
        with patch("apps.administration.security.reports.EXPORTS_PER_HOUR") as limit:
            limit.is_limited.return_value=True
            self.assertEqual(c.get(reverse("administration:security_export",args=["audit"])).status_code,429)

    def test_deleted_account_does_not_delete_security_history(self):
        self.login();row=Tracked.objects.get(user=self.member);account_id=self.member.pk
        # The existing last-super-admin and business PROTECT rules still apply.
        self.member.delete()
        row.refresh_from_db();self.assertIsNone(row.user_id)
        self.assertEqual(row.account_reference,account_id)
        self.assertTrue(AuditEvent.objects.filter(target_id=str(account_id),action="auth.login.succeeded").exists())
        self.assertFalse(security.can_revoke(self.root, None))

    def test_genuine_failed_password_uses_current_role_filter(self):
        Client().post(reverse("accounts:login"),{"username":self.member.email,"password":"wrong"})
        self.assertEqual(centre.event_query("logins",{"role":"MEMBER"},reports_period()).count(),1)

    def test_phone_edit_on_email_account_preserves_existing_auth_binding(self):
        c=self.login();before=self.member.security_epoch
        self.member.phone_number="+255712222333";self.member.save(update_fields=["phone_number"])
        self.assertEqual(self.member.security_epoch,before)
        self.assertEqual(c.get(reverse("accounts:profile")).status_code,200)

    def test_populated_report_queries_bounded(self):
        c=self.login();row=Tracked.objects.get(user=self.member)
        from uuid import uuid4
        rows=[]
        for index in range(100):
            rows.append(Tracked(user=self.member,account_reference=self.member.pk,account_label=self.member.email,credential_epoch=self.member.security_epoch,expires_at=timezone.now()-timedelta(days=1)))
        Tracked.objects.bulk_create(rows)
        with CaptureQueriesContext(connection) as queries:
            page=centre.Paginator(centre.session_query({},reports_period()),25).page(1)
            for item in page: _=item.user.email
        self.assertLessEqual(len(queries),3)

    def test_english_and_kiswahili(self):
        c=self.root_client()
        for lang in ("en","sw"):
            with translation.override(lang):
                for tab in ("logins","sessions","events","audit"):
                    self.assertEqual(c.get(self.url(tab)).status_code,200)


def reports_period(): return centre.reports.period_from()


class SessionConcurrencyTests(TransactionTestCase):
    def setUp(self):
        cache.clear();self.root=make_user("concurrent-root@example.com",role="SUPER_ADMIN");self.member=make_user("concurrent-member@example.com")
        self.client.post(reverse("accounts:login"),{"username":self.member.email,"password":PASSWORD})

    def test_concurrent_revocations_emit_once(self):
        from apps.memberships.tests.test_concurrency import run_threads
        row=Tracked.objects.get(user=self.member)
        results=run_threads(3,lambda i:security.revoke(self.root,account=self.member,current_reference=None,selected=row.pk,reason="Requested sign out"))
        self.assertEqual(sum(results),1)
        self.assertEqual(AuditEvent.objects.filter(action="auth.session.revoked").count(),1)

    def test_concurrent_save_and_revoke_never_restore_valid_session(self):
        from apps.memberships.tests.test_concurrency import run_threads
        row=Tracked.objects.get(user=self.member);key=row.session_id
        store=SessionStore(session_key=key);dict(store.items());store["ordinary"]=True
        from django.contrib.sessions.backends.base import UpdateError
        def action(index):
            if index: return security.revoke(self.root,account=self.member,current_reference=None,selected=row.pk,reason="Requested sign out")
            try: store.save();return "saved"
            except UpdateError: return "refused"
        results=run_threads(2,action)
        self.assertFalse(any(isinstance(item,Exception) for item in results),results)
        self.assertFalse(Session.objects.filter(pk=key).exists())
        self.assertEqual(security.valid_sessions().count(),0)

    def test_concurrent_activity_and_revoke_cannot_reactivate(self):
        from apps.memberships.tests.test_concurrency import run_threads
        from django.test import RequestFactory
        row=Tracked.objects.get(user=self.member);key=row.session_id
        def action(index):
            if index:return security.revoke(self.root,account=self.member,current_reference=None,selected=row.pk,reason="Requested sign out")
            request=RequestFactory().get("/accounts/profile/",HTTP_ACCEPT="text/html")
            request.user=User.objects.get(pk=self.member.pk);request.session=SessionStore(session_key=key)
            return security.observe(request)
        results=run_threads(2,action)
        self.assertFalse(any(isinstance(item,Exception) for item in results),results)
        row.refresh_from_db();self.assertEqual(row.state,"REVOKED")
        self.assertFalse(Session.objects.filter(pk=key).exists())

    def test_concurrent_throttled_login_history_is_deduplicated(self):
        from apps.memberships.tests.test_concurrency import run_threads
        from django.test import RequestFactory
        def action(index):
            request=RequestFactory().post(reverse("accounts:login"))
            security.failed_login(request,"auth.login.throttled",metadata={"interface":"web","identifier_hash":"a"*32})
            return True
        results=run_threads(4,action)
        self.assertEqual(results,[True]*4)
        self.assertEqual(AuditEvent.objects.filter(action="auth.login.throttled").count(),1)
