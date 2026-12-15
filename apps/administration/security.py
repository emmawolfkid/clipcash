"""Permission-scoped Security Centre over the canonical audit and Django sessions."""
import csv
import io
from datetime import timedelta
from django import forms
from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import DatabaseError
from django.db.models import Q, F, Count, Case, When, Value, CharField
from django.http import HttpResponse, Http404
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.translation import gettext_lazy as _
from django.views import View
from apps.accounts import session_security as sessions
from apps.accounts.models import AuthenticatedSession as Tracked
from apps.audit.models import AuditEvent
from apps.audit.events import Category, EVENT_TYPES
from apps.audit.admin import can_view_audit
from apps.audit.services import record_security_event, SUCCESS
from apps.reports import services as reports
from apps.core.services import get_site_configuration
from .labels import code_label
from .security_labels import action_label

User = get_user_model()
def safe_cell(value):
    text = str(value)
    return "'"+text if text.lstrip(" \t\r\n").startswith(("=","+","-","@")) or text.startswith(("\t","\r","\n")) else reports._cell(value)

DEVICE_LABELS = {"Unknown":_("Unknown"), "Other":_("Other"), "Desktop":_("Desktop"), "Mobile":_("Mobile"), "Tablet":_("Tablet"), "Bot":_("Automated client")}
REASONS = {"invalid_credentials":_("Invalid credentials"), "disabled":_("Disabled account"), "suspended":_("Suspended account"), "pending":_("Account not active")}
LOGIN_ACTIONS = ["auth.login.succeeded", "auth.login.failed", "auth.login.throttled"]
SECURITY_CATEGORIES = ["AUTHENTICATION", "AUTHORIZATION", "ACCOUNT", "CONFIGURATION"]
TITLES = {"overview": _("Security Centre"), "logins": _("Login history"), "sessions": _("Authentication sessions"),
          "events": _("Security events"), "audit": _("Audit logs"), "account": _("Account security activity")}


def capabilities(user):
    return {"overview": sessions.allowed(user, "accounts.view_security_summary") or can_view_audit(user),
            "logins": sessions.allowed(user, "accounts.view_login_history"),
            "sessions": sessions.allowed(user, "accounts.view_authenticatedsession"),
            "events": sessions.allowed(user, "accounts.view_security_events"), "audit": can_view_audit(user),
            "ip": sessions.allowed(user, "accounts.view_sensitive_ip"),
            "export": sessions.allowed(user, "accounts.export_security_records")}


def can_open(user): return any(value for key, value in capabilities(user).items() if key not in ("ip", "export"))


def classified_sessions():
    now = timezone.now()
    return Tracked.objects.select_related("user", "session", "revoked_by").annotate(display_state=Case(
        When(~Q(state="VALID"), then=F("state")),
        When(Q(session__isnull=True) | Q(session__expire_date__lte=now) | Q(expires_at__lte=now), then=Value("EXPIRED")),
        When(Q(user__isnull=True) | ~Q(user__status="ACTIVE") | ~Q(credential_epoch=F("user__security_epoch")), then=Value("INVALIDATED")),
        default=Value("VALID"), output_field=CharField()))


