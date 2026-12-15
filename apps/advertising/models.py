"""
Advertisers and campaigns (Phase 05). Use apps.advertising.services.

* Advertisers are organizations. Ordinary verified member accounts join them
  through AdvertiserMembership (OWNER / MANAGER); platform roles and account
  status are never changed by organization membership. Staff accounts cannot
  belong to an organization (no self-approval).
* An organization uses a Phase 04 video only through an explicit staff grant
  (AdvertiserVideo); media is never duplicated.
* Campaign budgets (demo_budget_amount, demo_reward_per_view) are the figures
  approved with the campaign; they are not money. FIN-01: real funding is only
  verified deposits committed through apps.earnings.funding to the campaign's
  restricted ledger account. funding_status becomes VERIFIED only together with
  that ledger entry (funding_entry), which the database checks.
* Approval covers one exact revision: any change returns the campaign to
  DRAFT with a new revision, so it must be reviewed again.

PostgreSQL guards (migration 0002): no deletes, valid status transitions,
ARCHIVED terminal.
"""

from django.conf import settings
from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils.translation import gettext_lazy as _

from apps.core.fields import AmountField
from apps.core.models import BaseModel
from apps.core.money import DEFAULT_CURRENCY


class Organization(BaseModel):
    class Verification(models.TextChoices):
        PENDING = "PENDING", _("Awaiting review")
        APPROVED = "APPROVED", _("Approved")
        REJECTED = "REJECTED", _("Rejected")
        SUSPENDED = "SUSPENDED", _("Suspended")

    display_name = models.CharField(_("display name"), max_length=100)
    legal_name = models.CharField(_("legal name"), max_length=200)
    contact_email = models.EmailField(_("contact email"))
    contact_phone = models.CharField(_("contact phone"), max_length=20, blank=True)
    website = models.URLField(_("website"), max_length=200, blank=True)
    country = models.CharField(_("country"), max_length=2, default="TZ",
                               help_text=_("ISO 3166-1 alpha-2 code, e.g. TZ."))
    # Text references only (no document uploads); visible to the organization
    # and to staff who review advertisers.
    registration_number = models.CharField(_("business registration number"), max_length=50, blank=True)
    tax_id = models.CharField(_("tax identification number (TIN)"), max_length=50, blank=True)
    verification_status = models.CharField(_("verification"), max_length=10, choices=Verification.choices,
                                           default=Verification.PENDING)
    submitted_at = models.DateTimeField(_("submitted for review"), null=True, blank=True)
    reviewed_at = models.DateTimeField(_("reviewed"), null=True, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+", verbose_name=_("reviewed by"))
    review_reason = models.CharField(_("review reason"), max_length=300, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+", verbose_name=_("created by"))

    class Meta:
        verbose_name = _("advertiser")
        verbose_name_plural = _("advertisers")
        ordering = ["display_name"]
        permissions = [
            ("review_advertisers", "Can review and verify advertisers"),
            ("review_campaigns", "Can review and moderate advertising campaigns"),
            ("manage_advertiser_videos", "Can authorize advertisers to use videos"),
            ("manage_campaigns", "Can create and manage campaigns on behalf of advertisers"),
        ]
        indexes = [models.Index(fields=["verification_status", "submitted_at"], name="adv_org_review_idx")]
        constraints = [
            models.UniqueConstraint(Lower("display_name"), name="adv_org_name_ci_unique",
                                    violation_error_message=_("An advertiser with this name already exists.")),
            models.CheckConstraint(condition=~Q(display_name="") & ~Q(legal_name=""), name="adv_org_names_not_blank"),
            models.CheckConstraint(condition=Q(country__regex=r"^[A-Z]{2}$"), name="adv_org_country_code"),
            models.CheckConstraint(condition=Q(verification_status__in=["PENDING", "APPROVED", "REJECTED",
                                                                        "SUSPENDED"]),
                                   name="adv_org_verification_valid"),
            models.CheckConstraint(
                condition=Q(verification_status="PENDING") | (Q(reviewed_at__isnull=False)
                                                              & Q(reviewed_by__isnull=False)),
                name="adv_org_decision_recorded"),
        ]

    def __str__(self):
        return self.display_name

    @property
    def is_approved(self):
        return self.verification_status == self.Verification.APPROVED


class AdvertiserMembership(BaseModel):
    class Role(models.TextChoices):
        OWNER = "OWNER", _("Owner")
        MANAGER = "MANAGER", _("Campaign manager")

    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="memberships")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="advertiser_memberships")
    role = models.CharField(_("role"), max_length=10, choices=Role.choices, default=Role.MANAGER)
    is_active = models.BooleanField(_("active"), default=True)
    removed_at = models.DateTimeField(_("removed"), null=True, blank=True)

    class Meta:
        verbose_name = _("advertiser team member")
        verbose_name_plural = _("advertiser team members")
        constraints = [
            models.UniqueConstraint(fields=["organization", "user"], condition=Q(is_active=True),
                                    name="adv_member_active_unique"),
            models.CheckConstraint(condition=Q(role__in=["OWNER", "MANAGER"]), name="adv_member_role_valid"),
            models.CheckConstraint(condition=Q(is_active=True, removed_at__isnull=True)
                                   | Q(is_active=False, removed_at__isnull=False),
                                   name="adv_member_removed_consistent"),
        ]

    def __str__(self):
        return f"{self.user} @ {self.organization}"


