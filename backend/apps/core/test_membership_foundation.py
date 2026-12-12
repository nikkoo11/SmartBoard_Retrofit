from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from django.db.migrations.exceptions import IrreversibleError
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from .models import Course, StudentEnrollment, StudentProfile


class MembershipTests(TestCase):
    def test_many_to_many_uniqueness_and_deletion(self):
        self.assertEqual(connection.vendor, 'postgresql')
        a, b = [Course.objects.create(code='A', name='Same') for _ in range(2)]
        s, t = [
            StudentProfile.objects.create(user=get_user_model().objects.create(username=name), course=a)
            for name in ('first', 'second')
        ]
        first = s.enrollments.create(course=a)
        s.enrollments.create(course=b)
        t.enrollments.create(course=a)
        self.assertIsNotNone(first.created_at)
        self.assertEqual(a.student_enrollments.count(), 2)
        self.assertEqual(s.enrollments.count(), 2)
        with self.assertRaises(IntegrityError), transaction.atomic():
            s.enrollments.create(course=a)
        t.user.delete()
        self.assertEqual(a.student_enrollments.count(), 1)
        a.delete()
        s.refresh_from_db()
        self.assertIsNone(s.course_id)
        self.assertEqual(list(StudentEnrollment.objects.values_list('student_id', 'course_id')), [(s.pk, b.pk)])


class MembershipMigrationTests(TransactionTestCase):
    def test_exact_historical_backfill(self):
        before = [('core', '0022_course_assigned_professor')]
        after = [('core', '0023_student_enrollment')]
        executor = MigrationExecutor(connection)
        self.addCleanup(lambda: MigrationExecutor(connection).migrate(executor.loader.graph.leaf_nodes()))
        executor.migrate(before)
        old = executor.loader.project_state(before).apps
        user = old.get_model('auth', 'User')
        professor = user.objects.create(username='teacher')
        teacher = old.get_model('core', 'TeacherProfile').objects.create(user=professor)
        course = old.get_model('core', 'Course')
        profile = old.get_model('core', 'StudentProfile')
        code = old.get_model('core', 'SectionEnrollmentCode')
        a, b = [course.objects.create(code='A', name='Same', section='A', assigned_professor=teacher)
                for _ in range(2)]
        expected = set()
        for index, assigned in enumerate((a, b, a, None)):
            student = profile.objects.create(user=user.objects.create(username=f's{index}'),
                                             course=assigned, section='A', year_level='2')
            if assigned is not None:
                expected.add((student.pk, assigned.pk))
        code.objects.create(course=a, teacher=professor, max_uses=7, use_count=3)
        def snapshot(model):
            return list(model.objects.order_by('pk').values())

        unchanged = [profile, course, code]
        original = [snapshot(model) for model in unchanged]
        MigrationExecutor(connection).migrate(after)
        new = executor.loader.project_state(after).apps
        memberships = new.get_model('core', 'StudentEnrollment')
        self.assertEqual(set(memberships.objects.values_list('student_id', 'course_id')), expected)
        self.assertEqual([snapshot(new.get_model(model._meta.label)) for model in unchanged], original)
        with self.assertRaises(IrreversibleError):
            MigrationExecutor(connection).migrate(before)
        self.assertEqual(set(memberships.objects.values_list('student_id', 'course_id')), expected)