class Filters(forms.Form):
    q = forms.CharField(label=_("Search account or target"), max_length=254, required=False)
    first = forms.DateField(label=_("From"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    last = forms.DateField(label=_("To"), required=False, widget=forms.DateInput(attrs={"type": "date"}))
    role = forms.ChoiceField(label=_("Account role"), required=False, choices=[("", _("All roles")), *User.Role.choices, ("ADVERTISER", _("Advertiser"))])
    outcome = forms.ChoiceField(label=_("Outcome"), required=False, choices=[("", _("All outcomes")), *AuditEvent.Outcome.choices])
    category = forms.ChoiceField(label=_("Category"), required=False, choices=[("", _("All categories")), *[(key, _(label)) for key,label in Category.choices]])
    action = forms.ChoiceField(label=_("Action"), required=False)
    actor = forms.UUIDField(label=_("Actor account ID"), required=False)
    target = forms.CharField(label=_("Target record"), max_length=64, required=False)
    status = forms.ChoiceField(label=_("Session status"), required=False, choices=[("", _("All statuses")), *Tracked.State.choices])
    recent = forms.ChoiceField(label=_("Recent activity"), required=False, choices=[("", _("Any activity")), ("yes", _("Within five minutes")), ("no", _("No activity in five minutes"))])

    def __init__(self, *args, tab, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["action"].choices = [("", _("All actions"))] + [(key, action_label(key)) for key in sorted(EVENT_TYPES)]
        keep = {"q", "role", "first", "last"}
        keep |= {"status", "recent"} if tab == "sessions" else {"outcome", "actor", "target", "action", "category"}
        for key in list(self.fields):
            if key not in keep: del self.fields[key]

    def clean(self):
        data = super().clean()
        try:
            self.period = reports.period_from(data["first"].isoformat() if data.get("first") else "", data["last"].isoformat() if data.get("last") else "")
        except reports.PeriodError as error: raise forms.ValidationError(str(error)) from None
        return data


def event_query(tab, data, period):
    rows = AuditEvent.objects.filter(**period.of("occurred_at"))
    if tab == "logins": rows = rows.filter(action__in=LOGIN_ACTIONS)
    if tab == "events": rows = rows.filter(Q(category__in=SECURITY_CATEGORIES) | Q(outcome__in=["FAILURE", "DENIED"]))
    for key, field in (("outcome", "outcome"), ("category", "category"), ("action", "action"), ("actor", "actor_id")):
        if data.get(key): rows = rows.filter(**{field: data[key]})
    if data.get("target"): rows = rows.filter(Q(target_id=data["target"]) | Q(target_repr__icontains=data["target"]))
    if data.get("q"): rows = rows.filter(Q(actor_email__icontains=data["q"]) | Q(target_repr__icontains=data["q"]))
    role = data.get("role")
    if role == "ADVERTISER":
        ids = User.objects.filter(advertiser_memberships__is_active=True).values("pk")
        rows = rows.filter(Q(actor_id__in=ids) | Q(metadata__account_category="advertiser"))
    elif role: rows = rows.filter(Q(actor_role=role) | Q(metadata__account_role=role))
    return rows.order_by("-occurred_at", "-pk")


def session_query(data, period):
    rows = classified_sessions()
    if data.get("q"):
        q = data["q"]
        rows = rows.filter(Q(user__email__icontains=q) | Q(user__phone_number__icontains=q) | Q(user__username__icontains=q) | Q(user__first_name__icontains=q) | Q(user__last_name__icontains=q))
    if data.get("role") == "ADVERTISER": rows = rows.filter(user__advertiser_memberships__is_active=True).distinct()
    elif data.get("role"): rows = rows.filter(user__role=data["role"])
    if data.get("status"): rows = rows.filter(display_state=data["status"])
    boundary = timezone.now()-timedelta(minutes=sessions.RECENT_MINUTES)
    if data.get("recent") == "yes": rows = rows.filter(last_activity_at__gte=boundary, display_state="VALID")
    if data.get("recent") == "no": rows = rows.filter(Q(last_activity_at__lt=boundary) | Q(last_activity_at__isnull=True))
    # Session date filters explicitly mean first observed, not fabricated login.
    if data.get("first") or data.get("last"): rows = rows.filter(**period.of("first_observed_at"))
    return rows.order_by("-first_observed_at", "pk")


def decorate_event(row, full_ip):
    row.label = action_label(row.action)
    row.reported = sessions.reported_device(row.user_agent)
    row.reported["device"] = DEVICE_LABELS.get(row.reported["device"],_("Unknown"))
    row.safe_ip = sessions.display_ip(row.ip_address, full_ip)
    row.reason_label = REASONS.get(row.metadata.get("reason"), "") if row.action == "auth.login.failed" else ""
    row.level = _("Warning") if row.action == "auth.login.throttled" or row.outcome == "DENIED" else _("Review") if row.outcome == "FAILURE" else _("Informational")
    return row


def account_context(actor, account):
    caps = capabilities(actor)
    if not (caps["logins"] or caps["sessions"] or caps["audit"] or caps["events"]): return None
    result = {"account": account, "caps": caps, "can_revoke": caps["sessions"] and sessions.can_revoke(actor,account)}
    if caps["sessions"]:
        valid = sessions.valid_sessions().filter(user=account)
        result.update(valid_count=valid.count(), last_activity=valid.order_by("-last_activity_at").values_list("last_activity_at", flat=True).first())
    history = AuditEvent.objects.filter(Q(actor_id=account.pk) | Q(target_model="user", target_id=str(account.pk)))
    if caps["logins"]:
        result["logins"] = list(history.filter(action__in=LOGIN_ACTIONS).order_by("-occurred_at")[:5])
        result["last_login"] = history.filter(action="auth.login.succeeded").order_by("-occurred_at").values_list("occurred_at", flat=True).first()
    if caps["audit"]: result["actions"] = list(history.filter(actor_id=account.pk).exclude(action__in=LOGIN_ACTIONS).order_by("-occurred_at")[:5])
    if caps["events"]: result["events"] = list(history.filter(outcome__in=["FAILURE", "DENIED"]).order_by("-occurred_at")[:5])
    return result


@method_decorator(staff_member_required(login_url="admin:login"), name="dispatch")
class SecurityCentre(View):
    def get(self, request, tab="overview", pk=None, export=False):
        caps = capabilities(request.user)
        if tab not in TITLES or not (can_open(request.user) if tab in ("account","overview") else caps.get(tab)): raise PermissionDenied
        if export and (tab not in ("logins", "events", "audit") or not caps["export"]): raise PermissionDenied
        from .views import console_links
        form = Filters(request.GET or None, tab=tab)
        # Bound empty GET too, so default period validation always runs.
        if not form.is_bound: form = Filters({}, tab=tab)
        valid = form.is_valid()
        context = dict(title=TITLES[tab], tab=tab, security_caps=caps, form=form, can=console_links(request.user), nav="security",
            tabs=[(key, title, reverse("administration:security") if key == "overview" else reverse("administration:security_tab", args=[key])) for key,title in TITLES.items() if caps.get(key) or key == "overview"],
            report_timezone=get_site_configuration().default_timezone)
        if tab == "account":
            account = get_object_or_404(User, pk=pk)
            context["account_activity"] = account_context(request.user, account)
        elif tab == "overview":
            from . import summary
            if caps["audit"]:
                context["summary"] = summary.security_summary()
                context["summary"]["staff_actions"] = list(AuditEvent.objects.filter(
                    actor_role__in=["SUPER_ADMIN","CONTENT_MANAGER"], occurred_at__gte=timezone.now()-timedelta(hours=24)).exclude(
                    action__in=LOGIN_ACTIONS+["auth.logout","authorization.denied"]).order_by("-occurred_at").values("occurred_at","action","actor_email")[:6])
                context["summary"]["events"] = context["summary"]["events"][:6]
            if caps["sessions"]:
                rows = sessions.valid_sessions()
                context["valid_count"] = rows.count()
                context["recent_count"] = rows.filter(last_activity_at__gte=timezone.now()-timedelta(minutes=5)).values("user").distinct().count()
            if caps["logins"]:
                date = timezone.now().astimezone(reports.ZoneInfo(context["report_timezone"])).date().isoformat()
                today = reports.period_from(date,date)
                rows = AuditEvent.objects.filter(**today.of("occurred_at"))
                context["successful_today"] = rows.filter(action="auth.login.succeeded").count()
                context["failed_today"] = rows.filter(action__in=["auth.login.failed", "auth.login.throttled"]).count()
            if caps["events"]: context["recent_events"] = [decorate_event(e,caps["ip"]) for e in AuditEvent.objects.filter(Q(category__in=SECURITY_CATEGORIES) | Q(outcome__in=["FAILURE","DENIED"])).order_by("-occurred_at")[:6]]
        elif valid:
            rows = session_query(form.cleaned_data, form.period) if tab == "sessions" else event_query(tab, form.cleaned_data, form.period)
            if export: return self.download(request, rows, form.period, tab, caps)
            page = Paginator(rows,25).get_page(request.GET.get("page"))
            for row in page.object_list:
                if tab == "sessions":
                    row.safe_ip = sessions.display_ip(row.ip_address,caps["ip"])
                    row.recent = row.display_state == "VALID" and bool(row.last_activity_at and row.last_activity_at >= timezone.now()-timedelta(minutes=5))
                    row.can_revoke = row.display_state == "VALID" and row.pk != sessions.reference(request) and row.user is not None and sessions.can_revoke(request.user,row.user)
                    row.status_label = Tracked.State(row.display_state).label
                    row.device = DEVICE_LABELS.get(row.device,_("Unknown"))
                else: decorate_event(row,caps["ip"])
            params=request.GET.copy();params.pop("page",None)
            context.update(page=page, has_report=True, page_query=params.urlencode(), period=form.period,
                export_url=reverse("administration:security_export",args=[tab])+"?"+params.urlencode() if caps["export"] and tab != "sessions" else "")
        response=render(request,"administration/security/centre.html",context,status=200 if valid else 400)
        response["Cache-Control"]="private, no-store"; response["Referrer-Policy"]="no-referrer"
        return response

    def download(self,request,rows,period,tab,caps):
        if reports.EXPORTS_PER_HOUR.is_limited(request.user.pk): return HttpResponse(_("Please wait before exporting another report."),status=429)
        reports.EXPORTS_PER_HOUR.hit(request.user.pk)
        if rows.count()>5000: return HttpResponse(_("Narrow the dates or filters to export at most 5,000 records."),status=400)
        stream=io.StringIO(); writer=csv.writer(stream)
        def write(values): writer.writerow([safe_cell(value) for value in values])
        write(["ClipCash",TITLES[tab],period.first,period.last,get_site_configuration().default_timezone,timezone.now().isoformat()])
        write([_("Time"),_("Action"),_("Event code"),_("Outcome"),_("Actor"),_("Role"),_("Target"),_("Reported browser"),_("Reported operating system"),_("Reported device"),_("IP address")])
        count=0
        for row in rows.iterator(chunk_size=200):
            row=decorate_event(row,caps["ip"])
            write([row.occurred_at.astimezone(reports.ZoneInfo(get_site_configuration().default_timezone)).isoformat(),row.label,row.action,row.get_outcome_display(),row.actor_email,row.actor_role,row.target_repr,*row.reported.values(),row.safe_ip]);count+=1
        record_security_event("audit.exported",outcome=SUCCESS,actor=request.user,metadata={"count":count,"start":str(period.first),"end":str(period.last)})
        response=HttpResponse("\ufeff"+stream.getvalue(),content_type="text/csv; charset=utf-8")
        response["Content-Disposition"]=f'attachment; filename="clipcash-security-{tab}-{period.first}-{period.last}.csv"'
        response["Cache-Control"]="private, no-store";response["X-Content-Type-Options"]="nosniff"
        return response


class RevokeForm(forms.Form):
    reason = forms.CharField(label=_("Reason"), min_length=3,max_length=300,widget=forms.Textarea(attrs={"rows":3}))
    confirm = forms.BooleanField(label=_("I confirm that these sessions should be signed out."))


@method_decorator(staff_member_required(login_url="admin:login"),name="dispatch")
class RevokeSession(View):
    def dispatch(self,request,*args,**kwargs):
        if not sessions.allowed(request.user,"accounts.revoke_authenticatedsession") or not sessions.allowed(request.user,"accounts.view_authenticatedsession"): raise PermissionDenied
        return super().dispatch(request,*args,**kwargs)

    def get(self,request,pk,bulk=False): return self.handle(request,pk,bulk)
    def post(self,request,pk,bulk=False): return self.handle(request,pk,bulk)

    def handle(self,request,pk,bulk):
        from .views import console_links
        item = None if bulk else get_object_or_404(Tracked.objects.select_related("user"),pk=pk)
        account = get_object_or_404(User,pk=pk) if bulk else item.user
        if not sessions.can_revoke(request.user,account): raise PermissionDenied
        if item and item.pk==sessions.reference(request): raise PermissionDenied
        form=RevokeForm(request.POST if request.method=="POST" else None)
        if request.method=="POST" and form.is_valid():
            try:
                count=sessions.revoke(request.user,account=account,current_reference=sessions.reference(request),
                    reason=form.cleaned_data["reason"],selected=item.pk if item else None)
            except ValueError as error: form.add_error(None,_(str(error)))
            except DatabaseError:
                sessions.log.error("security_revocation_failed")
                form.add_error(None,_("Sessions could not be revoked. No change was saved. Please try again."))
            else:
                messages.success(request,_("Revoked %(count)s sessions. Your current session was preserved.")%{"count":count})
                return redirect(reverse("administration:security_tab",args=["sessions"]))
        response=render(request,"administration/security/revoke.html",dict(form=form,account=account,item=item,bulk=bulk,can=console_links(request.user),nav="security"),status=400 if form.is_bound else 200)
        response["Cache-Control"]="private, no-store"
        return response
