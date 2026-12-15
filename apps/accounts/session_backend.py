"""Django database SessionStore with a revocation/save serialization guard."""
from uuid import UUID
from django.contrib.sessions.backends.db import SessionStore as DatabaseSessionStore
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare


class SessionStore(DatabaseSessionStore):
    def delete(self, session_key=None):
        from .models import AuthenticatedSession
        key = session_key or self.session_key
        if not key: return
        with transaction.atomic():
            rows = list(AuthenticatedSession.objects.select_for_update().filter(session_id=key, state="VALID"))
            for row in rows:
                AuthenticatedSession.objects.filter(pk=row.pk,state="VALID").update(state="INVALIDATED",closed_at=timezone.now())
            return super().delete(session_key=key)

    def save(self, must_create=False):
        from .session_security import REFERENCE, session_key_digest
        from .models import AuthenticatedSession
        data = self._get_session()
        value = data.get(REFERENCE)
        try: ref = UUID(str(value)) if value else None
        except (ValueError, TypeError): raise UpdateError from None
        if not ref and self.session_key and data.get(SESSION_KEY):
            # Legacy sessions may have been loaded before discovery attached their
            # monitoring reference. Keep their old key revocable during a race.
            with transaction.atomic():
                row = AuthenticatedSession.objects.select_for_update().filter(
                    session_key_digest=session_key_digest(self.session_key)).first()
                if row:
                    if row.state != "VALID":
                        raise UpdateError
                    data[REFERENCE] = str(row.pk)
                    self._session_cache = data
                    ref = row.pk
        if not ref: return super().save(must_create=must_create)
        with transaction.atomic():
            row = AuthenticatedSession.objects.select_for_update().filter(pk=ref).first()
            if not row or row.state != "VALID": raise UpdateError
            now = timezone.now()
            if row.expires_at <= now: raise UpdateError
            try:
                user = get_user_model().objects.filter(pk=data.get(SESSION_KEY)).first()
            except (TypeError, ValueError, ValidationError):
                raise UpdateError from None
            if not user or not user.is_active or user.status != "ACTIVE": raise UpdateError
            saved_hash = data.get(HASH_SESSION_KEY, "")
            hashes = [user.get_session_auth_hash(), *user.get_session_auth_fallback_hash()]
            hash_matches = any(constant_time_compare(saved_hash, item) for item in hashes)
            epoch_changed = row.credential_epoch != user.security_epoch
            # update_session_auth_hash() rotates first, then writes the new hash.
            # Permit only that one create-before-hash step; never advance the
            # credential epoch until the replacement hash matches the account.
            rotating_password_session = must_create and epoch_changed and row.session_id != self.session_key
            if not hash_matches and not rotating_password_session: raise UpdateError
            if row.session_id == self.session_key:
                from django.contrib.sessions.models import Session
                stored_expiry = Session.objects.filter(pk=self.session_key).values_list("expire_date", flat=True).first()
                if stored_expiry is None or stored_expiry <= now: raise UpdateError
            super().save(must_create=must_create)
            changes = {"session_key_digest": session_key_digest(self.session_key)}
            if row.session_id != self.session_key: changes["session_id"] = self.session_key
            if epoch_changed and hash_matches: changes["credential_epoch"] = user.security_epoch
            # Django's actual row expiration is the authority, including explicit expiry.
            from django.contrib.sessions.models import Session
            expiry = Session.objects.only("expire_date").get(pk=self.session_key).expire_date
            if row.expires_at != expiry: changes["expires_at"] = expiry
            if changes: AuthenticatedSession.objects.filter(pk=ref).update(**changes)
