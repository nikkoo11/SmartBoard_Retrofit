"""Identity only. One HTTPS worker; nothing here grants command authority."""
from dataclasses import dataclass
import json
import re
from secrets import compare_digest, randbelow, token_urlsafe
from threading import RLock
from time import monotonic

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import transaction
from django.db.models.expressions import RawSQL
from django.http import JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from rest_framework.exceptions import PermissionDenied

from .mobile_auth import teacher
from .mobile_controller import digest, locked_principal
from .mobile_session import CONTEXT, LIFETIME, MOBILE_KEY, SessionStore
from .models import CameraState, ControllerBoard

MAX_BODY = 512
METHODS = dict(challenge='POST', prove='POST', confirm='POST', status='GET', release='POST')
FIELDS = dict(challenge=set(), prove={'board_id', 'challenge'},
              confirm={'receipt', 'code'}, status=set(), release=set())
TOKEN = re.compile('[A-Za-z0-9_-]{43}')
CHALLENGE_SECONDS = 60
LEASE_SECONDS = 120
CONTACT_SECONDS = 30
MAX_ATTEMPTS = 3


@dataclass
class Attempt:
    user_id: int
    board: tuple
    deadline: float
    challenge_hash: str
    receipt_hash: str = ''
    code: str = ''
    remaining: int = MAX_ATTEMPTS
    verified: bool = False


class Registry:
    def __init__(self, capacity=128):
        self.lock = RLock()
        self.capacity = capacity
        self.entries = {}
        self.contact = None

    def clear(self, key):
        with self.lock:
            self.entries.pop(key, None)

    def prune(self, now, board):
        for key, item in list(self.entries.items()):
            if item.deadline <= now or item.board != board:
                self.clear(key)
        if self.contact and (self.contact[0] != board or self.contact[1] <= now):
            self.contact = None

    def start(self, key, uid, board, now):
        self.clear(key)
        if len(self.entries) >= self.capacity:
            self.clear(next(iter(self.entries)))
        nonce = token_urlsafe(32)
        self.entries[key] = Attempt(uid, board, now + CHALLENGE_SECONDS, digest(nonce))
        return dict(challenge=nonce, board_id=board[0], expires_in=CHALLENGE_SECONDS)


registry = Registry()


class Denied(Exception):
    pass


def check(condition):
    if not condition:
        raise Denied


def unique_fields(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs))
    return result


def payload(request, action):
    check(request.method == METHODS[action] and not request.META.get('QUERY_STRING'))
    if action == 'status':
        check(not request.body)
        return {}
    check(request.content_type == 'application/json' and 0 < len(request.body) <= MAX_BODY)
    data = json.loads(request.body.decode('utf8'), object_pairs_hook=unique_fields)
    check(isinstance(data, dict) and set(data) == FIELDS[action]
          and all(isinstance(v, str) and v.isascii() for v in data.values()))
    return data


def principal(key, uid):
    # Also used on cookie-free board callbacks, under the mobile signing authority.
    check(key and MOBILE_KEY.fullmatch(key))
    try:
        login, user = locked_principal(key, uid)
        data = login.get_decoded()
        issued = data.get('mobile_issued_at')
        now = timezone.now()
        check(login.expire_date > now and data.get('authentication_context') == CONTEXT
              and type(issued) is int and 0 <= now.timestamp() - issued < LIFETIME
              and teacher(user))
    except (Denied, ObjectDoesNotExist, PermissionDenied):
        registry.clear(key)
        raise Denied from None


def current_board():
    # PostgreSQL row version also invalidates an intervening disable/re-enable.
    state = CameraState.objects.select_for_update().get(pk=1)
    board = ControllerBoard.objects.select_for_update().annotate(
        revision=RawSQL('xmin::text', [])
    ).get(pk=state.controller_board_id, enabled=True)
    return str(board.pk), board.credential_digest, board.revision


def prove(request, data, board):
    header = request.META.get('HTTP_AUTHORIZATION', '')
    check('HTTP_COOKIE' not in request.META and 'HTTP_X_CSRFTOKEN' not in request.META
          and header.startswith('Board ') and TOKEN.fullmatch(header[6:])
          and not compare_digest(header[6:].encode(), settings.DEVICE_TOKEN.encode())
          and data['board_id'] == board[0] and TOKEN.fullmatch(data['challenge'])
          and compare_digest(digest(header[6:]), board[1]))
    target = digest(data['challenge'])
    for key, item in registry.entries.items():
        if compare_digest(item.challenge_hash, target):
            principal(key, item.user_id)
            now = monotonic()
            check(now < item.deadline)
            receipt = token_urlsafe(32)
            item.challenge_hash = ''
            item.receipt_hash = digest(receipt)
            item.code = f'{randbelow(1_000_000):06d}'
            registry.contact = (board, now + CONTACT_SECONDS)
            return dict(receipt=receipt, code=item.code)
    raise Denied


def transition(request, action, data):
    try:
        board = current_board()
    except ObjectDoesNotExist:
        registry.prune(monotonic(), None)
        raise Denied from None
    registry.prune(monotonic(), board)
    if action == 'prove':
        return prove(request, data, board)

    check('HTTP_AUTHORIZATION' not in request.META and isinstance(request.session, SessionStore))
    key = request.session.session_key
    uid = request.user.pk
    if uid is None:
        registry.clear(key)
        raise Denied
    principal(key, uid)
    now = monotonic()
    registry.prune(now, board)
    item = registry.entries.get(key)
    check(not item or item.user_id == uid)
    if action == 'challenge':
        return registry.start(key, uid, board, now)
    if action == 'release':
        registry.clear(key)
        return dict(released=True)
    if action == 'confirm':
        check(item and item.receipt_hash and TOKEN.fullmatch(data['receipt'])
              and compare_digest(item.receipt_hash, digest(data['receipt'])))
        if not compare_digest(item.code, data['code']):
            item.remaining -= 1
            if not item.remaining:
                registry.clear(key)
            raise Denied
        item.receipt_hash = item.code = ''
        item.verified = True
        item.deadline = now + LEASE_SECONDS
    verified = bool(item and item.verified)
    return dict(associated=verified, board_id=board[0], recent_contact=bool(registry.contact),
                expires_in=int(item.deadline - now) if verified else 0)


def endpoint(action):
    def view(request):
        try:
            check(settings.BOARD_IDENTITY_ENABLED and not settings.MOBILE_CONTROLLER_ENABLED
                  and request.is_secure() and settings.ROOT_URLCONF == 'config.mobile_urls')
            data = payload(request, action)
            with registry.lock:
                try:
                    with transaction.atomic():
                        result = transition(request, action, data)
                except Denied:
                    raise
                except Exception:
                    # Never retain a transition if its database transaction failed.
                    registry.entries.clear()
                    registry.contact = None
                    raise
            return JsonResponse(result, headers={'Cache-Control': 'no-store'})
        except (Denied, ValueError, RecursionError):
            return JsonResponse({'code': 'request_denied'}, status=403,
                                headers={'Cache-Control': 'no-store'})
    return csrf_exempt(view) if action == 'prove' else csrf_protect(view)


VIEWS = {action: endpoint(action) for action in METHODS}
