import json
import secrets
from datetime import timedelta
from unittest.mock import patch

from asgiref.sync import async_to_sync
from asgiref.testing import ApplicationCommunicator
from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.contrib.sessions.models import Session
from django.db import OperationalError
from django.test import TransactionTestCase, override_settings
from django.utils import timezone

from . import mobile_session as mobile, qr_association as qr, qr_views as views
from .mobile_controller import camera_ready_until, digest
from .models import (
    BoardAssociation, BoardAssociationEvent, CameraState, Capture, CaptureCommand,
    ControllerBoard, ControllerTicket, Course, LessonSession, PdfDocument, ProcessingTask,
    StudentProfile, TeacherProfile,
)
from .test_qr_board_api import Fixture, MOBILE

TEACHER = dict(**MOBILE, SESSION_COOKIE_NAME=mobile.COOKIE, CSRF_COOKIE_NAME=mobile.CSRF,
               CSRF_FAILURE_VIEW='apps.core.mobile_auth.csrf_failure',
               SESSION_COOKIE_SECURE=True, CSRF_COOKIE_SECURE=True, SESSION_COOKIE_AGE=mobile.LIFETIME)


def principal(name):
    user = get_user_model().objects.create_user(username=name)
    profile = TeacherProfile.objects.create(user=user, approval_status='approved')
    course = Course.objects.create(code=name, name=name, assigned_professor=profile)
    return user, course


def login(user):
    session = mobile.SessionStore()
    session.update({SESSION_KEY: str(user.pk), HASH_SESSION_KEY: user.get_session_auth_hash(),
                    BACKEND_SESSION_KEY: 'django.contrib.auth.backends.ModelBackend',
                    'authentication_context': mobile.CONTEXT,
                    'mobile_issued_at': int(timezone.now().timestamp())})
    session.set_expiry(timezone.now() + timedelta(hours=7))
    session.create()
    return session


class ClaimFixture(Fixture):
    def setUp(self):
        super().setUp()
        self.user, self.course = principal('owner')
        self.session = login(self.user)
        self.key = self.session.session_key
        ControllerBoard.objects.update(last_authenticated_at=timezone.now())
        self.row, self.payload = qr.reserve_offer(self.board.pk)
        self.data = dict(payload=self.payload, course_id=self.course.pk)