class AdvertiserInvitation(BaseModel):
    class Status(models.TextChoices):
        PENDING = "PENDING", _("Pending")
        ACCEPTED = "ACCEPTED", _("Accepted")
        DECLINED = "DECLINED", _("Declined")
        REVOKED = "REVOKED", _("Revoked")

    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="invitations")
    email = models.EmailField(_("email"))
    role = models.CharField(_("role"), max_length=10, choices=AdvertiserMembership.Role.choices,
                            default=AdvertiserMembership.Role.MANAGER)
    status = models.CharField(_("status"), max_length=10, choices=Status.choices, default=Status.PENDING)
    invited_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    expires_at = models.DateTimeField(_("expires"))
    responded_at = models.DateTimeField(_("responded"), null=True, blank=True)

    class Meta:
        verbose_name = _("advertiser invitation")
        constraints = [
            models.UniqueConstraint(F("organization"), Lower("email"), condition=Q(status="PENDING"),
                                    name="adv_invite_pending_unique"),
            models.CheckConstraint(condition=Q(role__in=["OWNER", "MANAGER"]), name="adv_invite_role_valid"),
        ]

    def __str__(self):
        return f"{self.email} → {self.organization}"


class AdvertiserVideo(BaseModel):
    """Staff grant: this organization may use this Phase 04 video in campaigns."""

    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="video_grants")
    video = models.ForeignKey("videos.Video", on_delete=models.PROTECT, related_name="advertiser_grants")
    granted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    revoked_at = models.DateTimeField(_("revoked"), null=True, blank=True)
    revoked_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                   related_name="+")

    class Meta:
        verbose_name = _("advertiser video")
        constraints = [
            models.UniqueConstraint(fields=["organization", "video"], condition=Q(revoked_at__isnull=True),
                                    name="adv_video_grant_unique"),
        ]

    def __str__(self):
        return f"{self.video} → {self.organization}"


