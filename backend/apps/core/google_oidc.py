"""Localhost-only Google authentication. Provider credentials never enter the session."""
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe

from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.contrib.sessions.models import Session
from django.db import IntegrityError, transaction
from django.http import HttpResponseRedirect
from django.utils import timezone
from django.views.decorators.cache import never_cache
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle

from .models import GoogleAuthTransaction, GoogleIdentity
from .views import _enforce_csrf

ISSUER = 'https://accounts.google.com'
CALLBACK = 'http://localhost:8000/api/auth/google/callback/'
FRONTEND = 'http://localhost:5173'


class GoogleThrottle(UserRateThrottle):
    scope = 'google_auth'
    rate = '10/min'


def available(request):
    try:
        from authlib.integrations.django_client import OAuth  # noqa: F401
        ttl = int(settings.GOOGLE_TRANSACTION_SECONDS)
    except (ImportError, ValueError, TypeError):
        return False
    return bool(settings.GOOGLE_AUTH_ENABLED and settings.GOOGLE_CLIENT_ID.strip()
                and settings.GOOGLE_CLIENT_SECRET.strip() and 0 < ttl <= 600
                and settings.GOOGLE_CALLBACK_URI == CALLBACK
                and settings.GOOGLE_FRONTEND_ORIGIN == FRONTEND
                and request.get_host() == 'localhost:8000')


def provider():
    from authlib.integrations.django_client import OAuth
    client = OAuth().register(
        'google', client_id=settings.GOOGLE_CLIENT_ID, client_secret=settings.GOOGLE_CLIENT_SECRET,
        server_metadata_url=ISSUER + '/.well-known/openid-configuration',
        client_kwargs={'scope': 'openid email', 'code_challenge_method': 'S256', 'default_timeout': 5},
    )
    metadata = client.load_server_metadata()
    if metadata.get('issuer') != ISSUER:
        raise ValueError('Unexpected provider')
    client.server_metadata['id_token_signing_alg_values_supported'] = ['RS256']
    return client


def digest(value):
    return sha256(value.encode()).hexdigest()


def failure(status_code=400):
    return Response({'detail': 'Google authentication could not be completed.'}, status=status_code)


@never_cache
@api_view(['GET'])
@permission_classes([AllowAny])
def status(request):
    return Response({'available': available(request)})


def begin(request, purpose):
    _enforce_csrf(request)
    if not available(request):
        return failure(503)
    user = request.user
    if purpose == 'link':
        password = request.data.get('password')
        if (set(request.data) != {'password'} or not isinstance(password, str)
                or not user.is_active or not user.check_password(password)):
            return failure(403)
    elif user.is_authenticated:
        return failure()
    if not request.session.session_key:
        request.session.create()
        request.session.modified = True
    # Ensure Django sends a cookie even for a previously empty anonymous session.
    request.session['google_flow'] = True
    state, nonce, verifier = (token_urlsafe(48) for _ in range(3))
    try:
        url = provider().create_authorization_url(
            CALLBACK, state=state, nonce=nonce, code_verifier=verifier, prompt='select_account',
        )['url']
    except Exception:
        return failure(503)
    now = timezone.now()
    expired = list(GoogleAuthTransaction.objects.filter(expires_at__lte=now)
                   .order_by('expires_at').values_list('pk', flat=True)[:100])
    GoogleAuthTransaction.objects.filter(pk__in=expired).delete()
    GoogleAuthTransaction.objects.create(
        state_digest=digest(state), nonce=nonce, verifier=verifier, purpose=purpose,
        session_digest=digest(request.session.session_key), user=user if purpose == 'link' else None,
        expires_at=now + timedelta(seconds=int(settings.GOOGLE_TRANSACTION_SECONDS)),
    )
    return Response({'authorization_url': url})


@never_cache
@api_view(['POST'])
@permission_classes([AllowAny])
@throttle_classes([GoogleThrottle])
def start(request):
    return begin(request, 'login')


