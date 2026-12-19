from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.accounts.tests.helpers import make_user, run_worker
from apps.audit.models import AuditEvent
from apps.payments import services as payments
from apps.payments import simulator
from apps.payments.models import PaymentIntent, SandboxPosting
from apps.payments.tests.helpers import SANDBOX, token
from apps.rewards import services as rewards
from apps.rewards.models import DemoReward
from apps.rewards.tests.helpers import RewardsTestCase
from apps.viewing.models import WatchSession
from apps.wallets import wallet_services
from apps.wallets.models import JournalEntry, Wallet
from apps.withdrawals.models import DemoWithdrawal

DASHBOARD = reverse("dashboard")
ACTIVITY = reverse("activity")


@SANDBOX
@override_settings(VIEWING_MAX_STARTS_PER_HOUR=100)
class MemberExperienceTestCase(RewardsTestCase):
    def counts(self):
        return (DemoReward.objects.count(), WatchSession.objects.count(), Wallet.objects.count(),
                JournalEntry.objects.count(), SandboxPosting.objects.count(), PaymentIntent.objects.count(),
                DemoWithdrawal.objects.count())


class AccessTests(MemberExperienceTestCase):
    def test_access_rules(self):
        self.assertEqual(self.client.get(DASHBOARD).status_code, 302)
        self.assertEqual(self.client.get(ACTIVITY).status_code, 302)
        self.client.force_login(make_user("u@x.example", verified=False))
        self.assertEqual(self.client.get(DASHBOARD).status_code, 200)  # PRD-03A: no confirmation needed.
        self.assertFalse(Wallet.objects.exists())  # Wallets still need a confirmed address (member_eligibility).
        self.client.force_login(self.manager)  # Staff: page works, no member wallet is implied.
        page = self.client.get(DASHBOARD)
        self.assertContains(page, "Not available")
        self.assertFalse(Wallet.objects.exists())

    def test_navigation_structure(self):
        self.client.force_login(self.member)
        page = self.client.get(DASHBOARD)
        content = page.content.decode()
        sidebar = content.split('<nav id="member-menu"', 1)[1].split("</nav>", 1)[0]
        bottom_nav = content.split('<nav class="member-bottom-nav"', 1)[1].split("</nav>", 1)[0]
        for nav in (sidebar, bottom_nav):
            for url in (DASHBOARD, reverse("videos:library"), reverse("transactions"),
                        reverse("accounts:profile")):
                self.assertIn(f'href="{url}"', nav)
            for hidden in (reverse("support:tickets"), reverse("referrals:overview"),
                           reverse("wallets:wallet"), reverse("memberships:plans")):
                self.assertNotIn(f'href="{hidden}"', nav)
        self.assertIn('aria-current="page" href="' + DASHBOARD + '"', sidebar)
        self.assertContains(page, 'aria-controls="member-menu"')
        self.assertContains(page, "js/member-nav.js")
        self.assertContains(page, 'action="' + reverse("accounts:logout") + '"')
        self.assertNotContains(page, reverse("administration:overview"))
        self.assertNotContains(page, "style=")


