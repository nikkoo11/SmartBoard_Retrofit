"""Internal lifecycle only. Never use a row or its state as authorization.

Lock order when applicable: Session -> user/profile -> CameraState -> board ->
course -> lesson -> associations by PK. Never enter the legacy board-first
ticket path while holding QR locks. Leaf-only operations take no parent locks.
Claims lock and validate the actual current mobile session and
ownership; neither a login digest nor its expiry snapshot proves authentication.
"""
import hashlib
import re
import secrets
from datetime import UTC, datetime, timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import salted_hmac
from rest_framework.exceptions import PermissionDenied

from .mobile_session import CONTEXT, LIFETIME, MOBILE_KEY
from .mobile_controller import digest, locked_principal
from .mobile_auth import teacher
from .models import (
    QR_LIVE, QR_OWNED, BoardAssociation, BoardAssociationEvent, CameraState, ControllerBoard,
    CaptureCommand, Course, LessonSession,
)

TOKEN_TTL = timedelta(seconds=60)
CONFIRMATION_WINDOW = timedelta(seconds=15)
LEASE_TTL = timedelta(seconds=120)
RENEW_INTERVAL = timedelta(seconds=40)
MAX_CONTACT_AGE = timedelta(seconds=30)
_PAYLOAD = re.compile(r'WB1:([A-Za-z0-9_-]{32})')


class Unavailable(Exception):
    """Generic rejection; no secret or submitted input in errors."""


def generate_payload():
    return 'WB1:' + secrets.token_urlsafe(24)


def token_digest(payload):
    match = _PAYLOAD.fullmatch(payload) if isinstance(payload, str) else None
    if not match:
        raise ValueError('Invalid QR payload')
    return hashlib.sha256(match[1].encode('ascii')).hexdigest()


def login_digest(key):
    if not isinstance(key, str) or not MOBILE_KEY.fullmatch(key):
        raise ValueError('Invalid mobile login')
    return hashlib.sha256(b'qr-login:' + key.encode('ascii')).hexdigest()


def _record(row, now):
    BoardAssociationEvent.objects.using(row._state.db).create(
        association_id=row.pk, board_id=row.board_id, station_id=row.station_id,
        teacher_id=row.teacher_id, state=row.state, occurred_at=now)


def _close_locked(row, state, now):
    row.state = state
    row.closed_at = now
    row.confirmation_digest = None
    row.save(update_fields=['state', 'closed_at', 'confirmation_digest'])
    _record(row, now)


def _expire_locked(row, now):
    if row.state == 'issued':
        deadline = row.token_expires_at
    elif row.state == 'pending':
        deadline = min(row.confirmation_expires_at, row.login_expires_at)
    elif row.state == 'active':
        deadline = min(row.lease_expires_at, row.login_expires_at)
    else:
        return False
    if now < deadline:
        return False
    _close_locked(row, 'expired', now)
    return True


@transaction.atomic
def expire(association_id):
    row = BoardAssociation.objects.select_for_update().get(pk=association_id)
    return _expire_locked(row, timezone.now())


def revoke_login(key, using):
    if not MOBILE_KEY.fullmatch(key):
        return
    with transaction.atomic(using=using):
        rows = BoardAssociation.objects.using(using).select_for_update().filter(
            state__in=QR_OWNED, login_digest=login_digest(key)).order_by('pk')
        for row in rows:
            _close_locked(row, 'revoked', timezone.now())


@transaction.atomic
def reserve_offer(board_id):
    """Persistence primitive, NOT a board authenticator. Caller must authenticate
    under the same locks before exposure. Return plaintext only to that caller.
    """
    station = CameraState.objects.select_for_update().get(pk=1)
    board = ControllerBoard.objects.select_for_update().get(pk=board_id)
    return _reserve_locked(station, board)


def _check_idle(station):
    if (station.armed_session_id is not None or station.arm_generation or station.armed_at
            or station.expires_at
            or LessonSession.objects.filter(status__in=['capturing', 'processing']).exists()
            or CaptureCommand.objects.filter(status__in=['pending', 'processing']).exists()):
        raise Unavailable


def _reserve_locked(station, board):
    live = list(BoardAssociation.objects.select_for_update().filter(
        Q(station=station) | Q(board=board), state__in=QR_LIVE).order_by('pk'))
    now = timezone.now()
    _check_idle(station)
    if (station.controller_board_id != board.pk
            or not board.enabled or board.last_authenticated_at is None
            or not timedelta(0) <= now - board.last_authenticated_at <= MAX_CONTACT_AGE):
        raise Unavailable
    for row in live:
        if not _expire_locked(row, now):
            raise Unavailable
    payload = generate_payload()
    row = BoardAssociation.objects.create(
        station=station, board=board, identity_generation=board.identity_generation,
        token_digest=token_digest(payload), state='issued', issued_at=now,
        token_expires_at=now + TOKEN_TTL)
    _record(row, now)
    return row, payload


class BoardDenied(Exception):
    pass


