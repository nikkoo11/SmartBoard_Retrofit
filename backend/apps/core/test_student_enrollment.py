"""Tests for student section enrollment API (Stage 4C-7).

Run:
    python manage.py test apps.core.test_student_enrollment --noinput
"""
from django.contrib.auth import get_user_model
from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.core.cache import cache
from rest_framework.test import APIClient
import threading

from apps.core.models import Course, SectionEnrollmentCode, StudentProfile, TeacherProfile

User = get_user_model()

STRONG = 'Classroom-Pass-2026!'


def items(response):
    data = response.json()
    return data['results'] if isinstance(data, dict) and 'results' in data else data


class StudentEnrollmentTests(TestCase):
    """Student section enrollment endpoint behavior."""

    def setUp(self):
        self.client = APIClient()
        cache.clear()

        # Create a student user with StudentProfile
        self.student = User.objects.create_user('student_enroll', password=STRONG)
        self.student_profile = StudentProfile.objects.create(
            user=self.student,
            student_id='ST-ENROLL-001',
            program='',
            year_level='',
            section='',
        )

        # Create a teacher who creates enrollment codes
        self.teacher = User.objects.create_user('teacher_enroll', password=STRONG)
        TeacherProfile.objects.create(
            user=self.teacher, approval_status='approved')

        # Create a course
        self.course = Course.objects.create(
            code='DSP', name='Digital Signal Processing',
            year_level='2nd Year', section='A')

        # Create an active enrollment code
        self.code = SectionEnrollmentCode.objects.create(
            course=self.course,
            teacher=self.teacher,
            max_uses=5,
        )

    def tearDown(self):
        cache.clear()

    def _auth_student(self):
        client = APIClient()
        client.force_authenticate(self.student)
        return client

    def _auth_teacher(self):
        client = APIClient()
        client.force_authenticate(self.teacher)
        return client

    def _auth_admin(self):
        client = APIClient()
        client.force_authenticate(User.objects.create_superuser(
            'admin_enroll', password=STRONG))
        return client

    # ---- successful enrollment --------------------------------------------
    def test_successful_student_enrollment(self):
        client = self._auth_student()
        response = client.post(
            '/api/student/join-section/',
            {'code': self.code.code},
            format='json',
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data['detail'], 'Successfully enrolled in section.')
        self.assertEqual(data['program'], '')
        self.assertEqual(data['year_level'], '2nd Year')
        self.assertEqual(data['section'], 'A')
        self.assertEqual(data['course']['code'], 'DSP')
        self.assertEqual(data['course']['section'], 'A')

    def test_correct_program_assignment(self):
        client = self._auth_student()
        client.post('/api/student/join-section/', {'code': self.code.code},
                    format='json')
        self.student_profile.refresh_from_db()
        self.assertEqual(self.student_profile.program, '')

    def test_correct_year_level_assignment(self):
        client = self._auth_student()
        client.post('/api/student/join-section/', {'code': self.code.code},
                    format='json')
        self.student_profile.refresh_from_db()
        self.assertEqual(self.student_profile.year_level, '')

    def test_correct_section_assignment(self):
        client = self._auth_student()
        client.post('/api/student/join-section/', {'code': self.code.code},
                    format='json')
        self.student_profile.refresh_from_db()
        self.assertEqual(self.student_profile.section, '')

    def test_enrollment_code_use_count_increments(self):
        client = self._auth_student()
        client.post('/api/student/join-section/', {'code': self.code.code},
                    format='json')
        self.code.refresh_from_db()
        self.assertEqual(self.code.use_count, 1)

    # ---- rejection cases ----------------------------------------------------
    def test_invalid_code_rejected(self):
        client = self._auth_student()
        response = client.post('/api/student/join-section/',
                               {'code': 'INVALID-CODE'}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_inactive_code_rejected(self):
        self.code.is_active = False
        self.code.save()
        client = self._auth_student()
        response = client.post('/api/student/join-section/',
                               {'code': self.code.code}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_expired_code_rejected(self):
        from django.utils import timezone
        from datetime import timedelta
        self.code.expires_at = timezone.now() - timedelta(hours=1)
        self.code.save()
        client = self._auth_student()
        response = client.post('/api/student/join-section/',
                               {'code': self.code.code}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_maximum_use_limit_enforced(self):
        self.code.use_count = self.code.max_uses
        self.code.save()
        client = self._auth_student()
        response = client.post('/api/student/join-section/',
                               {'code': self.code.code}, format='json')
        self.assertEqual(response.status_code, 400)

    def test_two_classes_persist(self):
        client = self._auth_student()
        client.post('/api/student/join-section/', {'code': self.code.code},
                    format='json')
        # Try to enroll again with a different code
        course2 = Course.objects.create(
            code='MATH', name='Mathematics', year_level='3rd Year',
            section='B')
        code2 = SectionEnrollmentCode.objects.create(
            course=course2, teacher=self.teacher, max_uses=5)
        response = client.post('/api/student/join-section/',
                               {'code': code2.code}, format='json')
        self.assertEqual(response.status_code, 200)
        profile = client.get('/api/auth/me/').data
        self.assertIsNone(profile['enrollment'])
        self.assertEqual([row['id'] for row in profile['enrollments']], [self.course.pk, course2.pk])

    def test_non_student_roles_rejected(self):
        # Teacher cannot enroll
        client = self._auth_teacher()
        response = client.post('/api/student/join-section/',
                               {'code': self.code.code}, format='json')
        self.assertEqual(response.status_code, 403)

        # Admin cannot enroll
        client = self._auth_admin()
        response = client.post('/api/student/join-section/',
                               {'code': self.code.code}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_anonymous_user_rejected(self):
        client = APIClient()
        response = client.post('/api/student/join-section/',
                               {'code': self.code.code}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_client_cannot_override_academic_fields(self):
        client = self._auth_student()
        # Try to override with fake academic data
        response = client.post('/api/student/join-section/',
                               {'code': self.code.code,
                                'program': 'FAKE-PROGRAM',
                                'year_level': 'FAKE-YEAR',
                                'section': 'FAKE-SECTION'},
                               format='json')
        self.assertEqual(response.status_code, 200)
        # Academic fields should come from Course, not client
        self.student_profile.refresh_from_db()
        self.assertEqual(self.student_profile.program, '')
        self.assertEqual(self.student_profile.year_level, '')
        self.assertEqual(self.student_profile.section, '')

    def test_failed_enrollment_does_not_increment_use_count(self):
        self.code.use_count = 0
        self.code.save()
        # Try with expired code
        from django.utils import timezone
        from datetime import timedelta
        self.code.expires_at = timezone.now() - timedelta(hours=1)
        self.code.save()
        client = self._auth_student()
        response = client.post('/api/student/join-section/',
                               {'code': self.code.code}, format='json')
        self.assertEqual(response.status_code, 400)
        self.code.refresh_from_db()
        self.assertEqual(self.code.use_count, 0)


class StudentEnrollmentConcurrencyTests(TransactionTestCase):
    """Concurrency tests for enrollment-code usage limits.

    These tests fire simultaneous enrollment requests against a code
    near its max-use limit and verify that use_count never exceeds
    max_uses, even under concurrent access.

    Note: These tests rely on PostgreSQL row-level locking via
    select_for_update(). They may be environment-dependent if the
    test database does not provide isolated connections per thread.
    """

    def setUp(self):
        self.client = APIClient()
        cache.clear()

        # Create 5 students
        self.students = []
        for i in range(5):
            student = User.objects.create_user(
                f'concurrent_student_{i}', password=STRONG)
            StudentProfile.objects.create(
                user=student,
                student_id=f'ST-CONC-{i:03d}',
                program='',
                year_level='',
                section='',
            )
            self.students.append(student)

        # Create a teacher
        self.teacher = User.objects.create_user(
            'concurrent_teacher', password=STRONG)
        TeacherProfile.objects.create(
            user=self.teacher, approval_status='approved')

        # Create a course
        self.course = Course.objects.create(
            code='CONC', name='Concurrent Course',
            year_level='1st Year', section='X')

        # Create a code with max_uses=3, use_count=0
        self.code = SectionEnrollmentCode.objects.create(
            course=self.course,
            teacher=self.teacher,
            max_uses=3,
            use_count=0,
        )

    def tearDown(self):
        cache.clear()

    def test_concurrent_enrollment_does_not_exceed_max_uses(self):
        """Fire 5 concurrent requests against a code with max_uses=3.

        Exactly 3 should succeed and 2 should fail with 400.
        use_count must never exceed max_uses (3).
        """
        results = []
        results_lock = threading.Lock()

        def enroll(student_index):
            try:
                client = APIClient()
                client.force_authenticate(self.students[student_index])
                response = client.post(
                    '/api/student/join-section/',
                    {'code': self.code.code},
                    format='json',
                )
                with results_lock:
                    results.append(response.status_code)
            finally:
                connections.close_all()

        threads = []
        for i in range(5):
            t = threading.Thread(target=enroll, args=(i,))
            threads.append(t)

        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # Verify use_count never exceeds max_uses
        self.code.refresh_from_db()
        self.assertEqual(self.code.use_count, 3,
                         'use_count must not exceed max_uses')

        # Verify exactly 3 succeeded and 2 failed
        self.assertEqual(results.count(200), 3,
                         'Exactly 3 enrollments should succeed')
        self.assertEqual(results.count(400), 2,
                         'Exactly 2 enrollments should fail (at limit)')

    def test_concurrent_enrollment_at_exact_limit(self):
        """Set use_count = max_uses - 1, fire 2 concurrent requests.

        Only 1 should succeed; use_count must stay at max_uses.
        """
        self.code.use_count = 2
        self.code.max_uses = 3
        self.code.save()

        results = []
        results_lock = threading.Lock()

        def enroll(student_index):
            try:
                client = APIClient()
                client.force_authenticate(self.students[student_index])
                response = client.post(
                    '/api/student/join-section/',
                    {'code': self.code.code},
                    format='json',
                )
                with results_lock:
                    results.append(response.status_code)
            finally:
                connections.close_all()

        threads = []
        for i in range(2):
            t = threading.Thread(target=enroll, args=(i,))
            threads.append(t)

        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.code.refresh_from_db()
        self.assertEqual(self.code.use_count, 3,
                         'use_count must equal max_uses after one success')
        self.assertEqual(results.count(200), 1)
        self.assertEqual(results.count(400), 1)

    def test_same_student_races(self):
        from concurrent.futures import ThreadPoolExecutor
        course = Course.objects.create(code=self.course.code, name=self.course.name)
        other = SectionEnrollmentCode.objects.create(course=course, teacher=self.teacher, max_uses=3)
        alternative = SectionEnrollmentCode.objects.create(course=self.course, teacher=self.teacher, max_uses=3)
        barrier = threading.Barrier(4, timeout=10)

        def join(code):
            try:
                client = APIClient()
                client.force_authenticate(self.students[0])
                barrier.wait()
                return client.post('/api/student/join-section/', {'code': code.code}).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(join, [self.code, self.code, alternative, other])), [200] * 4)
        self.assertEqual(set(self.students[0].student_profile.enrollments.values_list('course_id', flat=True)),
                         {self.course.pk, course.pk})
        for code in (self.code, alternative, other):
            code.refresh_from_db()
        self.assertEqual((self.code.use_count + alternative.use_count, other.use_count), (1, 1))
