from django.urls import path

from . import views
from . import delivery_views
from .performance_views import PerformanceView
from .creative_views import AdvertisementView

app_name = "advertising"

urlpatterns = [
    path("<uuid:organization_id>/performance/", PerformanceView.as_view(staff_surface=False), name="performance"),
    path("<uuid:organization_id>/performance/export/", PerformanceView.as_view(staff_surface=False, export=True), name="performance_export"),
    path("delivery/", delivery_views.api, name="delivery"),
    path("delivery/<uuid:pk>/media/", delivery_views.media, name="delivery_media"),
    path("advertisements/", AdvertisementView.as_view(staff_surface=False), name="advertisements"),
    path("advertisements/new/", AdvertisementView.as_view(page="create", staff_surface=False), name="advertisement_create"),
    path("advertisements/<uuid:pk>/", AdvertisementView.as_view(page="detail", staff_surface=False), name="advertisement"),
    path("advertisements/<uuid:pk>/edit/", AdvertisementView.as_view(page="edit", staff_surface=False), name="advertisement_edit"),
    path("advertisements/<uuid:pk>/picture/", AdvertisementView.as_view(page="media", staff_surface=False), name="advertisement_media"),
    path("", views.HomeView.as_view(), name="home"),
    path("new/", views.OnboardView.as_view(), name="onboard"),
    path("invitations/<uuid:invitation_id>/<str:response>/", views.InvitationResponseView.as_view(),
         name="invitation"),
    path("<uuid:organization_id>/", views.OrganizationView.as_view(), name="organization"),
    path("<uuid:organization_id>/profile/", views.ProfileView.as_view(), name="profile"),
    path("<uuid:organization_id>/team/", views.TeamView.as_view(), name="team"),
    path("<uuid:organization_id>/team/<str:change>/<uuid:item_id>/", views.TeamChangeView.as_view(),
         name="team_change"),
    path("<uuid:organization_id>/campaigns/", views.CampaignListView.as_view(), name="campaigns"),
    path("<uuid:organization_id>/reports/", views.ReportsView.as_view(), name="reports"),
    path("<uuid:organization_id>/reports/export/", views.ReportsExportView.as_view(), name="reports_export"),
    path("<uuid:organization_id>/creatives/", views.CreativesView.as_view(), name="creatives"),
    path("<uuid:organization_id>/campaigns/new/", views.CampaignCreateView.as_view(), name="campaign_create"),
    path("<uuid:organization_id>/campaigns/<uuid:campaign_id>/", views.CampaignDetailView.as_view(),
         name="campaign"),
    path("<uuid:organization_id>/campaigns/<uuid:campaign_id>/edit/", views.CampaignEditView.as_view(),
         name="campaign_edit"),
    path("<uuid:organization_id>/campaigns/<uuid:campaign_id>/<str:action>/", views.CampaignActionView.as_view(),
         name="campaign_action"),
]
