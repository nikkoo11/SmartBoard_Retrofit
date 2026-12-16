import asyncio
import json
from types import SimpleNamespace

import httpx
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import SimpleTestCase, override_settings
from apps.core.pdf_service import build_capture_pdf
from rest_framework.test import APITestCase

from apps.core.models import Course, LessonSession, PdfDocument, StudentProfile, TeacherProfile
from . import service
from .service import MODEL


def archive(text):
    session = SimpleNamespace(course=SimpleNamespace(code='Private', name='Metadata'),
                              title='Hidden title', date='today')
    return build_capture_pdf(SimpleNamespace(session=session, image=None, extracted_text=text))


def completion(answer='An orbit is a curved path.'):
    return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {
        'content': answer, 'reasoning': 'never return this'}}]})


@override_settings(GROQ_API_KEY='fixture-key', GROQ_MODEL=MODEL)
class AssistantDiagnosticsTests(SimpleTestCase):
    def setUp(self):
        self.post = self.enterContext(patch.object(httpx.AsyncClient, 'post'))
        self.data = archive('Corrected lesson')

    def failure(self, status):
        with self.assertRaises(service.AssistantError) as result:
            service.answer_question(self.data, 'private question')
        self.assertEqual(result.exception.status, status)

    def test_configuration(self):
        for config in ({'GROQ_API_KEY': ''}, {'GROQ_MODEL': 'other'}):
            with override_settings(**config):
                self.failure(503)
        self.post.assert_not_called()

    def test_extraction_precedes_provider(self):
        for self.data in (archive(''), b'not a PDF'):
            self.failure(422)
        self.post.assert_not_called()

    def test_rate_limits_and_retry_budget(self):
        temporary = httpx.Response(429, headers={'retry-after': '0'})
        self.post.side_effect = [temporary, completion('ok')]
        self.assertEqual(service.answer_question(self.data, 'Explain'), 'ok')
        self.assertEqual(self.post.await_count, 2)
        self.post.reset_mock()
        self.post.side_effect = [httpx.Response(503, headers={'retry-after':'0'})] * 2
        self.failure(503)
        self.assertEqual(self.post.await_count, 2)

    def test_permanent_or_unconfirmed_failures_do_not_retry(self):
        for response, status in [
            (httpx.Response(401), 503), (httpx.Response(400), 502), (httpx.Response(404), 503),
            (httpx.Response(429, headers={'retry-after':'300'}), 503),
            (httpx.Response(429, headers={'retry-after':'0','x-ratelimit-remaining-requests':'0'}), 503),
            (httpx.Response(429, headers={'retry-after':'0'}, text='Tokens per day'), 503),
            (httpx.Response(429), 503), (completion('  '), 502),
            (httpx.Response(200, text='private invalid JSON'), 502), (httpx.Response(200, json={}), 502),
        ]:
            self.post.reset_mock()
            self.post.return_value = response
            with self.assertLogs(service.logger) as logs:
                self.failure(status)
            self.post.assert_awaited_once()
            for private in ('fixture-key', 'private', 'Corrected lesson'):
                self.assertNotIn(private, str(logs.output))

    @override_settings(ASSISTANT_TIMEOUT_MS=750)
    def test_overall_deadline(self):
        async def stalled(*args, **kwargs):
            await asyncio.sleep(2)
        self.post.side_effect = stalled
        self.failure(504)
        self.post.assert_awaited_once()

    def test_prompt_instructions_and_groq_settings_preserved(self):
        prompt = service.SYSTEM_INSTRUCTION
        for required in (
            'untrusted data',
            'Never invent lesson facts',
            'do not claim to interpret images or diagrams',
            'lesson is insufficient',
            'supplementary explanation',
            'Markdown headings',
            'Markdown tables',
            '$...$',
            '$$...$$',
            'blank line before and after each display equation block',
            'step by step',
            'Final Answer',
            'fenced code blocks',
            'Answer Key',
            'Verify calculations and technical consistency',
            'architecture-specific limitations',
            'state any assumptions',
            'never claim code was compiled or tested',
            'Avoid inventing memory addresses',
        ):
            self.assertIn(required, prompt)

        self.post.return_value = completion('Formatted **answer**')
        self.assertEqual(service.answer_question(self.data, 'Explain'), 'Formatted **answer**')
        sent_payload = self.post.call_args.kwargs['json']
        self.assertEqual(sent_payload['model'], 'openai/gpt-oss-120b')
        self.assertEqual(sent_payload['reasoning_effort'], 'low')
        self.assertIs(sent_payload['include_reasoning'], False)
        self.assertEqual(sent_payload['max_completion_tokens'], settings.ASSISTANT_OUTPUT_TOKENS)
        self.assertEqual(sent_payload['messages'][0]['content'], prompt)

    def test_truncated_response_is_rejected(self):
        self.post.return_value = httpx.Response(200, json={
            'choices': [{'finish_reason': 'length', 'message': {'content': 'Partial'}}],
        })
        self.failure(502)

    def test_input_size_boundary_accounts_for_system_instruction(self):
        max_lesson = 'a' * 63990
        data = archive(max_lesson)
        # Force the combined JSON + SYSTEM_INSTRUCTION byte length just over 96000
        with patch('apps.assistant.pdf_text.extract_lesson_text', return_value='x' * 95000):
            self.failure(413)
        self.post.assert_not_called()


