from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from tempfile import TemporaryDirectory
from threading import Barrier

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Capture, CaptureCommand, Course, LessonSession, ProcessingTask, TeacherProfile
from .tests import DEVICE_TOKEN, _real_jpeg_bytes


@override_settings(DEVICE_TOKEN=DEVICE_TOKEN)
class CaptureCommandTransactionTests(TransactionTestCase):
    def setUp(self):
        self.enterContext(override_settings(MEDIA_ROOT=self.enterContext(TemporaryDirectory())))
        self.assertTrue(connection.get_autocommit())
        self.teacher = get_user_model().objects.create_user(username='claim-owner')
        TeacherProfile.objects.create(user=self.teacher, approval_status='approved')
        self.client = APIClient()
        self.client.force_authenticate(self.teacher)
        self.session = LessonSession.objects.create(
            owner=self.teacher, course=Course.objects.create(code='C1', name='Board'),
            title='Board capture', date=timezone.localdate(),
        )
        self.assertEqual(self.client.post(f'/api/sessions/{self.session.pk}/arm/').status_code, 200)
        response = self.client.post('/api/device/capture-request/', HTTP_AUTHORIZATION='Token ' + DEVICE_TOKEN)
        self.assertEqual(response.status_code, 201, response.data)
        self.command = CaptureCommand.objects.get(pk=response.data['command_id'])
        self.url = f'/api/device/capture-commands/{self.command.pk}/'

    def upload(self, tab):
        return self.client.post('/api/captures/', {
            'session': self.session.pk, 'command_id': self.command.pk, 'tab_id': tab,
            'image': SimpleUploadedFile('board.jpg', _real_jpeg_bytes(), content_type='image/jpeg'),
        }, format='multipart')

    def finish_lifecycle(self, tab, expected_tasks):
        uploaded = self.upload(tab)
        self.assertEqual(uploaded.status_code, 201, uploaded.data)
        capture_id = uploaded.data['id']
        self.command.refresh_from_db()
        self.assertEqual(self.command.status, 'processing')
        body = {'capture_id': capture_id, 'tab_id': tab}
        first = self.client.post(self.url + 'complete/', body)
        self.assertEqual(first.status_code, 200, first.data)
        self.assertEqual(first.data['capture_id'], str(capture_id))
        replay = self.client.post(self.url + 'complete/', body)
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertEqual(replay.data['detail'], 'Already completed.')
        self.assertEqual(replay.data['capture_id'], str(capture_id))
        retry = self.upload(tab)
        self.assertEqual(retry.status_code, 200, retry.data)
        self.assertEqual(retry.data['id'], capture_id)
        self.command.refresh_from_db()
        self.assertEqual(self.command.status, 'completed')
        self.assertEqual(CaptureCommand.objects.filter(session=self.session).count(), 1)
        self.assertEqual(Capture.objects.filter(session=self.session).count(), 1)
        self.assertEqual(self.command.capture_record.pk, capture_id)
        self.assertEqual(ProcessingTask.objects.filter(
            task_type='ocr_capture', session=self.session, capture_id=capture_id,
        ).count(), expected_tasks)

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=False)
    def test_first_completion_and_replay_without_ocr(self):
        self.assertEqual(self.client.post(self.url + 'claim/', {'tab_id': 'a'}).status_code, 200)
        self.finish_lifecycle('a', 0)

    @override_settings(OCR_UPLOAD_TRIGGER_ENABLED=True)
    def test_competing_claims_then_single_capture_and_task(self):
        rendezvous = Barrier(2, timeout=10)

        def claim(tab):
            client = APIClient()
            client.force_authenticate(self.teacher)

            def synchronize_lock(execute, sql, params, many, context):
                if 'FOR UPDATE' in sql and CaptureCommand._meta.db_table in sql:
                    rendezvous.wait()
                return execute(sql, params, many, context)

            try:
                with connection.execute_wrapper(synchronize_lock):
                    response = client.post(self.url + 'claim/', {'tab_id': tab})
                return tab, response.status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(claim, tab) for tab in ('a', 'b')]
            outcomes = dict(future.result(timeout=20) for future in futures)
        self.assertCountEqual(outcomes.values(), [200, 409])
        winner = next(tab for tab, code in outcomes.items() if code == 200)
        self.command.refresh_from_db()
        self.assertEqual(self.command.claimed_by, winner)
        self.finish_lifecycle(winner, 1)

    def test_reclaim_rejects_stale_tab_and_invalid_associations(self):
        self.assertEqual(self.client.post(self.url + 'claim/', {'tab_id': 'a'}).status_code, 200)
        CaptureCommand.objects.filter(pk=self.command.pk).update(claim_expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.post(self.url + 'claim/', {'tab_id': 'b'}).status_code, 200)
        self.assertEqual(self.upload('a').status_code, 403)
        uploaded = self.upload('b')
        self.assertEqual(uploaded.status_code, 201)
        capture_id = uploaded.data['id']
        other_session = LessonSession.objects.create(
            owner=self.teacher, course=self.session.course, date=self.session.date, title='Other',
        )
        wrong_session = Capture.objects.create(session=other_session)
        other_command = CaptureCommand.objects.create(session=self.session)
        wrong_link = Capture.objects.create(session=self.session, capture_command=other_command)
        unlinked = Capture.objects.create(session=self.session)
        for tab, pk, expected in [('a', capture_id, 403), ('b', wrong_session.pk, 400),
                                  ('b', wrong_link.pk, 400), ('b', unlinked.pk, 400)]:
            with self.subTest(tab=tab, capture=pk):
                response = self.client.post(self.url + 'complete/', {'tab_id': tab, 'capture_id': pk})
                self.assertEqual(response.status_code, expected)
                self.command.refresh_from_db()
                self.assertEqual(self.command.status, 'processing')
                self.assertEqual(self.command.capture_record.pk, capture_id)