class Campaign(BaseModel):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", _("Draft")
        SUBMITTED = "SUBMITTED", _("Awaiting review")
        REJECTED = "REJECTED", _("Changes requested")
        SCHEDULED = "SCHEDULED", _("Approved, scheduled")
        ACTIVE = "ACTIVE", _("Active")
        PAUSED = "PAUSED", _("Paused")
        COMPLETED = "COMPLETED", _("Completed")
        CANCELLED = "CANCELLED", _("Cancelled")
        ARCHIVED = "ARCHIVED", _("Archived")

    class Kind(models.TextChoices):
        VIDEO_VIEW = "VIDEO_VIEW", _("Sponsored video view")
        PROMOTIONAL = "PROMOTIONAL", _("Promotional advertising (no viewing rewards)")

    class Funding(models.TextChoices):
        # FIN-01: UNFUNDED, or VERIFIED with the campaign.funding_committed entry that funded it
        # (migration 0004). The other values are reserved and refused by the database.
        UNFUNDED = "UNFUNDED", _("Not funded")
        PENDING_RECONCILIATION = "PENDING_RECONCILIATION", _("Awaiting reconciliation")
        VERIFIED = "VERIFIED", _("Funding verified")
        REJECTED = "REJECTED", _("Funding rejected")

    organization = models.ForeignKey(Organization, on_delete=models.PROTECT, related_name="campaigns")
    name = models.CharField(_("name"), max_length=120)
    description = models.TextField(_("description"), max_length=2000, blank=True)
    kind = models.CharField(_("campaign type"), max_length=12, choices=Kind.choices, default=Kind.VIDEO_VIEW)
    video = models.ForeignKey("videos.Video", on_delete=models.PROTECT, related_name="campaigns", null=True, blank=True)
    starts_at = models.DateTimeField(_("starts"))
    ends_at = models.DateTimeField(_("ends"))
    # Targeting: empty = any member with an active membership.
    target_plans = models.ManyToManyField("memberships.MembershipPlan", blank=True, related_name="+",
                                          verbose_name=_("membership plans"))
    max_views_per_member = models.PositiveSmallIntegerField(_("views per member"), default=1)
    # Demonstration figures (whole shillings). Not money, never in the ledger.
    demo_budget_amount = AmountField(_("demo budget (TZS)"), non_negative=True)
    demo_reward_per_view = AmountField(_("demo reward per view (TZS)"), non_negative=True)
    demo_currency = models.CharField(_("currency"), max_length=3, default=DEFAULT_CURRENCY)
    funding_status = models.CharField(_("funding"), max_length=24, choices=Funding.choices,
                                      default=Funding.UNFUNDED)
    funding_entry = models.ForeignKey("wallets.JournalEntry", null=True, blank=True, on_delete=models.PROTECT,
                                      related_name="+", verbose_name=_("first funding entry"))

    status = models.CharField(_("status"), max_length=10, choices=Status.choices, default=Status.DRAFT)
    revision = models.PositiveIntegerField(_("revision"), default=1)
    approved_revision = models.PositiveIntegerField(_("approved revision"), null=True, blank=True)
    submitted_at = models.DateTimeField(_("submitted"), null=True, blank=True)
    reviewed_at = models.DateTimeField(_("reviewed"), null=True, blank=True)
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT,
                                    related_name="+")
    review_notes = models.CharField(_("review notes"), max_length=500, blank=True)
    activated_at = models.DateTimeField(_("activated"), null=True, blank=True)
    paused_by_staff = models.BooleanField(_("paused by staff"), default=False)
    completed_at = models.DateTimeField(_("completed"), null=True, blank=True)
    cancelled_at = models.DateTimeField(_("cancelled"), null=True, blank=True)
    archived_at = models.DateTimeField(_("archived"), null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="+")

    class Meta:
        verbose_name = _("campaign")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["organization", "status"], name="adv_campaign_org_idx"),
            models.Index(fields=["status", "submitted_at"], name="adv_campaign_review_idx"),
            models.Index(fields=["status", "starts_at", "ends_at"], name="adv_campaign_schedule_idx"),
        ]
        constraints = [
            models.CheckConstraint(condition=~Q(name=""), name="adv_campaign_name_not_blank"),
            models.CheckConstraint(condition=Q(kind="PROMOTIONAL", video__isnull=True) |
                                   Q(kind="VIDEO_VIEW", video__isnull=False), name="adv_campaign_video_kind"),
            models.CheckConstraint(condition=Q(ends_at__gt=F("starts_at")), name="adv_campaign_dates_ordered"),
            models.CheckConstraint(condition=Q(max_views_per_member__gte=1, max_views_per_member__lte=10),
                                   name="adv_campaign_frequency_range"),
            models.CheckConstraint(condition=(Q(kind="VIDEO_VIEW", demo_budget_amount__gt=0, demo_reward_per_view__gt=0)
                                   & Q(demo_reward_per_view__lte=F("demo_budget_amount")))
                                   | Q(kind="PROMOTIONAL", demo_budget_amount=0, demo_reward_per_view=0, video__isnull=True),
                                   name="adv_campaign_demo_budget_valid"),
            models.CheckConstraint(condition=Q(demo_currency="TZS"), name="adv_campaign_currency_supported"),
            # FIN-01 financial firewall: VERIFIED only with the ledger entry that committed verified funds
            # (the database also checks that entry's type and campaign, migration 0004).
            models.CheckConstraint(condition=(Q(funding_status="UNFUNDED") & Q(funding_entry__isnull=True))
                                   | (Q(funding_status="VERIFIED") & Q(funding_entry__isnull=False)),
                                   name="adv_campaign_funding_evidence"),
            models.CheckConstraint(condition=Q(status__in=["DRAFT", "SUBMITTED", "REJECTED", "SCHEDULED", "ACTIVE",
                                                           "PAUSED", "COMPLETED", "CANCELLED", "ARCHIVED"]),
                                   name="adv_campaign_status_valid"),
            # Approved states always run exactly the reviewed revision.
            models.CheckConstraint(
                condition=~Q(status__in=["SCHEDULED", "ACTIVE", "PAUSED", "COMPLETED"])
                | (Q(approved_revision=F("revision")) & Q(reviewed_at__isnull=False) & Q(reviewed_by__isnull=False)),
                name="adv_campaign_approved_revision"),
            models.CheckConstraint(condition=~Q(status="ACTIVE") | Q(activated_at__isnull=False),
                                   name="adv_campaign_active_has_time"),
            models.CheckConstraint(condition=~Q(status="ARCHIVED") | Q(archived_at__isnull=False),
                                   name="adv_campaign_archived_has_time"),
        ]

    def __str__(self):
        return self.name

    @property
    def is_editable(self):
        return self.status in (self.Status.DRAFT, self.Status.REJECTED)

    @property
    def financially_eligible(self):
        """Real-money eligibility: verified committed funding and real-money rewards switched on."""
        from apps.core import features

        return self.funding_status == self.Funding.VERIFIED and features.is_enabled("real_money_rewards")

    @property
    def demo_view_capacity(self):
        return self.demo_budget_amount // self.demo_reward_per_view if self.demo_reward_per_view else 0


