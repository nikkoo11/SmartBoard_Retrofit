from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.conf import settings
from django.db import DatabaseError
from reportlab import rl_config

from .cleaning_service import clean_board_image
from .management.commands.process_tasks import Command
from .models import Capture, PdfDocument
from .tasks import ensure_capture_ocr_task
from .tests import DEVICE_TOKEN, _DeviceTestBase, _real_jpeg_bytes


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN, OCR_UPLOAD_TRIGGER_ENABLED=True)
class ReviewIntegrationTests(_DeviceTestBase):
    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(MEDIA_ROOT=self.enterContext(TemporaryDirectory())))

    def upload(self):
        response = self.client.post('/api/captures/', {
            'session': self.session.pk,
            'image': SimpleUploadedFile('board.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(response.status_code, 201, response.data)
        return Capture.objects.get(pk=response.data['id'])

    def review(self, capture, text, **extra):
        response = self.client.patch(f'/api/captures/{capture.pk}/',
                                     {'extracted_text': text, **extra}, format='json')
        self.assertEqual(response.status_code, 200, response.data)
        capture.refresh_from_db()

    def test_session_mode_and_end_while_worker_pending(self):
        url = f'/api/sessions/{self.session.pk}/'
        self.assertIs(self.client.get(url).data['ocr_upload_trigger_enabled'], True)
        with override_settings(OCR_UPLOAD_TRIGGER_ENABLED=False):
            self.assertIs(self.client.get(url).data['ocr_upload_trigger_enabled'], False)
        self.client.post(url + 'arm/')
        capture = self.upload()
        self.review(capture, '')
        ended = self.client.post('/api/device/end-session/', **self.auth)
        self.assertEqual(ended.data['processing_status'], 'pending')
        self.assertEqual(list(self.session.processing_tasks.values_list('task_type', 'status')),
                         [('ocr_capture', 'pending')])
        for action in ('clean', 'ocr'):
            self.assertEqual(self.client.post(f'/api/captures/{capture.pk}/{action}/').status_code, 409)
        with patch('apps.core.processing_service.run_gemini_ocr', return_value={'text': 'Machine text'}):
            Command().process_pending_tasks()
        capture.refresh_from_db()
        self.assertEqual(capture.original_extracted_text, 'Machine text')
        self.assertEqual(capture.extracted_text, '')
        self.assertTrue(capture.text_reviewed)
        self.assertEqual(self.client.get(url).data['processing_status'], 'awaiting_review')
        self.assertEqual(self.session.processing_tasks.count(), 1)

    def test_whole_session_readiness_reviewed_pdf_and_archive_identity(self):
        # The oldest capture is outside the first API page.
        first = self.upload()
        task = ensure_capture_ocr_task(first)
        Capture.objects.bulk_create([Capture(session=self.session, status='done', extracted_text='Board page')
                                     for _ in range(20)])
        latest = self.session.captures.order_by('-pk').first()
        self.review(latest, 'Earlier correction')
        self.review(latest, 'Latest teacher correction')
        single = PdfDocument.objects.create(session=self.session, capture=latest, file='pdfs/single.pdf')
        url = f'/api/sessions/{self.session.pk}/generate-pdf/'
        self.assertEqual(self.client.post(url).status_code, 409)
        self.session.status = 'processing'
        self.session.save(update_fields=['status'])
        for state in ('pending', 'running', 'failed'):
            task.status = state
            task.save(update_fields=['status'])
            if state == 'failed':
                Capture.objects.filter(pk=first.pk).update(status='failed')
            self.assertEqual(self.client.post(url).status_code, 409)
        self.assertEqual(self.session.pdfs.count(), 1)
        self.review(first, '', status='queued', text_reviewed=False, original_extracted_text='forged')
        self.assertTrue(first.text_reviewed)
        self.assertEqual(first.status, 'done')
        self.assertEqual(first.original_extracted_text, '')
        with patch.object(rl_config, 'pageCompression', 0):
            self.assertEqual(self.client.post(url).status_code, 201)
            self.session.refresh_from_db()
            completed = self.session.processing_completed_at
            self.assertIsNotNone(completed)
            self.assertEqual((self.session.status, self.session.processing_status, self.session.pdf_generated),
                             ('finalized', 'completed', True))
            with patch('apps.core.pdf_service.build_session_pdf', side_effect=AssertionError):
                self.assertEqual(self.client.post(url).status_code, 200)
            self.session.refresh_from_db()
            self.assertEqual(self.session.processing_completed_at, completed)
        pdf = self.session.pdfs.get(capture__isnull=True)
        with pdf.file.open('rb') as stream:
            content = stream.read()
        self.assertIn(b'(Latest teacher correction) Tj', content)
        self.assertIn(b'(Status: finalized) Tj', content)
        self.assertNotIn(b'Earlier correction', content)
        self.assertNotIn(b'No text extracted', content)
        self.assertEqual(content.count(b'(Board page) Tj'), 19)
        single.refresh_from_db()
        self.assertEqual(single.file.name, 'pdfs/single.pdf')
        self.assertEqual(self.session.pdfs.count(), 2)

    def test_teacher_finalization_failures_do_not_publish(self):
        from .models import LessonSession
        self.session.status = 'processing'
        self.session.save()
        Capture.objects.create(session=self.session, status='done')
        directory = Path(settings.MEDIA_ROOT) / 'pdfs'
        directory.mkdir()
        prior = directory / 'prior.pdf'
        prior.write_bytes(b'prior')
        storage = PdfDocument._meta.get_field('file').storage

        def partial_write(name, content):
            Path(storage.path(name)).write_bytes(b'partial')
            raise OSError('storage failed')

        url = f'/api/sessions/{self.session.pk}/generate-pdf/'
        for failure in (patch('apps.core.pdf_service.build_session_pdf', side_effect=OSError),
                        patch.object(storage, 'save', side_effect=partial_write),
                        patch.object(LessonSession, 'save', side_effect=DatabaseError)):
            with failure, self.assertRaises((DatabaseError, OSError)):
                self.client.post(url)
            self.session.refresh_from_db()
            self.assertEqual(self.session.status, 'processing')
            self.assertFalse(self.session.pdf_generated)
            self.assertIsNone(self.session.processing_completed_at)
            self.assertFalse(self.session.pdfs.exists())
            self.assertEqual(list(directory.iterdir()), [prior])
            self.assertEqual(prior.read_bytes(), b'prior')

    def test_inconsistent_historical_archive_is_not_rewritten(self):
        self.session.status = 'finalized'
        self.session.processing_status = 'awaiting_review'
        self.session.save()
        pdf = PdfDocument.objects.create(session=self.session, file='pdfs/historical.pdf')
        with patch('apps.core.pdf_service.build_session_pdf', side_effect=AssertionError):
            response = self.client.post(f'/api/sessions/{self.session.pk}/generate-pdf/')
        self.assertEqual(response.status_code, 409)
        self.session.refresh_from_db()
        self.assertFalse(self.session.pdf_generated)
        self.assertEqual(self.session.processing_status, 'awaiting_review')
        self.assertEqual(self.session.pdfs.get().file.name, pdf.file.name)

    def test_teacher_final_pdf_preserves_two_reviewed_captures(self):
        from rest_framework.test import APIClient
        self.client.post(f'/api/sessions/{self.session.pk}/arm/')
        a, b = self.upload(), self.upload()
        with patch('apps.core.processing_service.run_gemini_ocr', return_value={'text': 'Original'}):
            for capture in (a, b):
                Command().process_pending_tasks()
        self.review(a, 'Reviewed A')
        self.review(b, '')
        self.client.post('/api/device/end-session/', **self.auth)
        self.session.refresh_from_db()
        ended = self.session.ended_at
        tasks = list(self.session.processing_tasks.values())
        url = f'/api/sessions/{self.session.pk}/generate-pdf/'
        self.assertEqual(APIClient().post(url).status_code, 403)
        with patch.object(rl_config, 'pageCompression', 0):
            self.assertEqual(self.client.post(url).status_code, 201)
        with self.session.pdfs.get().file.open('rb') as stream:
            content = stream.read()
        self.assertIn(b'(Reviewed A) Tj', content)
        self.assertEqual(content.count(b'(Cleaned image'), 2)
        self.assertNotIn(b'No text extracted', content)
        self.session.refresh_from_db()
        self.assertEqual(self.session.ended_at, ended)
        self.assertEqual(list(self.session.processing_tasks.values()), tasks)
        self.assertEqual(list(self.session.captures.order_by('pk').values_list(
            'original_extracted_text', 'extracted_text', 'text_reviewed')),
            [('Original', 'Reviewed A', True), ('Original', '', True)])

    def test_device_finalize_checks_readiness_before_committing_disarm(self):
        self.client.post(f'/api/sessions/{self.session.pk}/arm/')
        capture = self.upload()
        self.assertEqual(self.client.post('/api/device/finalize/', **self.auth).status_code, 409)
        self.assertTrue(self.client.get('/api/device/status/', **self.auth).data['armed'])
        self.assertFalse(self.session.pdfs.exists())
        with patch('apps.core.processing_service.run_gemini_ocr', return_value={'text': 'Board'}):
            Command().process_pending_tasks()
        self.review(capture, 'Teacher correction')
        self.assertEqual(self.client.post('/api/device/finalize/', **self.auth).status_code, 201)
        self.assertTrue(self.session.pdfs.filter(capture__isnull=True).exists())

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=False)
    def test_clean_preserves_review_saved_during_image_processing(self):
        capture = self.upload()

        def clean_while_reviewing(*args, **kwargs):
            self.review(capture, 'Saved during cleaning')
            return clean_board_image(*args, **kwargs)

        with patch('apps.core.views.clean_board_image', side_effect=clean_while_reviewing):
            response = self.client.post(f'/api/captures/{capture.pk}/clean/')
        self.assertEqual(response.status_code, 200)
        capture.refresh_from_db()
        self.assertEqual(capture.extracted_text, 'Saved during cleaning')
        self.assertTrue(capture.text_reviewed)

    def test_client_cannot_reset_review_or_worker_fields(self):
        capture = self.upload()
        self.review(capture, 'Saved text')
        response = self.client.patch(f'/api/captures/{capture.pk}/', {
            'text_reviewed': False, 'status': 'done', 'ocr_engine': 'client',
            'error_message': 'client message', 'clean_ms': 900, 'original_extracted_text': 'replacement',
            'upload_accepted_at': None,
        }, format='json')
        self.assertEqual(response.status_code, 200)
        capture.refresh_from_db()
        self.assertTrue(capture.text_reviewed)
        self.assertEqual(capture.extracted_text, 'Saved text')
        self.assertEqual((capture.status, capture.ocr_engine, capture.error_message), ('queued', '', ''))
        self.assertEqual((capture.clean_ms, capture.original_extracted_text), (None, ''))
        self.assertIsNotNone(capture.upload_accepted_at)


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN, OCR_UPLOAD_TRIGGER_ENABLED=True)
class RetryOwnershipTests(_DeviceTestBase):
    """Verify retry-gemini enforces worker ownership in backend-authoritative mode."""

    def setUp(self):
        super().setUp()
        self.enterContext(override_settings(MEDIA_ROOT=self.enterContext(TemporaryDirectory())))

    def _upload_and_fail_worker(self):
        res = self.client.post('/api/captures/', {
            'session': self.session.pk,
            'image': SimpleUploadedFile('retry.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        self.assertEqual(res.status_code, 201)
        capture = Capture.objects.get(pk=res.data['id'])
        with patch('apps.core.processing_service.run_gemini_ocr', side_effect=RuntimeError('Transient')):
            Command().process_pending_tasks()
        capture.refresh_from_db()
        task = capture.ocr_tasks.get(task_type='ocr_capture')
        return capture, task

    def test_enabled_retry_requeues_same_task_without_calling_gemini_and_unblocks_pdf(self):
        capture, task = self._upload_and_fail_worker()
        self.assertEqual(capture.status, 'failed')
        self.assertEqual(task.status, 'failed')
        self.assertEqual(task.attempt, 1)

        self.session.status = 'processing'
        self.session.save(update_fields=['status'])
        pdf_url = f'/api/sessions/{self.session.pk}/generate-pdf/'
        self.assertEqual(self.client.post(pdf_url).status_code, 409)

        with patch('apps.core.views.run_gemini_ocr') as mock_view_gemini:
            retry_res = self.client.post(f'/api/captures/{capture.pk}/retry-gemini/')
        mock_view_gemini.assert_not_called()

        self.assertEqual(retry_res.status_code, 202)
        self.assertEqual(retry_res.data['task_id'], task.pk)
        self.assertEqual(retry_res.data['task_status'], 'pending')
        self.assertEqual(retry_res.data['status'], 'queued')
        self.assertEqual(retry_res.data['retry_count'], 1)
        self.assertEqual(capture.ocr_tasks.filter(task_type='ocr_capture').count(), 1)

        # Cannot generate PDF while requeued task is pending
        self.assertEqual(self.client.post(pdf_url).status_code, 409)

        with patch('apps.core.processing_service.run_gemini_ocr', return_value={
            'text': 'Recovered board text',
            'engine': 'gemini',
            'model': 'gemini-3.1-flash-lite',
        }):
            Command().process_pending_tasks()

        capture.refresh_from_db()
        task.refresh_from_db()
        self.assertEqual(task.status, 'completed')
        self.assertEqual(task.attempt, 2)
        self.assertEqual(capture.status, 'done')
        self.assertEqual(capture.extracted_text, 'Recovered board text')

        # PDF generation now succeeds with the reconciled capture and task
        pdf_res = self.client.post(pdf_url)
        self.assertEqual(pdf_res.status_code, 201)

    def test_pending_and_running_tasks_reject_competing_retry(self):
        capture, task = self._upload_and_fail_worker()
        for active_status in ('pending', 'running'):
            task.status = active_status
            task.save(update_fields=['status'])
            Capture.objects.filter(pk=capture.pk).update(status='failed')
            res = self.client.post(f'/api/captures/{capture.pk}/retry-gemini/')
            self.assertEqual(res.status_code, 409)

    def test_missing_ocr_task_returns_409_without_creating_task_or_calling_gemini(self):
        with override_settings(OCR_UPLOAD_TRIGGER_ENABLED=False):
            res = self.client.post('/api/captures/', {
                'session': self.session.pk,
                'image': SimpleUploadedFile('no_task.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
            })
        capture = Capture.objects.get(pk=res.data['id'])
        Capture.objects.filter(pk=capture.pk).update(status='failed')

        with patch('apps.core.views.run_gemini_ocr') as mock_view_gemini:
            retry_res = self.client.post(f'/api/captures/{capture.pk}/retry-gemini/')
        mock_view_gemini.assert_not_called()
        self.assertEqual(retry_res.status_code, 409)
        self.assertEqual(capture.ocr_tasks.count(), 0)

    def test_retry_preserves_intentionally_blank_reviewed_text(self):
        capture, task = self._upload_and_fail_worker()
        Capture.objects.filter(pk=capture.pk).update(
            extracted_text='',
            text_reviewed=True,
        )
        retry_res = self.client.post(f'/api/captures/{capture.pk}/retry-gemini/')
        self.assertEqual(retry_res.status_code, 202)

        with patch('apps.core.processing_service.run_gemini_ocr', return_value={
            'text': 'Should not overwrite blank review',
            'engine': 'gemini',
            'model': 'gemini-3.1-flash-lite',
        }):
            Command().process_pending_tasks()

        capture.refresh_from_db()
        self.assertTrue(capture.text_reviewed)
        self.assertEqual(capture.extracted_text, '')
        self.assertEqual(capture.original_extracted_text, 'Should not overwrite blank review')

    def test_retry_enforces_max_retry_limit(self):
        capture, task = self._upload_and_fail_worker()
        task.retry_count = 3
        task.save(update_fields=['retry_count'])
        res = self.client.post(f'/api/captures/{capture.pk}/retry-gemini/')
        self.assertEqual(res.status_code, 409)

    def test_retry_authorization_checks_preserved(self):
        from django.contrib.auth import get_user_model
        from rest_framework.test import APIClient
        from .models import StudentProfile, TeacherProfile

        capture, _ = self._upload_and_fail_worker()
        User = get_user_model()
        student = User.objects.create_user(username='retry_stud', password='pw')
        StudentProfile.objects.create(user=student)
        other_teacher = User.objects.create_user(username='retry_other_t', password='pw')
        TeacherProfile.objects.create(user=other_teacher, approval_status='approved')

        self.assertEqual(APIClient().post(f'/api/captures/{capture.pk}/retry-gemini/').status_code, 403)
        c_stud = APIClient()
        c_stud.force_login(student)
        self.assertEqual(c_stud.post(f'/api/captures/{capture.pk}/retry-gemini/').status_code, 403)
        c_other = APIClient()
        c_other.force_login(other_teacher)
        self.assertEqual(c_other.post(f'/api/captures/{capture.pk}/retry-gemini/').status_code, 404)

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=False)
    def test_disabled_mode_legacy_retry_remains_compatible(self):
        res = self.client.post('/api/captures/', {
            'session': self.session.pk,
            'image': SimpleUploadedFile('legacy_retry.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        })
        capture = Capture.objects.get(pk=res.data['id'])
        Capture.objects.filter(pk=capture.pk).update(status='failed')

        with patch('apps.core.views.run_gemini_ocr', return_value={
            'text': 'Legacy sync retry',
            'engine': 'gemini',
            'model': 'gemini-3.1-flash-lite',
        }):
            retry_res = self.client.post(f'/api/captures/{capture.pk}/retry-gemini/')
        self.assertEqual(retry_res.status_code, 200)
        self.assertEqual(retry_res.data['text'], 'Legacy sync retry')


from django.test import TransactionTestCase


@override_settings(OCR_UPLOAD_TRIGGER_ENABLED=True)
class FinalizationConcurrencyTests(TransactionTestCase):
    def test_simultaneous_teacher_requests_publish_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from django.contrib.auth import get_user_model
        from django.db import connections
        from django.utils import timezone
        from rest_framework.test import APIClient
        from .models import Course, LessonSession, TeacherProfile

        self.enterContext(override_settings(MEDIA_ROOT=self.enterContext(TemporaryDirectory())))
        owner = get_user_model().objects.create_user(username='finalizer')
        TeacherProfile.objects.create(user=owner, approval_status='approved')
        session = LessonSession.objects.create(owner=owner, course=Course.objects.create(code='PDF'),
                                              date=timezone.localdate(), status='processing')
        Capture.objects.create(session=session, status='done')
        barrier = Barrier(2, timeout=10)

        def publish(_):
            try:
                client = APIClient()
                client.force_authenticate(owner)
                barrier.wait()
                return client.post(f'/api/sessions/{session.pk}/generate-pdf/').status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(publish, range(2)), [201, 200])
        self.assertEqual(session.pdfs.count(), 1)
        self.assertEqual(len(list(Path(settings.MEDIA_ROOT).rglob('*.pdf'))), 1)


@override_settings(OCR_UPLOAD_TRIGGER_ENABLED=True)
class RetryOwnershipConcurrencyTests(TransactionTestCase):
    """Verify concurrent retry-gemini requests cannot double-requeue the same task."""

    def test_concurrent_retry_requests_allow_only_one_requeue(self):
        import threading
        from django.contrib.auth import get_user_model
        from django.db import close_old_connections
        from django.utils import timezone
        from rest_framework.test import APIClient
        from .models import Course, LessonSession, ProcessingTask, TeacherProfile

        with TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                User = get_user_model()
                teacher = User.objects.create_user(username='conc_retry_t', password='pw')
                TeacherProfile.objects.create(user=teacher, approval_status='approved')
                course = Course.objects.create(code='RET101', name='Retry Concurrency')
                session = LessonSession.objects.create(
                    course=course, title='Retry Session',
                    date=timezone.now().date(), status='processing', owner=teacher,
                )
                capture = Capture.objects.create(
                    session=session,
                    image=SimpleUploadedFile('conc_r.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
                    status='failed',
                )
                task = ProcessingTask.objects.create(
                    session=session, capture=capture, task_type='ocr_capture',
                    status='failed', stage='failed', attempt=1,
                )

                barrier = threading.Barrier(2)
                statuses = []
                lock = threading.Lock()

                def worker():
                    close_old_connections()
                    client = APIClient()
                    client.force_login(teacher)
                    barrier.wait(timeout=5)
                    res = client.post(f'/api/captures/{capture.pk}/retry-gemini/')
                    with lock:
                        statuses.append(res.status_code)
                    close_old_connections()

                t1 = threading.Thread(target=worker)
                t2 = threading.Thread(target=worker)
                t1.start()
                t2.start()
                t1.join(timeout=15)
                t2.join(timeout=15)

                self.assertEqual(sorted(statuses), [202, 409])
                task.refresh_from_db()
                capture.refresh_from_db()
                self.assertEqual(task.status, 'pending')
                self.assertEqual(task.retry_count, 1)
                self.assertEqual(capture.status, 'queued')
                self.assertEqual(capture.ocr_tasks.filter(task_type='ocr_capture').count(), 1)
