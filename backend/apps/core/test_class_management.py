from concurrent.futures import ThreadPoolExecutor
from threading import Event
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from .models import (CameraState, Course, CourseMeeting, LessonSession, PdfDocument, ProcessingTask,
                     SectionEnrollmentCode, StudentProfile, TeacherProfile)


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


class LessonAuthorizationTests(APITestCase):
    def setUp(self):
        self.teacher = professor('teacher')
        self.other = professor('other')
        self.mine = Course.objects.create(code='A', assigned_professor=self.teacher)
        self.foreign = Course.objects.create(code='B', assigned_professor=self.other)
        self.free = Course.objects.create(code='C')
        self.client.force_authenticate(self.teacher.user)
        self.today = timezone.localdate()
        self.root = '/api/sessions/'

    def payload(self, course):
        return {'course': course.pk, 'title': 'Lesson', 'date': str(self.today)}

    def start(self, course=None):
        return self.client.post(self.root + 'start-now/', {'course': course.pk} if course else {})

    def test_creation(self):
        for course in (self.free, self.foreign):
            self.assertEqual(self.start(course).status_code, 404)
            self.assertEqual(self.client.post(self.root, self.payload(course)).status_code, 400)
        self.assertFalse(LessonSession.objects.exists())
        response = self.client.post(self.root, self.payload(self.mine))
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['owner'], self.teacher.user_id)
        LessonSession.objects.all().delete()
        self.assertEqual(self.start(self.mine).status_code, 201)
        self.client.force_authenticate(get_user_model().objects.create_superuser('admin'))
        self.assertEqual(self.start(self.free).status_code, 201)
        self.assertEqual(self.client.post(self.root, self.payload(self.foreign)).status_code, 201)

    def test_role_gate_before_side_effects(self):
        student = get_user_model().objects.create_user('student')
        StudentProfile.objects.create(user=student)
        for user in (student, professor('pending', 'pending').user, professor('rejected', 'rejected').user,
                     professor('inactive', active=False).user):
            self.client.force_authenticate(user)
            self.assertEqual(self.start(self.mine).status_code, 403)
            self.assertEqual(self.client.post(self.root, self.payload(self.mine)).status_code, 403)
            lesson = LessonSession.objects.create(course=self.mine, date=self.today, owner=user)
            detail = f'{self.root}{lesson.pk}/'
            for action in ('arm/', 'disarm/', 'generate-pdf/'):
                self.assertEqual(self.client.post(detail + action).status_code, 403)
            self.assertEqual(self.client.delete(detail).status_code, 403)
            self.assertEqual(self.client.patch(detail, {'title': 'changed'}).status_code, 403)
            lesson.refresh_from_db()
            self.assertEqual(lesson.status, 'draft')
            self.assertNotEqual(lesson.title, 'changed')
            self.assertEqual(LessonSession.objects.count(), 1)
            lesson.delete()
        self.assertFalse(CameraState.objects.exists())
        self.assertFalse(ProcessingTask.objects.exists())

    def test_schedule_and_resume(self):
        def schedule(course):
            CourseMeeting.objects.create(course=course, weekday=self.today.weekday(),
                                         start_time='00:00', end_time='23:59:59.999999')
        schedule(self.foreign)
        self.assertEqual(self.start().status_code, 404)
        schedule(self.mine)
        lesson_id = self.start().data['id']
        schedule(self.free)
        self.free.assigned_professor = self.teacher
        self.free.save()
        ambiguous = self.start()
        self.assertEqual(ambiguous.status_code, 409)
        self.assertEqual({row['id'] for row in ambiguous.data['choices']}, {self.free.pk, self.mine.pk})
        self.free.meetings.all().delete()
        self.mine.assigned_professor = self.other
        self.mine.save()
        self.assertEqual(self.start().data['id'], lesson_id)
        self.assertEqual(self.start(self.mine).data['id'], lesson_id)
        self.assertEqual(self.client.post(f'{self.root}{lesson_id}/arm/').status_code, 200)
        self.client.force_authenticate(self.other.user)
        self.assertEqual(self.start(self.mine).status_code, 409)
        self.assertEqual(self.client.patch(f'{self.root}{lesson_id}/', {'title': 'takeover'}).status_code, 404)
        self.client.force_authenticate(self.teacher.user)
        LessonSession.objects.filter(pk=lesson_id).update(date=self.today - timedelta(days=1))
        self.assertEqual(self.start(self.mine).status_code, 409)

    def test_transfer(self):
        from .pdf_access import visible_pdfs
        lesson = LessonSession.objects.create(course=self.mine, owner=self.teacher.user, date=self.today)
        pdf = PdfDocument.objects.create(session=lesson, file='pdfs/test.pdf')
        student = StudentProfile.objects.create(user=get_user_model().objects.create_user('reader'))
        membership = student.enrollments.create(course=self.mine)
        detail = f'{self.root}{lesson.pk}/'
        for method in (self.client.put, self.client.patch):
            self.assertEqual(method(detail, self.payload(self.foreign)).status_code, 400)
            lesson.refresh_from_db()
            self.assertEqual(lesson.course_id, self.mine.pk)
            self.assertTrue(student.enrollments.filter(pk=membership.pk, course=self.mine).exists())
            self.assertTrue(visible_pdfs(student.user).filter(pk=pdf.pk).exists())
        self.mine.assigned_professor = self.other
        self.mine.save()
        self.assertEqual(self.client.patch(detail, self.payload(self.mine)).status_code, 200)
        self.free.assigned_professor = self.teacher
        self.free.save()
        self.assertEqual(self.client.patch(detail, self.payload(self.free)).status_code, 200)
        lesson.refresh_from_db()
        self.assertEqual(lesson.course_id, self.free.pk)


