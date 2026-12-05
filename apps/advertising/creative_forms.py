from django import forms
from django.utils.translation import gettext_lazy as _

from . import creatives, services
from .models import Advertisement, Campaign
from .forms import DATETIME_FORMAT


class AdvertisementForm(forms.ModelForm):
    picture = forms.FileField(label=_("Upload picture"), required=False,
                              widget=forms.ClearableFileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}))
    starts_at = forms.DateTimeField(label=_("Starts"), input_formats=[DATETIME_FORMAT],
        widget=forms.DateTimeInput(format=DATETIME_FORMAT, attrs={"type": "datetime-local"}))
    ends_at = forms.DateTimeField(label=_("Ends"), input_formats=[DATETIME_FORMAT],
        widget=forms.DateTimeInput(format=DATETIME_FORMAT, attrs={"type": "datetime-local"}))

    class Meta:
        model = Advertisement
        fields = list(creatives.FIELDS)
        widgets = {"description": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, campaign, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["video"].queryset = services.granted_videos(campaign.organization)
        self.fields["video"].label_from_instance = lambda video: f"{video.title} — {video.get_processing_status_display()} · {video.get_publication_status_display()}"
        self.fields["display_seconds"].min_value = 3
        self.fields["display_seconds"].max_value = 60
        self.fields["display_seconds"].required = False
        self.fields["priority"].max_value = 1000
        self.fields["frequency_limit"].min_value = 1
        self.fields["frequency_limit"].max_value = 10
        self.basic = [self[name] for name in ("name", "title", "description", "media_type", "picture", "video",
                                              "placement", "starts_at", "ends_at", "cta_label", "destination_url")]
        self.advanced = [self[name] for name in ("display_seconds", "priority", "rotation_enabled", "frequency_limit",
                                                 "skip_after_seconds", "midroll_after_seconds")]

    def _post_clean(self):
        pass  # Service validates against the locked parent and persisted revision.

    def values(self):
        data = {name: self.cleaned_data[name] for name in creatives.FIELDS}
        data["display_seconds"] = data["display_seconds"] or 10
        return data


class CampaignChoiceForm(forms.Form):
    campaign = forms.ModelChoiceField(label=_("Campaign"), queryset=Campaign.objects.none())

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        qs = Campaign.objects.select_related("organization").filter(organization__verification_status="APPROVED").exclude(
            status__in=["COMPLETED", "CANCELLED", "ARCHIVED"])
        if not services.can_manage_campaigns(user):
            qs = qs.filter(organization__in=services.organizations_for(user))
        self.fields["campaign"].queryset = qs
        self.fields["campaign"].label_from_instance = lambda c: f"{c.organization.display_name} — {c.name}"
