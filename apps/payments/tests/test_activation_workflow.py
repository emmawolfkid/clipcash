from django.urls import reverse
from django.core.exceptions import ValidationError

from apps.memberships import services as memberships
from apps.notifications.models import Notification
from apps.payments import manual
from apps.payments.forms import ManualPaymentForm
from .manual_helpers import ManualPaymentTestCase


class ActivationWorkflowTests(ManualPaymentTestCase):
    def test_one_current_fee_across_providers_and_frozen_existing_quotes(self):
        manual.publish_instruction(self.root, method="TIGO", provider_label="Mixx by Yas",
                                   business_number="654321", recipient_name="TEST RECIPIENT", activation_fee=2700)
        subscription = memberships.ensure_activation_pending(self.member)
        self.assertEqual(subscription.price_amount, 2700)
        quote = manual.issue_instructions(self.member, subscription, self.instruction)
        self.assertEqual(quote.amount, 2700)
        manual.publish_instruction(self.root, activation_fee=3500, business_number="123456",
                                   recipient_name="NEW TEST RECIPIENT")
        self.assertEqual(memberships.ensure_activation_plan().price_amount, 3500)
        self.assertEqual(memberships.ensure_activation_pending(self.member).pk, subscription.pk)
        subscription.refresh_from_db(); quote.refresh_from_db()
        self.assertEqual(subscription.price_amount, 2700)
        self.assertEqual(quote.amount, 2700)

    def test_personal_and_wakala_names_and_phone_are_required_in_member_form(self):
        for name in ("Amina Juma", "Wakala Mtaa"):
            with self.subTest(name=name):
                form = ManualPaymentForm({"payer_name": name, "payer_phone": "0781234567"})
                self.assertTrue(form.is_valid(), form.errors)
        for missing in ("payer_name", "payer_phone"):
            values = {"payer_name": "Wakala Mtaa", "payer_phone": "0781234567"}
            del values[missing]
            self.assertIn(missing, ManualPaymentForm(values).errors)

    def test_staff_notice_is_persistent_authorized_and_deduplicated(self):
        subscription = memberships.ensure_activation_pending(self.member)
        claim, created = manual.submit_claim(self.member, subscription, payer_name="Wakala Mtaa",
                                              payer_phone="0781234567")
        self.assertTrue(created)
        notices = Notification.objects.filter(kind="membership.payment_submitted", category=Notification.Category.OPERATIONS)
        self.assertSetEqual(set(notices.values_list("recipient_id", flat=True)), {self.root.pk, self.verifier.pk})
        self.assertTrue(notices.filter(link=reverse("administration:membership_payment", args=[claim.pk])).exists())
        again, created = manual.submit_claim(self.member, subscription, payer_name="Wakala Mtaa",
                                              payer_phone="0781234567")
        self.assertFalse(created)
        self.assertEqual(again.pk, claim.pk)
        self.assertEqual(notices.count(), 2)
        self.assertEqual(claim.payer_name, "Wakala Mtaa")
        subscription.refresh_from_db()
        self.assertEqual(subscription.status, subscription.Status.PENDING)

    def test_new_activation_service_refuses_missing_payer_details(self):
        subscription = memberships.ensure_activation_pending(self.member)
        with self.assertRaises(ValidationError) as caught:
            manual.submit_claim(self.member, subscription)
        self.assertEqual(set(caught.exception.message_dict), {"payer_name", "payer_phone"})
        self.assertFalse(subscription.manual_payments.exists())
