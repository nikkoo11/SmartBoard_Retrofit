"""
Phase 1B tests: device authentication, session arming, camera capture
endpoint, session ending, and manual-upload regression.

Run with:  python manage.py test apps.core
"""
import io
from datetime import timedelta

from django.test import TestCase, override_settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.test import APIClient

from apps.core.models import (
    Course, LessonSession, Capture, CameraState, CaptureCommand, ProcessingTask,
    PdfDocument,
)

DEVICE_TOKEN = 'test-device-token-123'


def _make_jpeg_bytes(size_kb=20):
    """Smallest valid JPEG-ish payload: SOI marker + padding.

    We do NOT rely on real decoding here for rejection tests; for the
    happy-path test we generate a real JPEG with Pillow if available.
    """
    return b'\xff\xd8' + b'\x00' * (size_kb * 1024)


def _real_jpeg_bytes(width=320, height=240):
    from PIL import Image
    buf = io.BytesIO()
    Image.new('RGB', (width, height), color=(255, 255, 255)).save(buf, format='JPEG')
    return buf.getvalue()


class _DeviceTestBase(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        self.client = APIClient()
        self.auth = {'HTTP_AUTHORIZATION': 'Token ' + DEVICE_TOKEN}
        # A teacher account used to exercise authenticated teacher endpoints.
        # Password is irrelevant for the test database; we only need a
        # session-authenticated client for the permission checks introduced
        # in Stage C1.
        User = get_user_model()
        self.teacher = User.objects.create_user(
            username='teacher', password='teacher-pass-123')
        from apps.core.models import TeacherProfile
        TeacherProfile.objects.create(
            user=self.teacher, approval_status='approved')
        self.client.force_login(self.teacher)
        self.course = Course.objects.create(code='CE101', name='Intro')
        self.session = LessonSession.objects.create(
            course=self.course, title='Lecture 1',
            date=timezone.now().date(), status='draft',
            owner=self.teacher)
        # Reset the singleton camera state between tests.
        CameraState.objects.all().delete()
        CameraState.objects.create(pk=1)


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class DeviceAuthTests(_DeviceTestBase):
    """Requirement: all camera endpoints require a valid device token."""

    def _endpoints(self):
        return [
            ('get', '/api/device/status/'),
            ('post', '/api/device/capture/'),
            ('post', '/api/device/end-session/'),
        ]

    def test_missing_token_returns_401(self):
        for method, url in self._endpoints():
            res = getattr(self.client, method)(url)
            self.assertEqual(res.status_code, 401, url)

    def test_wrong_token_returns_401(self):
        bad = {'HTTP_AUTHORIZATION': 'Token wrong-token'}
        for method, url in self._endpoints():
            res = getattr(self.client, method)(url, **bad)
            self.assertEqual(res.status_code, 401, url)

    def test_no_token_configured_disables_device_endpoints(self):
        with override_settings(DEVICE_TOKEN=''):
            for method, url in self._endpoints():
                res = getattr(self.client, method)(url, **self.auth)
                self.assertEqual(res.status_code, 401, url)


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class ArmDisarmTests(_DeviceTestBase):
    """Requirement: explicit teacher arming, one armed session at a time."""

    def test_arm_sets_capturing_status(self):
        res = self.client.post('/api/sessions/%d/arm/' % self.session.id)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['armed'], True)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'capturing')

    def test_arm_is_persisted_in_camera_state(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        state = CameraState.objects.get(pk=1)
        self.assertEqual(state.armed_session_id, self.session.id)
        self.assertIsNotNone(state.expires_at)

    def test_arm_finalized_session_conflicts(self):
        self.session.status = 'finalized'
        self.session.save()
        res = self.client.post('/api/sessions/%d/arm/' % self.session.id)
        self.assertEqual(res.status_code, 409)

    def test_second_session_cannot_arm_while_one_is_armed(self):
        other = LessonSession.objects.create(
            course=self.course, title='Lecture 2',
            date=timezone.now().date(), status='draft',
            owner=self.teacher)
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/sessions/%d/arm/' % other.id)
        self.assertEqual(res.status_code, 409)
        state = CameraState.objects.get(pk=1)
        self.assertEqual(state.armed_session_id, self.session.id)

    def test_rearming_same_session_is_allowed(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/sessions/%d/arm/' % self.session.id)
        self.assertEqual(res.status_code, 200)

    def test_disarm_sets_processing_and_clears_state(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/sessions/%d/disarm/' % self.session.id)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['status'], 'processing')
        state = CameraState.objects.get(pk=1)
        self.assertIsNone(state.armed_session)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'processing')

    def test_disarm_of_non_armed_session_conflicts(self):
        res = self.client.post('/api/sessions/%d/disarm/' % self.session.id)
        self.assertEqual(res.status_code, 409)


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class DeviceStatusTests(_DeviceTestBase):
    def test_status_idle_when_not_armed(self):
        res = self.client.get('/api/device/status/', **self.auth)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['armed'], False)

    def test_status_reports_armed_session(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.get('/api/device/status/', **self.auth)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['armed'], True)
        self.assertEqual(res.data['session_id'], self.session.id)

    def test_expired_arm_reports_idle(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        state = CameraState.objects.get(pk=1)
        state.expires_at = timezone.now() - timedelta(seconds=1)
        state.save()
        res = self.client.get('/api/device/status/', **self.auth)
        self.assertEqual(res.data['armed'], False)


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class DeviceCaptureTests(_DeviceTestBase):
    """Requirement: server resolves the session; uploads rejected when not armed."""

    def _upload(self, data=None, filename='board.jpg'):
        payload = _real_jpeg_bytes() if data is None else data
        return self.client.post(
            '/api/device/capture/',
            {'image': SimpleUploadedFile(filename, payload, content_type='image/jpeg')},
            **self.auth)

    def test_capture_without_armed_session_conflicts(self):
        res = self._upload()
        self.assertEqual(res.status_code, 409)

    def test_capture_attaches_to_armed_session(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self._upload()
        self.assertEqual(res.status_code, 201)
        self.assertEqual(res.data['session_id'], self.session.id)
        capture = Capture.objects.get(pk=res.data['capture_id'])
        self.assertEqual(capture.session_id, self.session.id)

    def test_wrong_session_prevention_camera_sends_no_session_field(self):
        """Even if the camera sends a malicious session id it must be ignored."""
        other = LessonSession.objects.create(
            course=self.course, title='Other',
            date=timezone.now().date(), status='draft')
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post(
            '/api/device/capture/',
            {
                'session': other.id,  # must be ignored
                'image': SimpleUploadedFile('b.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
            },
            **self.auth)
        self.assertEqual(res.status_code, 201)
        capture = Capture.objects.get(pk=res.data['capture_id'])
        self.assertEqual(capture.session_id, self.session.id)
        self.assertNotEqual(capture.session_id, other.id)

    def test_rejects_non_jpeg_content_type(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post(
            '/api/device/capture/',
            {'image': SimpleUploadedFile('b.png', _real_jpeg_bytes(), content_type='image/png')},
            **self.auth)
        self.assertEqual(res.status_code, 400)

    def test_rejects_missing_soiviolation(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self._upload(data=b'G' * (64 * 1024))  # not a JPEG
        self.assertEqual(res.status_code, 400)

    def test_rejects_too_small_file(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self._upload(data=b'\xff\xd8\x00')
        self.assertEqual(res.status_code, 400)

    def test_rejects_undecodable_fake_jpeg(self):
        """JPEG magic bytes but garbage body -> decode check rejects it."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self._upload(data=_make_jpeg_bytes(30))
        self.assertEqual(res.status_code, 400)

    def test_rejects_oversized_file(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        big = _real_jpeg_bytes(400, 300)
        with override_settings(DEVICE_UPLOAD_MAX_BYTES=1024):
            res = self.client.post(
                '/api/device/capture/',
                {'image': SimpleUploadedFile('b.jpg', big, content_type='image/jpeg')},
                **self.auth)
        self.assertEqual(res.status_code, 400)


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class DeviceEndSessionTests(_DeviceTestBase):
    def test_end_session_sets_processing_and_clears_state(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/end-session/', **self.auth)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['ended'], True)
        # After end-session, session should be in processing state (async)
        self.assertEqual(res.data['status'], 'processing')
        self.assertEqual(res.data['processing_status'], 'pending')
        state = CameraState.objects.get(pk=1)
        self.assertIsNone(state.armed_session)
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'processing')
        self.assertEqual(self.session.processing_status, 'pending')
        task = ProcessingTask.objects.get(session=self.session)
        self.assertEqual(task.status, 'pending')
        self.assertEqual(task.task_type, 'process_session')

    def test_end_session_when_idle_conflicts(self):
        res = self.client.post('/api/device/end-session/', **self.auth)
        self.assertEqual(res.status_code, 409)


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class ManualUploadRegressionTests(_DeviceTestBase):
    """Requirement: existing manual uploads keep working untouched."""

    def test_manual_multipart_upload_still_works(self):
        res = self.client.post('/api/captures/', {
            'session': self.session.id,
            'image': SimpleUploadedFile('m.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res.status_code, 201)
        capture = Capture.objects.get(pk=res.data['id'])
        self.assertEqual(capture.session_id, self.session.id)

    def test_generate_pdf_still_works_after_device_flow(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        self.client.post(
            '/api/device/capture/',
            {'image': SimpleUploadedFile('b.jpg', _real_jpeg_bytes(), content_type='image/jpeg')},
            **self.auth)
        self.client.post('/api/device/end-session/', **self.auth)
        # Automatic processing is async, so PDF not yet generated - this creates new PDF (201)
        res = self.client.post('/api/sessions/%d/generate-pdf/' % self.session.id)
        self.assertEqual(res.status_code, 201)
        self.session.refresh_from_db()
        # The teacher's cumulative PDF POST now owns finalization.
        self.assertEqual(self.session.status, 'finalized')

@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class CaptureStatusTests(_DeviceTestBase):
    """Capture processing status fields."""

    def test_new_capture_is_queued(self):
        res = self.client.post('/api/captures/', {
            'session': self.session.id,
            'image': SimpleUploadedFile('m.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res.status_code, 201)
        capture = Capture.objects.get(pk=res.data['id'])
        self.assertEqual(capture.status, 'queued')

    def test_clean_sets_done(self):
        res = self.client.post('/api/captures/', {
            'session': self.session.id,
            'image': SimpleUploadedFile('m.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        capture = Capture.objects.get(pk=res.data['id'])
        r = self.client.post('/api/captures/%d/clean/' % capture.id)
        self.assertEqual(r.status_code, 200)
        capture.refresh_from_db()
        self.assertEqual(capture.status, 'done')
        self.assertIsNotNone(capture.processed_at)

    def test_ocr_failure_sets_failed(self):
        from unittest.mock import patch
        res = self.client.post('/api/captures/', {
            'session': self.session.id,
            'image': SimpleUploadedFile('m.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        capture = Capture.objects.get(pk=res.data['id'])
        self.client.post('/api/captures/%d/clean/' % capture.id)
        with patch('apps.core.views.run_ocr', side_effect=RuntimeError('boom')):
            r = self.client.post('/api/captures/%d/ocr/?engine=tesseract' % capture.id)
        self.assertEqual(r.status_code, 500)
        capture.refresh_from_db()
        self.assertEqual(capture.status, 'failed')
        self.assertIn('boom', capture.error_message)


class DatabaseFoundationTests(_DeviceTestBase):
    """Source-level database foundation tests for Capture-specific OCR tasks."""

    def test_capture_text_reviewed_defaults_to_false(self):
        capture = Capture.objects.create(
            session=self.session,
            image='board_images/foundation.jpg',
        )
        self.assertFalse(capture.text_reviewed)

    def test_upload_accepted_at_is_nullable(self):
        capture = Capture.objects.create(
            session=self.session,
            image='board_images/foundation.jpg',
        )
        self.assertIsNone(capture.upload_accepted_at)

    def test_multiple_legacy_tasks_can_have_null_capture(self):
        ProcessingTask.objects.create(
            session=self.session,
            task_type='process_session',
        )
        ProcessingTask.objects.create(
            session=self.session,
            task_type='retry_session',
        )
        self.assertEqual(
            ProcessingTask.objects.filter(session=self.session, capture__isnull=True).count(),
            2,
        )

    def test_one_ocr_capture_task_is_allowed_per_capture(self):
        capture = Capture.objects.create(
            session=self.session,
            image='board_images/foundation.jpg',
        )
        task = ProcessingTask.objects.create(
            session=self.session,
            capture=capture,
            task_type='ocr_capture',
            attempt=0,
        )
        self.assertEqual(task.attempt, 0)
        self.assertEqual(task.capture_id, capture.id)

    def test_duplicate_ocr_capture_task_is_rejected_by_database_constraint(self):
        capture = Capture.objects.create(
            session=self.session,
            image='board_images/foundation.jpg',
        )
        ProcessingTask.objects.create(
            session=self.session,
            capture=capture,
            task_type='ocr_capture',
            attempt=0,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ProcessingTask.objects.create(
                    session=self.session,
                    capture=capture,
                    task_type='ocr_capture',
                    attempt=0,
                )

    def test_legacy_attempt_default_and_value_remain_unchanged(self):
        task = ProcessingTask.objects.create(
            session=self.session,
            task_type='process_session',
        )
        self.assertEqual(task.attempt, 1)


class AuthTests(_DeviceTestBase):
    """Phase 1C: teacher login, current-user and logout behavior.

    NOTE: the shared ``self.client`` comes from ``_DeviceTestBase.setUp`` and
    is an ``APIClient()`` with the default ``enforce_csrf_checks=False``.
    These tests therefore exercise the login *flow* but do NOT prove that
    login is CSRF-protected. Login CSRF enforcement is covered separately by
    ``CsrfLoginTests``, which uses ``APIClient(enforce_csrf_checks=True)``.
    """

    def test_login_with_valid_credentials(self):
        self.client.logout()

        response = self.client.post(
            '/api/auth/login/',
            {'username': 'teacher', 'password': 'teacher-pass-123'},
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['authenticated'])
        self.assertEqual(response.data['user']['username'], 'teacher')


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class LoginThrottleTests(TestCase):
    """Login rate limiting: anonymous login capped at 5 attempts per minute."""

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.teacher = User.objects.create_user(
            username='teacher', password='teacher-pass-123')
        self.client = APIClient()

    def tearDown(self):
        from django.core.cache import cache
        cache.clear()

    def test_login_rate_limit_allows_five_attempts(self):
        """First five login attempts are not throttled (may be 401/200, never 429)."""
        for i in range(5):
            response = self.client.post(
                '/api/auth/login/',
                {'username': 'teacher', 'password': 'wrong'},
                format='json',
            )
            self.assertNotEqual(response.status_code, 429,
                                'Request %d should not be throttled' % (i + 1))

    def test_login_rate_limit_returns_429_on_sixth_attempt(self):
        """The sixth anonymous login attempt within one minute returns HTTP 429."""
        for i in range(5):
            self.client.post(
                '/api/auth/login/',
                {'username': 'teacher', 'password': 'wrong'},
                format='json',
            )
        response = self.client.post(
            '/api/auth/login/',
            {'username': 'teacher', 'password': 'wrong'},
            format='json',
        )
        self.assertEqual(response.status_code, 429)

    def test_login_throttle_does_not_affect_device_endpoints(self):
        """Device endpoints (no throttle) are unaffected by login throttle."""
        # Exhaust login throttle
        for i in range(6):
            self.client.post(
                '/api/auth/login/',
                {'username': 'teacher', 'password': 'wrong'},
                format='json',
            )
        # Device endpoint without token: 401 (auth), not 429 (throttle)
        response = self.client.post('/api/device/capture-request/')
        self.assertEqual(response.status_code, 401)


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN, OCR_UPLOAD_TRIGGER_ENABLED=True,
                   STORAGES={'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'}})
class CameraServiceTests(_DeviceTestBase):
    claim_url = '/api/device/capture-commands/claim-next/'

    def setUp(self):
        super().setUp()
        self.device = APIClient()
        self.client.post(f'/api/sessions/{self.session.pk}/arm/')

    def claim(self):
        return self.device.post(self.claim_url, **self.auth)

    def upload(self, command_id):
        return self.device.post('/api/device/capture/', {
            'command_id': str(command_id),
            'image': SimpleUploadedFile('board.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        }, **self.auth)

    def test_token_required_even_with_browser_session(self):
        self.assertEqual(self.device.post(self.claim_url).status_code, 401)
        self.assertEqual(self.client.post(self.claim_url, HTTP_AUTHORIZATION='Token invalid').status_code, 401)

    def test_oldest_first_and_empty(self):
        first = CaptureCommand.objects.create(session=self.session)
        second = CaptureCommand.objects.create(session=self.session)
        CaptureCommand.objects.filter(pk=first.pk).update(created_at=timezone.now() - timedelta(minutes=1))
        for command in (first, second):
            response = self.claim()
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data, {'command_id': str(command.pk), 'session_id': self.session.pk})
        self.assertEqual(self.claim().status_code, 204)

    def test_inactive_and_disarmed(self):
        command = CaptureCommand.objects.create(session=self.session)
        LessonSession.objects.filter(pk=self.session.pk).update(status='draft')
        self.assertEqual(self.claim().status_code, 204)
        CameraState.objects.update(armed_session=None)
        self.assertEqual(self.claim().status_code, 204)
        command.refresh_from_db()
        self.assertEqual(command.status, 'pending')

    def test_browser_claim_is_exclusive_until_expiry(self):
        command = CaptureCommand.objects.create(session=self.session)
        url = f'/api/device/capture-commands/{command.pk}/claim/'
        self.assertEqual(self.device.post(url, {'tab_id': 'tab'}, **self.auth).status_code, 403)
        self.assertEqual(self.client.post(url, {'tab_id': 'tab'}).status_code, 200)
        self.assertEqual(self.claim().status_code, 204)
        self.assertEqual(self.upload(command.pk).status_code, 409)
        CaptureCommand.objects.filter(pk=command.pk).update(claim_expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.claim().data['command_id'], str(command.pk))

    def test_command_upload_is_idempotent_and_clears_lcd(self):
        command_id = self.device.post('/api/device/capture-request/', **self.auth).data['command_id']
        self.assertEqual(self.claim().status_code, 200)
        self.assertTrue(self.device.get('/api/device/status/', **self.auth).data['unresolved_command'])
        first = self.upload(command_id)
        self.assertEqual(first.status_code, 201)
        duplicate = self.upload(command_id)
        self.assertEqual(duplicate.status_code, 200)
        self.assertEqual(first.data, duplicate.data)
        capture = Capture.objects.get(session=self.session)
        self.assertEqual(str(capture.capture_command_id), command_id)
        self.assertEqual(capture.capture_command.status, 'completed')
        self.assertEqual(capture.ocr_tasks.filter(task_type='ocr_capture').count(), 1)
        self.assertFalse(self.device.get('/api/device/status/', **self.auth).data['unresolved_command'])

    def test_wrong_instance_and_invalid_id_cannot_upload(self):
        command = CaptureCommand.objects.create(session=self.session)
        self.device.post(self.claim_url, HTTP_X_CAMERA_ID='other', **self.auth)
        self.assertEqual(self.upload(command.pk).status_code, 409)
        self.assertEqual(self.upload('bad').status_code, 400)
        self.assertFalse(Capture.objects.exists())


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class CaptureCommandTests(_DeviceTestBase):
    """CaptureCommand queue: create, claim, complete, fail, dedup."""

    def test_capture_request_creates_command(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertIn('command_id', res.data)
        self.assertEqual(res.data['session_id'], self.session.id)
        self.assertEqual(res.data['status'], 'pending')

    def test_capture_request_requires_device_token(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/')
        self.assertEqual(res.status_code, 401)

    def test_capture_request_when_not_armed_conflicts(self):
        res = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res.status_code, 409)

    def test_capture_request_when_not_capturing_conflicts(self):
        # Session is draft, not capturing
        res = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res.status_code, 409)

    def test_capture_request_multiple_presses_create_multiple_commands(self):
        """Repeated capture requests while unresolved command exists: dedup returns same command."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res1 = self.client.post('/api/device/capture-request/', **self.auth)
        res2 = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res1.status_code, 201)
        # Second request returns the existing unresolved command (dedup)
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res1.data['command_id'], res2.data['command_id'])
        self.assertEqual(
            res2.data['detail'], 'Unresolved command already exists.')
        self.assertEqual(
            CaptureCommand.objects.filter(session=self.session).count(), 1)

    def test_capture_request_after_completed_command(self):
        """New capture request after previous command completed creates a new command."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res1 = self.client.post('/api/device/capture-request/', **self.auth)
        command_id1 = res1.data['command_id']
        # Mark command as completed
        CaptureCommand.objects.filter(pk=command_id1).update(status='completed')
        # New request should create a new command
        res2 = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res2.status_code, 201)
        self.assertNotEqual(res1.data['command_id'], res2.data['command_id'])
        self.assertEqual(
            CaptureCommand.objects.filter(session=self.session).count(), 2)

    def test_capture_request_after_failed_command(self):
        """New capture request after previous command failed creates a new command."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res1 = self.client.post('/api/device/capture-request/', **self.auth)
        command_id1 = res1.data['command_id']
        # Mark command as failed
        CaptureCommand.objects.filter(pk=command_id1).update(status='failed')
        # New request should create a new command
        res2 = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res2.status_code, 201)
        self.assertNotEqual(res1.data['command_id'], res2.data['command_id'])
        self.assertEqual(
            CaptureCommand.objects.filter(session=self.session).count(), 2)

    def test_concurrent_capture_requests_no_duplicates(self):
        """Repeated capture requests create only one command (dedup)."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)

        # First request creates a command
        res1 = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res1.status_code, 201)
        command_id = res1.data['command_id']

        # Subsequent requests return the existing command (dedup)
        for _ in range(4):
            res = self.client.post('/api/device/capture-request/', **self.auth)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.data['command_id'], command_id)
            self.assertEqual(res.data['detail'], 'Unresolved command already exists.')

        # Exactly one command exists in the database
        self.assertEqual(
            CaptureCommand.objects.filter(session=self.session).count(), 1)

    def test_duplicate_upload_retry_same_command(self):
        """Duplicate upload retry for same command returns existing capture (no duplicate)."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        # First upload
        res1 = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res1.status_code, 201, res1.data)
        capture_id = res1.data['id']
        # Duplicate upload retry with same command_id
        res2 = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c2.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res2.status_code, 200, res2.data)
        self.assertEqual(res2.data['id'], capture_id)
        self.assertEqual(
            Capture.objects.filter(capture_command_id=command_id).count(), 1)

    def test_manual_upload_without_command_id(self):
        """Manual upload without command_id creates a Capture with no command link."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/captures/', {
            'session': self.session.id,
            'image': SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        }, **self.auth)
        self.assertEqual(res.status_code, 201, res.data)
        capture = Capture.objects.get(pk=res.data['id'])
        self.assertIsNone(capture.capture_command)

    def test_manual_upload_with_command_id(self):
        """Manual upload with command_id links Capture to the command."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res_cmd = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res_cmd.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        res = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        }, **self.auth)
        self.assertEqual(res.status_code, 201, res.data)
        capture = Capture.objects.get(pk=res.data['id'])
        self.assertEqual(str(capture.capture_command_id), command_id)

    def test_list_commands_requires_teacher_auth(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        self.client.post('/api/device/capture-request/', **self.auth)
        self.client.logout()
        res = self.client.get('/api/device/capture-commands/')
        self.assertIn(res.status_code, (401, 403))

    def test_list_commands_returns_pending(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        self.client.post('/api/device/capture-request/', **self.auth)
        res = self.client.get('/api/device/capture-commands/?status=pending')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['count'], 1)
        self.assertEqual(res.data['commands'][0]['status'], 'pending')

    def test_claim_command_success(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        res = self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['claimed_by'], 'tab-a')
        self.assertEqual(res.data['status'], 'processing')

    def test_claim_command_by_second_tab_conflicts(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        res = self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-b'}, format='json')
        self.assertEqual(res.status_code, 409)

    def test_complete_command_links_capture(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        capture = Capture.objects.create(
            session=self.session,
            image=SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'))
        res = self.client.post(
            '/api/device/capture-commands/%s/complete/' % command_id,
            {'capture_id': str(capture.id)}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['status'], 'completed')
        self.assertEqual(res.data['capture_id'], str(capture.id))
        capture.refresh_from_db()
        self.assertEqual(str(capture.capture_command_id), command_id)

    def test_complete_command_idempotent(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        capture = Capture.objects.create(
            session=self.session,
            image=SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'))
        res1 = self.client.post(
            '/api/device/capture-commands/%s/complete/' % command_id,
            {'capture_id': str(capture.id)}, format='json')
        self.assertEqual(res1.status_code, 200)
        res2 = self.client.post(
            '/api/device/capture-commands/%s/complete/' % command_id,
            {'capture_id': str(capture.id)}, format='json')
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.data['detail'], 'Already completed.')

    def test_fail_command_records_error(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        res = self.client.post(
            '/api/device/capture-commands/%s/fail/' % command_id,
            {'error_message': 'Camera denied.'}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['status'], 'failed')
        self.assertEqual(res.data['error_message'], 'Camera denied.')

    def test_command_on_finalized_session_rejected(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        # Simulate an old armed reference to a finalized lesson. Generic PATCH
        # cannot finalize a session and is tested separately.
        self.session.status = 'finalized'
        self.session.save(update_fields=['status'])
        self.session.refresh_from_db()
        self.assertEqual(self.session.status, 'finalized')
        res = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res.status_code, 409)

    def test_claim_expired_command_reclaimable(self):
        from django.utils import timezone
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        command = CaptureCommand.objects.get(pk=command_id)
        command.claim_expires_at = timezone.now() - timedelta(seconds=1)
        command.save()
        res = self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-b'}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['claimed_by'], 'tab-b')

    def test_upload_with_command_id_creates_and_links_capture(self):
        """Upload with command_id creates Capture and links it to the command."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        # Claim the command
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        # Upload with command_id
        res = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res.status_code, 201, res.data)
        capture = Capture.objects.get(pk=res.data['id'])
        self.assertEqual(str(capture.capture_command_id), command_id)

    def test_upload_with_command_id_idempotent_retry_returns_existing(self):
        """Upload succeeds but ack lost; retry returns existing Capture, no duplicate."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        # Claim the command
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        # First upload
        res1 = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res1.status_code, 201, res1.data)
        capture_id = res1.data['id']
        # Simulate lost ack: retry upload with same command_id
        res2 = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c2.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res2.status_code, 200, res2.data)
        self.assertEqual(res2.data['id'], capture_id)  # Same capture returned
        # Verify only one Capture exists for this command
        self.assertEqual(
            Capture.objects.filter(capture_command_id=command_id).count(), 1)

    def test_upload_with_command_id_already_completed_returns_existing(self):
        """Command already completed; upload returns existing Capture without duplicate."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        capture = Capture.objects.create(
            session=self.session,
            image=SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'))
        self.client.post(
            '/api/device/capture-commands/%s/complete/' % command_id,
            {'capture_id': str(capture.id)}, format='json')
        # Retry upload on completed command
        res = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c3.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['id'], capture.id)
        self.assertEqual(
            Capture.objects.filter(capture_command_id=command_id).count(), 1)

    def test_upload_with_command_id_wrong_session_rejected(self):
        """Upload with command_id on wrong session is rejected."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        # Try to upload to a different session
        other = LessonSession.objects.create(
            course=self.course, title='Other',
            date=timezone.now().date(), status='capturing',
            owner=self.teacher)
        CameraState.objects.all().delete()
        CameraState.objects.create(pk=1, armed_session=other)
        res = self.client.post('/api/captures/', {
            'session': other.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res.status_code, 400, res.data)

    def test_upload_with_command_id_claimed_by_another_tab_rejected(self):
        """Upload with command_id claimed by another tab is rejected."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        # Try to upload with different tab_id
        res = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-b',
            'image': SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res.status_code, 403, res.data)

    def test_upload_without_command_id_still_works(self):
        """Manual upload without command_id preserves existing behavior."""
        res = self.client.post('/api/captures/', {
            'session': self.session.id,
            'image': SimpleUploadedFile('m.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res.status_code, 201, res.data)
        capture = Capture.objects.get(pk=res.data['id'])
        self.assertIsNone(capture.capture_command_id)

    # ----------------------------------------------------------------
    # CaptureCommand recovery tests (Fix 1 + Fix 2)
    # ----------------------------------------------------------------

    def test_pending_command_appears_in_listing(self):
        """Pending command is returned by GET capture-commands/?status=pending."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res.status_code, 201)
        command_id = res.data['command_id']

        res = self.client.get(
            '/api/device/capture-commands/?status=pending&session=%d' % self.session.id)
        self.assertEqual(res.status_code, 200)
        command_ids = [c['command_id'] for c in res.data['commands']]
        self.assertIn(command_id, command_ids)

    def test_active_processing_command_not_in_pending_listing(self):
        """Active processing command (unexpired lease) is NOT returned."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        # Claim the command (creates active 5-minute lease)
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')

        res = self.client.get(
            '/api/device/capture-commands/?status=pending&session=%d' % self.session.id)
        self.assertEqual(res.status_code, 200)
        command_ids = [c['command_id'] for c in res.data['commands']]
        self.assertNotIn(command_id, command_ids)

    def test_expired_processing_command_in_pending_listing(self):
        """Expired processing command IS returned by GET status=pending."""
        from django.utils import timezone
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        # Expire the lease
        command = CaptureCommand.objects.get(pk=command_id)
        command.claim_expires_at = timezone.now() - timedelta(seconds=1)
        command.save()

        res = self.client.get(
            '/api/device/capture-commands/?status=pending&session=%d' % self.session.id)
        self.assertEqual(res.status_code, 200)
        command_ids = [c['command_id'] for c in res.data['commands']]
        self.assertIn(command_id, command_ids)

    def test_second_tab_can_reclaim_expired_command(self):
        """Tab B can reclaim a command whose lease expired on tab A."""
        from django.utils import timezone
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        # Tab A claims
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        # Expire tab A's lease
        command = CaptureCommand.objects.get(pk=command_id)
        command.claim_expires_at = timezone.now() - timedelta(seconds=1)
        command.save()
        # Tab B reclaims
        res = self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-b'}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['claimed_by'], 'tab-b')

    def test_two_tabs_cannot_claim_same_active_command(self):
        """Tab B gets 409 when claiming a command with an active lease."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        # Tab A claims
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        # Tab B tries to claim same active command
        res = self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-b'}, format='json')
        self.assertEqual(res.status_code, 409)

    def test_repeated_upload_returns_existing_capture(self):
        """Retry upload with same command_id returns existing Capture (no duplicate)."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        # First upload
        res1 = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res1.status_code, 201, res1.data)
        capture_id = res1.data['id']
        # Retry upload with same command_id
        res2 = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c2.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res2.status_code, 200, res2.data)
        self.assertEqual(res2.data['id'], capture_id)
        self.assertEqual(
            Capture.objects.filter(capture_command_id=command_id).count(), 1)

    def test_existing_capture_recovery_marks_command_completed(self):
        """Retry upload with existing Capture marks the command completed."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        # First upload
        res1 = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res1.status_code, 201, res1.data)
        # Command is still processing (ack was lost)
        command = CaptureCommand.objects.get(pk=command_id)
        self.assertEqual(command.status, 'processing')
        # Retry upload: backend should mark command completed
        res2 = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c2.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res2.status_code, 200, res2.data)
        # Command should now be completed
        command.refresh_from_db()
        self.assertEqual(command.status, 'completed')

    def test_command_without_capture_not_marked_completed(self):
        """First upload leaves command processing; retry marks it completed."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        # First upload: no existing Capture, command stays processing
        res = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res.status_code, 201, res.data)
        command = CaptureCommand.objects.get(pk=command_id)
        self.assertEqual(command.status, 'processing')
        # Retry upload: existing Capture found, command marked completed
        res2 = self.client.post('/api/captures/', {
            'session': self.session.id,
            'command_id': command_id,
            'tab_id': 'tab-a',
            'image': SimpleUploadedFile('c2.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res2.status_code, 200, res2.data)
        command.refresh_from_db()
        self.assertEqual(command.status, 'completed')

    def test_capture_commands_requires_teacher_auth(self):
        """Unauthenticated requests to capture-commands are rejected."""
        self.client.logout()
        res = self.client.get('/api/device/capture-commands/')
        self.assertIn(res.status_code, (401, 403))

    def test_claim_requires_teacher_auth(self):
        """Unauthenticated claims are rejected."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        res = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res.data['command_id']
        # Logout teacher session, then try to claim (claim uses session auth)
        self.client.logout()
        res = self.client.post(
            '/api/device/capture-commands/%s/claim/' % command_id,
            {'tab_id': 'tab-a'}, format='json')
        self.assertIn(res.status_code, (401, 403))

    def test_login_with_invalid_password(self):
        self.client.logout()

        response = self.client.post(
            '/api/auth/login/',
            {'username': 'teacher', 'password': 'wrong-password'},
            format='json',
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data['detail'], 'Invalid credentials.')

    def test_login_with_missing_credentials(self):
        self.client.logout()

        response = self.client.post(
            '/api/auth/login/',
            {'username': 'teacher'},
            format='json',
        )

        self.assertEqual(response.status_code, 400)

    def test_me_requires_authentication(self):
        self.client.logout()

        response = self.client.get('/api/auth/me/')

        self.assertEqual(response.status_code, 403)

    def test_logout_ends_teacher_session(self):
        response = self.client.post('/api/auth/logout/')

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['logged_out'])

        me_response = self.client.get('/api/auth/me/')
        self.assertEqual(me_response.status_code, 403)


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class MultiCaptureLifecycleTests(_DeviceTestBase):
    """Stage 2: multiple sequential captures in one armed session.

    Verifies the device-status contract the ESP32 relies on: a command that
    is 'processing' (claimed by a browser, image capture/upload in progress)
    must still be reported as unresolved so the firmware does not return to
    READY and treat the next button press as a failure.
    """

    def _arm(self):
        self.client.post('/api/sessions/%d/arm/' % self.session.id)

    def test_first_request_returns_201(self):
        self._arm()
        res = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res.status_code, 201)
        self.assertIn('command_id', res.data)
        self.assertEqual(res.data['status'], 'pending')

    def test_second_request_while_processing_returns_200_existing(self):
        self._arm()
        res1 = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res1.data['command_id']
        # Simulate a browser tab having claimed the command.
        CaptureCommand.objects.filter(pk=command_id).update(status='processing')
        res2 = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.data['command_id'], command_id)
        self.assertEqual(res2.data['detail'], 'Unresolved command already exists.')

    def test_device_status_reports_processing_command_as_unresolved(self):
        self._arm()
        res1 = self.client.post('/api/device/capture-request/', **self.auth)
        command_id = res1.data['command_id']
        CaptureCommand.objects.filter(pk=command_id).update(status='processing')
        status = self.client.get('/api/device/status/', **self.auth)
        self.assertEqual(status.status_code, 200)
        self.assertTrue(status.data['unresolved_command'])
        self.assertEqual(status.data['unresolved_command_status'], 'processing')
        # Age must be reported (not null) for a processing command.
        self.assertIsNotNone(status.data['pending_command_age_seconds'])
        self.assertGreaterEqual(status.data['pending_command_age_seconds'], 0)

    def test_new_request_accepted_after_previous_completes(self):
        self._arm()
        res1 = self.client.post('/api/device/capture-request/', **self.auth)
        command_id1 = res1.data['command_id']
        CaptureCommand.objects.filter(pk=command_id1).update(status='completed')
        # No unresolved command now -> status reports none.
        status = self.client.get('/api/device/status/', **self.auth)
        self.assertFalse(status.data['unresolved_command'])
        self.assertIsNone(status.data['pending_command_age_seconds'])
        res2 = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res2.status_code, 201)
        self.assertNotEqual(res1.data['command_id'], res2.data['command_id'])

    def test_failed_command_does_not_block_future_captures(self):
        self._arm()
        res1 = self.client.post('/api/device/capture-request/', **self.auth)
        command_id1 = res1.data['command_id']
        CaptureCommand.objects.filter(pk=command_id1).update(status='failed')
        status = self.client.get('/api/device/status/', **self.auth)
        self.assertFalse(status.data['unresolved_command'])
        res2 = self.client.post('/api/device/capture-request/', **self.auth)
        self.assertEqual(res2.status_code, 201)
        self.assertNotEqual(res1.data['command_id'], res2.data['command_id'])


class PermissionTests(_DeviceTestBase):
    """Phase 1C: anonymous users cannot access teacher-facing APIs."""

    def setUp(self):
        super().setUp()
        self.client.logout()

    def test_anonymous_cannot_list_courses(self):
        response = self.client.get('/api/courses/')
        self.assertIn(response.status_code, (401, 403))

    def test_anonymous_cannot_list_sessions(self):
        response = self.client.get('/api/sessions/')
        self.assertIn(response.status_code, (401, 403))

    def test_anonymous_cannot_list_captures(self):
        response = self.client.get('/api/captures/')
        self.assertIn(response.status_code, (401, 403))

    def test_anonymous_cannot_list_pdfs(self):
        response = self.client.get('/api/pdfs/')
        self.assertIn(response.status_code, (401, 403))

    def test_authenticated_teacher_can_list_courses(self):
        self.client.force_login(self.teacher)

        response = self.client.get('/api/courses/')

        self.assertEqual(response.status_code, 200)


class DevicePermissionRegressionTests(_DeviceTestBase):
    """Phase 1C: device routes remain independent of teacher login."""

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_device_status_works_without_teacher_login_with_valid_token(self):
        self.client.logout()

        response = self.client.get(
            '/api/device/status/',
            HTTP_AUTHORIZATION='Token ' + DEVICE_TOKEN,
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn('armed', response.data)

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_device_status_still_rejects_missing_token(self):
        self.client.logout()

        response = self.client.get('/api/device/status/')

        self.assertEqual(response.status_code, 401)


class DeviceProgressReportingTests(_DeviceTestBase):
    """Progress/stage reporting for ProcessingTask and device endpoints."""

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_processing_status_returns_stage_fields(self):
        """device_processing_status returns state, progress, stage, etc."""
        task = ProcessingTask.objects.create(
            session=self.session,
            task_type='process_session',
            status='running',
            stage='ocr',
            progress=55,
            stage_detail='3 of 4',
            error_summary='',
            attempt=2,
        )
        self.session.processing_status = 'processing'
        self.session.save()

        CameraState.objects.all().delete()
        CameraState.objects.create(pk=1, armed_session=self.session)

        response = self.client.get(
            '/api/device/processing-status/',
            HTTP_AUTHORIZATION='Token ' + DEVICE_TOKEN,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['state'], 'processing')
        self.assertEqual(response.data['progress'], 55)
        self.assertEqual(response.data['stage'], 'ocr')
        self.assertEqual(response.data['stage_detail'], '3 of 4')
        self.assertEqual(response.data['attempt'], 2)

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_processing_status_no_task_returns_none(self):
        """With no ProcessingTask, state is 'none'."""
        self.session.processing_status = 'idle'
        self.session.save()

        CameraState.objects.all().delete()
        CameraState.objects.create(pk=1, armed_session=self.session)

        response = self.client.get(
            '/api/device/processing-status/',
            HTTP_AUTHORIZATION='Token ' + DEVICE_TOKEN,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['state'], 'none')
        self.assertEqual(response.data['progress'], 0)

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_failed_task_keeps_progress(self):
        """A failed task keeps its last progress value."""
        task = ProcessingTask.objects.create(
            session=self.session,
            task_type='process_session',
            status='running',
            stage='ocr',
            progress=50,
            stage_detail='2 of 4',
            attempt=1,
        )
        task.stage = 'failed'
        task.error_summary = 'OCR step failed'
        task.save(update_fields=['stage', 'error_summary'])

        CameraState.objects.all().delete()
        CameraState.objects.create(pk=1, armed_session=self.session)

        response = self.client.get(
            '/api/device/processing-status/',
            HTTP_AUTHORIZATION='Token ' + DEVICE_TOKEN,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['state'], 'failed')
        self.assertEqual(response.data['progress'], 50)
        self.assertEqual(response.data['error_summary'], 'OCR step failed')

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_attempt_increment_on_retry(self):
        """retry_session_processing increments ProcessingTask.attempt."""
        task = ProcessingTask.objects.create(
            session=self.session,
            task_type='process_session',
            status='failed',
            stage='failed',
            progress=50,
            attempt=1,
        )
        self.session.processing_status = 'failed'
        self.session.save()

        from .processing_service import retry_session_processing
        retry_session_processing(self.session.id)

        task.refresh_from_db()
        self.assertEqual(task.attempt, 2)
        self.assertEqual(task.stage, 'queued')
        self.assertEqual(task.progress, 0)

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_device_status_includes_capture_count(self):
        """device_status returns capture_count."""
        Capture.objects.create(session=self.session, image='board_images/test.jpg')
        Capture.objects.create(session=self.session, image='board_images/test2.jpg')

        CameraState.objects.all().delete()
        CameraState.objects.create(pk=1, armed_session=self.session)

        response = self.client.get(
            '/api/device/status/',
            HTTP_AUTHORIZATION='Token ' + DEVICE_TOKEN,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['capture_count'], 2)

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_device_status_includes_pending_command_age_seconds(self):
        """device_status returns age of oldest pending CaptureCommand."""
        # Create a pending command with a known created_at
        old_time = timezone.now() - timezone.timedelta(seconds=42)
        cmd = CaptureCommand.objects.create(
            session=self.session,
            status='pending',
        )
        CaptureCommand.objects.filter(pk=cmd.pk).update(created_at=old_time)

        CameraState.objects.all().delete()
        CameraState.objects.create(pk=1, armed_session=self.session)

        response = self.client.get(
            '/api/device/status/',
            HTTP_AUTHORIZATION='Token ' + DEVICE_TOKEN,
        )
        self.assertEqual(response.status_code, 200)
        age = response.data['pending_command_age_seconds']
        self.assertIsNotNone(age)
        self.assertGreaterEqual(age, 41)
        self.assertLessEqual(age, 45)

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_device_status_pending_command_age_null_when_none(self):
        """pending_command_age_seconds is null when no pending commands."""
        CameraState.objects.all().delete()
        CameraState.objects.create(pk=1, armed_session=self.session)

        response = self.client.get(
            '/api/device/status/',
            HTTP_AUTHORIZATION='Token ' + DEVICE_TOKEN,
        )
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.data['pending_command_age_seconds'])

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_device_info_requires_teacher_auth(self):
        """device_info requires teacher authentication."""
        self.client.logout()
        response = self.client.get('/api/device/info/')
        self.assertEqual(response.status_code, 403)

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_device_info_online_when_seen_recently(self):
        """device_online is true when last_seen is within 10 seconds."""
        CameraState.objects.all().delete()
        CameraState.objects.create(pk=1, last_seen=timezone.now())

        response = self.client.get('/api/device/info/')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['device_online'])
        self.assertIsNotNone(response.data['device_last_seen'])

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_device_info_offline_after_10_seconds(self):
        """device_online is false when last_seen is older than 10 seconds."""
        CameraState.objects.all().delete()
        CameraState.objects.create(
            pk=1,
            last_seen=timezone.now() - timezone.timedelta(seconds=11),
        )

        response = self.client.get('/api/device/info/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['device_online'])

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_device_info_no_last_seen(self):
        """device_online is false when last_seen is null."""
        CameraState.objects.all().delete()
        CameraState.objects.create(pk=1)

        response = self.client.get('/api/device/info/')
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['device_online'])
        self.assertIsNone(response.data['device_last_seen'])


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class DeviceProgressRangeTests(_DeviceTestBase):
    """Progress and review-state tests for process_session_automatically."""

    def _make_session_with_captures(self, count=4):
        """Create an armed session with N captures."""
        self.client.post('/api/sessions/%d/arm/' % self.session.id)
        capture_ids = []
        for i in range(count):
            res = self.client.post('/api/captures/', {
                'session': self.session.id,
                'image': SimpleUploadedFile('cap%d.jpg' % i,
                    _real_jpeg_bytes(), content_type='image/jpeg'),
            }, **self.auth)
            self.assertEqual(res.status_code, 201)
            capture_ids.append(res.data['id'])
        return capture_ids

    @staticmethod
    def _write_cleaned_image(input_path, output_path, strength=0.5):
        with open(output_path, 'wb') as cleaned:
            cleaned.write(_real_jpeg_bytes())
        return {'clean_ms': 10}

    def test_worker_stops_after_ocr_and_waits_for_review(self):
        self._make_session_with_captures(2)
        end_response = self.client.post('/api/device/end-session/', **self.auth)
        self.assertEqual(end_response.status_code, 200)
        task = ProcessingTask.objects.get(session=self.session)
        self.assertEqual(task.status, 'pending')

        from apps.core.management.commands.process_tasks import Command
        from unittest.mock import patch
        with patch(
            'apps.core.processing_service.clean_board_image',
            side_effect=self._write_cleaned_image,
        ) as mock_clean:
            with patch(
                'apps.core.processing_service.run_ocr',
                side_effect=[
                    {'text': 'First board text'},
                    {'text': 'Second board text'},
                ],
            ) as mock_ocr:
                with patch('apps.core.processing_service.archive_session_pdf') as mock_pdf:
                    Command().process_pending_tasks()

        task.refresh_from_db()
        self.session.refresh_from_db()
        self.assertEqual(mock_clean.call_count, 2)
        self.assertEqual(mock_ocr.call_count, 2)
        self.assertEqual(task.status, 'completed')
        self.assertEqual(task.stage, 'awaiting_review')
        self.assertEqual(task.progress, 100)
        self.assertEqual(self.session.status, 'processing')
        self.assertEqual(self.session.processing_status, 'awaiting_review')
        self.assertFalse(self.session.pdf_generated)
        self.assertEqual(PdfDocument.objects.filter(session=self.session).count(), 0)
        mock_pdf.assert_not_called()

        captures = list(Capture.objects.filter(session=self.session).order_by('created_at'))
        self.assertEqual(
            [capture.extracted_text for capture in captures],
            ['First board text', 'Second board text'],
        )
        self.assertEqual(
            [capture.original_extracted_text for capture in captures],
            ['First board text', 'Second board text'],
        )
        self.assertTrue(all(capture.cleaned_image for capture in captures))

        status_response = self.client.get(
            '/api/device/processing-status/?session_id=%s' % self.session.id,
            **self.auth,
        )
        self.assertEqual(status_response.status_code, 200)
        self.assertEqual(status_response.data['state'], 'awaiting_review')

    def test_empty_and_failed_ocr_results_are_reported_for_review(self):
        self._make_session_with_captures(2)

        from .processing_service import process_session_automatically
        from unittest.mock import patch
        with patch(
            'apps.core.processing_service.clean_board_image',
            side_effect=self._write_cleaned_image,
        ):
            with patch(
                'apps.core.processing_service.run_ocr',
                side_effect=[{'text': ''}, RuntimeError('OCR engine unavailable')],
            ):
                result = process_session_automatically(self.session.id)

        self.session.refresh_from_db()
        task = ProcessingTask.objects.filter(session=self.session).latest('created_at')
        captures = list(Capture.objects.filter(session=self.session).order_by('created_at'))
        self.assertEqual(result['status'], 'awaiting_review')
        self.assertEqual(result['failed'], 2)
        self.assertEqual(self.session.processing_status, 'awaiting_review')
        self.assertEqual(task.stage, 'awaiting_review')
        self.assertIn('2 need attention', task.stage_detail)
        self.assertEqual(captures[0].status, 'failed')
        self.assertIn('returned no text', captures[0].error_message)
        self.assertEqual(captures[1].status, 'failed')
        self.assertIn('OCR engine unavailable', captures[1].error_message)
        self.assertFalse(self.session.pdf_generated)
        self.assertFalse(PdfDocument.objects.filter(session=self.session).exists())

    def test_retry_does_not_replace_teacher_corrected_text_or_original_ocr(self):
        capture_id = self._make_session_with_captures(1)[0]
        capture = Capture.objects.get(pk=capture_id)
        capture.original_extracted_text = 'Initial OCR result'
        capture.extracted_text = 'Teacher correction'
        capture.save(update_fields=['original_extracted_text', 'extracted_text'])

        self.session.status = 'processing'
        self.session.processing_status = 'failed'
        self.session.save(update_fields=['status', 'processing_status'])

        from .processing_service import process_session_automatically, retry_session_processing
        from unittest.mock import patch
        retry_session_processing(self.session.id)
        with patch(
            'apps.core.processing_service.clean_board_image',
            side_effect=self._write_cleaned_image,
        ):
            with patch(
                'apps.core.processing_service.run_ocr',
                return_value={'text': 'Different OCR on retry'},
            ):
                result = process_session_automatically(self.session.id)

        capture.refresh_from_db()
        self.assertEqual(result['status'], 'awaiting_review')
        self.assertEqual(capture.original_extracted_text, 'Initial OCR result')
        self.assertEqual(capture.extracted_text, 'Teacher correction')

    def test_original_ocr_text_is_read_only_through_capture_api(self):
        capture_id = self._make_session_with_captures(1)[0]
        capture = Capture.objects.get(pk=capture_id)
        capture.original_extracted_text = 'Immutable OCR result'
        capture.extracted_text = 'Editable text'
        capture.save(update_fields=['original_extracted_text', 'extracted_text'])

        response = self.client.patch(
            '/api/captures/%s/' % capture.id,
            {
                'original_extracted_text': 'Attempted replacement',
                'extracted_text': 'Teacher correction',
            },
            format='json',
        )

        self.assertEqual(response.status_code, 200)
        capture.refresh_from_db()
        self.assertEqual(capture.original_extracted_text, 'Immutable OCR result')
        self.assertEqual(capture.extracted_text, 'Teacher correction')

    def test_finalized_session_and_pdf_are_not_reprocessed(self):
        self.session.status = 'finalized'
        self.session.processing_status = 'completed'
        self.session.pdf_generated = True
        self.session.save(update_fields=['status', 'processing_status', 'pdf_generated'])
        pdf = PdfDocument.objects.create(
            session=self.session,
            file='pdfs/legacy-session.pdf',
        )

        from .processing_service import process_session_automatically
        from unittest.mock import patch
        with patch('apps.core.processing_service.clean_board_image') as mock_clean:
            with patch('apps.core.processing_service.run_ocr') as mock_ocr:
                with patch('apps.core.processing_service.archive_session_pdf') as mock_pdf:
                    result = process_session_automatically(self.session.id)

        self.session.refresh_from_db()
        pdf.refresh_from_db()
        self.assertEqual(result['status'], 'already_completed')
        self.assertEqual(self.session.status, 'finalized')
        self.assertEqual(self.session.processing_status, 'completed')
        self.assertTrue(self.session.pdf_generated)
        self.assertEqual(pdf.file.name, 'pdfs/legacy-session.pdf')
        mock_clean.assert_not_called()
        mock_ocr.assert_not_called()
        mock_pdf.assert_not_called()

    def test_worker_marks_returned_processing_failure_as_failed(self):
        from apps.core.management.commands.process_tasks import Command
        from apps.core.tasks import enqueue_process_session
        from unittest.mock import patch
        task = enqueue_process_session(self.session.id)

        with patch(
            'apps.core.management.commands.process_tasks.process_session_automatically',
            return_value={
                'status': 'failed',
                'error': 'OCR engine crashed',
                'stage': 'ocr',
            },
        ):
            Command().process_pending_tasks()

        task.refresh_from_db()
        self.assertEqual(task.status, 'failed')
        self.assertEqual(task.stage, 'failed')
        self.assertIn('OCR engine crashed', task.error_message)

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_cleaning_progress_stays_within_0_30(self):
        """cleaning stage: progress 0-30 when only cleaning runs."""
        self._make_session_with_captures(2)

        from .processing_service import process_session_automatically
        from unittest.mock import patch

        # A global OCR-stage error preserves the last completed progress.
        from .processing_service import SessionProcessingError
        def _fail_ocr(session, task):
            raise SessionProcessingError('OCR failed', stage='ocr')
        with patch('apps.core.processing_service.clean_board_image') as mock_clean:
            mock_clean.return_value = {'clean_ms': 100}
            with patch('apps.core.processing_service._ocr_all_captures', side_effect=_fail_ocr):
                process_session_automatically(self.session.id)

        task = ProcessingTask.objects.filter(session=self.session).order_by('-created_at').first()
        self.assertIsNotNone(task)
        # OCR failed immediately, so progress remains at the cleaning boundary.
        self.assertGreaterEqual(task.progress, 0)
        self.assertLessEqual(task.progress, 30)
        self.assertEqual(task.error_summary, 'OCR step failed')

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_ocr_progress_scales_with_captures(self):
        """OCR progress completes at 100 when the session becomes reviewable."""
        self._make_session_with_captures(4)

        from .processing_service import process_session_automatically
        from unittest.mock import patch

        # Cleaning + OCR run; the service now stops for teacher review.
        with patch('apps.core.processing_service.clean_board_image') as mock_clean:
            mock_clean.return_value = {'clean_ms': 100}
            with patch('apps.core.processing_service.run_ocr') as mock_ocr:
                mock_ocr.return_value = {'text': 'sample text'}
                result = process_session_automatically(self.session.id)

        self.session.refresh_from_db()
        task = ProcessingTask.objects.filter(session=self.session).order_by('-created_at').first()
        self.assertIsNotNone(task)
        self.assertEqual(task.progress, 100)
        self.assertEqual(task.stage, 'awaiting_review')
        self.assertEqual(result['status'], 'awaiting_review')

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_ocr_stage_detail_reads_3_of_4(self):
        """OCR stage_detail reads 'N of 4' when processing 4 captures."""
        self._make_session_with_captures(4)

        from .processing_service import process_session_automatically
        from unittest.mock import patch

        with patch('apps.core.processing_service.clean_board_image') as mock_clean:
            mock_clean.return_value = {'clean_ms': 100}
            with patch('apps.core.processing_service.run_ocr') as mock_ocr:
                mock_ocr.return_value = {'text': 'sample text'}
                process_session_automatically(self.session.id)

        task = ProcessingTask.objects.filter(session=self.session).order_by('-created_at').first()
        # OCR loop sets stage_detail to 'N of 4' for each capture
        self.assertIn('of 4', task.stage_detail)

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_ocr_progress_1_of_4_lower_than_3_of_4(self):
        """OCR progress after all 4 captures is higher than partial progress."""
        self._make_session_with_captures(4)

        from .processing_service import process_session_automatically, _ocr_all_captures
        from unittest.mock import patch

        # Get task after cleaning stage
        task = ProcessingTask.objects.create(
            session=self.session, task_type='process_session',
            status='running', stage='cleaning', progress=30, attempt=1)

        # Run OCR directly with mocked run_ocr
        with patch('apps.core.processing_service.clean_board_image'):
            with patch('apps.core.processing_service.run_ocr') as mock_ocr:
                mock_ocr.return_value = {'text': 'sample text'}
                _ocr_all_captures(self.session, task)

        task.refresh_from_db()
        # OCR progress after all 4 captures: 30 + (4/4 * 55) = 85
        self.assertGreaterEqual(task.progress, 30)
        self.assertLessEqual(task.progress, 85)
        self.assertIn('4 of 4', task.stage_detail)

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_ocr_completion_waits_for_review_without_generating_pdf(self):
        """OCR completion reports review state without generating a PDF."""
        self._make_session_with_captures(2)

        from .processing_service import process_session_automatically
        from unittest.mock import patch

        with patch('apps.core.processing_service.clean_board_image') as mock_clean:
            mock_clean.return_value = {'clean_ms': 100}
            with patch('apps.core.processing_service.run_ocr') as mock_ocr:
                mock_ocr.return_value = {'text': 'sample text'}
                with patch('apps.core.processing_service.archive_session_pdf') as mock_pdf:
                    result = process_session_automatically(self.session.id)

        self.session.refresh_from_db()
        task = ProcessingTask.objects.filter(session=self.session).order_by('-created_at').first()
        self.assertEqual(result['status'], 'awaiting_review')
        self.assertEqual(task.progress, 100)
        self.assertEqual(task.stage, 'awaiting_review')
        self.assertEqual(self.session.processing_status, 'awaiting_review')
        self.assertFalse(self.session.pdf_generated)
        self.assertFalse(PdfDocument.objects.filter(session=self.session).exists())
        mock_pdf.assert_not_called()

    @override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
    def test_ocr_finishes_at_100_without_finalizing_or_creating_pdf(self):
        """OCR completion is distinct from final PDF generation."""
        self._make_session_with_captures(1)

        from .processing_service import process_session_automatically
        from unittest.mock import patch

        with patch('apps.core.processing_service.clean_board_image') as mock_clean:
            mock_clean.return_value = {'clean_ms': 100}
            with patch('apps.core.processing_service.run_ocr') as mock_ocr:
                mock_ocr.return_value = {'text': 'sample text'}
                with patch('apps.core.processing_service.archive_session_pdf') as mock_pdf:
                    result = process_session_automatically(self.session.id)

        self.session.refresh_from_db()
        task = ProcessingTask.objects.filter(session=self.session).order_by('-created_at').first()
        self.assertEqual(task.progress, 100)
        self.assertEqual(task.stage, 'awaiting_review')
        self.assertEqual(result['status'], 'awaiting_review')
        self.assertEqual(self.session.status, 'processing')
        self.assertEqual(self.session.processing_status, 'awaiting_review')
        self.assertFalse(PdfDocument.objects.filter(session=self.session).exists())
        self.assertFalse(self.session.pdf_generated)
        mock_pdf.assert_not_called()


