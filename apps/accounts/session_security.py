"""Django-session monitoring and deliberate, transactional revocation."""
import ipaddress
import hashlib
import logging
from datetime import timedelta
from uuid import UUID
from django.contrib.auth import logout
from django.contrib.sessions.models import Session
from django.core.exceptions import PermissionDenied
from django.core.exceptions import ValidationError
from django.db import DatabaseError, transaction
from django.db.models import F, Q
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.crypto import constant_time_compare
from apps.audit.services import record_business_event, record_security_event, SUCCESS, DENIED
from .models import AuthenticatedSession as Tracked, User
from .throttling import Throttle, client_ip

REFERENCE = "_security_reference"
ACTIVITY_SECONDS = 60
RECENT_MINUTES = 5
log = logging.getLogger("clipcash.security")
FAILURE_VOLUME = Throttle("security-failure-volume", 2000, 3600)
FAILURE_IP = Throttle("security-failure-ip", 100, 900)
THROTTLED_EVENTS = Throttle("security-throttled-event", 1, 900)


def allowed(user, permission):
    return bool(user.is_authenticated and user.is_active and user.is_staff and user.has_perm(permission))


def reported_device(value):
    value = "".join(c for c in (value or "")[:512] if c.isprintable()).lower()
    browser = next((name for match, name in (("edg", "Edge"), ("opr/", "Opera"), ("firefox", "Firefox"),
        ("chrome", "Chrome"), ("crios", "Chrome"), ("safari", "Safari")) if match in value), "Other" if value else "Unknown")
    os = next((name for match, name in (("android", "Android"), ("iphone", "iOS"), ("ipad", "iOS"),
        ("windows", "Windows"), ("cros", "Chrome OS"), ("mac os", "macOS"), ("linux", "Linux")) if match in value), "Unknown")
    device = "Bot" if any(x in value for x in ("bot", "crawler", "spider")) else "Tablet" if "ipad" in value or ("android" in value and "mobile" not in value) else "Mobile" if "mobile" in value or "iphone" in value else "Desktop" if os != "Unknown" else "Unknown"
    return {"browser": browser, "operating_system": os, "device": device}


def display_ip(value, full=False):
    if not value: return "—"
    try:
        addr = ipaddress.ip_address(value)
        return str(addr) if full else str(ipaddress.ip_network(f"{addr}/{'24' if addr.version == 4 else '48'}", strict=False))
    except ValueError: return "—"


def session_key_digest(session_key):
    return hashlib.sha256(session_key.encode("utf-8")).hexdigest()


def valid_sessions():
    return Tracked.objects.filter(state="VALID", session__expire_date__gt=timezone.now(),
        expires_at__gt=timezone.now(), user__is_active=True, user__status="ACTIVE", credential_epoch=F("user__security_epoch"))


def reference(request):
    try: return UUID(str(request.session.get(REFERENCE, "")))
    except (ValueError, TypeError): return None


def human_request(request):
    # Navigation and deliberate forms only. Player heartbeats/polling do not imply presence.
    path = request.path
    return (request.method == "GET" and "text/html" in request.headers.get("Accept", "")
            and not path.startswith(("/static/", "/media/", "/healthz"))) or (
        request.method == "POST" and request.content_type in ("application/x-www-form-urlencoded", "multipart/form-data")
        and not any(x in path for x in ("/heartbeat", "/events", "/progress", "/poll")))


@transaction.atomic
def observe(request, *, login=False):
    user = request.user
    if not user.is_authenticated or not request.session.session_key: return None
    now = timezone.now()
    ref = reference(request)
    row = Tracked.objects.select_for_update().filter(pk=ref, user=user).first() if ref else None
    if row and row.state != "VALID":
        logout(request)
        return None
    if not row:
        # Pre-existing sessions have no fabricated login time or original device.
        django_session = Session.objects.filter(pk=request.session.session_key).first()
        if not django_session: return None
        defaults = dict(user=user, account_reference=user.pk, account_label=user.sign_in_identifier,
            session_key_digest=session_key_digest(django_session.session_key),
            credential_epoch=user.security_epoch, expires_at=django_session.expire_date,
            created_at=now if login else None, login_request_id=getattr(request, "request_id", "") if login else "")
        if login: defaults.update(reported_device(request.META.get("HTTP_USER_AGENT", "")), ip_address=client_ip(request))
        row, _ = Tracked.objects.get_or_create(session=django_session, defaults=defaults)
        modified = request.session.modified
        request.session[REFERENCE] = str(row.pk)
        if not login: request.session.modified = modified  # Discovery must not extend expiry.
    changes = {}
    if row.session_id != request.session.session_key:
        changes.update(session_id=request.session.session_key, credential_epoch=user.security_epoch,
                       expires_at=request.session.get_expiry_date())
    elif row.credential_epoch != user.security_epoch:
        logout(request)
        return None
    if human_request(request) and (not row.last_activity_at or row.last_activity_at <= now-timedelta(seconds=ACTIVITY_SECONDS)):
        changes["last_activity_at"] = now
    if changes:
        Tracked.objects.filter(pk=row.pk, state="VALID").update(**changes)
        for key, value in changes.items(): setattr(row, key, value)
    return row


