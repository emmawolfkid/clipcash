from django.contrib import admin
from django.urls import include, path

from apps.core.language import set_language
from apps.core.views import HomeView, MemberActivityView, MemberDashboardView, MemberTransactionsView, favicon

urlpatterns = [
    path("", HomeView.as_view(), name="home"),
    path("favicon.ico", favicon, name="favicon"),
    path("admin/", admin.site.urls),
    path("accounts/", include("apps.accounts.urls")),
    path("memberships/", include("apps.memberships.urls")),
    path("videos/", include("apps.videos.urls")),
    path("advertisers/", include("apps.advertising.urls")),
    path("watch/", include("apps.viewing.urls")),
    path("rewards/", include("apps.rewards.urls")),
    path("payments/", include("apps.payments.urls")),
    path("wallet/", include("apps.wallets.urls")),
    path("withdrawals/", include("apps.withdrawals.urls")),
    path("referrals/", include("apps.referrals.urls")),
    path("manage/", include("apps.administration.urls")),
    path("notifications/", include("apps.notifications.urls")),
    path("support/", include("apps.support.urls")),
    path("dashboard/", MemberDashboardView.as_view(), name="dashboard"),
    path("dashboard/activity/", MemberActivityView.as_view(), name="activity"),
    path("dashboard/transactions/", MemberTransactionsView.as_view(), name="transactions"),
    # ACC-01: the same set_language URL and name; it also saves the choice on the signed-in account.
    path("i18n/setlang/", set_language, name="set_language"),
    path("i18n/", include("django.conf.urls.i18n")),
]
