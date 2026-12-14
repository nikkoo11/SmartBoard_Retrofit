import base64
import hashlib
import json
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from joserfc import jwt
from joserfc.jwk import RSAKey
from requests import Response, Timeout
from rest_framework.test import APIClient, APITestCase

from .google_oidc import CALLBACK, FRONTEND, ISSUER
from .models import GoogleAuthTransaction, GoogleIdentity, StudentProfile, TeacherProfile

ROOT = '/api/auth/google/'
RECOVERY = FRONTEND + '/login?google=not_completed'
ENABLED = override_settings(GOOGLE_AUTH_ENABLED=True, GOOGLE_CLIENT_ID='mock-client',
                            GOOGLE_CLIENT_SECRET='mock-secret', GOOGLE_CALLBACK_URI=CALLBACK,
                            GOOGLE_FRONTEND_ORIGIN=FRONTEND, GOOGLE_TRANSACTION_SECONDS='300',
                            ALLOWED_HOSTS=['localhost', 'testserver'])


class ProviderFixture:
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.client = APIClient(HTTP_HOST='localhost:8000')
        self.key = RSAKey.generate_key(2048, parameters={'kid': 'mock'})
        self.claim_changes = {}
        self.user = get_user_model().objects.create_user('local', email='test@example.test', password='testpw')
        self.sender = patch('requests.Session.send', autospec=True, side_effect=self.respond)
        self.sender.start()
        self.addCleanup(self.sender.stop)

    def respond(self, session, request, **kwargs):
        self.assertEqual(kwargs['timeout'], 5)
        if request.url == ISSUER + '/.well-known/openid-configuration':
            data = dict(issuer=ISSUER, authorization_endpoint=ISSUER+'/authorize',
                        token_endpoint=ISSUER+'/token', jwks_uri=ISSUER+'/keys')
        elif request.url == ISSUER + '/keys':
            data = {'keys': [self.key.as_dict(private=False)]}
        elif request.url == ISSUER + '/token':
            form = parse_qs(request.body)
            self.assertEqual(form['redirect_uri'], [CALLBACK])
            verifier = form['code_verifier'][0]
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
            if challenge != self.query['code_challenge'][0]:
                raise ValueError('PKCE mismatch')
            now = int(time.time())
            claims = dict(iss=ISSUER, aud='mock-client', exp=now+120, iat=now, sub='stable',
                          nonce=self.query['nonce'][0], email=self.user.email, email_verified=True)
            claims.update(self.claim_changes)
            signed = jwt.encode({'alg':'RS256', 'kid':'mock'}, claims, getattr(self, 'signer', self.key))
            data = dict(id_token=signed, access_token='unused', token_type='Bearer')
        else:
            raise AssertionError('Unexpected provider endpoint')
        result = Response()
        result.status_code = 200
        result._content = json.dumps(data).encode()
        return result

    def begin(self, mode='start'):
        cache.clear()
        body = {'password':'testpw'} if mode == 'link' else {}
        response = self.client.post(ROOT+mode+'/', body, format='json')
        self.assertEqual(response.status_code, 200)
        self.query = parse_qs(urlparse(response.data['authorization_url']).query)
        for key, value in dict(prompt='select_account', scope='openid email', code_challenge_method='S256').items():
            self.assertEqual(self.query[key], [value])
        self.assertNotIn('access_type', self.query)
        return self.query['state'][0]

    def finish(self, state, **extra):
        return self.client.get(ROOT+'callback/', dict(state=state, code='mock', **extra))

    def associate(self):
        GoogleIdentity.objects.create(user=self.user, issuer=ISSUER, subject='stable')


