"""Exercise the restricted ASGI app, not a substitute URL configuration."""
import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch

from asgiref.sync import async_to_sync
from asgiref.testing import ApplicationCommunicator
from django.contrib.auth import get_user_model
from django.core.handlers.asgi import ASGIHandler
from django.db import OperationalError, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

import run_mobile_https as listener
from . import qr_association as qr, qr_views
from .mobile_controller import digest
from .models import (
    BoardAssociation, BoardAssociationEvent, CameraState, Capture, CaptureCommand,
    ControllerBoard, ControllerTicket, Course, LessonSession, ProcessingTask,
)

MOBILE = dict(
    QR_ASSOCIATION_ENABLED=True, BOARD_IDENTITY_ENABLED=False, MOBILE_CONTROLLER_ENABLED=False,
    ALLOWED_HOSTS=[listener.HOST], ROOT_URLCONF='config.mobile_urls', SECURE_PROXY_SSL_HEADER=None,
    DEVICE_TOKEN='z' * 43, MIDDLEWARE=[
        'django.middleware.security.SecurityMiddleware',
        'apps.core.mobile_session.MobileSessions',
        'django.middleware.common.CommonMiddleware',
        'django.middleware.csrf.CsrfViewMiddleware',
        'django.contrib.auth.middleware.AuthenticationMiddleware',
    ],
)


class Fixture:
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(qr_views, 'limits', qr_views.Limits()))
        self.secret = secrets.token_urlsafe(32)
        self.board = ControllerBoard.objects.create(enabled=True, credential_digest=digest(self.secret))
        self.station, _ = CameraState.objects.update_or_create(
            pk=1, defaults={'controller_board': self.board, 'last_seen': timezone.now()})
        self.data = dict(board_id=str(self.board.pk), identity_generation=1)
        self.app = ASGIHandler()
        self.boundary = listener.restricted(self.app)


