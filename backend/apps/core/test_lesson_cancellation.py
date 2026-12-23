from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from tempfile import TemporaryDirectory
from threading import Barrier
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.sessions.models import Session
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import CommandError
from django.db import connection, connections
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .management.commands.provision_controller_board import administer
from .models import (CameraState, Capture, CaptureCommand, ControllerBoard,
                     ControllerTicket, Course, LessonSession, PdfDocument,
                     ProcessingTask, TeacherProfile)
from .processing_service import (SessionProcessingError, process_session_automatically,
                                 retry_session_processing)
from .tasks import enqueue_process_session, enqueue_retry_session
from .tests import _real_jpeg_bytes


class CancellationMigrationTests(TransactionTestCase):
    def test_upgrade_keeps_existing_lesson_and_terminal_history(self):
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        before = [('core', '0025_mobile_controller')]
        executor.migrate(before)
        old = executor.loader.project_state(before).apps
        course = old.get_model('core', 'Course').objects.create(code='TEST', name='Test')
        lesson = old.get_model('core', 'LessonSession').objects.create(
            course=course, date=timezone.localdate(), title='Existing', status='draft')
        task = old.get_model('core', 'ProcessingTask').objects.create(
            session=lesson, task_type='ocr_capture', status='failed')
        command = old.get_model('core', 'CaptureCommand').objects.create(session=lesson, status='completed')
        MigrationExecutor(connection).migrate(latest)
        retained = LessonSession.objects.get(pk=lesson.pk)
        self.assertEqual((retained.status, retained.cancelled_at, retained.cancelled_by_id), ('draft', None, None))
        self.assertEqual(retained.processing_tasks.get(pk=task.pk).status, 'failed')
        self.assertEqual(retained.capture_commands.get(pk=command.pk).status, 'completed')


