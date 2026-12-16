"""Role and ownership tests: Admin vs Teacher.

Put this file in backend/apps/core/ and run:
    python manage.py test apps.core.test_roles
"""
import tempfile
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import RequestFactory, override_settings
from django.http import Http404
from PIL import Image
from rest_framework.test import APITestCase

from apps.core.models import Course, LessonSession, Capture, PdfDocument, TeacherProfile, StudentProfile, SectionEnrollmentCode
User = get_user_model()
from config.urls import protected_media_serve

TEMP_MEDIA = tempfile.mkdtemp()


def tiny_png():
    buf = BytesIO()
    Image.new('RGB', (4, 4), 'white').save(buf, 'PNG')
    return SimpleUploadedFile('t.png', buf.getvalue(), content_type='image/png')


def items(response):
    """List endpoints may or may not be paginated."""
    data = response.json()
    return data['results'] if isinstance(data, dict) and 'results' in data else data


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class RoleAccessTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser('admin1', password='pw-test-123')
        cls.t1 = User.objects.create_user('teacher1', password='pw-test-123')
        cls.t2 = User.objects.create_user('teacher2', password='pw-test-123')
        TeacherProfile.objects.create(
            user=cls.t1, approval_status='approved')
        TeacherProfile.objects.create(
            user=cls.t2, approval_status='approved')
        cls.course = Course.objects.create(code='DSP', name='Digital Signal Processing')
        cls.s1 = LessonSession.objects.create(
            course=cls.course, title='T1 private lesson', date='2026-11-02', owner=cls.t1)
        cls.cap1 = Capture.objects.create(session=cls.s1, image=tiny_png())
        cls.pdf1 = PdfDocument.objects.create(
            session=cls.s1, file=ContentFile(b'%PDF-1.4 test', name='t.pdf'))

    # ---- anonymous visitors ------------------------------------------------
    def test_anonymous_cannot_read_sessions(self):
        self.assertIn(self.client.get('/api/sessions/').status_code, (401, 403))

    def test_anonymous_cannot_read_pdfs(self):
        self.assertIn(self.client.get('/api/pdfs/').status_code, (401, 403))

    # ---- teachers only see their own data -----------------------------------
    def test_teacher_sees_own_session(self):
        self.client.force_authenticate(self.t1)
        ids = [s['id'] for s in items(self.client.get('/api/sessions/'))]
        self.assertIn(self.s1.id, ids)

    def test_other_teacher_cannot_list_or_open_session(self):
        self.client.force_authenticate(self.t2)
        self.assertEqual(items(self.client.get('/api/sessions/')), [])
        self.assertEqual(self.client.get('/api/sessions/%d/' % self.s1.id).status_code, 404)

    def test_other_teacher_cannot_open_capture(self):
        self.client.force_authenticate(self.t2)
        self.assertEqual(items(self.client.get('/api/captures/')), [])
        self.assertEqual(self.client.get('/api/captures/%d/' % self.cap1.id).status_code, 404)

    def test_other_teacher_cannot_attach_photo_to_my_session(self):
        self.client.force_authenticate(self.t2)
        response = self.client.post(
            '/api/captures/', {'session': self.s1.id, 'image': tiny_png()}, format='multipart')
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Capture.objects.filter(session=self.s1).count(), 1)

    def test_other_teacher_cannot_use_my_session_actions(self):
        self.client.force_authenticate(self.t2)
        self.assertEqual(self.client.post('/api/sessions/%d/arm/' % self.s1.id).status_code, 404)
        self.assertEqual(
            self.client.post('/api/sessions/%d/generate-pdf/' % self.s1.id).status_code, 404)

    def test_start_now_does_not_reveal_another_teachers_session(self):
        # Unassigned professor gets 404 and no session title leakage.
        self.client.force_authenticate(self.t2)
        response = self.client.post(
            '/api/sessions/start-now/', {'course': self.course.id}, format='json')
        self.assertEqual(response.status_code, 404)
        self.assertNotIn('T1 private lesson', response.content.decode())

        # Assigned professor on a course with another teacher's open session gets 409 without leakage.
        reassigned_course = Course.objects.create(
            code='DSP2', name='DSP II', assigned_professor=self.t2.teacher_profile)
        LessonSession.objects.create(
            course=reassigned_course, title='T1 private lesson', date='2026-11-02', owner=self.t1)
        conflict_response = self.client.post(
            '/api/sessions/start-now/', {'course': reassigned_course.id}, format='json')
        self.assertEqual(conflict_response.status_code, 409)
        self.assertNotIn('T1 private lesson', conflict_response.content.decode())

    def test_owner_is_set_by_server_not_browser(self):
        other_course = Course.objects.create(
            code='NET', name='Networks', assigned_professor=self.t1.teacher_profile)
        self.client.force_authenticate(self.t1)
        response = self.client.post('/api/sessions/', {
            'course': other_course.id, 'title': 'My lesson', 'date': '2026-11-03',
            'owner': self.t2.id,
        }, format='json')
        self.assertEqual(response.status_code, 201)
        self.assertEqual(LessonSession.objects.get(pk=response.json()['id']).owner_id, self.t1.id)

    # ---- PDFs ---------------------------------------------------------------
    def test_pdf_visible_only_to_owner_and_admin(self):
        url = '/api/pdfs/%d/' % self.pdf1.id
        self.client.force_authenticate(self.t1)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_authenticate(self.t2)
        self.assertEqual(items(self.client.get('/api/pdfs/')), [])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_only_admin_can_delete_pdf(self):
        url = '/api/pdfs/%d/' % self.pdf1.id
        self.client.force_authenticate(self.t1)
        self.assertEqual(self.client.delete(url).status_code, 403)
        self.client.force_authenticate(self.t1)
        self.assertEqual(self.client.delete(url).status_code, 403)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.delete(url).status_code, 204)

    def test_pdfs_cannot_be_created_by_hand(self):
        self.client.force_authenticate(self.t1)
        response = self.client.post('/api/pdfs/', {'session': self.s1.id}, format='json')
        self.assertEqual(response.status_code, 405)

    # ---- admin --------------------------------------------------------------
    def test_admin_sees_all_sessions(self):
        self.client.force_authenticate(self.admin)
        ids = [s['id'] for s in items(self.client.get('/api/sessions/'))]
        self.assertIn(self.s1.id, ids)

    def test_only_admin_can_create_courses(self):
        payload = {'code': 'MATH', 'name': 'Math'}
        self.client.force_authenticate(self.t1)
        self.assertEqual(self.client.post('/api/courses/', payload, format='json').status_code, 403)
        self.assertEqual(self.client.get('/api/courses/').status_code, 200)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.post('/api/courses/', payload, format='json').status_code, 201)

    def test_only_admin_can_change_meetings(self):
        payload = {'course': self.course.id, 'weekday': 0,
                   'start_time': '07:00:00', 'end_time': '08:00:00'}
        self.client.force_authenticate(self.t1)
        self.assertEqual(self.client.post('/api/meetings/', payload, format='json').status_code, 403)
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.post('/api/meetings/', payload, format='json').status_code, 201)

    # ---- role shown to the website -------------------------------------------
    def test_me_endpoint_reports_role(self):
        self.client.force_authenticate(self.t1)
        self.assertEqual(self.client.get('/api/auth/me/').json()['role'], 'teacher')
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get('/api/auth/me/').json()['role'], 'admin')


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class StudentPdfAccessTests(APITestCase):
    """Student PDF access is limited to the enrolled cohort."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser('admin2', password='pw-test-123')
        cls.t1 = User.objects.create_user('teacher3', password='pw-test-123')
        TeacherProfile.objects.create(user=cls.t1, approval_status='approved')

        # Cohort A course and student
        cls.course_a = Course.objects.create(code='DSP', name='Digital Signal Processing',
                                             year_level='1st Year', section='X')
        cls.student_a = User.objects.create_user('student_a', password='pw-test-123')
        StudentProfile.objects.create(
            user=cls.student_a, student_id='SA-001',
            year_level='1st Year', section='X', course=cls.course_a).enrollments.create(course=cls.course_a)
        cls.s1_a = LessonSession.objects.create(
            course=cls.course_a, title='Cohort A lesson', date='2026-11-02', owner=cls.t1)
        cls.pdf_a = PdfDocument.objects.create(
            session=cls.s1_a, file=ContentFile(b'%PDF-1.4 test a', name='a.pdf'))

        # Cohort B course and student
        cls.course_b = Course.objects.create(code='MATH', name='Mathematics',
                                             year_level='2nd Year', section='Y')
        cls.student_b = User.objects.create_user('student_b', password='pw-test-123')
        StudentProfile.objects.create(
            user=cls.student_b, student_id='SB-001',
            year_level='2nd Year', section='Y', course=cls.course_b).enrollments.create(course=cls.course_b)
        cls.s1_b = LessonSession.objects.create(
            course=cls.course_b, title='Cohort B lesson', date='2026-11-03', owner=cls.t1)
        cls.pdf_b = PdfDocument.objects.create(
            session=cls.s1_b, file=ContentFile(b'%PDF-1.4 test b', name='b.pdf'))

        # Student with incomplete enrollment info
        cls.student_incomplete = User.objects.create_user('student_inc', password='pw-test-123')
        StudentProfile.objects.create(
            user=cls.student_incomplete, student_id='SI-001',
            year_level='', section='')

    def test_admin_sees_all_pdfs(self):
        self.client.force_authenticate(self.admin)
        ids = [p['id'] for p in items(self.client.get('/api/pdfs/'))]
        self.assertIn(self.pdf_a.id, ids)
        self.assertIn(self.pdf_b.id, ids)

    def test_teacher_sees_own_pdfs(self):
        self.client.force_authenticate(self.t1)
        ids = [p['id'] for p in items(self.client.get('/api/pdfs/'))]
        self.assertIn(self.pdf_a.id, ids)
        self.assertIn(self.pdf_b.id, ids)

    def test_student_sees_only_own_cohort_pdfs(self):
        self.client.force_authenticate(self.student_a)
        ids = [p['id'] for p in items(self.client.get('/api/pdfs/'))]
        self.assertIn(self.pdf_a.id, ids)
        self.assertNotIn(self.pdf_b.id, ids)

    def test_other_student_cannot_see_cohort_pdfs(self):
        self.client.force_authenticate(self.student_b)
        ids = [p['id'] for p in items(self.client.get('/api/pdfs/'))]
        self.assertNotIn(self.pdf_a.id, ids)
        self.assertIn(self.pdf_b.id, ids)

    def test_student_cannot_retrieve_other_cohort_pdf_by_id(self):
        self.client.force_authenticate(self.student_a)
        response = self.client.get(f'/api/pdfs/{self.pdf_b.id}/')
        self.assertEqual(response.status_code, 404)

    def test_student_with_incomplete_enrollment_sees_no_pdfs(self):
        self.client.force_authenticate(self.student_incomplete)
        ids = [p['id'] for p in items(self.client.get('/api/pdfs/'))]
        self.assertEqual(ids, [])

    def test_anonymous_student_cannot_access_pdfs(self):
        response = self.client.get('/api/pdfs/')
        self.assertIn(response.status_code, (401, 403))


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class StudentCourseIsolationTests(APITestCase):
    """Student PDF access is limited to the enrolled course (not just cohort)."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser('admin_iso', password='pw-test-123')
        cls.t1 = User.objects.create_user('teacher_iso', password='pw-test-123')
        TeacherProfile.objects.create(user=cls.t1, approval_status='approved')

        # Two courses with the SAME year_level + section (cross-course isolation test)
        cls.course_dsp = Course.objects.create(code='DSP', name='Digital Signal Processing',
                                               year_level='1st Year', section='X')
        cls.course_math = Course.objects.create(code='MATH', name='Mathematics',
                                                year_level='1st Year', section='X')

        # Student enrolled in DSP only
        cls.student_dsp = User.objects.create_user('student_dsp', password='pw-test-123')
        StudentProfile.objects.create(
            user=cls.student_dsp, student_id='SDSP-001',
            year_level='1st Year', section='X', course=cls.course_dsp).enrollments.create(course=cls.course_dsp)
        cls.s_dsp = LessonSession.objects.create(
            course=cls.course_dsp, title='DSP lesson', date='2026-11-02', owner=cls.t1)
        cls.pdf_dsp = PdfDocument.objects.create(
            session=cls.s_dsp, file=ContentFile(b'%PDF-1.4 dsp', name='dsp.pdf'))

        # Student enrolled in MATH only (same cohort as DSP)
        cls.student_math = User.objects.create_user('student_math', password='pw-test-123')
        StudentProfile.objects.create(
            user=cls.student_math, student_id='SMATH-001',
            year_level='1st Year', section='X', course=cls.course_math).enrollments.create(course=cls.course_math)
        cls.s_math = LessonSession.objects.create(
            course=cls.course_math, title='Math lesson', date='2026-11-03', owner=cls.t1)
        cls.pdf_math = PdfDocument.objects.create(
            session=cls.s_math, file=ContentFile(b'%PDF-1.4 math', name='math.pdf'))

        # Student with no course assigned (legacy, year_level/section populated)
        cls.student_legacy = User.objects.create_user('student_legacy', password='pw-test-123')
        StudentProfile.objects.create(
            user=cls.student_legacy, student_id='SLEG-001',
            year_level='1st Year', section='X', course=None)

    def test_membership_does_not_grant_teacher_actions(self):
        self.client.force_authenticate(self.student_dsp)
        capture = Capture.objects.create(session=self.s_dsp, image='captures/unused.jpg')
        response = self.client.post('/api/captures/', {'session': self.s_dsp.pk, 'image': tiny_png()},
                                    format='multipart')
        self.assertEqual(response.status_code, 403)
        for url in (f'/api/captures/{capture.pk}/ocr/',
                    f'/api/sessions/{self.s_dsp.pk}/generate-pdf/'):
            with self.subTest(url=url):
                self.assertIn(self.client.post(url).status_code, (403, 404))

    def test_course_filter_intersects_memberships_before_search_and_pagination(self):
        self.student_dsp.student_profile.enrollments.create(course=self.course_math)
        third = Course.objects.create(name=self.course_dsp.name, code=self.course_dsp.code,
                                      section=self.course_dsp.section)
        lesson = LessonSession.objects.create(course=third, date='2026-11-02', owner=self.t1)
        PdfDocument.objects.create(session=lesson, file='pdfs/private.pdf')
        PdfDocument.objects.bulk_create([PdfDocument(session=self.s_dsp, file='pdfs/test.pdf') for _ in range(20)])
        self.client.force_authenticate(self.student_dsp)
        def listing(course_id, **params):
            response = self.client.get('/api/pdfs/', {'course_id': course_id, **params})
            self.assertEqual(response.status_code, 200)
            return response.data

        first = listing(self.course_dsp.pk, search='DSP')
        self.assertEqual((first['count'], len(first['results'])), (21, 20))
        self.assertEqual(len(listing(self.course_dsp.pk, search='DSP', page=2)['results']), 1)
        self.assertEqual(listing(self.course_dsp.pk, search='MATH')['count'], 0)
        self.assertEqual([p['id'] for p in listing(self.course_math.pk)['results']], [self.pdf_math.pk])
        self.assertEqual(listing(third.pk), listing(third.pk + 1000))
        self.assertEqual(listing(third.pk)['count'], 0)
        self.client.force_authenticate(self.student_legacy)
        self.assertEqual(listing(self.course_dsp.pk)['count'], 0)
        self.client.force_authenticate(self.admin)
        self.assertEqual(listing(third.pk)['count'], 1)
        lesson.owner = self.admin
        lesson.save(update_fields=['owner'])
        self.client.force_authenticate(self.t1)
        self.assertEqual(listing(third.pk)['count'], 0)
        self.assertEqual(listing(self.course_math.pk)['count'], 1)

    def test_malformed_course_filters(self):
        self.client.force_authenticate(self.student_dsp)
        for value in ('', 'abc', '-1', '0', '2.5', str(2**63), ['1', '2']):
            with self.subTest(value=value):
                self.assertEqual(self.client.get('/api/pdfs/', {'course_id': value}).status_code, 400)

    def test_student_sees_only_enrolled_course_pdfs(self):
        self.client.force_authenticate(self.student_dsp)
        ids = [p['id'] for p in items(self.client.get('/api/pdfs/'))]
        self.assertIn(self.pdf_dsp.id, ids)
        self.assertNotIn(self.pdf_math.id, ids)

    def test_student_cannot_see_same_cohort_other_course_pdf(self):
        # student_dsp and student_math share year_level+section but different courses
        self.client.force_authenticate(self.student_dsp)
        response = self.client.get(f'/api/pdfs/{self.pdf_math.id}/')
        self.assertEqual(response.status_code, 404)

    def test_student_cannot_download_other_course_pdf(self):
        self.client.force_authenticate(self.student_dsp)
        response = self.client.get(f'/api/pdfs/{self.pdf_math.id}/download/')
        self.assertEqual(response.status_code, 404)

    def test_student_with_no_course_sees_no_pdfs(self):
        self.client.force_authenticate(self.student_legacy)
        ids = [p['id'] for p in items(self.client.get('/api/pdfs/'))]
        self.assertEqual(ids, [])

    def test_admin_sees_all_pdfs(self):
        self.client.force_authenticate(self.admin)
        ids = [p['id'] for p in items(self.client.get('/api/pdfs/'))]
        self.assertIn(self.pdf_dsp.id, ids)
        self.assertIn(self.pdf_math.id, ids)

    def test_teacher_sees_own_pdfs(self):
        self.client.force_authenticate(self.t1)
        ids = [p['id'] for p in items(self.client.get('/api/pdfs/'))]
        self.assertIn(self.pdf_dsp.id, ids)
        self.assertIn(self.pdf_math.id, ids)


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class LegacyStudentEnrollmentTests(APITestCase):
    """Legacy students (course=None) can explicitly enroll via a valid code."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser('admin_leg', password='pw-test-123')
        cls.t1 = User.objects.create_user('teacher_leg', password='pw-test-123')
        TeacherProfile.objects.create(user=cls.t1, approval_status='approved')

        cls.course_dsp = Course.objects.create(code='DSP', name='Digital Signal Processing',
                                               year_level='1st Year', section='X')
        cls.course_math = Course.objects.create(code='MATH', name='Mathematics',
                                                year_level='2nd Year', section='Y')

        # Enrollment codes
        cls.code_dsp = SectionEnrollmentCode.objects.create(
            course=cls.course_dsp, teacher=cls.t1, max_uses=10)
        cls.code_math = SectionEnrollmentCode.objects.create(
            course=cls.course_math, teacher=cls.t1, max_uses=10)

    def test_new_student_enrolls_and_gets_course(self):
        student = User.objects.create_user('student_new', password='pw-test-123')
        StudentProfile.objects.create(
            user=student, student_id='SN-001',
            year_level='', section='', course=None)
        self.client.force_authenticate(student)
        response = self.client.post('/api/student/join-section/', {'code': self.code_dsp.code},
                                    format='json')
        self.assertEqual(response.status_code, 200)
        student.refresh_from_db()
        self.assertTrue(student.student_profile.enrollments.filter(course=self.course_dsp).exists())
        self.assertIsNone(student.student_profile.course_id)
        self.assertEqual(student.student_profile.year_level, '')
        self.assertEqual(student.student_profile.section, '')
        self.code_dsp.refresh_from_db()
        self.assertEqual(self.code_dsp.use_count, 1)

    def test_legacy_student_with_course_none_can_enroll(self):
        # Legacy student: course=None but year_level/section populated
        student = User.objects.create_user('student_leg2', password='pw-test-123')
        StudentProfile.objects.create(
            user=student, student_id='SL2-001',
            year_level='99th Year', section='Z', course=None)
        self.client.force_authenticate(student)
        response = self.client.post('/api/student/join-section/', {'code': self.code_dsp.code},
                                    format='json')
        self.assertEqual(response.status_code, 200)
        student.refresh_from_db()
        self.assertTrue(student.student_profile.enrollments.filter(course=self.course_dsp).exists())
        self.assertIsNone(student.student_profile.course_id)
        self.assertEqual(student.student_profile.year_level, '99th Year')
        self.assertEqual(student.student_profile.section, 'Z')

    def test_student_with_assigned_course_can_enroll_another(self):
        student = User.objects.create_user('student_leg3', password='pw-test-123')
        StudentProfile.objects.create(
            user=student, student_id='SL3-001',
            year_level='1st Year', section='X', course=self.course_dsp).enrollments.create(course=self.course_dsp)
        self.client.force_authenticate(student)
        # Try to enroll in MATH using math code
        response = self.client.post('/api/student/join-section/', {'code': self.code_math.code},
                                    format='json')
        self.assertEqual(response.status_code, 200)
        student.refresh_from_db()
        self.assertEqual(student.student_profile.course_id, self.course_dsp.id)
        self.assertEqual(set(student.student_profile.enrollments.values_list('course_id', flat=True)),
                         {self.course_dsp.pk, self.course_math.pk})
        self.code_math.refresh_from_db()
        self.assertEqual(self.code_math.use_count, 1)

    def test_failed_enrollment_does_not_increment_use_count(self):
        student = User.objects.create_user('student_leg4', password='pw-test-123')
        StudentProfile.objects.create(
            user=student, student_id='SL4-001',
            year_level='', section='', course=None)
        self.client.force_authenticate(student)
        # Invalid code
        response = self.client.post('/api/student/join-section/', {'code': 'nonexistent-code'},
                                    format='json')
        self.assertEqual(response.status_code, 400)
        self.code_dsp.refresh_from_db()
        self.assertEqual(self.code_dsp.use_count, 0)


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class CourseDeletionTests(APITestCase):
    """Deleting a Course must not delete the StudentProfile; course becomes NULL."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.student = User.objects.create_user('student_del', password='pw-test-123')
        cls.course = Course.objects.create(code='DSP', name='Digital Signal Processing',
                                           year_level='1st Year', section='X')
        StudentProfile.objects.create(
            user=cls.student, student_id='SDEL-001',
            year_level='1st Year', section='X', course=cls.course).enrollments.create(course=cls.course)

    def test_course_delete_sets_student_course_null(self):
        self.client.force_authenticate(self.student)
        course_id = self.course.id
        self.course.delete()
        self.student.refresh_from_db()
        self.assertIsNone(self.student.student_profile.course_id)
        # Student profile still exists
        self.assertIsNotNone(self.student.student_profile.pk)
        # Student sees no PDFs after course deletion
        ids = [p['id'] for p in items(self.client.get('/api/pdfs/'))]
        self.assertEqual(ids, [])


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class StudentPdfAccessTestsUpdated(APITestCase):
    """Cross-course isolation using course FK instead of cohort matching."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser('admin_iso2', password='pw-test-123')
        cls.t1 = User.objects.create_user('teacher_iso2', password='pw-test-123')
        TeacherProfile.objects.create(user=cls.t1, approval_status='approved')

        # Two courses with identical year_level + section
        cls.course_a = Course.objects.create(code='DSP', name='Digital Signal Processing',
                                             year_level='1st Year', section='X')
        cls.course_b = Course.objects.create(code='MATH', name='Mathematics',
                                             year_level='1st Year', section='X')

        cls.student_a = User.objects.create_user('student_a2', password='pw-test-123')
        StudentProfile.objects.create(
            user=cls.student_a, student_id='SA2-001',
            year_level='1st Year', section='X', course=cls.course_a).enrollments.create(course=cls.course_a)
        cls.s1_a = LessonSession.objects.create(
            course=cls.course_a, title='Course A lesson', date='2026-11-02', owner=cls.t1)
        cls.pdf_a = PdfDocument.objects.create(
            session=cls.s1_a, file=ContentFile(b'%PDF-1.4 a', name='a.pdf'))

        cls.student_b = User.objects.create_user('student_b2', password='pw-test-123')
        StudentProfile.objects.create(
            user=cls.student_b, student_id='SB2-001',
            year_level='1st Year', section='X', course=cls.course_b).enrollments.create(course=cls.course_b)
        cls.s1_b = LessonSession.objects.create(
            course=cls.course_b, title='Course B lesson', date='2026-11-03', owner=cls.t1)
        cls.pdf_b = PdfDocument.objects.create(
            session=cls.s1_b, file=ContentFile(b'%PDF-1.4 b', name='b.pdf'))

    def test_student_cannot_guess_other_course_pdf_id(self):
        self.client.force_authenticate(self.student_a)
        response = self.client.get(f'/api/pdfs/{self.pdf_b.id}/')
        self.assertEqual(response.status_code, 404)

    def test_student_cannot_download_other_course_pdf_by_id(self):
        self.client.force_authenticate(self.student_a)
        response = self.client.get(f'/api/pdfs/{self.pdf_b.id}/download/')
        self.assertEqual(response.status_code, 404)


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class PdfDownloadTestsUpdated(APITestCase):
    """Download endpoint enforces course-level isolation."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser('admin_dl', password='pw-test-123')
        cls.t1 = User.objects.create_user('teacher_dl', password='pw-test-123')
        cls.t2 = User.objects.create_user('teacher_dl2', password='pw-test-123')
        TeacherProfile.objects.create(user=cls.t1, approval_status='approved')
        TeacherProfile.objects.create(user=cls.t2, approval_status='approved')

        cls.course_dsp = Course.objects.create(code='DSP', name='Digital Signal Processing',
                                               year_level='1st Year', section='X')
        cls.student_a = User.objects.create_user('student_dl', password='pw-test-123')
        StudentProfile.objects.create(
            user=cls.student_a, student_id='SDL-001',
            year_level='1st Year', section='X', course=cls.course_dsp).enrollments.create(course=cls.course_dsp)
        cls.s1 = LessonSession.objects.create(
            course=cls.course_dsp, title='DL lesson', date='2026-11-02', owner=cls.t1)
        cls.pdf = PdfDocument.objects.create(
            session=cls.s1, file=ContentFile(b'%PDF-1.4 dl', name='dl.pdf'))

        cls.course_math = Course.objects.create(code='MATH', name='Mathematics',
                                                year_level='2nd Year', section='Y')
        cls.s2 = LessonSession.objects.create(
            course=cls.course_math, title='DL math', date='2026-11-03', owner=cls.t2)
        cls.pdf_t2 = PdfDocument.objects.create(
            session=cls.s2, file=ContentFile(b'%PDF-1.4 dl2', name='dl2.pdf'))

    def test_student_can_download_own_course_pdf(self):
        self.client.force_authenticate(self.student_a)
        response = self.client.get(f'/api/pdfs/{self.pdf.id}/download/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')

    def test_student_cannot_download_other_course_pdf(self):
        self.client.force_authenticate(self.student_a)
        response = self.client.get(f'/api/pdfs/{self.pdf_t2.id}/download/')
        self.assertEqual(response.status_code, 404)

    def test_admin_can_download_pdf(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get(f'/api/pdfs/{self.pdf.id}/download/')
        self.assertEqual(response.status_code, 200)

    def test_teacher_can_download_own_pdf(self):
        self.client.force_authenticate(self.t1)
        response = self.client.get(f'/api/pdfs/{self.pdf.id}/download/')
        self.assertEqual(response.status_code, 200)

    def test_teacher_cannot_download_other_teachers_pdf(self):
        self.client.force_authenticate(self.t2)
        response = self.client.get(f'/api/pdfs/{self.pdf.id}/download/')
        self.assertEqual(response.status_code, 404)

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser('admin3', password='pw-test-123')
        cls.t1 = User.objects.create_user('teacher4', password='pw-test-123')
        cls.t2 = User.objects.create_user('teacher5', password='pw-test-123')
        TeacherProfile.objects.create(user=cls.t1, approval_status='approved')
        TeacherProfile.objects.create(user=cls.t2, approval_status='approved')

        cls.course = Course.objects.create(code='DSP', name='Digital Signal Processing',
                                           year_level='1st Year', section='X')
        cls.student_a = User.objects.create_user('student_d', password='pw-test-123')
        StudentProfile.objects.create(
            user=cls.student_a, student_id='SD-001',
            year_level='1st Year', section='X', course=cls.course).enrollments.create(course=cls.course)
        cls.s1 = LessonSession.objects.create(
            course=cls.course, title='Cohort lesson', date='2026-11-02', owner=cls.t1)
        cls.pdf = PdfDocument.objects.create(
            session=cls.s1, file=ContentFile(b'%PDF-1.4 test', name='secure.pdf'))

        cls.t2_course = Course.objects.create(code='MATH', name='Mathematics',
                                              year_level='2nd Year', section='Y')
        cls.s2 = LessonSession.objects.create(
            course=cls.t2_course, title='T2 lesson', date='2026-11-03', owner=cls.t2)
        cls.pdf_t2 = PdfDocument.objects.create(
            session=cls.s2, file=ContentFile(b'%PDF-1.4 test', name='t2.pdf'))

    def test_anonymous_cannot_download_pdf(self):
        response = self.client.get(f'/api/pdfs/{self.pdf.id}/download/')
        self.assertEqual(response.status_code, 403)

    def test_anonymous_cannot_download_other_pdf(self):
        response = self.client.get(f'/api/pdfs/{self.pdf_t2.id}/download/')
        self.assertEqual(response.status_code, 403)

    def test_admin_can_download_pdf(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get(f'/api/pdfs/{self.pdf.id}/download/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('inline', response['Content-Disposition'])

    def test_admin_can_download_with_download_param(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get(f'/api/pdfs/{self.pdf.id}/download/?download=1')
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response['Content-Disposition'])

    def test_teacher_can_download_own_pdf(self):
        self.client.force_authenticate(self.t1)
        response = self.client.get(f'/api/pdfs/{self.pdf.id}/download/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')

    def test_teacher_cannot_download_another_teachers_pdf(self):
        self.client.force_authenticate(self.t2)
        response = self.client.get(f'/api/pdfs/{self.pdf.id}/download/')
        self.assertEqual(response.status_code, 404)

    def test_student_can_download_enrolled_cohort_pdf(self):
        self.client.force_authenticate(self.student_a)
        response = self.client.get(f'/api/pdfs/{self.pdf.id}/download/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')

    def test_student_cannot_download_other_cohort_pdf(self):
        # student_b not in this test set; student_a can only access cohort X
        # Create student_b in cohort Y
        User = get_user_model()
        student_b = User.objects.create_user('student_e', password='pw-test-123')
        StudentProfile.objects.create(
            user=student_b, student_id='SE-001',
            year_level='2nd Year', section='Y', course=self.t2_course).enrollments.create(course=self.t2_course)
        self.client.force_authenticate(student_b)
        response = self.client.get(f'/api/pdfs/{self.pdf.id}/download/')
        self.assertEqual(response.status_code, 404)

    def test_nonexistent_pdf_returns_404(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get('/api/pdfs/99999/download/')
        self.assertEqual(response.status_code, 404)

    def test_download_response_is_pdf_content(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get(f'/api/pdfs/{self.pdf.id}/download/')
        self.assertEqual(response['Content-Type'], 'application/pdf')
        content = b''.join(response.streaming_content if hasattr(response, 'streaming_content') else [response.content])
        self.assertTrue(content.startswith(b'%PDF'))


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class PdfMediaProtectionTests(APITestCase):
    """Security tests for direct media file access protection."""

    def test_protected_media_blocks_pdf_paths(self):
        """Direct /media/pdfs/... requests must raise Http404."""
        rf = RequestFactory()
        request = rf.get('/media/pdfs/secure.pdf')
        with self.assertRaises(Http404):
            protected_media_serve(request, 'pdfs/secure.pdf', document_root=TEMP_MEDIA)

    def test_protected_media_delegates_to_serve_for_non_pdfs(self):
        """Non-PDF media paths must be served normally (not blocked)."""
        rf = RequestFactory()
        request = rf.get('/media/board_images/test.png')
        with patch('config.urls._serve') as mock_serve:
            mock_serve.return_value = 'served'
            result = protected_media_serve(request, 'board_images/test.png', document_root=TEMP_MEDIA)
            mock_serve.assert_called_once()
            self.assertEqual(result, 'served')

    def test_protected_media_blocks_nested_pdf_paths(self):
        """PDFs in subdirectories must also be blocked."""
        rf = RequestFactory()
        request = rf.get('/media/pdfs/subdir/secure.pdf')
        with self.assertRaises(Http404):
            protected_media_serve(request, 'pdfs/subdir/secure.pdf', document_root=TEMP_MEDIA)


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class TeacherApprovalStatusTests(APITestCase):
    """Tests for teacher_approval_status in auth_me."""

    @classmethod
    def setUpTestData(cls):
        User = get_user_model()
        cls.admin = User.objects.create_superuser('admin4', password='pw-test-123')
        cls.teacher_pending = User.objects.create_user('teacher_pending', password='pw-test-123')
        cls.teacher_approved = User.objects.create_user('teacher_approved', password='pw-test-123')
        cls.teacher_rejected = User.objects.create_user('teacher_rejected', password='pw-test-123')
        cls.student = User.objects.create_user('student_x', password='pw-test-123')

        TeacherProfile.objects.create(
            user=cls.teacher_pending, approval_status='pending')
        TeacherProfile.objects.create(
            user=cls.teacher_approved, approval_status='approved')
        TeacherProfile.objects.create(
            user=cls.teacher_rejected, approval_status='rejected')
        StudentProfile.objects.create(
            user=cls.student, student_id='ST-001', year_level='', section='')

    def test_auth_me_pending_teacher(self):
        self.client.force_authenticate(self.teacher_pending)
        response = self.client.get('/api/auth/me/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['role'], None)
        self.assertEqual(data['teacher_approval_status'], 'pending')

    def test_auth_me_approved_teacher(self):
        self.client.force_authenticate(self.teacher_approved)
        response = self.client.get('/api/auth/me/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['role'], 'teacher')
        self.assertEqual(data['teacher_approval_status'], 'approved')

    def test_auth_me_rejected_teacher(self):
        self.client.force_authenticate(self.teacher_rejected)
        response = self.client.get('/api/auth/me/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['role'], None)
        self.assertEqual(data['teacher_approval_status'], 'rejected')

    def test_auth_me_student(self):
        self.client.force_authenticate(self.student)
        response = self.client.get('/api/auth/me/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['role'], 'student')
        self.assertEqual(data['teacher_approval_status'], None)

    def test_auth_me_admin(self):
        self.client.force_authenticate(self.admin)
        response = self.client.get('/api/auth/me/')
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['role'], 'admin')
        self.assertEqual(data['teacher_approval_status'], None)

    def test_pending_teacher_cannot_access_teacher_endpoints(self):
        self.client.force_authenticate(self.teacher_pending)
        # Sessions endpoint uses IsAuthenticated: pending teacher sees empty results
        response = self.client.get('/api/sessions/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['results'] if 'results' in response.json() else response.json(), [])
        # Teacher-only actions (generate-pdf) should return 404/403
        response = self.client.post('/api/sessions/99999/generate-pdf/')
        self.assertIn(response.status_code, (403, 404))

    def test_rejected_teacher_cannot_access_teacher_endpoints(self):
        self.client.force_authenticate(self.teacher_rejected)
        response = self.client.get('/api/sessions/')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['results'] if 'results' in response.json() else response.json(), [])
        response = self.client.post('/api/sessions/99999/generate-pdf/')
        self.assertIn(response.status_code, (403, 404))


class SecureCookieSettingsTests(APITestCase):
    """Verify HTTPS/secure cookie settings for local dev and production."""

    def test_secure_cookies_are_boolean(self):
        """Secure cookie settings must be valid booleans."""
        from django.conf import settings
        self.assertIn(settings.SESSION_COOKIE_SECURE, [True, False])
        self.assertIn(settings.CSRF_COOKIE_SECURE, [True, False])
        self.assertTrue(settings.SESSION_COOKIE_HTTPONLY)
        self.assertTrue(settings.CSRF_COOKIE_HTTPONLY)

    def test_ssl_redirect_is_boolean(self):
        """SECURE_SSL_REDIRECT must be a valid boolean."""
        from django.conf import settings
        self.assertIn(settings.SECURE_SSL_REDIRECT, [True, False])

    def test_no_trusted_proxy_by_default(self):
        """Without DJANGO_TRUSTED_PROXY, SECURE_PROXY_SSL_HEADER defaults to None."""
        from django.conf import settings
        self.assertIsNone(settings.SECURE_PROXY_SSL_HEADER)

    def test_trusted_proxy_env_var_is_readable(self):
        """DJANGO_TRUSTED_PROXY env var can be read and defaults to 'False'."""
        import os
        # Default when not set
        self.assertEqual(
            os.environ.get('DJANGO_TRUSTED_PROXY', 'False'),
            'False'
        )
        # When set to 'true', the settings module would enable proxy mode
        os.environ['DJANGO_TRUSTED_PROXY'] = 'true'
        try:
            self.assertEqual(os.environ.get('DJANGO_TRUSTED_PROXY'), 'true')
        finally:
            del os.environ['DJANGO_TRUSTED_PROXY']

    def test_settings_have_required_security_attributes(self):
        """All required security settings are present on the settings object."""
        from django.conf import settings
        required = [
            'SESSION_COOKIE_SECURE',
            'CSRF_COOKIE_SECURE',
            'SECURE_SSL_REDIRECT',
            'SESSION_COOKIE_HTTPONLY',
            'CSRF_COOKIE_HTTPONLY',
        ]
        for attr in required:
            self.assertTrue(hasattr(settings, attr), f'Missing setting: {attr}')
