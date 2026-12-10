"""Read-only advertisement reporting over transactional event projections.

Presentation metrics use the qualifying presentation cohort in the period.
Selections use selection time; before-presentation failures use selection time.
Later accepted clicks/completions update their presentation cohort, keeping CTR
and completion denominators consistent. Reach is COUNT(DISTINCT), never a sum.
"""
import csv
import io
from datetime import timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django import forms
from django.conf import settings
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.db.models.functions import TruncDate
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from apps.core.services import get_site_configuration
from apps.reports import services as reports
from apps.audit.services import record_security_event, SUCCESS
from . import services
from .models import Advertisement, Campaign, Organization, AdvertisementPerformance as Fact

LABELS = {
    "selections": _("Selections"), "impressions": _("Impressions"), "audience": _("Unique members reached"),
    "clicks": _("Clicks"), "ctr": _("Click-through rate"), "starts": _("Video starts"),
    "completions": _("Video completions"), "completion_rate": _("Completion rate"),
    "skips": _("Skips"), "skip_rate": _("Skip rate"), "failures": _("Delivery failures"),
    "failure_rate": _("Failure rate"), "before_failure": _("Failures before presentation"),
    "after_failure": _("Failures after presentation"),
    "unpresented": _("Selections without qualifying presentation"),
}
PRESETS = [("today", _("Today")), ("yesterday", _("Yesterday")), ("7", _("Last 7 days")),
           ("30", _("Last 30 days")), ("month", _("This month")), ("custom", _("Custom date range"))]


def can_view(user):
    return reports.can_view(user, "advertising")