@override_settings(**TEACHER)
class ClaimAPI(ClaimFixture, TransactionTestCase):
    def call(self, *, body=None, key=None, cookie=None, csrf='a'*32, extra=(), **changes):
        if body is None:
            body = json.dumps(self.data).encode()
        if cookie is None:
            cookie = f'{mobile.COOKIE}={mobile.envelope().sign(key or self.key)}; {mobile.CSRF}={"a"*32}'
        headers = [(b'host', b'192.168.137.1:8443'), (b'origin', b'https://192.168.137.1:8443'),
                   (b'content-type', b'application/json'), (b'content-length', str(len(body)).encode()),
                   *extra]
        if cookie:
            headers.append((b'cookie', cookie.encode()))
        if csrf:
            headers.append((b'x-csrftoken', csrf.encode()))
        scope = dict(type='http', asgi={'version': '3.0'}, http_version='1.1', scheme='https',
                     method='POST', path=views.CLAIM, raw_path=views.CLAIM.encode(), query_string=b'',
                     server=('192.168.137.1', 8443), client=('192.168.137.23', 50001), headers=headers)
        scope.update(changes)

        async def send():
            c = ApplicationCommunicator(self.boundary, scope)
            await c.send_input({'type': 'http.request', 'body': body})
            start = await c.receive_output(timeout=6)
            message = await c.receive_output(timeout=6)
            await c.wait(timeout=6)
            self.assertIn((b'cache-control', b'no-store'), start['headers'])
            return start['status'], json.loads(message['body'])
        return async_to_sync(send)()

    def untouched(self):
        self.row.refresh_from_db()
        self.assertEqual(self.row.state, 'issued')
        self.assertIsNone(self.row.teacher_id)
        self.assertEqual(BoardAssociationEvent.objects.get().state, 'issued')

    def lesson(self, **kwargs):
        args = dict(course=self.course, owner=self.user, title='Test', date=timezone.localdate())
        return LessonSession.objects.create(**{**args, **kwargs})

    def test_claim_and_no_side_effects(self):
        code, result = self.call()
        self.assertEqual(code, 200)
        self.row.refresh_from_db()
        row = self.row
        self.assertEqual(result, dict(association_id=str(row.pk), state='pending_confirmation',
                                      confirmation_expires_at=row.confirmation_expires_at.isoformat()))
        self.assertEqual((row.state, row.teacher_id, row.course_id, row.lesson_id),
                         ('pending', self.user.pk, self.course.pk, None))
        self.assertEqual(row.confirmation_expires_at - row.claimed_at, timedelta(seconds=15))
        self.assertEqual(row.login_digest, qr.login_digest(self.key))
        challenge = qr._confirmation_challenge(row)
        self.assertEqual(digest(challenge), row.confirmation_digest)
        row.identity_generation += 1
        self.assertNotEqual(challenge, qr._confirmation_challenge(row))
        self.assertIsNone(row.confirmed_at)
        self.assertIsNone(row.lease_expires_at)
        self.assertEqual(BoardAssociationEvent.objects.filter(state='pending').count(), 1)
        stored = str(list(BoardAssociation.objects.values())) + str(list(BoardAssociationEvent.objects.values()))
        for secret in (self.payload[4:], self.key, challenge, self.secret):
            self.assertNotIn(secret, stored + str(result))
        self.station.refresh_from_db()
        self.assertIsNone(self.station.armed_session_id)
        self.assertIsNone(camera_ready_until(self.station, None))
        for model in (LessonSession, ControllerTicket, CaptureCommand, ProcessingTask, Capture, PdfDocument):
            self.assertFalse(model.objects.exists())

    def test_owned_draft(self):
        lesson = self.lesson()
        self.data['lesson_id'] = lesson.pk
        self.assertEqual(self.call()[0], 200)
        self.assertEqual(BoardAssociation.objects.get().lesson_id, lesson.pk)
        lesson.refresh_from_db()
        self.assertEqual(lesson.status, 'draft')

    def test_wrong_course_owner_lifecycle(self):
        other, course = principal('other')
        self.assertEqual(self.call(key=login(other).session_key)[0], 409)
        for kwargs in (dict(owner=other), dict(course=course), dict(status='finalized')):
            self.data['lesson_id'] = self.lesson(**kwargs).pk
            self.assertEqual(self.call()[0], 409)
        self.untouched()

    def test_ineligible_profiles(self):
        for status in ('pending', 'rejected'):
            TeacherProfile.objects.update(approval_status=status)
            self.assertEqual(self.call()[0], 409)
        TeacherProfile.objects.update(approval_status='approved')
        get_user_model().objects.update(is_superuser=True)
        self.assertEqual(self.call()[0], 409)
        get_user_model().objects.update(is_superuser=False)
        StudentProfile.objects.create(user=self.user)
        self.assertEqual(self.call()[0], 409)
        get_user_model().objects.update(is_active=False)
        self.assertEqual(self.call()[0], 403)
        self.untouched()

    def test_cookie_and_csrf(self):
        for options in (dict(cookie=''), dict(cookie='sessionid=legacy'),
                        dict(cookie=f'{mobile.COOKIE}=bad'), dict(cookie=f'{mobile.CSRF}={"a"*32}'),
                        dict(csrf=''), dict(csrf='b'*32), dict(extra=[(b'authorization', b'Board test')])):
            self.assertIn(self.call(**options)[0], (401, 403))
        self.untouched()

    def test_context_expiry_and_replacement(self):
        self.session['authentication_context'] = 'legacy'
        self.session.save()
        self.assertEqual(self.call()[0], 401)
        self.session['authentication_context'] = mobile.CONTEXT
        self.session['mobile_issued_at'] -= mobile.LIFETIME
        self.session.save()
        self.assertEqual(self.call()[0], 401)
        Session.objects.update(expire_date=timezone.now())
        self.assertIn(self.call()[0], (401, 403))
        self.session.flush()
        login(self.user)
        self.assertIn(self.call()[0], (401, 403))
        self.untouched()

    def test_boundary(self):
        for change in (dict(query_string=b'token=bad'), dict(method='GET'), dict(scheme='http'),
                       dict(raw_path=b'/api/controller/qr/%63laim/'), dict(body=b'x'*193)):
            self.assertEqual(self.call(**change)[0], 403)
        for name in (b'forwarded', b'x-forwarded-proto', b'cookie', b'content-length',
                     b'transfer-encoding', b'x-csrftoken', b'content-type'):
            self.assertEqual(self.call(extra=[(name, b'https')])[0], 403)
        with override_settings(QR_ASSOCIATION_ENABLED=False):
            self.assertEqual(self.call()[0], 403)
        self.untouched()

    def test_strict_json(self):
        valid = json.dumps(self.data).encode()
        for body in (b'[]', b'\xff', b'{}', valid[:-1]+b',"course_id":1}',
                     valid[:-1]+b',"teacher_id":1}', valid[:-1]+b',"lesson_id":null}',
                     valid[:-1]+b',"lesson_id":true}', valid[:-1]+b',"lesson_id":"1"}',
                     valid[:-1]+b',"lesson_id":-1}', valid[:-1]+b',"lesson_id":1.5}'):
            self.assertEqual(self.call(body=body)[0], 400)
        self.untouched()

    def test_payload(self):
        for value in ('https://example.invalid/', self.payload[:-1], self.payload+'=', None, [], 1):
            self.data['payload'] = value
            self.assertEqual(self.call()[0], 400)
        self.untouched()

    def test_replay_and_lost_response(self):
        code, original = self.call()
        self.assertEqual(code, 200)
        self.row.refresh_from_db()
        self.assertEqual(self.call(), (200, original))
        self.assertEqual(self.call(key=login(self.user).session_key)[0], 409)
        other, course = principal('other')
        self.data['course_id'] = course.pk
        self.assertEqual(self.call(key=login(other).session_key), (409, {'code': 'unavailable'}))
        self.data['course_id'] = self.course.pk
        self.data['lesson_id'] = self.lesson().pk
        self.assertEqual(self.call()[0], 409)
        del self.data['lesson_id']
        with patch.object(timezone, 'now', return_value=self.row.confirmation_expires_at):
            self.assertEqual(self.call()[0], 409)
        self.assertEqual(BoardAssociationEvent.objects.filter(state='pending').count(), 1)

    def test_closed_offer(self):
        for state in ('cancelled', 'revoked', 'expired'):
            BoardAssociation.objects.update(state=state, closed_at=timezone.now())
            self.assertEqual(self.call()[0], 409)
        self.assertFalse(BoardAssociationEvent.objects.filter(state='pending').exists())

    def test_exact_expiry(self):
        ControllerBoard.objects.update(last_authenticated_at=self.row.token_expires_at)
        with patch.object(timezone, 'now', return_value=self.row.token_expires_at):
            self.assertEqual(self.call()[0], 409)
        self.untouched()

    def test_board_and_station(self):
        ControllerBoard.objects.update(enabled=False)
        self.assertEqual(self.call()[0], 409)
        ControllerBoard.objects.update(enabled=True, identity_generation=2)
        self.assertEqual(self.call()[0], 409)
        ControllerBoard.objects.update(identity_generation=1)
        CameraState.objects.update(controller_board=None)
        self.assertEqual(self.call()[0], 409)
        CameraState.objects.update(controller_board=self.board, armed_session=self.lesson())
        self.assertEqual(self.call()[0], 409)
        self.untouched()

    def test_contact_boundary(self):
        now = timezone.now()
        with patch.object(timezone, 'now', return_value=now):
            for age in (31, -1):
                ControllerBoard.objects.update(last_authenticated_at=now - timedelta(seconds=age))
                self.assertEqual(self.call()[0], 409)
            self.untouched()
            ControllerBoard.objects.update(last_authenticated_at=now - timedelta(seconds=30))
            self.assertEqual(self.call()[0], 200)

    def test_teacher_limit(self):
        with patch.object(views, 'monotonic', return_value=1):
            for _ in range(10):
                views.limits.take(('claim', self.user.pk), 10)
            self.assertEqual(self.call()[0], 429)
        self.untouched()

    def test_rollback(self):
        with patch.object(qr, '_record', side_effect=OperationalError(self.payload)):
            self.assertEqual(self.call(), (503, {'code': 'service_unavailable'}))
        self.untouched()
