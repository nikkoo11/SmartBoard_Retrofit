from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from rest_framework.test import APIClient, APITestCase

from .models import Course, SectionEnrollmentCode, StudentProfile, TeacherProfile


def professor(name, status='approved', active=True):
    user = get_user_model().objects.create_user(name, is_active=active)
    return TeacherProfile.objects.create(user=user, approval_status=status)


def code_payload(previous=None):
    return {'previous_id': previous, 'max_uses': 10, 'expires_at': None}


class ClassManagementTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        cls.first = professor('first')
        cls.other = professor('other')
        cls.pending = professor('pending', 'pending')
        cls.rejected = professor('rejected', 'rejected')
        cls.inactive = professor('inactive', active=False)
        cls.admin = get_user_model().objects.create_superuser('admin')
        cls.student = get_user_model().objects.create_user('student')
        StudentProfile.objects.create(user=cls.student, student_id='S1')
        cls.course = Course.objects.create(name='Physics', code='PHY', year_level='2', section='B',
                                          assigned_professor=cls.first)
        cls.foreign = Course.objects.create(name='Other', code='OTH', assigned_professor=cls.other)

    def setUp(self):
        self.class_url = f'/api/my-classes/{self.course.pk}/'
        self.course_url = f'/api/courses/{self.course.pk}/'

    def test_assignment_candidates_and_updates(self):
        self.client.force_authenticate(self.admin)
        self.assertEqual([p['id'] for p in self.client.get('/api/assignment-candidates/').data],
                         [self.first.pk, self.other.pk])
        for invalid in (self.inactive.pk, self.pending.pk, self.rejected.pk, 999999):
            result = self.client.patch(self.course_url, {'assigned_professor': invalid}, format='json')
            self.assertEqual(result.status_code, 400, result.data)
        for assignment in (self.other.pk, None, self.first.pk):
            result = self.client.patch(self.course_url, {'assigned_professor': assignment}, format='json')
            self.assertEqual(result.status_code, 200, result.data)
            self.course.refresh_from_db()
            self.assertEqual(self.course.assigned_professor_id, assignment)
        self.client.force_authenticate(self.first.user)
        self.assertEqual(self.client.patch(self.course_url, {'assigned_professor': self.first.pk}).status_code, 403)
        self.assertEqual(self.client.get('/api/assignment-candidates/').status_code, 403)

    def test_role_and_assignment_boundaries(self):
        for user in (None, self.admin, self.student, self.pending.user, self.rejected.user, self.inactive.user):
            self.client.force_authenticate(user)
            self.assertEqual(self.client.get('/api/my-classes/').status_code, 403)
            self.assertEqual(self.client.get(self.class_url + 'students/').status_code, 403)
            self.assertEqual(self.client.post(self.class_url + 'code/', code_payload(), format='json').status_code, 403)
        self.client.force_authenticate(self.first.user)
        self.assertEqual([c['id'] for c in self.client.get('/api/my-classes/').data], [self.course.pk])
        url = f'/api/my-classes/{self.foreign.pk}/'
        self.assertEqual(self.client.get(url + 'students/').status_code, 404)
        self.assertEqual(self.client.post(url + 'code/', code_payload(), format='json').status_code, 404)

    def test_rotate_join_and_persistent_roster(self):
        self.client.force_authenticate(self.first.user)
        url = self.class_url + 'code/'
        old = self.client.post(url, code_payload(), format='json')
        self.assertEqual(old.status_code, 201, old.data)
        self.assertGreaterEqual(len(old.data['value']), 20)
        self.client.force_authenticate(self.student)
        self.assertIsNone(self.client.get('/api/auth/me/').data['enrollment'])
        self.assertEqual(self.client.post('/api/student/join-section/', {'code': old.data['value']}).status_code, 200)
        self.client.force_authenticate(self.first.user)
        new = self.client.post(url, code_payload(old.data['id']), format='json')
        self.assertEqual(new.status_code, 201)
        self.assertNotEqual(old.data['value'], new.data['value'])
        self.assertEqual(self.client.post(url, code_payload(old.data['id']), format='json').status_code, 409)
        self.assertEqual(self.client.get(self.class_url + 'students/').data, [{'username': 'student', 'student_id': 'S1'}])
        self.assertEqual(self.client.get('/api/my-classes/').data[0]['student_count'], 1)
        self.client.force_authenticate(self.student)
        self.assertEqual(self.client.get('/api/auth/me/').data['enrollment'], {
            'id': self.course.pk, 'name': 'Physics', 'code': 'PHY', 'year_level': '2', 'section': 'B'})
        response = self.client.post('/api/student/join-section/', {'code': old.data['value']})
        self.assertEqual(response.data['detail'], 'Invalid or expired enrollment code.')
        self.client.force_authenticate(self.admin)
        self.client.patch(self.course_url, {'assigned_professor': self.other.pk}, format='json')
        self.client.force_authenticate(self.first.user)
        self.assertEqual(self.client.get(self.class_url + 'students/').status_code, 404)
        self.assertEqual(self.client.post(url, code_payload(new.data['id']), format='json').status_code, 404)

    def test_shared_student_visible_once_per_assigned_class(self):
        for course in (self.course, self.foreign):
            self.student.student_profile.enrollments.create(course=course)
        for teacher, course in ((self.first, self.course), (self.other, self.foreign)):
            self.client.force_authenticate(teacher.user)
            classes = self.client.get('/api/my-classes/').data
            self.assertEqual([(row['id'], row['student_count']) for row in classes], [(course.pk, 1)])
            self.assertEqual(self.client.get(f'/api/my-classes/{course.pk}/students/').data,
                             [{'username': 'student', 'student_id': 'S1'}])
        self.client.force_authenticate(self.student)
        rows = self.client.get('/api/auth/me/').data['enrollments']
        self.assertEqual([row['assigned_professor']['id'] for row in rows], [self.first.pk, self.other.pk])

    def test_duplicate_code_retry_and_atomic_rollback(self):
        self.client.force_authenticate(self.first.user)
        current = SectionEnrollmentCode.objects.create(course=self.course, teacher=self.first.user, max_uses=3)
        field = SectionEnrollmentCode._meta.get_field('code')
        with patch.object(field, 'get_default', return_value=current.code):
            result = self.client.post(self.class_url + 'code/', code_payload(current.pk), format='json')
        self.assertEqual(result.status_code, 503)
        current.refresh_from_db()
        self.assertTrue(current.is_active)
        with patch.object(field, 'get_default', side_effect=[current.code, 'distinct-test-code']):
            result = self.client.post(self.class_url + 'code/', code_payload(current.pk), format='json')
        self.assertEqual(result.status_code, 201)


