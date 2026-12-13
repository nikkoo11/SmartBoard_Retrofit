from django.contrib.auth import get_user_model
from django.core.cache import cache
from rest_framework.test import APITestCase

from .models import StudentProfile, TeacherProfile


class IdentifierLoginTests(APITestCase):
    password = ' synthetic password '

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def account(self, username, email='', **flags):
        return get_user_model().objects.create_user(username, email, self.password, **flags)

    def submit(self, identifier, password=None):
        return self.client.post('/api/auth/login/', {
            'username': identifier, 'password': self.password if password is None else password,
        }, format='json')

    def assertDenied(self, identifier, password=None):
        response = self.submit(identifier, password)
        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json(), {'detail': 'Invalid credentials.'})
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_exact_username_with_blank_email(self):
        user = self.account('CaseSensitive')
        self.assertDenied('casesensitive')
        self.assertEqual(self.submit(' CaseSensitive ').data['user']['id'], user.pk)

    def test_both_fields_match_one_account(self):
        user = self.account('same@example.test', 'same@example.test')
        self.assertEqual(self.submit(user.username).data['user']['id'], user.pk)

    def test_username_email_collision(self):
        self.account('one@example.test')
        self.account('two', 'ONE@example.test')
        self.assertDenied('one@example.test')

    def test_duplicate_email(self):
        self.account('one', 'Shared@example.test')
        self.account('two', 'shared@example.test')
        self.assertDenied('SHARED@example.test')

    def test_unknown_wrong_password_and_inactive(self):
        self.account('one', 'one@example.test')
        self.account('inactive', 'inactive@example.test', is_active=False)
        self.assertDenied('unknown')
        self.assertDenied('one@example.test', 'wrong')
        self.assertDenied('inactive@example.test')

    def test_email_preserves_roles_sessions_and_logout(self):
        for name, role, approval in [
            ('admin', 'admin', None), ('student', 'student', None),
            ('prof', 'teacher', 'approved'), ('pending', None, 'pending'),
            ('rejected', None, 'rejected'),
        ]:
            with self.subTest(name=name):
                user = self.account(name, name + '@example.test', is_superuser=name == 'admin')
                if approval:
                    TeacherProfile.objects.create(user=user, approval_status=approval)
                if role == 'student':
                    StudentProfile.objects.create(user=user)
                response = self.submit(' ' + user.email.upper() + ' ')
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.data['user']['role'], role)
                self.assertEqual(response.data['user']['teacher_approval_status'], approval)
                self.assertEqual(self.client.get('/api/auth/me/').data['id'], user.pk)
                if approval in ('pending', 'rejected'):
                    self.assertEqual(self.client.get('/api/my-classes/').status_code, 403)
                self.client.post('/api/auth/logout/')
                self.assertNotIn('_auth_user_id', self.client.session)
