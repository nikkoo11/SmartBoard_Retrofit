"""Session-authorized controller commands. BLE is not an authentication factor."""
from datetime import timedelta
from hashlib import sha256
import re
from secrets import compare_digest, token_urlsafe
from uuid import UUID

from django.conf import settings
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.exceptions import ObjectDoesNotExist
from django.db import OperationalError, transaction
from django.db.models import Q
from django.http import Http404
from django.utils import timezone
from rest_framework.authentication import SessionAuthentication
from rest_framework.exceptions import APIException, NotFound, PermissionDenied
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from .lesson_commands import capture_locked, end_locked
from .models import CameraState, ControllerBoard, ControllerTicket, LessonSession, TeacherProfile
from .permissions import can_access_session, is_admin


class Conflict(APIException):
    status_code = 409
    default_detail = 'Controller action unavailable.'


def camera_ready_until(state, lesson):
    """No authenticated capture station exists yet."""
    return None


def digest(raw):
    return sha256(raw.encode('ascii')).hexdigest()


def invalid():
    return NotFound('Invalid controller request.')


def binding(data):
    try:
        action = data['action']
        lesson_text = str(data['lesson_id'])
        if not lesson_text.isascii() or not lesson_text.isdecimal() or len(lesson_text) > 19:
            raise ValueError
        lesson = int(lesson_text)
        generation = UUID(str(data['arm_generation']))
        if action not in ('capture', 'end') or not 0 < lesson < 2**63:
            raise ValueError
        return lesson, generation, action
    except (KeyError, ValueError, TypeError, OverflowError):
        raise invalid()


def locked_principal(login_id, user_id):
    if settings.SESSION_ENGINE != 'django.contrib.sessions.backends.db':
        raise PermissionDenied()
    login = Session.objects.select_for_update().get(pk=login_id)
    data = login.get_decoded()
    if not isinstance(data, dict):
        raise PermissionDenied()
    backend = data.get(BACKEND_SESSION_KEY)
    user = get_user_model().objects.select_for_update(no_key=True).get(pk=user_id)
    session_hash = data.get(HASH_SESSION_KEY)
    if (not user.is_active or str(data.get(SESSION_KEY)) != str(user.pk)
            or backend != 'django.contrib.auth.backends.ModelBackend' or backend not in settings.AUTHENTICATION_BACKENDS
            or not isinstance(session_hash, str) or not session_hash.isascii()
            or not compare_digest(user.get_session_auth_hash(), session_hash)):
        raise PermissionDenied()
    if not is_admin(user) and not TeacherProfile.objects.select_for_update().filter(
        user=user, approval_status='approved'
    ).exists():
        raise PermissionDenied()
    return login, user


def locked_target(board_id, lesson_id, user, credential=None):
    board = ControllerBoard.objects.select_for_update().get(pk=board_id, enabled=True)
    if credential is not None and not compare_digest(board.credential_digest, credential):
        raise invalid()
    state = CameraState.objects.select_for_update().get(pk=1)
    lesson = LessonSession.objects.select_for_update(no_key=True).get(pk=lesson_id)
    if not can_access_session(user, lesson):
        raise invalid()
    return board, state, lesson


def armed(state, lesson, now):
    return bool(state.armed_session_id == lesson.pk and state.arm_generation and
                state.expires_at and state.expires_at > now and lesson.status == 'capturing')


def require_live(state, board, lesson, generation, action, now):
    if state.controller_board_id != board.pk or state.arm_generation != generation or not armed(state, lesson, now):
        raise Conflict()
    if action == 'capture':
        until = camera_ready_until(state, lesson)
        if until is None or until <= now:
            raise Conflict()


class ControllerThrottle(UserRateThrottle):
    scope = 'controller_phone'
    rate = '60/min'


class RedeemThrottle(ControllerThrottle):
    scope = 'controller_board'
    rate = '120/min'


class ControllerView(APIView):
    authentication_classes = [SessionAuthentication]
    permission_classes = [IsAuthenticated]
    throttle_classes = [ControllerThrottle]

    def initial(self, request, *args, **kwargs):
        if not settings.MOBILE_CONTROLLER_ENABLED:
            raise Http404
        # Use the server-supplied native transport scheme, never a client header.
        if request._request._get_scheme() != 'https':
            raise PermissionDenied('HTTPS required.')
        super().initial(request, *args, **kwargs)

    def handle_exception(self, exc):
        if isinstance(exc, ObjectDoesNotExist):
            exc = invalid()
        return super().handle_exception(exc)

    def finalize_response(self, *args, **kwargs):
        response = super().finalize_response(*args, **kwargs)
        response['Cache-Control'] = 'no-store'
        return response