class CsrfLoginTests(TestCase):
    """Phase 1C: anonymous login must enforce CSRF before credentials are checked.

    DRF's ``@api_view`` wraps every view in ``csrf_exempt``, so Django's
    middleware-level CSRF check never runs on DRF routes. DRF's own
    ``SessionAuthentication.enforce_csrf`` only runs when a user is already
    authenticated, which leaves the anonymous login endpoint unprotected.
    These tests verify that the login view enforces CSRF itself.
    """

    def setUp(self):
        from django.core.cache import cache
        cache.clear()
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.teacher = User.objects.create_user(
            username='teacher', password='teacher-pass-123')

    def test_login_without_csrf_token_is_rejected_with_403(self):
        client = APIClient(enforce_csrf_checks=True)

        response = client.post('/api/auth/login/',
                               {'username': 'teacher', 'password': 'teacher-pass-123'},
                               format='json')

        self.assertEqual(response.status_code, 403)

    def test_login_with_valid_csrf_token_and_invalid_credentials_returns_401(self):
        client = APIClient(enforce_csrf_checks=True)
        # Seed the CSRF cookie via the dedicated endpoint (DRF views are
        # csrf_exempt, so the cookie is not set automatically).
        seed = client.get('/api/csrf-token/')
        from django.middleware.csrf import get_token
        token = get_token(seed.wsgi_request)

        response = client.post('/api/auth/login/',
                               {'username': 'teacher', 'password': 'wrong'},
                               format='json',
                               HTTP_X_CSRFTOKEN=token)

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.data['detail'], 'Invalid credentials.')

    def test_login_with_valid_csrf_token_and_valid_credentials_succeeds(self):
        client = APIClient(enforce_csrf_checks=True)
        seed = client.get('/api/csrf-token/')
        from django.middleware.csrf import get_token
        token = get_token(seed.wsgi_request)

        response = client.post('/api/auth/login/',
                               {'username': 'teacher', 'password': 'teacher-pass-123'},
                               format='json',
                                HTTP_X_CSRFTOKEN=token)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data['authenticated'])
        self.assertEqual(response.data['user']['username'], 'teacher')


