"""
Central feature flags.

Every flag has an explicit default. Business flags are stored on
SiteConfiguration and can be changed only by Super Administrators (see
apps.core.services). Financial flags have no storage and no admin override.
live_payments is locked off in code. FIN-02: withdrawals needs DJANGO_WITHDRAWALS
and DJANGO_WITHDRAWALS_APPROVED; withdrawal_settlement only the approval. REF-01:
referral_rewards needs DJANGO_REFERRAL_REWARDS and DJANGO_REFERRAL_REWARDS_APPROVED;
referral_settlement only the approval. FIN-01: real_money_rewards
is off unless the deployment sets BOTH DJANGO_REAL_MONEY_REWARDS (the switch)
and DJANGO_REAL_MONEY_REWARDS_APPROVED (the recorded operational, legal and
accounting approval), and never in a restricted demonstration.

Flags marked ``demo_restricted`` are also off while the environment-owned
RESTRICTED_DEMO_MODE setting is on, whatever the stored value.
"""

from dataclasses import dataclass
from functools import wraps

from django.conf import settings
from django.http import Http404
from django.utils.translation import gettext_lazy as _

from .services import get_site_configuration


class UnknownFeatureError(LookupError):
    """A feature name that is not registered (a programming error)."""


@dataclass(frozen=True)
class Feature:
    key: str
    label: str
    default: bool
    config_field: str | None = None
    financial: bool = False
    demo_restricted: bool = False
    # Environment-owned switch (a settings name) instead of a SiteConfiguration field.
    setting: str | None = None
    # Settings name that must also be True (an explicit, reviewed approval).
    requires_setting: str | None = None

    @property
    def locked(self):
        return self.config_field is None and self.setting is None


FEATURES = {
    feature.key: feature
    for feature in (
        Feature("registration", _("Public registration"), True, "registration_enabled", demo_restricted=True,
                requires_setting="PUBLIC_REGISTRATION_APPROVED"),
        Feature("memberships", _("Membership features"), False, "memberships_enabled"),
        Feature("videos", _("Video features"), False, "videos_enabled"),
        Feature("advertisers", _("Advertiser features"), False, "advertisers_enabled"),
        Feature("advertisement_delivery", _("Automatic advertisement delivery"), False, "advertisement_delivery_enabled"),
        # FIN-01: environment-owned and approval-gated; no field and no admin control.
        Feature("real_money_rewards", _("Real-money rewards"), False, financial=True, demo_restricted=True,
                setting="REAL_MONEY_REWARDS_ENABLED", requires_setting="REAL_MONEY_REWARDS_APPROVED"),
        # Locked: no field, no setting, no admin control.
        Feature("live_payments", _("Live payments"), False, financial=True),
        # FIN-02: new withdrawal requests and payout processing need BOTH environment settings.
        Feature("withdrawals", _("Withdrawals and payouts"), False, financial=True, demo_restricted=True,
                setting="WITHDRAWALS_ENABLED", requires_setting="WITHDRAWALS_APPROVED"),
        # FIN-02: settling obligations that already exist (verifying recorded payouts, releasing
        # reservations, reconciliation) needs only the approval, so switching new withdrawals off
        # never strands money that is already reserved.
        Feature("withdrawal_settlement", _("Settlement of existing withdrawals"), False, financial=True,
                demo_restricted=True, setting="WITHDRAWALS_APPROVED"),
        # REF-01: new referral rewards (funded by the verified marketing budget) need BOTH settings.
        # Referral tracking needs neither: switching tracking on never enables money.
        Feature("referral_rewards", _("Referral rewards"), False, financial=True, demo_restricted=True,
                setting="REFERRAL_REWARDS_ENABLED", requires_setting="REFERRAL_REWARDS_APPROVED"),
        # REF-01: clearing or reversing referral rewards that already exist, and releasing unused
        # budget, needs only the approval, so pausing new rewards never strands an obligation.
        Feature("referral_settlement", _("Settlement of existing referral rewards"), False, financial=True,
                demo_restricted=True, setting="REFERRAL_REWARDS_APPROVED"),
        # PAY-01: real membership fees paid manually (Airtel Lipa) and verified by staff.
        # Environment-owned, off by default and never on in a restricted demonstration.
        # Not one of the locked FINANCIAL_FEATURES: it moves no money out of ClipCash and
        # funds nothing but membership revenue. See apps.payments.manual.
        Feature("manual_membership_payments", _("Manual membership payments (staff verified)"), False,
                demo_restricted=True, setting="MANUAL_MEMBERSHIP_PAYMENTS_ENABLED"),
    )
}

FINANCIAL_FEATURES = frozenset(key for key, feature in FEATURES.items() if feature.financial)


def get_feature(key):
    try:
        return FEATURES[key]
    except KeyError:
        raise UnknownFeatureError(f"Unknown feature flag: {key!r}") from None


def is_enabled(key, config=None):
    feature = get_feature(key)
    if feature.locked or (feature.financial and feature.setting is None):
        return False
    if feature.demo_restricted and settings.RESTRICTED_DEMO_MODE:
        return False  # Before the configuration lookup: no stored value can override it.
    if feature.requires_setting and getattr(settings, feature.requires_setting, False) is not True:
        return False
    if feature.setting is not None:
        return getattr(settings, feature.setting, False) is True
    config = config if config is not None else get_site_configuration()
    value = getattr(config, feature.config_field, feature.default)
    return value if isinstance(value, bool) else feature.default


def feature_states(config=None):
    config = config if config is not None else get_site_configuration()
    return {key: is_enabled(key, config) for key in FEATURES}


def feature_required(key):
    """View decorator: 404 when the feature is disabled."""
    get_feature(key)  # Fail at import time for typos.

    def decorator(view_func):
        @wraps(view_func)
        def wrapper(request, *args, **kwargs):
            if not is_enabled(key):
                raise Http404
            return view_func(request, *args, **kwargs)

        return wrapper

    return decorator