class AssignmentRaceTest(TransactionTestCase):
    def test_waiting_rotation_rechecks_committed_reassignment(self):
        owner = professor('old')
        new = professor('new')
        course = Course.objects.create(code='A', name='A', assigned_professor=owner)
        waiting = Event()

        def rotate():
            try:
                client = APIClient()
                client.force_authenticate(owner.user)
                def signal_lock(execute, sql, params, many, context):
                    if 'FOR UPDATE' in sql:
                        waiting.set()
                    return execute(sql, params, many, context)
                with connection.execute_wrapper(signal_lock):
                    return client.post(f'/api/my-classes/{course.pk}/code/', code_payload(), format='json').status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=1) as pool:
            with transaction.atomic():
                Course.objects.filter(pk=course.pk).update(assigned_professor=new)
                future = pool.submit(rotate)
                self.assertTrue(waiting.wait(10))
            self.assertEqual(future.result(timeout=10), 404)
        self.assertFalse(SectionEnrollmentCode.objects.exists())


class AssignmentMigrationTest(TransactionTestCase):
    def test_existing_records_remain_unassigned_and_linked(self):
        before = [('core', '0021_checkpoint1_capture_ocr_foundation')]
        after = [('core', '0022_course_assigned_professor')]
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(latest))
        executor.migrate(before)
        try:
            apps = executor.loader.project_state(before).apps
            user = apps.get_model('auth', 'User').objects.create(username='historical')
            apps.get_model('core', 'TeacherProfile').objects.create(user=user, approval_status='approved')
            course = apps.get_model('core', 'Course').objects.create(code='A', name='A')
            student = apps.get_model('auth', 'User').objects.create(username='enrolled')
            member = apps.get_model('core', 'StudentProfile').objects.create(user=student, course=course)
            lesson = apps.get_model('core', 'LessonSession').objects.create(course=course, owner=user, date='2026-12-10')
            pdf = apps.get_model('core', 'PdfDocument').objects.create(session=lesson, file='pdfs/historical.pdf')
            code = apps.get_model('core', 'SectionEnrollmentCode').objects.create(course=course, teacher=user, max_uses=3)
        finally:
            MigrationExecutor(connection).migrate(after)
        self.assertIsNone(Course.objects.get(pk=course.pk).assigned_professor_id)
        self.assertEqual(StudentProfile.objects.get(pk=member.pk).course_id, course.pk)
        self.assertEqual(SectionEnrollmentCode.objects.get(pk=code.pk).course_id, course.pk)
        from .models import PdfDocument
        retained = PdfDocument.objects.get(pk=pdf.pk)
        self.assertEqual((retained.session.course_id, retained.session.owner_id, retained.file.name),
                         (course.pk, user.pk, 'pdfs/historical.pdf'))