class Advertisement(BaseModel):
    """Reviewed promotional configuration; never a watch session or financial entry."""

    class Type(models.TextChoices):
        PICTURE = "PICTURE", _("Picture")
        VIDEO = "VIDEO", _("Video")

    class Placement(models.TextChoices):
        PRE_ROLL = "PRE_ROLL", _("Before member video")
        MID_ROLL = "MID_ROLL", _("During member video")
        POST_ROLL = "POST_ROLL", _("After member video")
        BANNER = "BANNER", _("Rotating sponsored banner")

    class Status(models.TextChoices):
        DRAFT = "DRAFT", _("Draft")
        SUBMITTED = "SUBMITTED", _("Awaiting review")
        APPROVED = "APPROVED", _("Approved")
        PUBLISHED = "PUBLISHED", _("Published")
        PAUSED = "PAUSED", _("Paused")
        REJECTED = "REJECTED", _("Changes requested")
        ENDED = "ENDED", _("Ended")
        ARCHIVED = "ARCHIVED", _("Archived")

    campaign = models.ForeignKey(Campaign, on_delete=models.PROTECT, related_name="advertisements")
    name = models.CharField(_("Advertisement name"), max_length=120)
    title = models.CharField(_("Advertisement title"), max_length=150)
    description = models.CharField(_("Short promotional description"), max_length=500, blank=True)
    media_type = models.CharField(_("Advertisement type"), max_length=7, choices=Type.choices)
    # Private storage key, never a URL or a user-supplied filesystem path.
    image_key = models.CharField(max_length=80, blank=True, editable=False)
    video = models.ForeignKey("videos.Video", on_delete=models.PROTECT, related_name="advertisements",
                              null=True, blank=True)
    placement = models.CharField(_("Advertisement placement"), max_length=9, choices=Placement.choices)
    starts_at = models.DateTimeField(_("Starts"))
    ends_at = models.DateTimeField(_("Ends"))
    destination_url = models.URLField(_("Destination URL"), max_length=500, blank=True)
    cta_label = models.CharField(_("Call-to-action label"), max_length=50, blank=True)
    display_seconds = models.PositiveSmallIntegerField(_("Picture display duration (seconds)"), default=10)
    priority = models.PositiveSmallIntegerField(_("Placement priority"), default=100)
    rotation_enabled = models.BooleanField(_("Eligible for rotation"), default=True)
    frequency_limit = models.PositiveSmallIntegerField(_("Maximum advertisements per member session"), default=3)
    skip_after_seconds = models.PositiveSmallIntegerField(_("Allow skip after (seconds)"), null=True, blank=True)
    midroll_after_seconds = models.PositiveSmallIntegerField(_("Mid-roll starts after (seconds)"), null=True, blank=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT, editable=False)
    revision = models.PositiveIntegerField(default=1, editable=False)
    approved_revision = models.PositiveIntegerField(null=True, blank=True, editable=False)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    configured_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)
    review_notes = models.CharField(max_length=500, blank=True)
    last_selected_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["status", "placement", "starts_at", "ends_at"], name="adv_creative_delivery_idx"),
                   models.Index(fields=["status", "placement", "priority", "last_selected_at"], name="ad_rotation_order_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(ends_at__gt=F("starts_at")), name="adv_creative_dates"),
            models.CheckConstraint(condition=~Q(name="") & ~Q(title=""), name="adv_creative_names"),
            models.CheckConstraint(condition=~Q(status__in=["SUBMITTED", "APPROVED", "PUBLISHED", "PAUSED"]) |
                                   (Q(media_type="PICTURE") & ~Q(image_key="")) |
                                   Q(media_type="VIDEO", video__isnull=False), name="adv_creative_media_required"),
            models.CheckConstraint(condition=Q(media_type__in=["PICTURE", "VIDEO"]), name="adv_creative_type"),
            models.CheckConstraint(condition=Q(placement__in=["PRE_ROLL", "MID_ROLL", "POST_ROLL", "BANNER"]), name="adv_creative_placement"),
            models.CheckConstraint(condition=~Q(placement="BANNER") | Q(media_type="PICTURE"), name="adv_creative_banner_picture"),
            models.CheckConstraint(condition=(Q(media_type="PICTURE", video__isnull=True) | Q(media_type="VIDEO", image_key="")), name="adv_creative_media_exclusive"),
            models.CheckConstraint(condition=Q(display_seconds__gte=3, display_seconds__lte=60, priority__lte=1000, frequency_limit__gte=1, frequency_limit__lte=10), name="adv_creative_bounds"),
            models.CheckConstraint(condition=Q(status__in=["DRAFT", "SUBMITTED", "APPROVED", "PUBLISHED", "PAUSED", "REJECTED", "ENDED", "ARCHIVED"]), name="adv_creative_status"),
            models.CheckConstraint(condition=~Q(status__in=["APPROVED", "PUBLISHED", "PAUSED"]) | Q(approved_revision=F("revision"), approved_revision__isnull=False, reviewed_by__isnull=False, reviewed_at__isnull=False), name="adv_creative_reviewed"),
        ]

    def __str__(self):
        return self.name

    @property
    def organization(self):
        return self.campaign.organization

    @property
    def is_editable(self):
        return self.status in (self.Status.DRAFT, self.Status.REJECTED)