class FilterForm(forms.Form):
    period = forms.ChoiceField(label=_("Reporting period"), choices=PRESETS, initial="30")
    first = forms.DateField(label=_("From"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    last = forms.DateField(label=_("To"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    advertiser = forms.ModelChoiceField(label=_("Advertiser"), empty_label=_("All advertisers"), queryset=Organization.objects.none(), required=False)
    campaign = forms.ModelChoiceField(label=_("Campaign"), empty_label=_("All campaigns"), queryset=Campaign.objects.none(), required=False)
    advertisement = forms.ModelChoiceField(label=_("Advertisement"), empty_label=_("All advertisements"), queryset=Advertisement.objects.none(), required=False)
    placement = forms.ChoiceField(label=_("Placement"), required=False, choices=[("", _("All placements")), *Advertisement.Placement.choices])
    media_type = forms.ChoiceField(label=_("Advertisement type"), required=False, choices=[("", _("All types")), *Advertisement.Type.choices])

    def __init__(self, *args, organizations, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["advertiser"].queryset = organizations
        self.fields["campaign"].queryset = Campaign.objects.filter(organization__in=organizations).order_by("name")
        self.fields["advertisement"].queryset = Advertisement.objects.filter(campaign__organization__in=organizations).order_by("name")

    def clean(self):
        data = super().clean()
        org, campaign, ad = (data.get(key) for key in ("advertiser", "campaign", "advertisement"))
        if campaign and org and campaign.organization_id != org.pk:
            raise forms.ValidationError(_("Choose a campaign belonging to the selected advertiser."))
        if ad and ((campaign and ad.campaign_id != campaign.pk) or (org and ad.campaign.organization_id != org.pk)):
            raise forms.ValidationError(_("Choose an advertisement belonging to the selected campaign and advertiser."))
        today = timezone.now().astimezone(ZoneInfo(get_site_configuration().default_timezone)).date()
        choice = data.get("period", "30")
        first, last = data.get("first"), data.get("last")
        if choice == "custom":
            if not first or not last:
                raise forms.ValidationError(_("Enter both dates for a custom reporting period."))
        elif choice == "today": first = last = today
        elif choice == "yesterday": first = last = today - timedelta(days=1)
        elif choice == "month": first, last = today.replace(day=1), today
        else: first, last = today - timedelta(days=int(choice) - 1), today
        try:
            self.report_period = reports.period_from(first.isoformat(), last.isoformat())
        except reports.PeriodError as error:
            raise forms.ValidationError(str(error)) from None
        return data


def scope(organizations, data):
    # Authorization is applied BEFORE every aggregate and every export.
    qs = Fact.objects.filter(organization_id__in=organizations.values("pk"))
    for key, field in (("advertiser", "organization_id"), ("campaign", "campaign_id"), ("advertisement", "advertisement_id")):
        if data.get(key): qs = qs.filter(**{field: data[key].pk})
    for field in ("placement", "media_type"):
        if data.get(field): qs = qs.filter(**{field: data[field]})
    return qs


def expressions(period):
    imp = Q(**period.of("presented_at"))
    selected = Q(**period.of("selected_at"))
    started = imp & Q(media_type="VIDEO", started_at__isnull=False)
    return dict(opportunities=Count("pk"), selections=Count("pk", filter=selected), impressions=Count("pk", filter=imp),
        unpresented=Count("pk", filter=selected & Q(presented_at__isnull=True)),
        audience=Count("audience_key", distinct=True, filter=imp), clicks=Count("pk", filter=imp & Q(clicked_at__isnull=False)),
        starts=Count("pk", filter=started), completions=Count("pk", filter=started & Q(completed_at__isnull=False)),
        skips=Count("pk", filter=started & Q(skipped_at__isnull=False)),
        before_failure=Count("pk", filter=selected & Q(presented_at__isnull=True, failed_at__isnull=False)),
        after_failure=Count("pk", filter=imp & Q(failed_at__isnull=False)))


def metrics(values):
    values = dict(values)
    values["failures"] = values["before_failure"] + values["after_failure"]
    for key, numerator, denominator in (("ctr", "clicks", "impressions"), ("completion_rate", "completions", "starts"),
                                        ("skip_rate", "skips", "starts"), ("failure_rate", "failures", "opportunities")):
        values[key] = (Decimal(values[numerator]) * 100 / values[denominator]).quantize(Decimal("0.01")) if values[denominator] else Decimal(0)
    return values


def display(values, *, exact):
    output = {}
    for key, value in values.items():
        if key not in LABELS: continue
        if key in {"ctr", "completion_rate", "skip_rate", "failure_rate"}: continue
        figure = services.report_figure(value, for_advertiser=not exact)
        output[key] = figure["display"] if figure["value"] is not None else _("Fewer than %(count)s") % {"count": settings.ADVERTISING_REPORT_MIN_COUNT}
    for key, a, b in (("ctr", "clicks", "impressions"), ("completion_rate", "completions", "starts"),
                       ("skip_rate", "skips", "starts"), ("failure_rate", "failures", "opportunities")):
        if key not in values: continue
        safe = exact or all(services.report_figure(values[field], for_advertiser=True)["value"] is not None for field in (a,b))
        output[key] = f"{values[key]}%" if safe else _("Withheld for privacy")
    return output


def bounded(qs, period):
    return qs.filter(Q(**period.of("selected_at")) | Q(**period.of("presented_at")))


def build(qs, period, *, exact=True, page=1):
    qs = bounded(qs, period)
    totals = metrics(qs.aggregate(**expressions(period)))
    grouped = qs.values("advertisement_id", "revision", "advertisement_name", "campaign_id", "campaign_name",
        "organization_id", "organization_name", "media_type", "placement").annotate(**expressions(period)).order_by("-impressions", "advertisement_name", "revision")
    result_page = Paginator(grouped, 25).get_page(page)
    rows = []
    for row in result_page.object_list:
        row = dict(row); row["metrics"] = display(metrics(row), exact=exact); rows.append(row)
    result_page.object_list = rows
    placements = []
    for row in qs.values("placement", "media_type").annotate(**expressions(period)).order_by("placement", "media_type"):
        placements.append({**row, "placement_label": Advertisement.Placement(row["placement"]).label,
            "media_label": Advertisement.Type(row["media_type"]).label, "metrics": display(metrics(row), exact=exact)})
    zone = ZoneInfo(get_site_configuration().default_timezone)
    days = []
    # Impression cohorts, never daily unique counts added into period reach.
    for row in qs.filter(**period.of("presented_at")).annotate(day=TruncDate("presented_at", tzinfo=zone)).values("day").annotate(
            impressions=Count("pk"), audience=Count("audience_key", distinct=True)).order_by("day"):
        days.append({"day": row["day"], "impressions": display({"impressions": row["impressions"]}, exact=exact)["impressions"],
                     "raw": row["impressions"] if exact or services.report_figure(row["impressions"], for_advertiser=True)["value"] is not None else None})
    chart = ""; chart_points = []
    if days and all(row["raw"] is not None for row in days):
        maximum = max(1, max(row["raw"] for row in days))
        chart = " ".join(f"{20 + i * 760 / max(1,len(days)-1):.1f},{180 - row['raw'] * 150 / maximum:.1f}" for i,row in enumerate(days))
        chart_points = [dict(x=pair.split(",")[0], y=pair.split(",")[1]) for pair in chart.split(" ")]
    summaries = {}
    for group in ("campaign", "organization"):
        summaries[group] = [{**row, "metrics": display(metrics(row), exact=exact)} for row in qs.values(
            group + "_id", group + "_name").annotate(**expressions(period)).order_by("-impressions")[:100]]
    primary = ("impressions","audience","clicks","ctr","starts","completions","completion_rate","skips","failures")
    return {"totals": display(totals, exact=exact), "cards": [(LABELS[key], display(totals, exact=exact)[key]) for key in primary],
            "page": result_page, "placements": placements, "days": days, "chart": chart, "chart_points": chart_points, "summaries": summaries,
            "has_events": bool(totals["selections"] or totals["impressions"])}


def safe_cell(value):
    # Reuse the report export convention, including whitespace-prefixed formulas.
    text = str(value)
    return "'" + text if text.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")) else reports._cell(value)


def export(user, qs, period, *, scope_labels=()):
    groups = bounded(qs, period).values("advertisement_id", "revision", "advertisement_name", "campaign_name", "organization_name",
        "placement", "media_type").annotate(**expressions(period)).order_by("organization_name", "campaign_name", "advertisement_name", "revision")
    if groups.count() > 5000:
        raise reports.PeriodError(_("This export is too large. Narrow the reporting period or filters."))
    buffer = io.StringIO(); writer = csv.writer(buffer, lineterminator="\r\n")
    def write(row): writer.writerow([safe_cell(value) for value in row])
    write(["ClipCash", _("Advertisement performance"), _("Not an invoice or billing statement")])
    write([_("From"), period.first.isoformat(), _("To"), period.last.isoformat(), _("Generated"), timezone.now().astimezone(ZoneInfo(get_site_configuration().default_timezone)).isoformat()])
    write([_("Timezone"), get_site_configuration().default_timezone])
    for label, value in scope_labels: write([label, value])
    write([_("Metric definition"), _("Impressions require accepted loaded, visible presentation. Client reports do not verify human attention.")])
    write([_("Metric definition"), _("Clicks, starts, completions and skips use the presentation cohort; selections use selection time. CTR is unique clicked impressions / impressions.")])
    write([_("Advertiser"), _("Campaign"), _("Advertisement"), _("Revision"), _("Placement"), _("Advertisement type"), *LABELS.values()])
    for row in groups.iterator(chunk_size=200):
        values = display(metrics(row), exact=False)  # Existing D12 privacy for files that travel.
        if row["media_type"] == "PICTURE":
            for key in ("starts","completions","completion_rate","skips","skip_rate"): values[key] = _("Not applicable")
        write([row["organization_name"], row["campaign_name"], row["advertisement_name"], row["revision"],
               Advertisement.Placement(row["placement"]).label, Advertisement.Type(row["media_type"]).label, *[values[key] for key in LABELS]])
    record_security_event("reports.exported", outcome=SUCCESS, actor=user, metadata={
        "report": "advertisement_performance", "start": period.first.isoformat(), "end": period.last.isoformat(), "rows": groups.count()})
    return "\ufeff" + buffer.getvalue()
