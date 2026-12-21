"""Standalone C2 boundary checks. No database, network or deployment keys."""
import asyncio
from pathlib import Path
import secrets
import tempfile
import unittest


class AnonymousBoundary(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import os
        import sys
        from django.conf import settings
        if settings.configured:
            raise unittest.SkipTest('Standalone boundary suite only')
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        os.environ.update(LOCALAPPDATA=tmp.name, DJANGO_SETTINGS_MODULE='config.mobile_https',
                          DJANGO_SECRET_KEY=secrets.token_hex(64), DJANGO_DEBUG='False')
        root = Path(tmp.name) / 'SmartBoardPhysical' / 'BT33C'
        root.mkdir(parents=True)
        (root / 'mobile.key').write_text(secrets.token_hex(64), encoding='ascii')
        import config.settings as base
        base.DATABASES = {'default': {'ENGINE': 'django.db.backends.dummy'}}
        sys.modules['smartboard_physical_settings'] = base
        from config.asgi import application
        from run_mobile_https import restricted
        cls.application = staticmethod(restricted(application))

    def request(self, path, method='GET', extra=(), scheme='https'):
        from asgiref.testing import ApplicationCommunicator
        async def invoke():
            scope = {'type':'http', 'asgi':{'version':'3.0'}, 'http_version':'1.1',
                     'scheme':scheme, 'method':method, 'path':path,
                     'raw_path':path.encode(), 'query_string':b'',
                     'client':('192.168.137.150', 39871),
                     'server':('192.168.137.1', 8443),
                     'headers':[(b'host',b'192.168.137.1:8443'), *extra]}
            c = ApplicationCommunicator(self.application, scope)
            await c.send_input({'type':'http.request','body':b''})
            result = await c.receive_output(timeout=5)
            while (await c.receive_output()).get('more_body'):
                pass
            await c.wait()
            self.assertIn((b'cache-control', b'no-store'),
                          [(k.lower(),v) for k,v in result['headers']])
            return result['status']
        return asyncio.run(invoke())

    def test_allowed(self):
        for path in ('/api/health/', '/api/csrf-token/'):
            self.assertEqual(self.request(path), 200)
        self.assertEqual(self.request('/api/auth/me/'), 401)
        self.assertEqual(self.request('/api/my-classes/'), 401)
        self.assertEqual(self.request('/api/auth/logout/', 'POST'), 403)
        self.assertEqual(self.request('/api/auth/login/', 'POST'), 403)

    def test_blocked(self):
        from django.test import override_settings
        from run_mobile_https import restricted
        from config.asgi import application
        proof = '/api/controller/association/prove/'
        self.assertEqual(self.request(proof, 'POST'), 403)
        with override_settings(BOARD_IDENTITY_ENABLED=True):
            self.application = restricted(application)
            auth = (b'authorization', b'Board invalid')
            size = (b'content-length', b'2')
            for headers in ((size,), (auth, auth, size), (auth, size, (b'cookie', b'x=y')),
                            (auth, (b'content-length', b'513')), (auth, size, size),
                            (auth, size, (b'transfer-encoding', b'chunked'))):
                self.assertEqual(self.request(proof, 'POST', headers), 403)
            self.assertEqual(self.request(proof, 'GET', (auth,)), 403)
            self.assertEqual(self.request(proof, 'POST', (auth, size), 'http'), 403)
            self.assertEqual(self.request('/api/controller/association/challenge/', 'POST',
                                          (auth, size)), 403)
        for method in ('POST', 'PUT', 'PATCH', 'DELETE', 'HEAD', 'OPTIONS'):
            self.assertEqual(self.request('/api/my-classes/', method), 403)
        for path in ('/api/auth/login/', '/api/auth/logout/', '/api/my-classes/1/code/',
                     '/api/my-classes/1/students/', '/api/classes/', '/api/my-classes/1/',
                     '/api/controller/tickets/', '/api/sessions/', '/api/auth/register/teacher/',
                     '/api/device/status/', '/admin/', '/api/pdfs/', '/api/health'):
            self.assertEqual(self.request(path), 403)
        self.assertEqual(self.request('/api/auth/me/', 'POST'), 403)
        self.assertEqual(self.request('/api/health/', scheme='http',
                                     extra=[(b'x-forwarded-proto',b'https')]),403)
        for headers in [[(b'authorization', b'invalid')], [(b'cookie',b'a=b'),(b'cookie',b'c=d')],
                        [(b'cookie',b'sessionid=invalid')],
                        [(b'cookie',b'__Host-wb-session=x; __Host-wb-session=y')]]:
            self.assertEqual(self.request('/api/auth/me/',extra=headers),403)
        self.assertEqual(self.request('/api/auth/me/',extra=[(b'cookie',b'__Host-wb-session=bad')]),401)