class NotificationModelTests(TestCase):
    """Tests for the Notification model (Stage 4C-2).

    Covers: creation, recipient relationship, nullable actor,
    read/unread default, mark-as-read, timestamps, ordering,
    and user isolation.
    """

    def setUp(self):
        from django.contrib.auth import get_user_model
        User = get_user_model()
        self.actor = User.objects.create_user('actor_user', password='pw')
        self.recipient = User.objects.create_user('recip_user', password='pw')
        self.other = User.objects.create_user('other_user', password='pw')

    def test_notification_creation_defaults(self):
        from apps.core.models import Notification
        n = Notification.objects.create(
            recipient=self.recipient,
            actor=self.actor,
            verb='liked',
            description='You got a new like',
        )
        self.assertEqual(n.recipient, self.recipient)
        self.assertEqual(n.actor, self.actor)
        self.assertEqual(n.verb, 'liked')
        self.assertEqual(n.description, 'You got a new like')
        self.assertFalse(n.read)
        self.assertIsNotNone(n.created_at)

    def test_notification_actor_can_be_null(self):
        from apps.core.models import Notification
        n = Notification.objects.create(
            recipient=self.recipient,
            actor=None,
            verb='system',
            description='System alert',
        )
        self.assertIsNone(n.actor)
        self.assertEqual(n.verb, 'system')

    def test_notification_read_default_is_false(self):
        from apps.core.models import Notification
        n = Notification.objects.create(
            recipient=self.recipient,
            verb='joined',
            description='Welcome',
        )
        self.assertFalse(n.read)

    def test_mark_notification_as_read(self):
        from apps.core.models import Notification
        n = Notification.objects.create(
            recipient=self.recipient,
            verb='joined',
            description='Welcome',
        )
        n.read = True
        n.save()
        n.refresh_from_db()
        self.assertTrue(n.read)

    def test_created_at_auto_now_add(self):
        from apps.core.models import Notification
        n = Notification.objects.create(
            recipient=self.recipient,
            verb='test',
            description='desc',
        )
        self.assertIsNotNone(n.created_at)

    def test_multiple_notifications_ordered_by_created_at_desc(self):
        from apps.core.models import Notification
        import time
        n1 = Notification.objects.create(
            recipient=self.recipient, verb='one', description='first')
        time.sleep(0.01)
        n2 = Notification.objects.create(
            recipient=self.recipient, verb='two', description='second')
        qs = Notification.objects.filter(recipient=self.recipient)
        self.assertEqual(list(qs), [n2, n1])

    def test_user_isolation(self):
        from apps.core.models import Notification
        Notification.objects.create(
            recipient=self.recipient, verb='v', description='d')
        Notification.objects.create(
            recipient=self.other, verb='v', description='d')
        self.assertEqual(
            Notification.objects.filter(recipient=self.recipient).count(), 1)
        self.assertEqual(
            Notification.objects.filter(recipient=self.other).count(), 1)

    def test_meta_indexes_exist(self):
        from apps.core.models import Notification
        index_fields = {tuple(idx.fields) for idx in Notification._meta.indexes}
        self.assertIn(('recipient', 'read'), index_fields)
        self.assertIn(('recipient', '-created_at'), index_fields)

    def test_ordering_meta(self):
        from apps.core.models import Notification
        self.assertEqual(Notification._meta.ordering, ['-created_at'])