@override_settings(MOBILE_CONTROLLER_ENABLED=False, OCR_UPLOAD_TRIGGER_ENABLED=True)
class LessonCancellationTests(TransactionTestCase):
    def setUp(self):
        self.enterContext(override_settings(MEDIA_ROOT=self.enterContext(TemporaryDirectory())))
        self.owner = get_user_model().objects.create_user(username='teacher')
        profile = TeacherProfile.objects.create(user=self.owner, approval_status='approved')
        self.course = Course.objects.create(code='TEST', name='Board', assigned_professor=profile)
        self.lesson = LessonSession.objects.create(
            owner=self.owner, course=self.course, title='Discarded test', date=timezone.localdate())
        self.state = CameraState.objects.get_or_create(pk=1)[0]
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.url = f'/api/sessions/{self.lesson.pk}/'

    def cancel(self, client=None):
        return (client or self.client).post(self.url + 'cancel/', {'confirm': True}, format='json')

    def upload(self, client):
        return client.post('/api/captures/', {
            'session': self.lesson.pk,
            'image': SimpleUploadedFile('test.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })

    def test_cancel_preserves_history_and_replay_preserves_audit(self):
        for status in ('completed', 'failed'):
            ProcessingTask.objects.create(session=self.lesson, task_type='ocr_capture', status=status)
        for _ in range(2):
            CaptureCommand.objects.create(session=self.lesson, status='completed')
        tasks = list(ProcessingTask.objects.order_by('pk').values())
        commands = list(CaptureCommand.objects.order_by('pk').values())
        before = timezone.now()
        self.assertEqual(self.cancel().status_code, 200)
        self.lesson.refresh_from_db()
        self.assertEqual(self.lesson.status, 'cancelled')
        self.assertEqual(self.lesson.cancelled_by, self.owner)
        self.assertGreaterEqual(self.lesson.cancelled_at, before)
        original = self.lesson.cancelled_at
        self.client.force_authenticate(get_user_model().objects.create_superuser(username='admin'))
        self.assertEqual(self.cancel().status_code, 200)
        self.lesson.refresh_from_db()
        self.assertEqual(self.lesson.cancelled_at, original)
        self.assertEqual(self.lesson.cancelled_by, self.owner)
        self.assertEqual(self.lesson.processing_status, 'idle')
        self.assertFalse(self.lesson.pdf_generated or PdfDocument.objects.exists())
        self.assertEqual(self.client.delete(f'/api/courses/{self.course.pk}/').status_code, 409)
        self.assertEqual(tasks, list(ProcessingTask.objects.order_by('pk').values()))
        self.assertEqual(commands, list(CaptureCommand.objects.order_by('pk').values()))

    def test_confirmation_and_permissions(self):
        for body in ({}, {'confirm': False}, {'confirm': 'true'}, {'confirm': 1}):
            self.assertEqual(self.client.post(self.url + 'cancel/', body, format='json').status_code, 400)
        self.assertIn(self.cancel(APIClient()).status_code, (401, 403))
        other = get_user_model().objects.create_user(username='other')
        TeacherProfile.objects.create(user=other, approval_status='approved')
        self.client.force_authenticate(other)
        self.assertEqual(self.cancel().status_code, 404)
        self.lesson.refresh_from_db()
        self.assertIsNone(self.lesson.cancelled_at)
        admin = get_user_model().objects.create_superuser(username='admin')
        self.client.force_authenticate(admin)
        self.assertEqual(self.cancel().status_code, 200)
        self.lesson.refresh_from_db()
        self.assertEqual(self.lesson.cancelled_by, admin)

    def test_armed_even_expired(self):
        self.state.armed_session = self.lesson
        self.state.expires_at = timezone.now() - timedelta(minutes=1)
        self.state.save()
        self.assertEqual(self.cancel().status_code, 409)

    def test_reject_noneligible_lifecycle_states(self):
        for status, processing in [('capturing', 'idle'), ('finalized', 'completed'),
                                   ('processing', 'pending'), ('processing', 'ocr')]:
            self.lesson.status = status
            self.lesson.processing_status = processing
            self.lesson.save()
            self.assertEqual(self.cancel().status_code, 409)
            self.lesson.refresh_from_db()
            self.assertIsNone(self.lesson.cancelled_at)
            self.assertEqual(self.lesson.status, status)

    def test_capture(self):
        capture = Capture.objects.create(session=self.lesson, image='preserved.jpg', status='done')
        self.assertEqual(self.cancel().status_code, 409)
        capture.refresh_from_db()
        self.assertEqual(capture.image.name, 'preserved.jpg')

    def test_pdf(self):
        PdfDocument.objects.create(session=self.lesson, file='existing.pdf')
        self.assertEqual(self.cancel().status_code, 409)

    def test_active_work(self):
        cmd = CaptureCommand.objects.create(session=self.lesson)
        self.assertEqual(self.cancel().status_code, 409)
        cmd.status = 'processing'
        cmd.save()
        self.assertEqual(self.cancel().status_code, 409)
        cmd.status = 'completed'
        cmd.save()
        task = ProcessingTask.objects.create(session=self.lesson)
        self.assertEqual(self.cancel().status_code, 409)
        task.status = 'running'
        task.save()
        self.assertEqual(self.cancel().status_code, 409)

    def test_ticket_expiry(self):
        now = timezone.now()
        board = ControllerBoard.objects.create(credential_digest='synthetic')
        login = Session.objects.create(session_key='fixture', session_data='', expire_date=now + timedelta(hours=1))
        ticket = ControllerTicket.objects.create(
            digest='fixture', board=board, user=self.owner, lesson=self.lesson, login=login,
            generation=uuid4(), action='end', issued_at=now - timedelta(seconds=10),
            expires_at=now + timedelta(seconds=30))
        self.assertEqual(self.cancel().status_code, 409)
        ticket.expires_at = now
        ticket.save()
        self.assertEqual(self.cancel().status_code, 200)

    def test_no_generic_bypass_or_reactivation(self):
        for fields in ({'status': 'cancelled'}, {'cancelled_by': self.owner.pk}, {'status': 'finalized'}):
            self.assertEqual(self.client.patch(self.url, fields, format='json').status_code, 400)
        self.assertEqual(self.client.post('/api/sessions/', {
            'course': self.course.pk, 'title': 'Invalid', 'date': str(timezone.localdate()),
            'status': 'cancelled'}, format='json').status_code, 400)
        self.assertEqual(self.cancel().status_code, 200)
        self.assertEqual(self.client.patch(self.url, {'status': 'draft'}).status_code, 400)
        self.assertEqual(self.client.delete(self.url).status_code, 409)
        for action in ('arm/', 'generate-pdf/'):
            self.assertEqual(self.client.post(self.url + action).status_code, 409)
        self.assertEqual(self.upload(self.client).status_code, 409)
        for entry in (enqueue_process_session, enqueue_retry_session, process_session_automatically,
                      retry_session_processing):
            self.assertRaises(SessionProcessingError, entry, self.lesson.pk)
        self.assertFalse(ProcessingTask.objects.exists() or Capture.objects.exists())
        resumed = self.client.post('/api/sessions/start-now/', {'course': self.course.pk})
        self.assertEqual(resumed.status_code, 201)
        self.assertNotEqual(resumed.data['id'], self.lesson.pk)

    def test_real_idle_guard_without_creating_board(self):
        with connection.cursor() as cursor:
            cursor.execute('SELECT current_database(),host(inet_server_addr()),inet_server_port(),current_schema()')
            target = cursor.fetchone()
        # A supplied ID stops register immediately AFTER the unmodified idle guard.
        def check(message):
            with self.assertRaisesMessage(CommandError, message):
                administer('register', uuid4(), target, self.fail)
        check('Classroom not idle')
        self.lesson.status = 'processing'
        self.lesson.save()
        check('Classroom not idle')
        self.assertEqual(self.cancel().status_code, 200)
        check('Registration generates its own ID')
        LessonSession.objects.create(course=self.course, title='Real', date=timezone.localdate())
        check('Classroom not idle')
        self.assertFalse(ControllerBoard.objects.exists())

    def race(self, operation, success):
        barrier = Barrier(2)

        def run(action):
            try:
                client = APIClient()
                client.force_authenticate(self.owner)
                barrier.wait(timeout=5)
                return action(client)
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            result = tuple(pool.map(run, (lambda client: self.cancel(client).status_code, operation)))
        self.assertIn(result, ((200, 409), (409, success)))
        self.lesson.refresh_from_db()
        self.state.refresh_from_db()
        if self.lesson.status == 'cancelled':
            self.assertIsNone(self.state.armed_session_id)
            self.assertFalse(self.lesson.captures.exists())

    def test_racing_arm(self):
        self.race(lambda client: client.post(self.url + 'arm/').status_code, 200)

    def test_racing_upload(self):
        self.race(lambda client: self.upload(client).status_code, 201)

    def test_racing_enqueue(self):
        def enqueue(client):
            try:
                enqueue_process_session(self.lesson.pk)
            except SessionProcessingError:
                return 409
            return 201

        self.race(enqueue, 201)
        self.assertEqual(ProcessingTask.objects.exists(), self.lesson.status != 'cancelled')