class LessonAssignmentRaceTests(TransactionTestCase):
    def test_waiting_creation_and_transfer(self):
        owner, other = professor('owner'), professor('other')
        source = Course.objects.create(code='S', assigned_professor=owner)
        target = Course.objects.create(code='T', assigned_professor=owner)
        lesson = LessonSession.objects.create(owner=owner.user, course=source, date=timezone.localdate())
        for operation in ('create', 'transfer', 'start'):
            target.assigned_professor = owner
            target.save()
            waiting = Event()
            def attempt():
                client = APIClient()
                client.force_authenticate(owner.user)
                def signal(execute, sql, params, many, context):
                    if 'FOR UPDATE' in sql and 'FROM "core_course"' in sql:
                        waiting.set()
                    return execute(sql, params, many, context)
                try:
                    with connection.execute_wrapper(signal):
                        if operation == 'transfer':
                            return client.patch(f'/api/sessions/{lesson.pk}/', {'course': target.pk}).status_code
                        if operation == 'start':
                            return client.post('/api/sessions/start-now/', {'course': target.pk}).status_code
                        return client.post('/api/sessions/', {'course': target.pk, 'title': 'T',
                                           'date': str(timezone.localdate())}).status_code
                finally:
                    connections.close_all()
            with ThreadPoolExecutor(max_workers=1) as pool:
                with transaction.atomic():
                    Course.objects.filter(pk=target.pk).update(assigned_professor=other)
                    future = pool.submit(attempt)
                    self.assertTrue(waiting.wait(10))
                self.assertEqual(future.result(timeout=10), 404)
            self.assertFalse(LessonSession.objects.filter(course=target).exists())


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
        # Resolve the related lesson at 0022, before cancellation audit columns exist.
        historical = executor.loader.project_state(after).apps
        retained = historical.get_model('core', 'PdfDocument').objects.get(pk=pdf.pk)
        self.assertEqual((retained.session.course_id, retained.session.owner_id, retained.file.name),
                         (course.pk, user.pk, 'pdfs/historical.pdf'))
