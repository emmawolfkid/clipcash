from django.contrib.auth import logout
from django.db import DatabaseError
from django.http import HttpResponse
from django.utils.translation import gettext as _
from . import session_security as security


class SessionSecurityMiddleware:
    def __init__(self, get_response): self.get_response = get_response

    def __call__(self, request):
        initial_key = request.session.session_key
        initially_authenticated = request.user.is_authenticated
        if request.user.is_authenticated:
            try: security.observe(request)
            except DatabaseError:
                security.log.error("security_session_check_unavailable")
                return HttpResponse(_("Authentication service temporarily unavailable."), status=503)
        response = self.get_response(request)
        if request.user.is_authenticated and response.status_code < 500:
            # Only a request already authenticated before its view may preserve
            # its own rotated key after a password/identifier change.
            ref = security.reference(request)
            if ref:
                row = security.Tracked.objects.filter(pk=ref, user=request.user).first()
                if row and row.state == "VALID" and initial_key != request.session.session_key:
                    request.user.refresh_from_db(fields=["security_epoch","password","email","phone_number","username","status","is_active"])
                    from django.contrib.auth import HASH_SESSION_KEY
                    from django.utils.crypto import constant_time_compare
                    if constant_time_compare(request.session.get(HASH_SESSION_KEY, ""), request.user.get_session_auth_hash()):
                        security.Tracked.objects.filter(pk=ref, state="VALID").update(credential_epoch=request.user.security_epoch)
            try: security.observe(request)
            except DatabaseError:
                security.log.error("security_session_observation_unavailable")
                return HttpResponse(_("Authentication service temporarily unavailable."), status=503)
        if (initially_authenticated or request.user.is_authenticated) and response.get("Content-Type", "").startswith("text/html"):
            response["Cache-Control"] = "private, no-store"
        return response
