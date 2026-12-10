import os
from io import BytesIO
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import override_settings
from google.genai.errors import APIError
from reportlab.pdfgen.canvas import Canvas
from rest_framework.test import APITestCase

from apps.core.models import Course, LessonSession, PdfDocument, StudentProfile, TeacherProfile
from .service import MODEL


class StudyAssistantTests(APITestCase):
    url = '/api/assistant/ask/'

    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        media = override_settings(MEDIA_ROOT=directory.name)
        media.enable()
        cls.addClassCleanup(media.disable)
        super().setUpClass()

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.teacher = users.create_user('professor')
        TeacherProfile.objects.create(user=cls.teacher, approval_status='approved')
        cls.student = users.create_user('student')
        cls.admin = users.create_superuser('admin')
        cls.ordinary = users.create_user('ordinary')
        cls.unassigned = users.create_user('unassigned')
        StudentProfile.objects.create(user=cls.unassigned, student_id='U')
        buffer = BytesIO()
        document = Canvas(buffer)
        document.drawString(30, 500, 'An orbit is a curved path.')
        document.save()
        cls.pdf_bytes = buffer.getvalue()
        for code in ('PHY', 'CHEM'):
            course = Course.objects.create(code=code, name=code, section='A', year_level='1')
            session = LessonSession.objects.create(course=course, owner=cls.teacher, title='Lesson',
                                                   date='2026-12-10')
            pdf = PdfDocument.objects.create(session=session, file=ContentFile(cls.pdf_bytes, name='lesson.pdf'))
            if code == 'PHY':
                cls.own = pdf
                StudentProfile.objects.create(user=cls.student, student_id='S', course=course)
            else:
                cls.other = pdf

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        key = patch.dict(os.environ, GEMINI_API_KEY='mock-only')
        key.start()
        self.addCleanup(key.stop)
        sdk = patch('google.genai.Client')
        self.sdk = sdk.start()
        self.addCleanup(sdk.stop)
        self.generate = self.sdk.return_value.__enter__.return_value.models.generate_content
        self.generate.return_value.text = 'An orbit is a curved path.'
        self.client.force_authenticate(self.student)

    def ask(self, **fields):
        return self.client.post(self.url, {'pdf_id': self.own.pk, 'question': 'Explain an orbit.', **fields},
                                format='json')

    def test_document_question_and_protected_source(self):
        response = self.ask(file_path='ignored', contents='ignored', course_id=self.other.session.course_id)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data['answer'], 'An orbit is a curved path.')
        source = response.data['source']
        self.assertEqual((source['id'], source['session_title'], source['course_name']),
                         (self.own.pk, 'Lesson', 'PHY'))
        self.assertEqual(source['download_url'], f'http://testserver/api/pdfs/{self.own.pk}/download/')
        args = self.generate.call_args.kwargs
        self.assertEqual(args['model'], MODEL)
        part, question = args['contents']
        self.assertEqual((part.inline_data.mime_type, part.inline_data.data), ('application/pdf', self.pdf_bytes))
        self.assertEqual(question, 'Explain an orbit.')
        self.assertEqual(args['config'].max_output_tokens, settings.ASSISTANT_OUTPUT_TOKENS)
        options = self.sdk.call_args.kwargs['http_options']
        self.assertEqual((options.timeout, options.retry_options.attempts), (settings.ASSISTANT_TIMEOUT_MS, 1))

    def test_unavailable_documents_indistinguishable_before_file_or_provider(self):
        with patch.object(self.own.file.storage, 'open') as file_open:
            missing = self.ask(pdf_id=max(self.own.pk, self.other.pk) + 1)
            foreign = self.ask(pdf_id=self.other.pk)
            self.client.force_authenticate(self.unassigned)
            unassigned = self.ask()
            for result in (missing, foreign, unassigned):
                self.assertEqual(result.status_code, 404)
                self.assertEqual(result.json(), missing.json())
            file_open.assert_not_called()
            self.sdk.assert_not_called()

    def test_roles_denied_before_file_or_provider(self):
        with patch.object(self.own.file.storage, 'open') as file_open:
            for user in (None, self.teacher, self.admin, self.ordinary):
                with self.subTest(user=user):
                    self.client.force_authenticate(user)
                    self.assertEqual(self.ask().status_code, 403)
            file_open.assert_not_called()
            self.sdk.assert_not_called()

    def test_blank_and_long_questions(self):
        with patch.object(self.own.file.storage, 'open') as file_open:
            for question in ('   ', 'x' * (settings.ASSISTANT_QUESTION_CHARS + 1)):
                self.assertEqual(self.ask(question=question).status_code, 400)
            file_open.assert_not_called()
            self.sdk.assert_not_called()

    def test_missing_file(self):
        PdfDocument.objects.filter(pk=self.own.pk).update(file='pdfs/missing.pdf')
        self.assertEqual(self.ask().status_code, 503)
        self.sdk.assert_not_called()

    def test_invalid_file(self):
        self.own.file.save('broken.pdf', ContentFile(b'%PDF-1.4 truncated'))
        self.assertEqual(self.ask().status_code, 422)
        self.sdk.assert_not_called()

    @override_settings(ASSISTANT_PDF_BYTES=128)
    def test_oversize_file(self):
        self.assertEqual(self.ask().status_code, 413)
        self.sdk.assert_not_called()

    @override_settings(ASSISTANT_REQUESTS_PER_MINUTE=10)
    def test_provider_errors_are_sanitized(self):
        for error, status in [(TimeoutError('private'), 504), (RuntimeError('private'), 502),
                              (APIError(429, {'message': 'private'}), 503),
                              (APIError(400, {'message': 'private'}), 422)]:
            with self.subTest(status=status):
                self.generate.side_effect = error
                response = self.ask()
                self.assertEqual(response.status_code, status)
                self.assertNotIn('private', str(response.json()))

    @override_settings(ASSISTANT_REQUESTS_PER_MINUTE=1)
    def test_throttled_before_file_or_provider(self):
        self.assertEqual(self.ask().status_code, 200)
        with patch.object(self.own.file.storage, 'open') as file_open:
            self.assertEqual(self.ask().status_code, 429)
            file_open.assert_not_called()
        self.generate.assert_called_once()

    def test_pdf_list_and_download_share_access_policy(self):
        listing = self.client.get('/api/pdfs/').json()
        self.assertEqual([p['id'] for p in listing['results']], [self.own.pk])
        allowed = self.client.get(f'/api/pdfs/{self.own.pk}/download/')
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(b''.join(allowed.streaming_content), self.pdf_bytes)
        self.assertEqual(self.client.get(f'/api/pdfs/{self.other.pk}/download/').status_code, 404)
        self.sdk.assert_not_called()