class AdvertisementSession(BaseModel):
    """Two-hour, authenticated browser session; no reward or billing relationship."""
    member = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="advertisement_sessions")
    browser_digest = models.CharField(max_length=64, editable=False)
    expires_at = models.DateTimeField()
    window_started_at = models.DateTimeField()
    window_requests = models.PositiveSmallIntegerField(default=0)

    class Meta:
        indexes = [models.Index(fields=["member", "browser_digest", "expires_at"], name="ad_session_member_idx"),
                   models.Index(fields=["expires_at"], name="ad_session_expiry_idx")]
        constraints = [models.CheckConstraint(condition=Q(expires_at__gt=F("created_at")), name="ad_session_expiry")]


class AdvertisementContext(BaseModel):
    session = models.ForeignKey(AdvertisementSession, on_delete=models.CASCADE, related_name="contexts")
    video = models.ForeignKey("videos.Video", on_delete=models.PROTECT, related_name="advertisement_contexts")
    original_started_at = models.DateTimeField(null=True, blank=True)
    original_completed_at = models.DateTimeField(null=True, blank=True)
    last_position_ms = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["session", "video"], name="ad_context_video_unique")]


class AdvertisementDelivery(BaseModel):
    class State(models.TextChoices):
        SELECTED = "SELECTED", _("Selected")
        PRESENTED = "PRESENTED", _("Presented")
        STARTED = "STARTED", _("Started")
        COMPLETED = "COMPLETED", _("Completed")
        SKIPPED = "SKIPPED", _("Skipped")
        FAILED = "FAILED", _("Failed")

    context = models.ForeignKey(AdvertisementContext, on_delete=models.CASCADE, related_name="deliveries")
    advertisement = models.ForeignKey(Advertisement, on_delete=models.PROTECT, related_name="deliveries")
    revision = models.PositiveIntegerField()
    placement = models.CharField(max_length=9, choices=Advertisement.Placement.choices)
    slot = models.PositiveSmallIntegerField(default=0)
    state = models.CharField(max_length=10, choices=State.choices, default=State.SELECTED)
    expires_at = models.DateTimeField()
    presented_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    clicked_at = models.DateTimeField(null=True, blank=True)
    last_sequence = models.PositiveSmallIntegerField(default=0)
    last_position_ms = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["context", "placement", "slot"], name="ad_delivery_slot_unique"),
            models.CheckConstraint(condition=Q(placement__in=["PRE_ROLL", "MID_ROLL", "POST_ROLL", "BANNER"]), name="ad_delivery_placement"),
            models.CheckConstraint(condition=Q(state__in=["SELECTED", "PRESENTED", "STARTED", "COMPLETED", "SKIPPED", "FAILED"]), name="ad_delivery_state"),
            models.CheckConstraint(condition=Q(expires_at__gt=F("created_at")), name="ad_delivery_expiry"),
            models.CheckConstraint(condition=Q(placement="BANNER") | Q(slot=0), name="ad_delivery_timed_once"),
        ]
        indexes = [models.Index(fields=["advertisement", "context"], name="ad_delivery_frequency_idx")]