@ENABLED
class GoogleTests(ProviderFixture, APITestCase):
    def test_unavailable_and_password_fallback(self):
        for options in [dict(GOOGLE_AUTH_ENABLED=False), dict(GOOGLE_CLIENT_SECRET=''),
                        dict(GOOGLE_TRANSACTION_SECONDS='bad'), dict(GOOGLE_FRONTEND_ORIGIN='http://192.168.1.2')]:
            with self.settings(**options):
                self.assertFalse(self.client.get(ROOT+'status/').data['available'])
                self.assertEqual(self.client.post(ROOT+'start/').status_code, 503)
        with patch('requests.Session.send', side_effect=Timeout):
            self.assertEqual(self.client.post(ROOT+'start/').status_code, 503)
            self.assertEqual(self.client.post('/api/auth/login/', {'username':'local','password':'testpw'}).status_code, 200)

    def test_untrusted_recovery_origin(self):
        with self.settings(GOOGLE_FRONTEND_ORIGIN='https://untrusted.invalid'):
            response = self.client.get(ROOT + 'callback/')
        self.assertEqual(response.status_code, 503)
        self.assertNotIn('Location', response)

    def test_link_and_login(self):
        self.client.force_login(self.user)
        for _ in range(2):
            self.assertEqual(self.finish(self.begin('link')).status_code, 302)
        self.assertEqual(GoogleIdentity.objects.count(), 1)
        self.client.post('/api/auth/logout/')
        state = self.begin()
        old = self.client.session.session_key
        self.claim_changes['email'] = 'changed@example.test'
        self.assertEqual(self.finish(state)['Location'], FRONTEND+'/login')
        self.assertNotEqual(old, self.client.session.session_key)
        self.assertEqual(self.client.get('/api/auth/me/').data['id'], self.user.pk)
        self.client.post('/api/auth/logout/')
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_no_email_link_or_registration(self):
        self.assertRedirects(self.finish(self.begin()), RECOVERY, fetch_redirect_response=False)
        self.associate()
        self.claim_changes['sub'] = 'different'
        self.assertRedirects(self.finish(self.begin()), RECOVERY, fetch_redirect_response=False)
        self.assertEqual(get_user_model().objects.count(), 1)
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_link_ownership_and_conflicts(self):
        self.client.force_login(self.user)
        for payload in [{'password':'wrong'}, {'password':'testpw','user_id':self.user.pk}]:
            self.assertEqual(self.client.post(ROOT+'link/',payload).status_code, 403)
        self.associate()
        self.claim_changes['sub']='replacement'
        self.assertRedirects(self.finish(self.begin('link')), RECOVERY, fetch_redirect_response=False)
        other = get_user_model().objects.create_user('other', password='testpw')
        self.client.force_login(other)
        self.claim_changes.clear()
        self.assertRedirects(self.finish(self.begin('link')), RECOVERY, fetch_redirect_response=False)
        self.assertEqual(self.client.get('/api/auth/me/').data['id'], other.pk)
        self.assertEqual(GoogleIdentity.objects.get().user_id, self.user.pk)

    def test_state_and_purpose(self):
        state = self.begin()
        stranger = APIClient(HTTP_HOST='localhost:8000')
        self.assertRedirects(stranger.get(ROOT+'callback/', {'state':state,'code':'mock'}), RECOVERY, fetch_redirect_response=False)
        for params in [{}, {'state':'unknown','code':'mock'}, {'state':state,'error':'access_denied'}]:
            self.assertRedirects(self.client.get(ROOT+'callback/', params), RECOVERY, fetch_redirect_response=False)
        self.assertRedirects(self.finish(state), RECOVERY, fetch_redirect_response=False)
        self.assertRedirects(self.finish(self.begin(), purpose='link'), RECOVERY, fetch_redirect_response=False)
        state = self.begin()
        GoogleAuthTransaction.objects.update(expires_at=timezone.now())
        self.assertRedirects(self.finish(state), RECOVERY, fetch_redirect_response=False)

    def test_invalid_tokens_and_exchange(self):
        self.associate()
        for change in [dict(iss='other'),dict(aud='other'),dict(azp='other'),dict(exp=1),
                       dict(sub=''),dict(email_verified=False),dict(nonce='wrong')]:
            with self.subTest(change=change):
                self.claim_changes=change
                self.assertRedirects(self.finish(self.begin()), RECOVERY, fetch_redirect_response=False)
                self.assertNotIn('_auth_user_id', self.client.session)
        self.claim_changes={}
        self.signer=RSAKey.generate_key(2048, parameters={'kid':'mock'})
        self.assertRedirects(self.finish(self.begin()), RECOVERY, fetch_redirect_response=False)
        del self.signer
        state=self.begin()
        GoogleAuthTransaction.objects.update(verifier='modified')
        self.assertRedirects(self.finish(state), RECOVERY, fetch_redirect_response=False)
        state=self.begin()
        with patch('requests.Session.send', side_effect=Timeout):
            self.assertRedirects(self.finish(state), RECOVERY, fetch_redirect_response=False)
        self.assertRedirects(self.finish(state), RECOVERY, fetch_redirect_response=False)

    def test_switching_local_accounts_invalidates_link(self):
        self.client.force_login(self.user)
        state = self.begin('link')
        self.client.logout()
        other = get_user_model().objects.create_user('second', password='other')
        self.client.force_login(other)
        self.assertRedirects(self.finish(state), RECOVERY, fetch_redirect_response=False)
        self.assertFalse(GoogleIdentity.objects.exists())

    def test_role_permissions(self):
        for role in ['admin','approved','student','pending','rejected']:
            with self.subTest(role=role):
                u=get_user_model().objects.create_user(role,is_superuser=role=='admin')
                if role=='student':
                    StudentProfile.objects.create(user=u)
                elif role!='admin':
                    TeacherProfile.objects.create(user=u,approval_status=role)
                self.claim_changes['sub']=role
                GoogleIdentity.objects.create(user=u,issuer=ISSUER,subject=role)
                self.assertEqual(self.finish(self.begin()).status_code,302)
                self.assertEqual(self.client.get('/api/my-classes/').status_code,200 if role=='approved' else 403)
                self.assertEqual(self.client.get('/api/teacher-approvals/').status_code,200 if role=='admin' else 403)
                self.assertEqual(self.client.post('/api/student/join-section/', {}).status_code,
                                 400 if role == 'student' else 403)
                self.client.logout()
        self.associate()
        self.user.is_active=False
        self.user.save()
        self.claim_changes.clear()
        self.assertRedirects(self.finish(self.begin()), RECOVERY, fetch_redirect_response=False)

    def test_csrf_and_throttle(self):
        strict=APIClient(enforce_csrf_checks=True, HTTP_HOST='localhost:8000')
        self.assertEqual(strict.post(ROOT+'start/').status_code,403)
        strict.force_login(self.user)
        self.assertEqual(strict.post(ROOT+'link/',{'password':'testpw'}).status_code,403)
        cache.clear()
        for _ in range(10):
            self.assertEqual(self.client.post(ROOT+'start/').status_code,200)
        self.assertEqual(self.client.post(ROOT+'start/').status_code,429)