@never_cache
@api_view(['POST'])
@permission_classes([IsAuthenticated])
@throttle_classes([GoogleThrottle])
def link(request):
    return begin(request, 'link')


def consume(request):
    state = request.GET.get('state', '')
    key = request.session.session_key
    if not key or not state or len(state) > 128:
        return None
    with transaction.atomic():
        flow = GoogleAuthTransaction.objects.select_for_update().filter(
            pk=digest(state), session_digest=digest(key),
        ).first()
        if flow is None:
            return None
        flow.delete()
    if flow.expires_at <= timezone.now():
        return None
    if flow.purpose == 'login' and flow.user_id is None and not request.user.is_authenticated:
        return flow
    if flow.purpose == 'link' and request.user.is_authenticated and flow.user_id == request.user.pk:
        return flow
    return None


def verified_subject(code, flow):
    client = provider()
    token = client.fetch_access_token(code=code, redirect_uri=CALLBACK, grant_type='authorization_code',
                                      code_verifier=flow.verifier)
    if not isinstance(token.get('id_token'), str):
        raise ValueError('Missing identity token')
    claims = client.parse_id_token(token, flow.nonce, leeway=0, claims_options={
        'iss': {'essential': True, 'values': [ISSUER, 'accounts.google.com']},
        'aud': {'essential': True, 'value': settings.GOOGLE_CLIENT_ID},
    })
    subject = claims.get('sub')
    if (not isinstance(subject, str) or not subject.strip() or len(subject) > 255
            or claims.get('email_verified') is not True or not claims.get('email')
            or claims.get('azp', settings.GOOGLE_CLIENT_ID) != settings.GOOGLE_CLIENT_ID):
        raise ValueError('Invalid identity')
    return subject


@never_cache
@api_view(['GET'])
@permission_classes([AllowAny])
@throttle_classes([GoogleThrottle])
def callback(request):
    origin = getattr(settings, 'GOOGLE_FRONTEND_ORIGIN', None)
    if origin != FRONTEND:
        return failure(503)

    def recover():
        response = HttpResponseRedirect(origin + '/login?google=not_completed')
        response['Referrer-Policy'] = 'no-referrer'
        return response

    if not available(request):
        return recover()

    from authlib.common.errors import AuthlibBaseError
    from joserfc.errors import JoseError
    from requests.exceptions import RequestException
    flow = consume(request)
    if (flow is None or 'error' in request.GET or not request.GET.get('code')
            or 'purpose' in request.GET or any(len(v) != 1 for _, v in request.GET.lists())):
        return recover()
    try:
        subject = verified_subject(request.GET['code'], flow)
    except (AuthlibBaseError, JoseError, RequestException, ValueError):
        return recover()
    with transaction.atomic():
        # Logout or password reset may race the provider round trip. Recheck
        # the initiating DB session and its lifetime before any account write.
        now = timezone.now()
        if flow.expires_at <= now or not Session.objects.select_for_update().filter(
                session_key=request.session.session_key, expire_date__gt=now).exists():
            return recover()
        if flow.purpose == 'link':
            user = get_user_model().objects.select_for_update().filter(pk=flow.user_id, is_active=True).first()
            if not user or user.get_session_auth_hash() != request.session.get('_auth_user_hash'):
                return recover()
            try:
                with transaction.atomic():
                    GoogleIdentity.objects.get_or_create(user=user, issuer=ISSUER, subject=subject)
            except IntegrityError:
                return recover()
        else:
            user = get_user_model().objects.select_for_update().filter(
                googleidentity__issuer=ISSUER, googleidentity__subject=subject, is_active=True,
            ).first()
            if not user:
                return recover()
            login(request._request, user, backend='django.contrib.auth.backends.ModelBackend')
    response = HttpResponseRedirect(origin + '/login')
    response['Referrer-Policy'] = 'no-referrer'
    return response