@override_settings(**MOBILE)
class BoardAPI(Fixture, TransactionTestCase):
    def request(self, action='issue', body=None, auth=True, extra=(), direct=False, **changes):
        if body is None:
            body = json.dumps(self.data).encode()
        path = qr_views.PREFIX + action + '/'
        headers = [(b'host', b'192.168.137.1:8443'), (b'content-type', b'application/json'),
                   (b'content-length', str(len(body)).encode()), *extra]
        if auth:
            headers.append((b'authorization', ('Board ' + self.secret).encode() if auth is True else auth))
        scope = dict(type='http', asgi={'version': '3.0'}, http_version='1.1', scheme='https',
                     method='POST', path=path, raw_path=path.encode(), query_string=b'',
                     server=(listener.HOST, listener.PORT), client=('192.168.137.20', 50001),
                     headers=headers)
        scope.update(changes)

        async def invoke():
            c = ApplicationCommunicator(self.app if direct else self.boundary, scope)
            await c.send_input({'type': 'http.request', 'body': body})
            start = await c.receive_output(timeout=8)
            response = await c.receive_output(timeout=8)
            await c.wait(timeout=8)
            self.assertIn((b'cache-control', b'no-store'),
                          [(k.lower(), v) for k, v in start['headers']])
            return start['status'], json.loads(response['body'])
        return async_to_sync(invoke)()

    def untouched(self):
        self.board.refresh_from_db()
        self.assertIsNone(self.board.last_authenticated_at)
        self.assertFalse(BoardAssociation.objects.exists() or BoardAssociationEvent.objects.exists())

    def test_issue(self):
        code, value = self.request()
        self.assertEqual(code, 201)
        self.assertEqual(set(value), {'state', 'payload', 'expires_at'})
        self.assertRegex(value['payload'], r'\AWB1:[A-Za-z0-9_-]{32}\Z')
        row = BoardAssociation.objects.get()
        self.assertEqual(row.token_digest, qr.token_digest(value['payload']))
        self.assertEqual(row.token_expires_at - row.issued_at, timedelta(seconds=60))
        self.assertEqual(BoardAssociationEvent.objects.get().state, 'issued')
        self.board.refresh_from_db()
        self.assertTrue(timezone.is_aware(self.board.last_authenticated_at))
        self.assertLessEqual(self.board.last_authenticated_at, row.issued_at)
        self.assertEqual(CameraState.objects.get().last_seen, self.station.last_seen)
        self.assertIsNone(CameraState.objects.get().armed_session_id)
        for model in (ControllerTicket, LessonSession, CaptureCommand, ProcessingTask, Capture):
            self.assertFalse(model.objects.exists())
        stored = str(list(BoardAssociation.objects.values())) + str(list(BoardAssociationEvent.objects.values()))
        for secret in (self.secret, value['payload'][4:]):
            self.assertNotIn(secret, stored)

    def test_missing_wrong_shared(self):
        for auth in (False, b'Bearer invalid', b'Board invalid', b'Board ' + b'x'*43):
            self.assertEqual(self.request(auth=auth)[0], 403)
        ControllerBoard.objects.update(credential_digest=digest('z'*43))
        self.assertEqual(self.request(auth=b'Board ' + b'z'*43)[0], 403)
        self.untouched()

    def test_disabled_unbound_wrong_binding(self):
        ControllerBoard.objects.update(enabled=False)
        self.assertEqual(self.request()[0], 403)
        ControllerBoard.objects.update(enabled=True)
        CameraState.objects.update(controller_board=None)
        self.assertEqual(self.request('status')[0], 403)
        other = ControllerBoard.objects.create(enabled=True, credential_digest=digest('a'*43))
        CameraState.objects.update(controller_board=other)
        self.assertEqual(self.request()[0], 403)
        self.assertEqual(self.request(auth=b'Board ' + b'a'*43)[0], 403)
        other.refresh_from_db()
        self.assertIsNone(other.last_authenticated_at)
        self.untouched()

    def test_generation(self):
        ControllerBoard.objects.update(identity_generation=2)
        self.assertEqual(self.request()[0], 403)
        self.untouched()
        self.data['identity_generation'] = 2
        self.assertEqual(self.request()[0], 201)
        self.assertEqual(BoardAssociation.objects.get().identity_generation, 2)

    def test_disabled_and_direct_bypass(self):
        for flag in (dict(QR_ASSOCIATION_ENABLED=False), dict(BOARD_IDENTITY_ENABLED=True),
                     dict(MOBILE_CONTROLLER_ENABLED=True)):
            with override_settings(**flag):
                self.assertEqual(self.request()[0], 403)
        self.assertEqual(self.request(direct=True)[0], 403)
        self.untouched()

    def test_transport(self):
        for change in (dict(scheme='http'), dict(method='GET'), dict(query_string=b'a=b'),
                       dict(raw_path=b'/api/controller/qr/board/%69ssue/'),
                       dict(client=('10.1.1.1', 1000)), dict(body=b'x'*129)):
            self.assertEqual(self.request(**change)[0], 403)
        for name in (b'cookie', b'x-csrftoken', b'forwarded', b'x-forwarded-proto', b'x_forwarded_proto',
                     b'authorization', b'content-type', b'content-length', b'transfer-encoding',
                     b'origin', b'host', b'x-device-token'):
            self.assertEqual(self.request(extra=[(name, b'https')])[0], 403)
        self.untouched()

    def test_malformed_body(self):
        valid = json.dumps(self.data).encode()
        for body in (b'{}', b'null', b'[]', b'\xff', b'{', valid + b'{}',
                     valid[:-1] + b',"identity_generation":1}', valid[:-1] + b',"extra":1}',
                     valid.replace(b': 1}', b': true}'), valid.replace(b': 1}', b': 0}')):
            self.assertEqual(self.request(body=body)[0], 400)
        self.untouched()

    def test_lost_response_and_expiration(self):
        start = timezone.now()
        with patch.object(timezone, 'now', return_value=start) as clock:
            _, issued = self.request()
            clock.return_value += timedelta(seconds=59)
            self.assertEqual(self.request(), (409, {'code': 'unavailable'}))
            self.board.refresh_from_db()
            self.assertEqual(self.board.last_authenticated_at, start)
            self.assertEqual(self.request('status'), (200, dict(state='issued', expires_at=issued['expires_at'])))
            self.assertEqual(BoardAssociation.objects.count(), 1)
            clock.return_value += timedelta(seconds=1)
            code, replacement = self.request()
            self.assertEqual(code, 201)
            self.assertNotEqual(replacement['payload'], issued['payload'])
            self.assertEqual(BoardAssociation.objects.filter(state='expired').count(), 1)
            self.assertEqual(BoardAssociationEvent.objects.count(), 3)

    def test_status_expiry_contact_and_isolation(self):
        self.request()
        row = BoardAssociation.objects.get()
        with patch.object(timezone, 'now', return_value=row.token_expires_at):
            self.assertEqual(self.request('status'), (200, dict(state='idle', expires_at=None)))
        self.board.refresh_from_db()
        self.assertEqual(self.board.last_authenticated_at, row.token_expires_at)
        self.assertEqual(BoardAssociation.objects.get().state, 'expired')
        self.assertEqual(self.request()[0], 409)  # clock moved backwards

    def test_reassignment(self):
        self.request()
        self.secret = secrets.token_urlsafe(32)
        other = ControllerBoard.objects.create(enabled=True, credential_digest=digest(self.secret))
        CameraState.objects.update(controller_board=other)
        self.assertEqual(self.request('status')[0], 403)
        self.data['board_id'] = str(other.pk)
        self.assertEqual(self.request('status'), (200, dict(state='idle', expires_at=None)))
        self.assertEqual(self.request()[0], 409)

    def test_pending_and_active_are_read_only(self):
        # Synthetic persisted states only; no claim or confirmation service.
        self.assertEqual(self.request()[0], 201)
        now = timezone.now()
        BoardAssociation.objects.update(
            state='pending', teacher=get_user_model().objects.create_user(username='synthetic'),
            course=Course.objects.create(code='T', name='Test'), login_digest='a'*64,
            login_expires_at=now + timedelta(hours=1), claimed_at=now,
            confirmation_digest='b'*64, confirmation_expires_at=now + qr.CONFIRMATION_WINDOW)
        for state in ('pending', 'active'):
            if state == 'active':
                BoardAssociation.objects.update(state='active', confirmation_digest=None,
                                                confirmed_at=now, lease_expires_at=now + qr.LEASE_TTL)
            before = BoardAssociation.objects.values().get()
            code, status = self.request('status')
            self.assertEqual(code, 200)
            self.assertEqual(set(status), {'state', 'expires_at'})
            self.assertEqual(status['state'], state)
            self.assertEqual(self.request()[0], 409)
            self.assertEqual(BoardAssociation.objects.values().get(), before)
            self.assertFalse(ControllerTicket.objects.exists())

    def test_old_generation_is_not_reported(self):
        self.assertEqual(self.request()[0], 201)
        ControllerBoard.objects.update(identity_generation=2)
        self.assertEqual(self.request('status')[0], 403)
        self.data['identity_generation'] = 2
        self.assertEqual(self.request('status'), (200, dict(state='idle', expires_at=None)))
        self.assertEqual(self.request()[0], 409)

    def test_busy_station(self):
        lesson = LessonSession.objects.create(
            course=Course.objects.create(code='T', name='Synthetic'), date=timezone.localdate(), title='T')
        CameraState.objects.update(armed_session=lesson)
        self.assertEqual(self.request()[0], 409)
        self.untouched()

    def test_source_limit(self):
        with patch.object(qr_views, 'monotonic', return_value=1):
            for _ in range(90):
                self.assertEqual(self.request(auth=False)[0], 403)
            self.assertEqual(self.request()[0], 429)
        self.untouched()

    def test_board_limit(self):
        with patch.object(qr_views, 'monotonic', return_value=1) as clock:
            self.assertEqual(self.request()[0], 201)
            for _ in range(3):
                self.assertEqual(self.request()[0], 409)
            self.assertEqual(self.request(client=('192.168.137.21', 3456))[0], 429)
            self.assertEqual(self.request('status')[0], 200)
            clock.return_value = 61
            self.assertEqual(self.request()[0], 409)

    def test_failure_sanitized_and_atomic(self):
        with patch.object(qr, '_record', side_effect=OperationalError(self.secret)):
            self.assertEqual(self.request(), (503, {'code': 'service_unavailable'}))
        self.untouched()

    def test_concurrent_issue(self):
        barrier = Barrier(2, timeout=8)

        def call():
            try:
                barrier.wait()
                return self.request()[0]
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(call) for _ in range(2)]
            self.assertCountEqual([f.result(timeout=12) for f in futures], [201, 409])
        self.assertEqual(BoardAssociation.objects.count(), 1)
        self.assertEqual(BoardAssociationEvent.objects.count(), 1)
