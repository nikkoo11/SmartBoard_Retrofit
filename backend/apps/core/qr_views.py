"""Disjoint board and mobile teacher endpoints behind the restricted TLS wrapper."""
import json
import re
from threading import Lock
from time import monotonic

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import DatabaseError
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt, csrf_protect
from rest_framework.exceptions import PermissionDenied

from . import qr_association as qr
from .mobile_session import MOBILE_KEY, SessionStore

PREFIX = '/api/controller/qr/board/'
ROUTES = {PREFIX + action + '/': action for action in ('issue', 'status')}
TLS_MARKER = object()
MAX_BODY = 128
CLAIM = '/api/controller/qr/claim/'
CLAIM_MAX_BODY = 192
HEADERS = {b'host', b'authorization', b'content-type', b'content-length', b'accept',
           b'connection', b'user-agent', b'accept-encoding'}
AUTH = re.compile(r'Board ([A-Za-z0-9_-]{43})')
CLAIM_HEADERS = (HEADERS - {b'authorization'}) | {b'cookie', b'x-csrftoken', b'origin', b'referer'}
BOARD_ID = re.compile(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}')


def enabled():
    # BLE uses the board row revision, which changes on authenticated contact.
    return (getattr(settings, 'QR_ASSOCIATION_ENABLED', False) is True
            and not settings.BOARD_IDENTITY_ENABLED and not settings.MOBILE_CONTROLLER_ENABLED)


class Limited(Exception):
    pass


class Limits:
    """Single-worker, bounded fixed windows. Never used for exclusivity."""
    def __init__(self):
        self.lock = Lock()
        self.counts = {}
        self.window = None

    def take(self, key, maximum):
        with self.lock:
            window = int(monotonic() // 60)
            if window != self.window:
                self.counts.clear()
                self.window = window
            count = self.counts.get(key, 0)
            if count >= maximum or (not count and len(self.counts) >= 512):
                raise Limited
            self.counts[key] = count + 1


limits = Limits()


def board_limit(pk, action):
    limits.take((action, pk), 4 if action == 'issue' else 60)


def reply(code, status):
    return JsonResponse({'code': code}, status=status, headers={'Cache-Control': 'no-store'})


def claim_fields(pairs):
    data = dict(pairs)
    if len(pairs) != len(data) or set(data) not in (
            {'payload', 'course_id'}, {'payload', 'course_id', 'lesson_id'}):
        raise ValueError
    for name in data.keys() - {'payload'}:
        if type(data[name]) is not int or not 0 < data[name] < 2**63:
            raise ValueError
    return data


@csrf_protect
def claim(request):
    scope = getattr(request, 'scope', {})
    if (not enabled() or scope.get('wb.qr') is not TLS_MARKER
            or scope.get('scheme') != 'https' or not request.is_secure()
            or request.method != 'POST' or request.path != CLAIM
            or request.META.get('QUERY_STRING') or 'HTTP_AUTHORIZATION' in request.META
            or request.META.get('CONTENT_TYPE') != 'application/json'
            or not isinstance(request.session, SessionStore)):
        return reply('request_denied', 403)
    try:
        key = request.session.session_key
        if not MOBILE_KEY.fullmatch(key or '') or not request.user.is_authenticated:
            return reply('request_denied', 403)
        limits.take(('claim', request.user.pk), 10)
        body = request.body
        if not 0 < len(body) <= CLAIM_MAX_BODY or str(len(body)) != request.META.get('CONTENT_LENGTH'):
            raise ValueError
        data = json.loads(body.decode('ascii'), object_pairs_hook=claim_fields)
        if not isinstance(data, dict):
            raise ValueError
        receipt = qr.claim(key, request.user.pk, **data)
    except ValueError:
        return reply('invalid_request', 400)
    except Limited:
        return reply('rate_limited', 429)
    except (ObjectDoesNotExist, PermissionDenied, qr.Unavailable):
        return reply('unavailable', 409)
    except DatabaseError:
        return reply('service_unavailable', 503)
    return JsonResponse(receipt, headers={'Cache-Control': 'no-store'})


def fields(pairs):
    data = dict(pairs)
    if len(pairs) != 2 or set(data) != {'board_id', 'identity_generation'}:
        raise ValueError
    return data


@csrf_exempt
def board(request, action):
    scope = getattr(request, 'scope', {})
    if (not enabled() or scope.get('wb.qr') is not TLS_MARKER
            or scope.get('scheme') != 'https' or not request.is_secure()
            or request.method != 'POST' or ROUTES.get(request.path) != action
            or request.META.get('QUERY_STRING') or 'HTTP_COOKIE' in request.META
            or request.META.get('CONTENT_TYPE') != 'application/json'):
        return reply('request_denied', 403)
    auth = AUTH.fullmatch(request.META.get('HTTP_AUTHORIZATION', ''))
    if not auth:
        return reply('request_denied', 403)
    try:
        body = request.body
        if not 0 < len(body) <= MAX_BODY or str(len(body)) != request.META.get('CONTENT_LENGTH'):
            raise ValueError
        data = json.loads(body.decode('ascii'), object_pairs_hook=fields)
        if (not isinstance(data, dict) or not isinstance(data['board_id'], str)
                or not BOARD_ID.fullmatch(data['board_id'])
                or type(data['identity_generation']) is not int
                or not 0 < data['identity_generation'] < 2**63):
            raise ValueError
    except (ValueError, KeyError):
        return reply('invalid_request', 400)
    try:
        result = qr.board_request(action, data['board_id'], data['identity_generation'],
                                  auth[1], board_limit)
    except (ObjectDoesNotExist, qr.BoardDenied):
        return reply('request_denied', 403)
    except Limited:
        return reply('rate_limited', 429)
    except qr.Unavailable:
        return reply('unavailable', 409)
    except DatabaseError:
        return reply('service_unavailable', 503)
    return JsonResponse(result, status=201 if action == 'issue' else 200,
                        headers={'Cache-Control': 'no-store'})