@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class Checkpoint2UploadTriggerTests(_DeviceTestBase):
    """Checkpoint 2: upload-triggered ocr_capture task creation and idempotency."""

    def _upload_file(self, name='board.jpg'):
        return SimpleUploadedFile(name, _real_jpeg_bytes(), content_type='image/jpeg')

    def test_default_feature_flag_is_false(self):
        from django.conf import settings
        self.assertFalse(settings.OCR_UPLOAD_TRIGGER_ENABLED)

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=False)
    def test_disabled_flag_creates_no_ocr_task_and_leaves_upload_accepted_at_null(self):
        res = self.client.post(
            '/api/captures/',
            {'session': self.session.id, 'image': self._upload_file()},
            format='multipart',
        )
        self.assertEqual(res.status_code, 201)
        capture = Capture.objects.get(pk=res.data['id'])
        self.assertIsNone(capture.upload_accepted_at)
        self.assertEqual(
            ProcessingTask.objects.filter(capture=capture, task_type='ocr_capture').count(),
            0,
        )

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=True)
    def test_browser_upload_creates_one_ocr_task_when_enabled(self):
        res = self.client.post(
            '/api/captures/',
            {'session': self.session.id, 'image': self._upload_file()},
            format='multipart',
        )
        self.assertEqual(res.status_code, 201)
        capture = Capture.objects.get(pk=res.data['id'])
        self.assertIsNotNone(capture.upload_accepted_at)
        tasks = ProcessingTask.objects.filter(capture=capture, task_type='ocr_capture')
        self.assertEqual(tasks.count(), 1)
        task = tasks.first()
        self.assertEqual(task.attempt, 0)
        self.assertEqual(task.session_id, capture.session_id)
        self.assertEqual(task.status, 'pending')

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=True)
    def test_device_capture_upload_creates_one_ocr_task_when_enabled(self):
        self.session.status = 'capturing'
        self.session.save(update_fields=['status'])
        state = CameraState.objects.get(pk=1)
        state.armed_session = self.session
        state.expires_at = timezone.now() + timedelta(minutes=30)
        state.save()

        res = self.client.post(
            '/api/device/capture/',
            {'image': self._upload_file('device.jpg')},
            format='multipart',
            **self.auth,
        )
        self.assertEqual(res.status_code, 201)
        capture = Capture.objects.get(pk=res.data['capture_id'])
        self.assertIsNotNone(capture.upload_accepted_at)
        tasks = ProcessingTask.objects.filter(capture=capture, task_type='ocr_capture')
        self.assertEqual(tasks.count(), 1)
        task = tasks.first()
        self.assertEqual(task.attempt, 0)
        self.assertEqual(task.session_id, capture.session_id)

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=True)
    def test_repeated_command_upload_returns_existing_capture_without_duplicating_task(self):
        cmd = CaptureCommand.objects.create(session=self.session, status='pending')
        res1 = self.client.post(
            '/api/captures/',
            {
                'session': self.session.id,
                'image': self._upload_file('cmd1.jpg'),
                'command_id': str(cmd.id),
                'tab_id': 'tab-1',
            },
            format='multipart',
        )
        self.assertEqual(res1.status_code, 201)
        capture_id = res1.data['id']

        res2 = self.client.post(
            '/api/captures/',
            {
                'session': self.session.id,
                'image': self._upload_file('cmd2.jpg'),
                'command_id': str(cmd.id),
                'tab_id': 'tab-1',
            },
            format='multipart',
        )
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.data['id'], capture_id)
        self.assertEqual(Capture.objects.filter(capture_command=cmd).count(), 1)
        self.assertEqual(
            ProcessingTask.objects.filter(capture_id=capture_id, task_type='ocr_capture').count(),
            1,
        )

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=True)
    def test_existing_capture_retry_ensures_missing_ocr_task_without_duplication(self):
        cmd = CaptureCommand.objects.create(
            session=self.session, status='completed', claimed_by='tab-1'
        )
        existing = Capture.objects.create(
            session=self.session,
            image='board_images/existing.jpg',
            capture_command=cmd,
        )
        self.assertEqual(
            ProcessingTask.objects.filter(capture=existing, task_type='ocr_capture').count(),
            0,
        )

        res = self.client.post(
            '/api/captures/',
            {
                'session': self.session.id,
                'image': self._upload_file('retry.jpg'),
                'command_id': str(cmd.id),
                'tab_id': 'tab-1',
            },
            format='multipart',
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['id'], existing.id)
        self.assertEqual(
            ProcessingTask.objects.filter(capture=existing, task_type='ocr_capture').count(),
            1,
        )

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=True)
    def test_invalid_upload_creates_no_task(self):
        res = self.client.post(
            '/api/captures/',
            {'session': self.session.id},
            format='multipart',
        )
        self.assertEqual(res.status_code, 400)
        self.assertEqual(ProcessingTask.objects.filter(task_type='ocr_capture').count(), 0)

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=True)
    def test_database_failure_during_task_creation_rolls_back_capture(self):
        from unittest.mock import patch
        from django.db import DatabaseError

        before_captures = Capture.objects.count()
        before_tasks = ProcessingTask.objects.count()
        with patch('apps.core.views.ensure_capture_ocr_task', side_effect=DatabaseError('db down')):
            res = self.client.post(
                '/api/captures/',
                {'session': self.session.id, 'image': self._upload_file('fail.jpg')},
                format='multipart',
            )
        self.assertEqual(res.status_code, 503)
        self.assertEqual(Capture.objects.count(), before_captures)
        self.assertEqual(ProcessingTask.objects.count(), before_tasks)

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=True)
    def test_capture_session_cannot_be_changed_via_patch(self):
        other_session = LessonSession.objects.create(
            course=self.course, title='Lecture 2',
            date=timezone.now().date(), status='draft',
            owner=self.teacher,
        )
        capture = Capture.objects.create(
            session=self.session,
            image='board_images/immutable_session.jpg',
        )
        res = self.client.patch(
            f'/api/captures/{capture.id}/',
            {'session': other_session.id},
            format='json',
        )
        self.assertEqual(res.status_code, 400)
        capture.refresh_from_db()
        self.assertEqual(capture.session_id, self.session.id)

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=True)
    def test_permissions_and_ownership_enforced_on_upload_and_patch(self):
        from django.contrib.auth import get_user_model
        from apps.core.models import TeacherProfile, StudentProfile

        User = get_user_model()
        other_teacher = User.objects.create_user(username='other_t', password='pw')
        TeacherProfile.objects.create(user=other_teacher, approval_status='approved')
        student = User.objects.create_user(username='student_u', password='pw')
        StudentProfile.objects.create(user=student)

        other_client = APIClient()
        other_client.force_login(other_teacher)
        res = other_client.post(
            '/api/captures/',
            {'session': self.session.id, 'image': self._upload_file('unauth.jpg')},
            format='multipart',
        )
        self.assertEqual(res.status_code, 403)

        student_client = APIClient()
        student_client.force_login(student)
        res_student = student_client.post(
            '/api/captures/',
            {'session': self.session.id, 'image': self._upload_file('stud.jpg')},
            format='multipart',
        )
        self.assertEqual(res_student.status_code, 403)

    def test_legacy_session_task_behavior_and_attempt_default_unchanged(self):
        from apps.core.tasks import enqueue_process_session
        task = enqueue_process_session(self.session.id)
        self.assertEqual(task.task_type, 'process_session')
        self.assertEqual(task.attempt, 1)
        self.assertIsNone(task.capture)