def login_succeeded(sender, request, user, **kwargs):
    # Django test helpers and non-HTTP callers do not represent a browser sign-in.
    if not request or not request.path: return
    request.user = user
    request.session.pop(REFERENCE, None)
    try:
        if not request.session.session_key: request.session.create()
        if observe(request, login=True) is None: raise DatabaseError("Authentication reference unavailable")
    except DatabaseError:
        log.error("security_session_observation_failed")
        logout(request)
        raise  # Never issue an unmonitored new browser authentication on storage failure.
    record_security_event("auth.login.succeeded", outcome=SUCCESS, actor=user, target=user,
        metadata={"interface": getattr(request, "_login_interface", "admin" if request.path.startswith("/admin/") else "web")})


def logged_out(sender, request, user, **kwargs):
    if not request: return
    ref = reference(request)
    if ref:
        Tracked.objects.filter(pk=ref, state="VALID").update(state="LOGGED_OUT", closed_at=timezone.now())
    if user is not None and request.path:
        record_security_event("auth.logout", outcome=SUCCESS, actor=user, target=user)


def failed_login(request, action, *, target=None, metadata):
    ip = client_ip(request) or "unresolved"
    if FAILURE_VOLUME.is_limited("global") or FAILURE_IP.is_limited(ip): return
    if action == "auth.login.throttled":
        key = (metadata.get("identifier_hash", ""), ip)
        if THROTTLED_EVENTS.is_limited(*key): return
        THROTTLED_EVENTS.hit(*key)
    FAILURE_VOLUME.hit("global"); FAILURE_IP.hit(ip)
    from apps.audit.services import hash_identifier
    key = f"login-throttle:{hash_identifier(ip + metadata.get('identifier_hash',''))}:{int(timezone.now().timestamp())//900}" if action.endswith("throttled") else None
    record_security_event(action, outcome=DENIED if action.endswith("throttled") else "FAILURE", actor=None,
                          target=target, metadata=metadata, idempotency_key=key)


def can_revoke(actor, target):
    return bool(target and allowed(actor, "accounts.revoke_authenticatedsession")
        and allowed(actor, "accounts.view_authenticatedsession") and (
            actor.is_superuser or (not target.is_staff and not target.is_superuser and target.role == "MEMBER")))


@transaction.atomic
def revoke(actor, *, account, current_reference, reason, selected=None):
    # Account lock serializes bulk revocations and validates a fresh target.
    account = User.objects.select_for_update().get(pk=account.pk)
    if not can_revoke(actor, account): raise PermissionDenied
    if selected and str(selected) == str(current_reference):
        raise ValueError(_("Use Sign out to end your current session deliberately."))
    reason = (reason or "").strip()
    if not 3 <= len(reason) <= 300: raise ValueError(_("Enter a reason between 3 and 300 characters."))
    rows = Tracked.objects.select_for_update().filter(user=account, state="VALID").exclude(pk=current_reference)
    rows = rows.filter(expires_at__gt=timezone.now(), session__expire_date__gt=timezone.now(),
                       credential_epoch=account.security_epoch, user__is_active=True)
    if selected: rows = rows.filter(pk=selected)
    ids = list(rows.order_by("pk").values_list("pk", "session_id")[:501])
    if len(ids) > 500: raise ValueError(_("Too many sessions. Revoke selected sessions first."))
    for pk, key in ids:
        # Locks and deletion share the same transaction with mandatory audit.
        Tracked.objects.filter(pk=pk).update(state="REVOKED", closed_at=timezone.now(), revoked_by=actor, reason=reason)
        if key: Session.objects.filter(pk=key).delete()
        record_business_event("auth.session.revoked", actor=actor, target=account,
                              metadata={"reference": str(pk), "reason": reason, "bulk": not bool(selected)})
    return len(ids)


def import_existing(limit=500):
    """Bounded discovery; verify Django auth hash, never invent login history."""
    from django.contrib.auth import SESSION_KEY, HASH_SESSION_KEY, BACKEND_SESSION_KEY
    from django.conf import settings
    found = 0
    for item in Session.objects.filter(expire_date__gt=timezone.now(), authenticatedsession__isnull=True).order_by("session_key")[:limit]:
        data = item.get_decoded()
        if data.get(BACKEND_SESSION_KEY) not in settings.AUTHENTICATION_BACKENDS: continue
        try: user = User.objects.filter(pk=data.get(SESSION_KEY), is_active=True).first() if data.get(SESSION_KEY) else None
        except (ValueError, ValidationError):
            user = None
        if not user or not any(constant_time_compare(data.get(HASH_SESSION_KEY, ""), digest) for digest in [user.get_session_auth_hash(), *user.get_session_auth_fallback_hash()]): continue
        _, created = Tracked.objects.get_or_create(session=item, defaults={"user": user, "account_reference":user.pk, "account_label":user.sign_in_identifier,
            "session_key_digest":session_key_digest(item.session_key),
            "credential_epoch": user.security_epoch, "expires_at": item.expire_date})
        found += int(created)
    return found