class ControllerStatus(ControllerView):
    @transaction.atomic
    def get(self, request, lesson_id):
        login, user = locked_principal(request.session.session_key, request.user.pk)
        state = CameraState.objects.select_for_update().filter(pk=1).first()
        lesson = LessonSession.objects.select_for_update(no_key=True).get(pk=lesson_id)
        now = timezone.now()
        if not can_access_session(user, lesson) or login.expire_date <= now:
            raise invalid()
        active = bool(state and armed(state, lesson, now))
        until = camera_ready_until(state, lesson) if active else None
        return Response(dict(lesson_id=lesson.pk, board_id=state.controller_board_id if state else None,
                             armed=active, arm_generation=state.arm_generation if active else None,
                             board_online=bool(state and state.controller_board_id and
                                               cache.get(f'controller-contact:{state.controller_board_id}')),
                             camera_ready=bool(until and until > now), camera_ready_until=until,
                             unresolved_command=lesson.capture_commands.filter(status__in=['pending','processing']).exists(),
                             capture_count=lesson.captures.count()))


class IssueTicket(ControllerView):
    @transaction.atomic
    def post(self, request):
        lesson_id, generation, action = binding(request.data)
        try:
            board_id = UUID(str(request.data.get('board_id')))
        except ValueError:
            raise invalid()
        login, user = locked_principal(request.session.session_key, request.user.pk)
        board, state, lesson = locked_target(board_id, lesson_id, user)
        now = timezone.now()
        if login.expire_date <= now:
            raise invalid()
        require_live(state, board, lesson, generation, action, now)
        # Bounded opportunistic pruning; validity never depends on cleanup running.
        expired = (Q(consumed_at__isnull=True, expires_at__lte=now) |
                   Q(consumed_at__lte=now - timedelta(minutes=10)))
        stale = list(ControllerTicket.objects.select_for_update(skip_locked=True)
                     .filter(expired).order_by('expires_at').values_list('pk', flat=True)[:64])
        ControllerTicket.objects.filter(pk__in=stale).delete()
        raw = token_urlsafe(32)
        expires = now + timedelta(seconds=30)
        ControllerTicket.objects.create(digest=digest(raw), board=board, user=user, login=login,
                                        lesson=lesson, generation=generation, action=action,
                                        issued_at=now, expires_at=expires)
        return Response({'ticket': raw, 'expires_at': expires}, status=201)


class RedeemTicket(ControllerView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [RedeemThrottle]

    @transaction.atomic
    def post(self, request):
        if not hasattr(request.data, 'get'):
            raise invalid()
        raw = request.data.get('ticket')
        header = request.headers.get('Authorization', '')
        match = re.fullmatch(r'Board ([A-Za-z0-9_-]{43})', header)
        if not match or not isinstance(raw, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', raw):
            raise invalid()
        credential = digest(match[1])
        ticket_id = digest(raw)
        board_id = ControllerBoard.objects.values_list('pk', flat=True).get(credential_digest=credential, enabled=True)
        hint = ControllerTicket.objects.values('login_id', 'user_id', 'lesson_id').get(
            pk=ticket_id, board_id=board_id)
        try:
            login, user = locked_principal(hint['login_id'], hint['user_id'])
        except PermissionDenied:
            raise invalid()
        board, state, lesson = locked_target(board_id, hint['lesson_id'], user, credential)
        # Normal logout locks the login first. An independent cascading deletion
        # can already own the child row: fail closed rather than waiting in reverse.
        try:
            ticket = ControllerTicket.objects.select_for_update(nowait=True).get(
                pk=ticket_id, login=login, user=user, board=board, lesson=lesson)
        except OperationalError as exc:
            if getattr(exc.__cause__, 'sqlstate', None) == '55P03':
                raise invalid() from exc
            raise
        expected = (lesson.pk, ticket.generation, ticket.action)
        now = timezone.now()
        if binding(request.data) != expected or login.expire_date <= now:
            raise invalid()
        transaction.on_commit(lambda: cache.set(f'controller-contact:{board.pk}', True, timeout=10))
        if ticket.consumed_at:
            if ticket.consumed_at + timedelta(minutes=10) <= now:
                raise invalid()
            return Response({**ticket.receipt, 'already_executed': True})
        if ticket.expires_at <= now:
            raise invalid()
        require_live(state, board, lesson, ticket.generation, ticket.action, now)
        operation = capture_locked if ticket.action == 'capture' else end_locked
        result = operation(state, lesson)
        if result.status_code not in (200, 201):
            raise Conflict()
        receipt = dict(lesson_id=lesson.pk, action=ticket.action)
        fields = ('command_id','status') if ticket.action == 'capture' else ('ended','status','processing_status')
        receipt.update({key: result.data[key] for key in fields})
        if ticket.action == 'end':
            receipt['session_status'] = receipt.pop('status')
        ticket.consumed_at = now
        ticket.receipt = receipt
        ticket.save(update_fields=['consumed_at','receipt'])
        return Response({**receipt, 'already_executed': False})