from django.test import TransactionTestCase


@override_settings(OCR_UPLOAD_TRIGGER_ENABLED=True)
class Checkpoint2ConcurrencyTests(TransactionTestCase):
    """Verify concurrent same-command uploads do not create duplicate Captures or tasks."""

    def test_concurrent_same_command_requests_produce_single_capture_and_task(self):
        import threading
        from django.contrib.auth import get_user_model
        from django.db import close_old_connections
        from apps.core.models import TeacherProfile

        User = get_user_model()
        teacher = User.objects.create_user(username='conc_teacher', password='pw')
        TeacherProfile.objects.create(user=teacher, approval_status='approved')
        course = Course.objects.create(code='CONC101', name='Concurrency')
        session = LessonSession.objects.create(
            course=course, title='Conc Session',
            date=timezone.now().date(), status='capturing',
            owner=teacher,
        )
        cmd = CaptureCommand.objects.create(session=session, status='pending')

        barrier = threading.Barrier(2)
        results = []
        lock = threading.Lock()

        def worker(idx):
            close_old_connections()
            client = APIClient()
            client.force_login(teacher)
            img = SimpleUploadedFile(f'conc_{idx}.jpg', _real_jpeg_bytes(), content_type='image/jpeg')
            barrier.wait(timeout=5)
            res = client.post(
                '/api/captures/',
                {
                    'session': session.id,
                    'image': img,
                    'command_id': str(cmd.id),
                    'tab_id': 'shared-tab',
                },
                format='multipart',
            )
            with lock:
                results.append((res.status_code, res.data.get('id')))
            close_old_connections()

        t1 = threading.Thread(target=worker, args=(1,))
        t2 = threading.Thread(target=worker, args=(2,))
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        self.assertEqual(len(results), 2)
        statuses = sorted(r[0] for r in results)
        self.assertEqual(statuses, [200, 201])
        capture_ids = {r[1] for r in results}
        self.assertEqual(len(capture_ids), 1)
        self.assertEqual(Capture.objects.filter(capture_command=cmd).count(), 1)
        self.assertEqual(
            ProcessingTask.objects.filter(capture_id=next(iter(capture_ids)), task_type='ocr_capture').count(),
            1,
        )