class AdvertisementRotation(models.Model):
    """One mutex per placement, shared across members and application processes."""
    placement = models.CharField(primary_key=True, max_length=9, choices=Advertisement.Placement.choices)


class AdvertisementAnalyticsCoverage(models.Model):
    """Start of durable collection, never a backfill of ADS-02 coordination."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    started_at = models.DateTimeField()


class AdvertisementPerformance(models.Model):
    """Transactional projection of immutable events; independent of lease cleanup.

    IDs/names are historical snapshots. No member FK, cookie, URL or provider ID.
    Each timestamp can be set only once by the owning event service.
    """
    id = models.UUIDField(primary_key=True, editable=False)  # delivery identifier
    advertisement_id = models.UUIDField(editable=False)
    revision = models.PositiveIntegerField(editable=False)
    campaign_id = models.UUIDField(editable=False)
    organization_id = models.UUIDField(editable=False)
    advertisement_name = models.CharField(max_length=120)
    campaign_name = models.CharField(max_length=120)
    organization_name = models.CharField(max_length=100)
    placement = models.CharField(max_length=9, choices=Advertisement.Placement.choices)
    media_type = models.CharField(max_length=7, choices=Advertisement.Type.choices)
    audience_key = models.CharField(max_length=64, editable=False)
    selected_at = models.DateTimeField()
    presented_at = models.DateTimeField(null=True)
    started_at = models.DateTimeField(null=True)
    completed_at = models.DateTimeField(null=True)
    skipped_at = models.DateTimeField(null=True)
    clicked_at = models.DateTimeField(null=True)
    failed_at = models.DateTimeField(null=True)

    class Meta:
        indexes = [models.Index(fields=["selected_at"], name="ad_perf_selected_idx"),
                   models.Index(fields=["presented_at", "audience_key"], name="ad_perf_audience_idx"),
                   models.Index(fields=["organization_id", "selected_at"], name="ad_perf_org_idx"),
                   models.Index(fields=["campaign_id", "selected_at"], name="ad_perf_campaign_idx"),
                   models.Index(fields=["advertisement_id", "revision"], name="ad_perf_revision_idx"),
                   models.Index(fields=["organization_id", "presented_at"], name="ad_perf_org_present_idx"),
                   models.Index(fields=["campaign_id", "presented_at"], name="ad_perf_camp_present_idx"),
                   models.Index(fields=["advertisement_id", "presented_at"], name="ad_perf_ad_present_idx")]
        constraints = [
            models.CheckConstraint(condition=Q(revision__gte=1), name="ad_perf_revision"),
            models.CheckConstraint(condition=Q(placement__in=Advertisement.Placement.values), name="ad_perf_placement"),
            models.CheckConstraint(condition=Q(media_type__in=Advertisement.Type.values), name="ad_perf_type"),
            models.CheckConstraint(condition=Q(started_at__isnull=True) | Q(media_type="VIDEO", presented_at__isnull=False), name="ad_perf_started"),
            models.CheckConstraint(condition=Q(completed_at__isnull=True) | Q(media_type="VIDEO", started_at__isnull=False) | Q(media_type="PICTURE", presented_at__isnull=False), name="ad_perf_completed"),
            models.CheckConstraint(condition=Q(skipped_at__isnull=True) | Q(media_type="VIDEO", started_at__isnull=False), name="ad_perf_skipped"),
            models.CheckConstraint(condition=Q(clicked_at__isnull=True) | Q(presented_at__isnull=False), name="ad_perf_clicked"),
            models.CheckConstraint(condition=Q(completed_at__isnull=True) | Q(skipped_at__isnull=True), name="ad_perf_terminal"),
        ]


class AdvertisementPerformanceEvent(models.Model):
    """Immutable source records: at most seven canonical events per delivery.

    PROTECT deliberately prevents a projection cleanup from erasing history.
    No automatic deletion policy is introduced for durable analytics.
    """
    performance = models.ForeignKey(AdvertisementPerformance, on_delete=models.PROTECT, related_name="events")
    kind = models.CharField(max_length=10)
    sequence = models.PositiveSmallIntegerField()
    occurred_at = models.DateTimeField()

    class Meta:
        constraints = [models.UniqueConstraint(fields=["performance", "kind"], name="ad_event_kind_unique"),
                       models.UniqueConstraint(fields=["performance", "sequence"], name="ad_event_sequence_unique"),
                       models.CheckConstraint(condition=Q(sequence__lte=100), name="ad_event_sequence_bound"),
                       models.CheckConstraint(condition=Q(kind="selected", sequence=0) | (~Q(kind="selected") & Q(sequence__gte=1)), name="ad_event_initial_sequence"),
                       models.CheckConstraint(condition=Q(kind__in=["selected", "presented", "started", "completed", "skipped", "click", "failed"]), name="ad_event_kind")]