class SummaryTests(MemberExperienceTestCase):
    def test_empty_states(self):
        newcomer = make_user("new@x.example")
        self.client.force_login(newcomer)
        page = self.client.get(DASHBOARD)
        for text in ("You do not have an active membership.", "Not available", "View withdrawal options"):
            self.assertContains(page, text)
        self.assertNotContains(page, "TZS 0")  # No wallet yet: no figure at all.
        self.assertNotContains(page, "No demo rewards yet")
        self.assertNotContains(page, "No test payments")
        transactions = self.client.get(reverse("transactions"))
        for text in ("No wallet movements have been posted.", "No manual membership payment claims.",
                     "No withdrawal requests.", "No viewing history."):
            self.assertContains(transactions, text)
        self.assertFalse(Wallet.objects.filter(member=newcomer).exists())

    def test_full_member_summary(self):
        self.approved_policy(amount=100)
        session = self.verified_session()
        rewards.evaluate_session(session.pk)
        wallet_services.ensure_wallet(self.member)
        self.client.force_login(self.member)
        page = self.client.get(DASHBOARD)
        self.assertContains(page, "Membership status")
        self.assertContains(page, "Your account is activated")
        self.assertContains(page, "TZS 0")
        self.assertContains(page, "Real rewards are not available yet.")
        history = self.client.get(reverse("rewards:history"))
        self.assertContains(history, "100")
        self.assertContains(history, "Credits are non-cash")
        for misleading in ("Available earnings", "Withdraw now", "Guaranteed", "Cash balance"):
            self.assertNotContains(page, misleading)

    def test_reversal_and_isolation(self):
        self.approved_policy(amount=100)
        reward = rewards.evaluate_session(self.verified_session().pk)
        rewards.reverse_reward(self.root, reward, reason="Duplicate account")
        other = self.new_member("other@x.example")
        self.client.force_login(self.member)
        self.assertContains(self.client.get(reverse("rewards:history")), "Reversed after review.")
        self.client.force_login(other)
        page = self.client.get(DASHBOARD)
        self.assertNotContains(page, "Duplicate account")
        self.assertContains(self.client.get(reverse("rewards:history")), "No credits yet.")
        self.assertEqual(DemoReward.objects.filter(member=other).count(), 0)

    def test_sandbox_payments_are_labelled(self):
        from apps.memberships import services as memberships

        newcomer = make_user("pay@x.example")
        subscription = memberships.choose_plan(newcomer, self.plan)
        intent = payments.create_membership_intent(newcomer, subscription, idempotency_key=token())
        simulator.simulate(self.root, intent, "pay")
        simulator.simulate(self.root, intent, "settle")
        self.client.force_login(newcomer)
        page = self.client.get(reverse("payments:history"))
        self.assertContains(page, intent.reference)
        self.assertContains(page, "test payment intents only")
        self.assertContains(page, "never confirm a real charge or membership activation")
        subscription.refresh_from_db()
        self.assertEqual(subscription.status, "PENDING")  # Never activated by sandbox money.
        membership_page = self.client.get(reverse("memberships:mine"))
        self.assertContains(membership_page, "never activates your membership")

    def test_dashboard_writes_nothing(self):
        self.approved_policy()
        self.verified_session()  # Verified, not yet evaluated: loading pages must not evaluate it.
        before = self.counts()
        audit_before = AuditEvent.objects.count()
        self.client.force_login(self.member)
        for url in (DASHBOARD, ACTIVITY, reverse("transactions"), reverse("accounts:profile"), reverse("wallets:wallet"),
                    reverse("withdrawals:overview"), reverse("rewards:history"), reverse("viewing:list")):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertEqual(self.counts(), before)
        self.assertEqual(AuditEvent.objects.count(), audit_before)

    def test_dashboard_query_count_is_bounded(self):
        self.client.force_login(self.member)

        def count():
            # The test client delivers queued email after every request (DeliveringClient);
            # deliver notices queued by the setup first so only the page is measured.
            run_worker()
            with CaptureQueriesContext(connection) as queries:
                self.assertEqual(self.client.get(DASHBOARD).status_code, 200)
            return len(queries)

        count()
        baseline = count()
        self.approved_policy()
        for index in range(3):
            campaign = self.running_campaign(name=f"Extra {index}")
            self.approved_policy(campaign=campaign)
            rewards.evaluate_session(self.verified_session(campaign=campaign).pk)
        wallet_services.ensure_wallet(self.member)
        grown = count()
        self.assertLessEqual(grown - baseline, 3)  # Fixed overhead (wallet), not per record.
        more = self.running_campaign(name="Extra more")
        self.approved_policy(campaign=more)
        rewards.evaluate_session(self.verified_session(campaign=more).pk)
        self.assertEqual(count(), grown)


class ProfileAndActivityTests(MemberExperienceTestCase):
    def test_profile_security_links(self):
        self.client.force_login(self.member)
        page = self.client.get(reverse("accounts:profile"))
        for url in (reverse("accounts:password_change"), reverse("accounts:password_reset"), reverse("dashboard")):
            self.assertContains(page, f'href="{url}"')
        self.assertContains(page, "Email confirmed")
        self.assertContains(page, "never ask for your password")
        self.assertContains(page, 'aria-label="Breadcrumb"')
        self.assertContains(page, "Account activation")

    def test_activity_is_private_and_safe(self):
        self.approved_policy(amount=100)
        rewards.evaluate_session(self.verified_session().pk)
        wallet = wallet_services.ensure_wallet(self.member)
        wallet_services.place_restriction(self.root, wallet, kind="FRAUD_REVIEW", reason="Secret reviewer note")
        other = self.new_member("other@x.example")
        self.client.force_login(self.member)
        page = self.client.get(ACTIVITY)
        self.assertContains(page, "Wallet placed under review")
        self.assertContains(page, "View verified")
        self.assertContains(page, "(TZS 100, simulated)")
        self.assertNotContains(page, "Secret reviewer note")
        self.assertNotContains(page, self.root.email)
        self.client.force_login(other)
        page = self.client.get(ACTIVITY)
        self.assertNotContains(page, "View verified")
        self.assertNotContains(page, "Wallet placed under review")