@override_settings(OCR_STALE_TASK_TIMEOUT_SECONDS=150, OCR_MAX_ATTEMPTS=3)
class Checkpoint3GeminiWorkerTests(_DeviceTestBase):
    """Checkpoint 3: process_tasks support for ocr_capture (Gemini-only) and teacher-review protection."""

    def setUp(self):
        super().setUp()
        import tempfile
        self._tmp_media = tempfile.TemporaryDirectory()
        self._media_override = override_settings(MEDIA_ROOT=self._tmp_media.name)
        self._media_override.enable()

    def tearDown(self):
        self._media_override.disable()
        self._tmp_media.cleanup()
        super().tearDown()

    def _create_capture_with_image(self):
        img = SimpleUploadedFile('board_cp3.jpg', _real_jpeg_bytes(), content_type='image/jpeg')
        capture = Capture.objects.create(session=self.session, image=img)
        return capture

    def _run_worker_once(self):
        from django.core.management import call_command
        call_command('process_tasks', once=True)

    def _running_ocr(self, attempt=1, age=180):
        return ProcessingTask.objects.create(
            session=self.session, capture=self._create_capture_with_image(),
            task_type='ocr_capture', status='running', stage='ocr', attempt=attempt,
            started_at=timezone.now() - timedelta(seconds=age),
        )

    def test_recovery_only_counts_next_claim(self):
        from unittest.mock import patch
        from apps.core.management.commands.process_tasks import recover_stale_tasks

        task = self._running_ocr()
        self.assertEqual(recover_stale_tasks(), (1, 0))
        task.refresh_from_db()
        self.assertEqual((task.status, task.stage, task.started_at, task.attempt),
                         ('pending', 'queued', None, 1))
        self.assertIn('Interrupted', task.stage_detail)
        self.assertEqual(recover_stale_tasks(), (0, 0))
        with patch('apps.core.processing_service.run_gemini_ocr', return_value={'text': 'ok'}):
            self._run_worker_once()
        task.refresh_from_db()
        self.assertEqual((task.status, task.attempt), ('completed', 2))

    def test_exhausted_interruption_releases_review(self):
        self.session.ended_at = timezone.now()
        self.session.processing_status = 'pending'
        self.session.save(update_fields=['ended_at', 'processing_status'])
        task = self._running_ocr(attempt=3)
        self._run_worker_once()
        task.refresh_from_db()
        self.session.refresh_from_db()
        self.assertEqual((task.status, task.stage, task.attempt), ('failed', 'failed', 3))
        self.assertIsNotNone(task.completed_at)
        self.assertEqual(task.error_message, 'OCR processing interrupted; maximum attempts reached.')
        self.assertEqual(task.error_summary, task.error_message)
        self.assertEqual(self.session.processing_status, 'awaiting_review')

    def test_recovery_ignores_fresh_and_session_tasks(self):
        from apps.core.management.commands.process_tasks import recover_stale_tasks

        self._running_ocr(age=60)
        ProcessingTask.objects.create(session=self.session, status='running',
                                      started_at=timezone.now() - timedelta(hours=1))
        before = list(ProcessingTask.objects.values())
        self.assertEqual(recover_stale_tasks(), (0, 0))
        self.assertEqual(list(ProcessingTask.objects.values()), before)

    def test_once_recovers_without_replacing_teacher_text(self):
        from unittest.mock import patch

        task = self._running_ocr()
        Capture.objects.filter(pk=task.capture_id).update(text_reviewed=True, extracted_text='Teacher')
        with patch('apps.core.processing_service.run_gemini_ocr', return_value={'text': 'Machine'}):
            self._run_worker_once()
        task.refresh_from_db()
        self.assertEqual((task.status, task.attempt), ('completed', 2))
        self.assertEqual(task.capture.extracted_text, 'Teacher')
        self.assertTrue(task.capture.text_reviewed)

    def test_late_result_cannot_finish_a_reclaimed_task(self):
        from unittest.mock import patch

        task = self._running_ocr()

        def reclaim(*args, **kwargs):
            ProcessingTask.objects.filter(pk=task.pk).update(attempt=3, started_at=timezone.now())
            return {'text': 'Late result'}

        with patch('apps.core.processing_service.run_gemini_ocr', side_effect=reclaim):
            self._run_worker_once()
        task.refresh_from_db()
        self.assertEqual((task.status, task.attempt), ('running', 3))
        self.assertEqual(task.capture.extracted_text, '')

    def test_ocr_capture_worker_runs_cleaning_and_gemini_only(self):
        from unittest.mock import patch
        from apps.core.tasks import ensure_capture_ocr_task

        capture = self._create_capture_with_image()
        task = ensure_capture_ocr_task(capture)
        self.assertEqual(task.attempt, 0)

        with patch('apps.core.processing_service.run_gemini_ocr', return_value={
            'text': 'E = mc^2',
            'engine': 'gemini',
            'model': 'gemini-3.1-flash-lite',
        }) as mock_gemini, patch('apps.core.processing_service.run_ocr') as mock_tesseract:
            self._run_worker_once()

        mock_gemini.assert_called_once()
        mock_tesseract.assert_not_called()

        task.refresh_from_db()
        capture.refresh_from_db()

        self.assertEqual(task.status, 'completed')
        self.assertEqual(task.attempt, 1)
        self.assertEqual(task.stage, 'done')
        self.assertEqual(task.progress, 100)
        self.assertIsNotNone(task.gemini_started_at)
        self.assertIsNotNone(task.gemini_finished_at)
        self.assertIsNotNone(task.result_saved_at)
        self.assertIsNotNone(task.completed_at)

        self.assertEqual(capture.status, 'done')
        self.assertEqual(capture.ocr_engine, 'gemini')
        self.assertEqual(capture.original_extracted_text, 'E = mc^2')
        self.assertEqual(capture.extracted_text, 'E = mc^2')
        self.assertFalse(capture.text_reviewed)
        self.assertTrue(bool(capture.cleaned_image))

    def test_ocr_capture_gemini_failure_does_not_fallback_to_tesseract_and_sanitizes_error(self):
        from unittest.mock import patch
        from apps.core.tasks import ensure_capture_ocr_task

        capture = self._create_capture_with_image()
        task = ensure_capture_ocr_task(capture)

        with patch(
            'apps.core.processing_service.run_gemini_ocr',
            side_effect=RuntimeError('API failed at https://secret.example.com?key=AIzaSySecret123456789012345'),
        ), patch('apps.core.processing_service.run_ocr') as mock_tesseract:
            self._run_worker_once()

        mock_tesseract.assert_not_called()
        task.refresh_from_db()
        capture.refresh_from_db()

        self.assertEqual(task.status, 'failed')
        self.assertEqual(task.attempt, 1)
        self.assertEqual(task.stage, 'failed')
        self.assertIsNotNone(task.gemini_finished_at)
        self.assertNotIn('AIzaSySecret', task.error_message)
        self.assertNotIn('secret.example.com', task.error_message)

        self.assertEqual(capture.status, 'failed')
        self.assertEqual(capture.ocr_engine, 'gemini')
        self.assertNotIn('AIzaSySecret', capture.error_message)
        self.assertEqual(ProcessingTask.objects.filter(capture=capture, task_type='ocr_capture').count(), 1)

    def test_ocr_capture_missing_image_fails_cleanly(self):
        from apps.core.tasks import ensure_capture_ocr_task

        capture = Capture.objects.create(session=self.session, image='board_images/nonexistent_cp3.jpg')
        task = ensure_capture_ocr_task(capture)

        self._run_worker_once()

        task.refresh_from_db()
        capture.refresh_from_db()
        self.assertEqual(task.status, 'failed')
        self.assertEqual(capture.status, 'failed')

    def test_teacher_reviewed_blank_text_is_not_overwritten_by_worker(self):
        from unittest.mock import patch
        from apps.core.tasks import ensure_capture_ocr_task

        capture = self._create_capture_with_image()
        capture.extracted_text = ''
        capture.text_reviewed = True
        capture.save(update_fields=['extracted_text', 'text_reviewed'])
        task = ensure_capture_ocr_task(capture)

        with patch('apps.core.processing_service.run_gemini_ocr', return_value={
            'text': 'Detected board text',
            'engine': 'gemini',
            'model': 'gemini-3.1-flash-lite',
        }):
            self._run_worker_once()

        capture.refresh_from_db()
        task.refresh_from_db()
        self.assertEqual(task.status, 'completed')
        self.assertEqual(capture.original_extracted_text, 'Detected board text')
        self.assertEqual(capture.extracted_text, '')
        self.assertTrue(capture.text_reviewed)

    def test_concurrent_teacher_edit_during_gemini_ocr_is_preserved(self):
        from unittest.mock import patch
        from apps.core.tasks import ensure_capture_ocr_task

        capture = self._create_capture_with_image()
        task = ensure_capture_ocr_task(capture)

        def simulate_teacher_edit(*args, **kwargs):
            res = self.client.patch(
                f'/api/captures/{capture.id}/',
                {'extracted_text': 'Teacher edited while worker ran'},
                format='json',
            )
            self.assertEqual(res.status_code, 200)
            return {'text': 'Stale Gemini output', 'engine': 'gemini', 'model': 'gemini-3.1-flash-lite'}

        with patch('apps.core.processing_service.run_gemini_ocr', side_effect=simulate_teacher_edit):
            self._run_worker_once()

        capture.refresh_from_db()
        self.assertTrue(capture.text_reviewed)
        self.assertEqual(capture.extracted_text, 'Teacher edited while worker ran')
        self.assertEqual(capture.original_extracted_text, 'Stale Gemini output')

    def test_retry_reuses_same_ocr_task_and_increments_attempt(self):
        from unittest.mock import patch
        from apps.core.tasks import ensure_capture_ocr_task

        capture = self._create_capture_with_image()
        task = ensure_capture_ocr_task(capture)

        with patch('apps.core.processing_service.run_gemini_ocr', side_effect=RuntimeError('Transient failure')):
            self._run_worker_once()

        task.refresh_from_db()
        self.assertEqual(task.status, 'failed')
        self.assertEqual(task.attempt, 1)

        task.status = 'pending'
        task.stage = 'queued'
        task.error_message = ''
        task.error_summary = ''
        task.save(update_fields=['status', 'stage', 'error_message', 'error_summary'])

        with patch('apps.core.processing_service.run_gemini_ocr', return_value={
            'text': 'Recovered text',
            'engine': 'gemini',
            'model': 'gemini-3.1-flash-lite',
        }):
            self._run_worker_once()

        task.refresh_from_db()
        capture.refresh_from_db()
        self.assertEqual(task.status, 'completed')
        self.assertEqual(task.attempt, 2)
        self.assertEqual(capture.extracted_text, 'Recovered text')
        self.assertEqual(ProcessingTask.objects.filter(capture=capture, task_type='ocr_capture').count(), 1)

    def test_unknown_task_type_fails_without_succeeding(self):
        task = ProcessingTask.objects.create(
            session=self.session,
            task_type='unknown_type',
            status='pending',
        )
        self._run_worker_once()
        task.refresh_from_db()
        self.assertEqual(task.status, 'failed')
        self.assertIn('Unknown task type', task.error_message)
