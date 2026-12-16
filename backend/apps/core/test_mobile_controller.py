from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from secrets import token_urlsafe
from threading import Barrier, Event
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import BACKEND_SESSION_KEY, HASH_SESSION_KEY, SESSION_KEY, get_user_model
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.db import connection, connections, transaction
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .mobile_controller import digest
from .models import (
    CameraState, CaptureCommand, ControllerBoard, ControllerTicket, Course,
    LessonSession, PdfDocument, ProcessingTask, TeacherProfile,
)


@override_settings(MOBILE_CONTROLLER_ENABLED=True, OCR_UPLOAD_TRIGGER_ENABLED=True,
                   DEVICE_TOKEN='test-physical-token')
class MobileControllerTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.phone = APIClient()
        self.owner = get_user_model().objects.create_user(username='owner')
        self.profile = TeacherProfile.objects.create(user=self.owner, approval_status='approved')
        self.phone.force_login(self.owner)
        self.lesson = LessonSession.objects.create(
            owner=self.owner, course=Course.objects.create(code='C', name='Board'),
            title='Lesson', date=timezone.localdate())
        self.arm()
        self.key = token_urlsafe(32)
        self.board = ControllerBoard.objects.create(credential_digest=digest(self.key), enabled=True)
        CameraState.objects.update(controller_board=self.board)
        self.body = dict(lesson_id=self.lesson.pk, action='end', board_id=str(self.board.pk),
                         arm_generation=str(CameraState.objects.get().arm_generation))
        self.status_url = f'/api/controller/lessons/{self.lesson.pk}/status/'

    def arm(self):
        self.assertEqual(self.phone.post(f'/api/sessions/{self.lesson.pk}/arm/').status_code, 200)

    def issue(self, **changes):
        return self.phone.post('/api/controller/tickets/', self.body | changes, format='json', secure=True)

    def ticket(self, action='end'):
        response = self.issue(action=action)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response['Cache-Control'], 'no-store')
        return self.body | dict(action=action, ticket=response.data['ticket'])

    def redeem(self, body, key=None):
        return APIClient().post('/api/controller/redeem/', body, format='json', secure=True,
                                HTTP_AUTHORIZATION='Board ' + (key or self.key))

    def ready(self):
        self.enterContext(patch('apps.core.mobile_controller.camera_ready_until',
                                return_value=timezone.now() + timedelta(minutes=1)))

    def physical(self, endpoint):
        return APIClient().post('/api/device/' + endpoint + '/', HTTP_AUTHORIZATION='Token test-physical-token')

    @override_settings(MOBILE_CONTROLLER_ENABLED=False)
    def test_disabled(self):
        CameraState.objects.all().delete()
        self.assertEqual(self.phone.get(self.status_url).status_code, 404)
        self.assertEqual(self.issue().status_code, 404)
        self.assertEqual(self.redeem(self.body).status_code, 404)
        self.assertFalse(CameraState.objects.exists() or ControllerTicket.objects.exists())

    def test_transport_csrf_and_readiness(self):
        self.assertEqual(self.phone.get(self.status_url, HTTP_X_FORWARDED_PROTO='https').status_code, 403)
        strict = APIClient(enforce_csrf_checks=True)
        strict.force_login(self.owner)
        self.assertEqual(strict.post('/api/controller/tickets/', self.body, secure=True).status_code, 403)
        response = self.phone.get(self.status_url, secure=True)
        self.assertFalse(response.data['camera_ready'])
        self.assertEqual(self.issue(action='capture').status_code, 409)
        with patch('apps.core.mobile_controller.camera_ready_until', return_value=timezone.now()+timedelta(minutes=1)):
            capture = self.ticket('capture')
        self.assertEqual(self.redeem(capture).status_code, 409)
        self.assertFalse(CaptureCommand.objects.exists())

    def test_binding_and_receipt(self):
        body = self.ticket()
        for changes in [dict(action='capture'), dict(lesson_id=self.lesson.pk+1), dict(arm_generation=str(uuid4()))]:
            self.assertEqual(self.redeem(body | changes).status_code, 404)
        other = token_urlsafe(32)
        ControllerBoard.objects.create(credential_digest=digest(other), enabled=True)
        self.assertEqual(self.redeem(body, other).status_code, 404)
        self.assertFalse(self.redeem(body).data['already_executed'])
        self.assertTrue(self.redeem(body).data['already_executed'])
        ControllerTicket.objects.update(consumed_at=timezone.now()-timedelta(minutes=11))
        self.assertEqual(self.redeem(body).status_code, 404)
        self.assertFalse(PdfDocument.objects.exists() or ProcessingTask.objects.exists())

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=False)
    def test_legacy_end_receipt_after_reassignment(self):
        other = get_user_model().objects.create_user(username='new-professor')
        professor = TeacherProfile.objects.create(user=other, approval_status='approved')
        Course.objects.update(assigned_professor=professor)
        body = self.ticket()
        self.assertFalse(ProcessingTask.objects.exists())
        end = self.redeem(body)
        self.assertEqual(end.data['session_status'], 'processing')
        self.assertTrue(self.redeem(body).data['already_executed'])
        self.assertEqual(ProcessingTask.objects.filter(task_type='process_session').count(), 1)
        self.assertFalse(PdfDocument.objects.exists())
        self.profile.approval_status = 'rejected'
        self.profile.save()
        self.assertEqual(self.redeem(body).status_code, 404)

    def test_board_contact_and_credential_isolation(self):
        body = self.ticket()
        CameraState.objects.update(last_seen=timezone.now())
        self.assertFalse(self.phone.get(self.status_url, secure=True).data['board_online'])
        for auth in ('', 'Token test-physical-token'):
            response = self.phone.post('/api/controller/redeem/', body, secure=True,
                                       format='json', HTTP_AUTHORIZATION=auth)
            self.assertEqual(response.status_code, 404)
        self.assertEqual(self.redeem(body).status_code, 200)
        self.assertTrue(self.phone.get(self.status_url, secure=True).data['board_online'])

    def test_board_disabled_and_session_expired(self):
        body = self.ticket()
        ControllerBoard.objects.update(enabled=False)
        self.assertEqual(self.issue().status_code, 404)
        self.assertEqual(self.redeem(body).status_code, 404)
        ControllerBoard.objects.update(enabled=True)
        Session.objects.update(expire_date=timezone.now())
        self.assertEqual(self.redeem(body).status_code, 404)

    def test_invalid_login_data(self):
        body = self.ticket()
        login = self.phone.session
        original = dict(login.items())
        for field, value in [(BACKEND_SESSION_KEY, 'other'), (SESSION_KEY, '0'), (HASH_SESSION_KEY, {})]:
            with self.subTest(field=field):
                login.update(original)
                login[field] = value
                login.save()
                self.assertEqual(self.redeem(body).status_code, 404)
        self.assertFalse(ControllerTicket.objects.exclude(consumed_at=None).exists())

    def test_issue_prunes_expired_tickets_without_extending_authority(self):
        expired = self.ticket()
        now = timezone.now()
        ControllerTicket.objects.update(issued_at=now-timedelta(minutes=2), expires_at=now)
        self.assertEqual(self.redeem(expired).status_code, 404)
        fresh = self.ticket()
        self.assertNotEqual(expired['ticket'], fresh['ticket'])
        self.assertEqual(ControllerTicket.objects.count(), 1)

    def test_authority_changes(self):
        body = self.ticket()
        self.profile.approval_status = 'rejected'
        self.profile.save()
        self.assertEqual(self.redeem(body).status_code, 404)
        self.assertEqual(self.issue().status_code, 403)
        other = get_user_model().objects.create_user(username='other')
        self.phone.force_login(other)
        self.assertEqual(self.issue().status_code, 403)
        TeacherProfile.objects.create(user=other, approval_status='approved')
        self.assertEqual(self.issue().status_code, 404)
        other.is_superuser = True
        other.save()
        admin_ticket = self.ticket()
        other.is_active = False
        other.save()
        self.assertEqual(self.redeem(admin_ticket).status_code, 404)

    def test_password_and_logout(self):
        body = self.ticket()
        self.owner.set_unusable_password()
        self.owner.save()
        self.assertEqual(self.redeem(body).status_code, 404)
        self.phone.force_login(self.owner)
        body = self.ticket()
        self.phone.logout()
        self.assertEqual(self.redeem(body).status_code, 404)

    def test_generation_and_expiry(self):
        body = self.ticket()
        self.phone.post(f'/api/sessions/{self.lesson.pk}/disarm/')
        self.arm()
        self.assertNotEqual(str(CameraState.objects.get().arm_generation), body['arm_generation'])
        self.assertEqual(self.redeem(body).status_code, 409)
        self.body['arm_generation'] = str(CameraState.objects.get().arm_generation)
        body = self.ticket()
        CameraState.objects.update(expires_at=timezone.now())
        self.assertEqual(self.redeem(body).status_code, 409)

    def test_rollback(self):
        self.ready()
        body = self.ticket('capture')
        with patch.object(ControllerTicket, 'save', side_effect=RuntimeError('failed receipt')):
            with self.assertRaises(RuntimeError):
                self.redeem(body)
        self.assertFalse(CaptureCommand.objects.exists())
        self.assertIsNone(ControllerTicket.objects.get().consumed_at)

    def race(self, *operations):
        barrier = Barrier(len(operations), timeout=10)
        def run(operation):
            try:
                barrier.wait()
                return operation()
            finally:
                connections.close_all()
        with ThreadPoolExecutor(len(operations)) as pool:
            return list(pool.map(run, operations))

    def test_capture_coalesces_and_replays(self):
        self.ready()
        body = self.ticket('capture')
        first, second, physical = self.race(lambda: self.redeem(body), lambda: self.redeem(body),
                                            lambda: self.physical('capture-request'))
        self.assertEqual({first.data['already_executed'], second.data['already_executed']}, {True, False})
        self.assertEqual(first.data['command_id'], physical.data['command_id'])
        self.assertEqual(CaptureCommand.objects.count(), 1)

    def test_physical_and_mobile_end(self):
        body = self.ticket()
        results = self.race(lambda: self.redeem(body), lambda: self.physical('end-session'))
        self.assertEqual(sorted(r.status_code for r in results), [200, 409])
        self.assertFalse(PdfDocument.objects.exists() or ProcessingTask.objects.exists())

    def test_physical_end_and_mobile_capture(self):
        self.ready()
        body = self.ticket('capture')
        capture, end = self.race(lambda: self.redeem(body), lambda: self.physical('end-session'))
        self.assertEqual(end.status_code, 200)
        self.assertIn(capture.status_code, (200, 409))
        self.assertEqual(CaptureCommand.objects.count(), int(capture.status_code == 200))

    def test_rearm_and_mobile_end(self):
        body = self.ticket()
        end, _ = self.race(lambda: self.redeem(body), self.arm)
        self.assertIn(end.status_code, (200, 409))
        state = CameraState.objects.get()
        self.assertEqual(state.armed_session_id, self.lesson.pk)
        self.assertNotEqual(str(state.arm_generation), body['arm_generation'])

    def test_logout_race(self):
        body = self.ticket()
        end, logout = self.race(lambda: self.redeem(body), lambda: self.phone.post('/api/auth/logout/'))
        self.assertEqual(logout.status_code, 200)
        self.assertIn(end.status_code, (200, 404))
        self.assertEqual(self.redeem(body).status_code, 404)
        self.assertFalse(Session.objects.exists())

    def test_expiry_after_lock_wait(self):
        body = self.ticket()
        reached = Event()
        def observe(execute, sql, params, many, context):
            if 'FOR UPDATE' in sql and ControllerBoard._meta.db_table in sql:
                reached.set()
            return execute(sql, params, many, context)
        def redeem_waiting():
            try:
                with connection.execute_wrapper(observe):
                    return self.redeem(body)
            finally:
                connections.close_all()
        with ThreadPoolExecutor(1) as pool:
            with transaction.atomic():
                ControllerBoard.objects.select_for_update().get(pk=self.board.pk)
                future = pool.submit(redeem_waiting)
                self.assertTrue(reached.wait(10))
                now = timezone.now()
                ControllerTicket.objects.update(issued_at=now-timedelta(minutes=1), expires_at=now)
            self.assertEqual(future.result(10).status_code, 404)
        self.assertIsNone(ControllerTicket.objects.get().consumed_at)