@ENABLED
class ConcurrentLinkTests(ProviderFixture, TransactionTestCase):
    def test_two_users_linking_one_subject(self):
        other = get_user_model().objects.create_user('other', password='testpw')
        attempts = []
        for user in [self.user, other]:
            self.client = APIClient(HTTP_HOST='localhost:8000')
            self.client.force_login(user)
            attempts.append((self.client, self.begin('link')))
        barrier = Barrier(2)

        def simultaneous_identity(code, flow):
            barrier.wait(timeout=10)
            return 'stable'

        def finish(attempt):
            client, state = attempt
            try:
                return client.get(ROOT+'callback/', dict(state=state, code='mock')).url
            finally:
                connections.close_all()

        with patch('apps.core.google_oidc.verified_subject', side_effect=simultaneous_identity):
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sorted(pool.map(finish, attempts)), [FRONTEND + '/login', RECOVERY])
        self.assertEqual(GoogleIdentity.objects.count(), 1)

    def test_same_callback_consumed_once(self):
        self.client.force_login(self.user)
        state=self.begin('link')
        barrier=Barrier(2)
        def complete():
            try:
                client=APIClient(HTTP_HOST='localhost:8000')
                client.cookies.update(self.client.cookies)
                barrier.wait(timeout=10)
                return client.get(ROOT+'callback/',dict(state=state,code='mock')).url
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures=[pool.submit(complete) for _ in range(2)]
            self.assertEqual(sorted(f.result(timeout=15) for f in futures),[FRONTEND + '/login', RECOVERY])
        self.assertEqual(GoogleIdentity.objects.count(),1)