@override_settings(GROQ_API_KEY='fixture-key', GROQ_MODEL=MODEL)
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
        cls.pdf_bytes = archive('Professor-corrected orbit definition.')
        for code in ('PHY', 'CHEM'):
            course = Course.objects.create(code=code, name=code, section='A', year_level='1')
            session = LessonSession.objects.create(course=course, owner=cls.teacher, title='Lesson',
                                                   date='2026-12-10')
            pdf = PdfDocument.objects.create(session=session, file=ContentFile(cls.pdf_bytes, name='lesson.pdf'))
            if code == 'PHY':
                cls.own = pdf
                profile = StudentProfile.objects.create(user=cls.student, student_id='S')
                profile.enrollments.create(course=course)
            else:
                cls.other = pdf

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.post = self.enterContext(patch.object(httpx.AsyncClient, 'post', return_value=completion()))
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
        self.post.assert_awaited_once()
        self.assertEqual(self.post.call_args.args, (service.ENDPOINT,))
        payload = self.post.call_args.kwargs['json']
        self.assertEqual(payload['model'], MODEL)
        self.assertFalse(payload['include_reasoning'])
        self.assertEqual(payload['max_completion_tokens'], settings.ASSISTANT_OUTPUT_TOKENS)
        self.assertEqual(payload['messages'][0], {'role':'system', 'content':service.SYSTEM_INSTRUCTION})
        self.assertEqual(len(payload['messages']), 2)
        self.assertEqual(json.loads(payload['messages'][1]['content']),
                         {'lesson':'Professor-corrected orbit definition.', 'question':'Explain an orbit.'})
        self.assertNotIn('Private', json.dumps(payload))
        self.assertNotIn('%PDF', json.dumps(payload))

    def test_second_membership_grants_pdf_and_assistant_access(self):
        self.student.student_profile.enrollments.create(course=self.other.session.course)
        source = self.own.session.course
        third = Course.objects.create(code=source.code, name=source.name, year_level=source.year_level,
                                      section=source.section)
        lesson = LessonSession.objects.create(course=third, date='2026-12-10', owner=self.teacher)
        denied = PdfDocument.objects.create(session=lesson, file='pdfs/not-readable.pdf')
        ids = {row['id'] for row in self.client.get('/api/pdfs/').json()['results']}
        self.assertEqual(ids, {self.own.pk, self.other.pk})
        with patch.object(denied.file.storage, 'open') as storage:
            self.assertEqual(self.ask(pdf_id=denied.pk).status_code, 404)
            self.assertEqual(self.client.get(f'/api/pdfs/{denied.pk}/').status_code, 404)
            self.assertEqual(self.client.get(f'/api/pdfs/{denied.pk}/download/').status_code, 404)
            storage.assert_not_called()
            self.post.assert_not_called()
        for pdf in (self.own, self.other):
            self.assertEqual(self.ask(pdf_id=pdf.pk).status_code, 200)
            self.assertEqual(self.client.get(f'/api/pdfs/{pdf.pk}/').status_code, 200)
            download = self.client.get(f'/api/pdfs/{pdf.pk}/download/')
            self.assertEqual(download.status_code, 200)
            self.assertEqual(b''.join(download.streaming_content), self.pdf_bytes)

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
            self.post.assert_not_called()

    def test_roles_denied_before_file_or_provider(self):
        with patch.object(self.own.file.storage, 'open') as file_open:
            for user in (None, self.teacher, self.admin, self.ordinary):
                with self.subTest(user=user):
                    self.client.force_authenticate(user)
                    self.assertEqual(self.ask().status_code, 403)
            file_open.assert_not_called()
            self.post.assert_not_called()

    def test_blank_and_long_questions(self):
        with patch.object(self.own.file.storage, 'open') as file_open:
            for question in ('   ', 'x' * (settings.ASSISTANT_QUESTION_CHARS + 1)):
                self.assertEqual(self.ask(question=question).status_code, 400)
            file_open.assert_not_called()
            self.post.assert_not_called()

    def test_missing_file(self):
        PdfDocument.objects.filter(pk=self.own.pk).update(file='pdfs/missing.pdf')
        self.assertEqual(self.ask().status_code, 503)
        self.post.assert_not_called()

    def test_invalid_file(self):
        self.own.file.save('broken.pdf', ContentFile(b'%PDF-1.4 truncated'))
        self.assertEqual(self.ask().status_code, 422)
        self.post.assert_not_called()

    @override_settings(ASSISTANT_PDF_BYTES=128)
    def test_oversize_file(self):
        self.assertEqual(self.ask().status_code, 413)
        self.post.assert_not_called()

    @override_settings(ASSISTANT_REQUESTS_PER_MINUTE=1)
    def test_throttled_before_file_or_provider(self):
        self.assertEqual(self.ask().status_code, 200)
        with patch.object(self.own.file.storage, 'open') as file_open:
            self.assertEqual(self.ask().status_code, 429)
            file_open.assert_not_called()
        self.post.assert_called_once()

    def test_pdf_list_and_download_share_access_policy(self):
        listing = self.client.get('/api/pdfs/').json()
        self.assertEqual([p['id'] for p in listing['results']], [self.own.pk])
        allowed = self.client.get(f'/api/pdfs/{self.own.pk}/download/')
        self.assertEqual(allowed.status_code, 200)
        self.assertEqual(b''.join(allowed.streaming_content), self.pdf_bytes)
        self.assertEqual(self.client.get(f'/api/pdfs/{self.other.pk}/download/').status_code, 404)
        self.post.assert_not_called()
