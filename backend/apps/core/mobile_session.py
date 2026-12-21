"""Separate wire format and disjoint database keys, with Django DB serialization."""
import re
from datetime import timedelta

from django.conf import settings
from django.contrib.sessions.backends import db
from django.contrib.sessions.backends.base import VALID_KEY_CHARS
from django.contrib.sessions.middleware import SessionMiddleware
from django.core import signing
from django.http import JsonResponse
from django.utils import timezone
from django.utils.crypto import get_random_string

CONTEXT = 'mobile_teacher_v1'
LIFETIME = 8 * 3600
COOKIE = '__Host-wb-session'
CSRF = '__Host-wb-csrf'
MOBILE_KEY = re.compile(r'm1_[a-z0-9]{32}')


def denied(code='session_invalid', status=401):
    return JsonResponse({'code': code}, status=status)


def cookie_names(request):
    return [part.partition('=')[0].strip() for part in
            request.META.get('HTTP_COOKIE', '').split(';') if part.strip()]


class LegacyBoundary:
    """Do not hand a foreign session ID to Django, even on anonymous login."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        names = cookie_names(request)
        key = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
        if (COOKIE in names or names.count(settings.SESSION_COOKIE_NAME) > 1
                or names.count(settings.CSRF_COOKIE_NAME) > 1
                or (key and not re.fullmatch(r'[a-z0-9]{32}', key))):
            return denied('invalid_cookie', 403)
        return self.get_response(request)


class SessionStore(db.SessionStore):
    # Keep Django's normal signing salt for Session.get_decoded() and tickets.
    @property
    def key_salt(self):
        return db.SessionStore().key_salt

    def _get_new_session_key(self):
        return 'm1_' + get_random_string(32, VALID_KEY_CHARS)

    async def _aget_new_session_key(self):
        return self._get_new_session_key()


def envelope():
    return signing.TimestampSigner(salt='wb.mobile.cookie.v1', fallback_keys=[])


class MobileSessions(SessionMiddleware):
    def process_request(self, request):
        names = cookie_names(request)
        if (any(n not in (COOKIE, CSRF) for n in names) or len(names) != len(set(names))
                or set(names) != set(request.COOKIES)):
            return denied('invalid_cookie', 403)
        if COOKIE not in names:
            request.session = SessionStore()
            return None
        try:
            key = envelope().unsign(request.COOKIES[COOKIE], max_age=LIFETIME)
        except (signing.BadSignature, ValueError, OverflowError):
            return denied()
        if not MOBILE_KEY.fullmatch(key):
            return denied()
        session = SessionStore(key)
        issued = session.get('mobile_issued_at')
        now = timezone.now()
        if (session.get('authentication_context') != CONTEXT or type(issued) is not int
                or not 0 <= now.timestamp() - issued < LIFETIME
                or session.get_expiry_date() > now + timedelta(seconds=LIFETIME)):
            return denied()
        request.session = session
        return None

    def process_response(self, request, response):
        response = super().process_response(request, response)
        cookie = response.cookies.get(COOKIE)
        if cookie and cookie.value:
            if not MOBILE_KEY.fullmatch(cookie.value):
                return denied('session_error', 503)
            response.set_cookie(COOKIE, envelope().sign(cookie.value),
                                max_age=cookie['max-age'], secure=True,
                                httponly=True, samesite='Lax', path='/')
        return response
