"""Shared password check for the physical website and mobile listeners."""
from django.conf import settings
from django.contrib.auth import (
    authenticate, check_password_with_timing_attack_mitigation, get_user_model,
)
from django.db.models import Q

from . import login_throttle as limits


def check_credentials(request, username, password):
    candidates = list(get_user_model().objects.filter(
        Q(username=username) | Q(email__iexact=username)
    ).values_list('pk', 'username')[:2])
    unique = len(candidates) == 1
    identity = 'user:' + str(candidates[0][0]) if unique else 'name:' + username.casefold()
    root = getattr(settings, 'LOGIN_LIMIT_DIRECTORY', None)
    if root is not None:
        reservation = limits.reserve(root, request.META.get('REMOTE_ADDR'), identity)
    if not unique:
        check_password_with_timing_attack_mitigation(None, password)
        return None
    pk, canonical = candidates[0]
    user = authenticate(request, username=canonical, password=password)
    if user is None or user.pk != pk:
        return None
    if root is not None:
        limits.succeeded(root, reservation)
    return user