@transaction.atomic
def board_request(action, board_id, generation, credential, check_limit):
    """Only the bound board is a candidate. Never select by untrusted input.

    Contact and any lifecycle changes commit together. An exception (including
    conflict or throttling) rolls both back. Never touch the shared heartbeat.
    """
    station = CameraState.objects.select_for_update().get(pk=1)
    board = ControllerBoard.objects.select_for_update().get(pk=station.controller_board_id)
    valid = secrets.compare_digest(digest(credential), board.credential_digest)
    shared = secrets.compare_digest(credential.encode('ascii'), settings.DEVICE_TOKEN.encode())
    if (not valid or shared or not board.enabled or str(board.pk) != board_id
            or generation != board.identity_generation or generation < 1):
        raise BoardDenied
    check_limit(board.pk, action)
    now = timezone.now()
    if board.last_authenticated_at and board.last_authenticated_at > now:
        raise Unavailable
    board.last_authenticated_at = now
    board.save(update_fields=['last_authenticated_at'])
    if action == 'issue':
        row, payload = _reserve_locked(station, board)
        return dict(state='issued', payload=payload, expires_at=row.token_expires_at)
    if action != 'status':
        raise BoardDenied
    row = BoardAssociation.objects.select_for_update().filter(
        station=station, board=board, identity_generation=generation, state__in=QR_LIVE).first()
    if not row or _expire_locked(row, timezone.now()):
        return dict(state='idle', expires_at=None)
    deadline = {
        'issued': row.token_expires_at,
        'pending': row.confirmation_expires_at,
        'active': row.lease_expires_at,
    }[row.state]
    if row.login_expires_at:
        deadline = min(deadline, row.login_expires_at)
    return dict(state=row.state, expires_at=deadline)


def _confirmation_challenge(row):
    """Re-derive only for this pending generation; never persist or log the result."""
    context = f'{row.pk}:{row.board_id}:{row.identity_generation}:{row.confirmation_expires_at.isoformat()}'
    return salted_hmac('wb.qr.confirm.v1', context, algorithm='sha256').hexdigest()


@transaction.atomic
def claim(key, uid, payload, course_id, lesson_id=None):
    """One state change; an identical pending retry reads only the original receipt."""
    target = token_digest(payload)
    binding = login_digest(key)
    login, user = locked_principal(key, uid)
    context = login.get_decoded()
    issued = context.get('mobile_issued_at')
    if (context.get('authentication_context') != CONTEXT or type(issued) is not int
            or user.is_superuser):
        raise PermissionDenied
    station = CameraState.objects.select_for_update().get(pk=1)
    board = ControllerBoard.objects.select_for_update().get(pk=station.controller_board_id)
    course = Course.objects.select_for_update().get(pk=course_id)
    lesson = (LessonSession.objects.select_for_update().get(pk=lesson_id)
              if lesson_id is not None else None)
    rows = list(BoardAssociation.objects.select_for_update().filter(
        Q(token_digest=target) | Q(login_digest=binding, state__in=QR_OWNED)).order_by('pk'))
    row = next((item for item in rows if item.token_digest == target), None)
    if not teacher(user) or course.assigned_professor_id != user.teacher_profile.pk:
        raise PermissionDenied
    if lesson and (lesson.owner_id != user.pk or lesson.course_id != course.pk
                   or lesson.status != 'draft' or lesson.ended_at or lesson.cancelled_at):
        raise PermissionDenied
    _check_idle(station)
    now = timezone.now()
    if not 0 <= now.timestamp() - issued < LIFETIME or login.expire_date <= now:
        raise PermissionDenied
    if (not row or not board.enabled or row.station_id != station.pk or row.board_id != board.pk
            or row.identity_generation != board.identity_generation
            or not board.last_authenticated_at
            or not timedelta(0) <= now - board.last_authenticated_at <= MAX_CONTACT_AGE):
        raise Unavailable
    if row.state == 'pending':
        if (row.login_digest != binding or row.teacher_id != user.pk or row.course_id != course.pk
                or row.lesson_id != lesson_id or not row.claimed_at <= now < min(
                    row.confirmation_expires_at, row.login_expires_at)):
            raise Unavailable
    else:
        if row.state != 'issued' or not row.issued_at <= now < row.token_expires_at:
            raise Unavailable
        for other in rows:
            if other.pk != row.pk and not _expire_locked(other, now):
                raise Unavailable
        row.state = 'pending'
        row.teacher = user
        row.course = course
        row.lesson = lesson
        row.login_digest = binding
        row.login_expires_at = min(login.expire_date, datetime.fromtimestamp(issued + LIFETIME, UTC))
        row.claimed_at = now
        row.confirmation_expires_at = now + CONFIRMATION_WINDOW
        row.confirmation_digest = digest(_confirmation_challenge(row))
        row.save(update_fields=['state', 'teacher', 'course', 'lesson', 'login_digest',
                                'login_expires_at', 'claimed_at', 'confirmation_expires_at',
                                'confirmation_digest'])
        _record(row, now)
    return dict(association_id=str(row.pk), state='pending_confirmation',
                confirmation_expires_at=row.confirmation_expires_at.isoformat())
