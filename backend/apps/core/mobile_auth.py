"""Mobile-only views; Django middleware enforces CSRF even before login."""
import json
from datetime import timedelta

from django.contrib.auth import login, logout
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.debug import sensitive_post_parameters
from rest_framework.exceptions import Throttled

from .auth_credentials import check_credentials
from .class_management import assigned_classes
from .login_throttle import Unavailable
from .mobile_session import CONTEXT, LIFETIME, denied
from .permissions import role_of


def release_board(key):
    from .board_association import registry
    registry.clear(key)


def csrf_failure(request, reason=''):
    return denied('csrf_failed', 403)


def teacher(user):
    return user.is_authenticated and user.is_active and role_of(user) == 'teacher'


def profile(user):
    return {'id': user.pk, 'username': user.username, 'display_name': user.username,
            'role': 'teacher', 'teacher_approval_status': 'approved'}


@sensitive_post_parameters()
def sign_in(request):
    if request.content_type != 'application/json':
        return denied('invalid_request', 400)
    try:
        data = json.loads(request.body)
    except (ValueError, RecursionError):
        return denied('invalid_request', 400)
    if (not isinstance(data, dict) or set(data) != {'username', 'password'}
            or not all(isinstance(v, str) and v and '\x00' not in v for v in data.values())
            or not data['username'].strip()):
        return denied('invalid_request', 400)
    try:
        user = check_credentials(request, data['username'].strip(), data['password'])
    except Throttled as exc:
        response = denied('rate_limited', 429)
        response['Retry-After'] = str(exc.wait)
        return response
    except Unavailable:
        return denied('temporarily_unavailable', 503)
    if user is None:
        return denied('invalid_credentials')
    if not teacher(user):
        return denied('teacher_required', 403)
    # Never reuse a session, including a same-account reauthentication.
    previous = request.session.session_key
    request.session.flush()
    release_board(previous)
    login(request, user)
    now = timezone.now()
    request.session['authentication_context'] = CONTEXT
    request.session['mobile_issued_at'] = int(now.timestamp())
    request.session.set_expiry(now + timedelta(seconds=LIFETIME))
    return JsonResponse({'authenticated': True, 'user': profile(user)})


def current(request):
    if not teacher(request.user):
        release_board(request.session.session_key)
        request.session.flush()
        return denied()
    return JsonResponse({**profile(request.user), 'is_authenticated': True})


def my_classes(request):
    if request.method != 'GET' or request.GET:
        return denied('request_denied', 403)
    if not teacher(request.user):
        release_board(request.session.session_key)
        request.session.flush()
        return denied()
    # One assignment-scoped query; never load enrollment or student records.
    rows = assigned_classes(request.user).order_by('code', 'section', 'pk').values(
        'id', 'code', 'name', 'section', 'year_level',
    )
    return JsonResponse({'classes': list(rows)})


def sign_out(request):
    allowed = teacher(request.user)
    key = request.session.session_key
    logout(request)
    release_board(key)
    return JsonResponse({'logged_out': True}) if allowed else denied()
