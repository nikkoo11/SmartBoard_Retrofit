"""Explicit standalone disposable-DB C2 integration checks. Never use a test runner."""
import logging
import multiprocessing as mp
import os
from pathlib import Path
import secrets
import sys
import tempfile
import traceback

TARGET = ('smartboard_c1_test_db', '::1', 5432)
HOST = '192.168.137.1'
MS, MC = '__Host-wb-session', '__Host-wb-csrf'
WS, WC = 'sessionid', 'csrftoken'
owned = set()


def require(condition, label):
    if not condition:
        raise RuntimeError(label)


def setup(tmp, mobile):
    logging.disable(logging.CRITICAL)
    os.environ.update(LOCALAPPDATA=tmp, DJANGO_SECRET_KEY=secrets.token_hex(64),
                      DJANGO_SETTINGS_MODULE='config.mobile_https' if mobile else 'smartboard_physical_settings',
                      DJANGO_DEBUG='True', DJANGO_ALLOWED_HOSTS=HOST, DJANGO_TRUSTED_PROXY='False',
                      DB_NAME=TARGET[0], DB_HOST=TARGET[1], DB_PORT='5432',
                      MOBILE_CONTROLLER_ENABLED='False', OCR_UPLOAD_TRIGGER_ENABLED='False')
    import config.settings as base
    base.DATABASES['default'].update(NAME=TARGET[0], HOST='::1', PORT='5432',
                                     CONN_MAX_AGE=None, OPTIONS={'options': '-c default_transaction_read_only=on'})
    sys.modules['smartboard_physical_settings'] = base
    import django
    from django.db.backends.signals import connection_created

    def guard(sender, connection, **kwargs):
        db = connection.settings_dict
        require(connection.alias == 'default' and db['NAME'] not in ('smartboard_db', 'smartboard_physical_db')
                and (db['NAME'], db['HOST'], int(db['PORT'])) == TARGET, 'configuration')
        with connection.connection.cursor() as cur:
            cur.execute("SELECT current_database(),host(inet_server_addr()),inet_server_port(),current_setting('transaction_read_only'),current_schema()")
            require(tuple(cur.fetchone()) == TARGET + ('on', 'public'), 'database identity')
            cur.execute("SET default_transaction_read_only=off")

    connection_created.connect(guard, weak=False)
    django.setup()
    from django.conf import settings
    from django.db import connection
    from django.db.models.signals import post_save
    from django.contrib.sessions.models import Session
    from django.db.migrations.executor import MigrationExecutor
    from apps.core import login_throttle
    require(settings.LOGIN_LIMIT_DIRECTORY == Path(tmp)/'SmartBoardPhysical'/'BT33C'
            and not settings.MOBILE_CONTROLLER_ENABLED and not settings.SECRET_KEY_FALLBACKS
            and settings.SESSION_COOKIE_NAME == (MS if mobile else WS)
            and (mobile or 'apps.core.mobile_session.LegacyBoundary' in settings.MIDDLEWARE), 'test isolation')
    connection.ensure_connection()
    executor = MigrationExecutor(connection)
    require(not executor.migration_plan(executor.loader.graph.leaf_nodes()), 'schema')
    print('verified', os.getpid(), settings.SETTINGS_MODULE, TARGET, 'schema current', flush=True)
    if not mobile:
        login_throttle.initialize(settings.LOGIN_LIMIT_DIRECTORY)
    post_save.connect(lambda sender, instance, created, **kw: owned.add(instance.pk) if created else None,
                      sender=Session, weak=False)


def counts():
    from django.db import connection
    with connection.cursor() as c:
        c.execute("SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
        result = {}
        for name, in c.fetchall():
            c.execute('SELECT COUNT(*) FROM public.' + connection.ops.quote_name(name))
            result[name] = c.fetchone()[0]
        return result


def request(mobile, action, cookies='', data=None, token='', ip=None, origin=None, before=False):
    from django.conf import settings
    from django.test import Client, override_settings
    host = HOST + (':8443' if mobile else ':8000')
    headers = dict(HTTP_HOST=host, secure=mobile, HTTP_COOKIE=cookies,
                   REMOTE_ADDR=ip or '192.168.137.100',
                   HTTP_X_FORWARDED_FOR='192.0.2.' + str(secrets.randbelow(240)+1),
                   HTTP_ORIGIN=origin or ('https://' if mobile else 'http://') + host)
    if token:
        headers['HTTP_X_CSRFTOKEN'] = token
    path = '/api/csrf-token/' if action == 'csrf' else '/api/auth/' + action + '/'
    middleware = [m for m in settings.MIDDLEWARE if not before or not m.endswith('LegacyBoundary')]
    with override_settings(MIDDLEWARE=middleware):
        client = Client(enforce_csrf_checks=True, raise_request_exception=False)
        if data is None:
            r = client.get(path, **headers)
        else:
            r = client.post(path, data, content_type='application/json', **headers)
    result = r.json() if 'application/json' in r.get('Content-Type', '') else {}
    if mobile:
        for name, cookie in r.cookies.items():
            if cookie.value:
                require(name in (MC, MS) and cookie['secure'] and cookie['httponly']
                        and cookie['samesite'] == 'Lax' and cookie['path'] == '/' and not cookie['domain'],
                        'cookie protections')
                if name == MS:
                    require(28790 <= int(cookie['max-age']) <= 28800, 'session lifetime')
    return r.status_code, result, {k:v.value for k,v in r.cookies.items()}


def child(tmp, pipe):
    try:
        setup(tmp, True)
        pipe.send('ready')
        while (args := pipe.recv()) is not None:
            if 'fixture' in args:
                from apps.core.mobile_session import SessionStore, envelope, LIFETIME
                from django.contrib.sessions.models import Session
                from unittest.mock import patch
                import time
                wire = args['wire']
                key = envelope().unsign(wire)
                require(key in owned, 'fixture ownership')
                store = SessionStore(key)
                if args['fixture'] == 'signature_age':
                    with patch('django.core.signing.time.time', return_value=time.time()-LIFETIME-2):
                        wire = envelope().sign(key)
                elif args['fixture'] == 'decode':
                    Session.objects.filter(pk=key).update(session_data='invalid')
                else:
                    store[args['fixture']] = 0
                    store.save()
                pipe.send(wire)
                continue
            pipe.send(request(True, **args))
    except Exception as exc:
        report(exc)
        pipe.send('failure')
    finally:
        from django.db import connections
        connections.close_all()
        pipe.send(owned)


def report(exc):
    print('ERROR', type(exc).__name__, [(Path(t.filename).name, t.lineno) for t in traceback.extract_tb(exc.__traceback__)][-6:],
          str(exc) if type(exc) is RuntimeError and exc.__traceback__.tb_next is not None and traceback.extract_tb(exc.__traceback__)[-1].name == 'require' else '', flush=True)


def suite(pipe, prefix, users):
    from django.contrib.auth.models import User
    from django.contrib.sessions.models import Session
    from apps.core.models import TeacherProfile, StudentProfile
    from django.utils import timezone
    from datetime import timedelta
    password = secrets.token_urlsafe(28)
    for role in ('teacher', 'student', 'admin', 'pending', 'rejected', 'inactive', 'none', 'limit', 'life', 'alias'):
        name = prefix + role
        u = User.objects.create_user(name, name + '@example.invalid', password,
                                     is_active=role != 'inactive', is_superuser=role == 'admin')
        users[role] = u
        if role == 'student':
            StudentProfile.objects.create(user=u)
        elif role != 'none':
            TeacherProfile.objects.create(user=u, approval_status=role if role in ('pending','rejected') else 'approved')

    def call(m, action, expected=200, **kw):
        if m:
            pipe.send(dict(action=action, **kw))
            result = pipe.recv()
        else:
            result = request(False, action, **kw)
        require(isinstance(result, tuple) and result[0] == expected,
                f'{m} {action} expected {expected} got {result[0]}')
        return result[1:]

    csrf = {}
    for m in (False, True):
        body, jar = call(m, 'csrf')
        csrf[m] = (jar[MC if m else WC], body['csrfToken'])
    addresses = iter(range(2, 190))

    def login(m=True, role='teacher', expected=200, *, name=None, wrong=False, session='', ip=None,
              token=None, defer=False, **kw):
        c, t = csrf[m]
        args = dict(cookies=(MC if m else WC)+'='+c+('; '+session if session else ''),
                    data={'username':name or users[role].username, 'password':'bad' if wrong else password},
                    ip=ip or '192.168.137.'+str(next(addresses)), token=t if token is None else token, **kw)
        if defer:
            return dict(action='login', **args)
        body, jar = call(m, 'login', expected, **args)
        key = MS if m else WS
        if expected != 200:
            require(not jar.get(key), 'unexpected cookie')
            if expected == 401:
                require(body == ({'code':'invalid_credentials'} if m else {'detail':'Invalid credentials.'}), 'generic error')
            return
        require(body['authenticated'] and body['user']['id'] == users[role].pk, 'identity')
        fresh = jar[MC if m else WC]
        require(fresh != c, 'csrf rotation')
        return key+'='+jar[key], fresh

    def logout(m, session, c, expected=200, token=None):
        body, _ = call(m, 'logout', expected, cookies=session+'; '+(MC if m else WC)+'='+c,
                       token=c if token is None else token, data={})
        if expected == 200:
            require(body == {'logged_out':True}, 'logout')

    def me(m, session, expected=200, role='teacher'):
        body, _ = call(m, 'me', expected, cookies=session)
        if expected == 200:
            require(body['role'] == role and body['is_authenticated'] and body['id'] == users[role].pk, 'me')

    web, wc = login(False, before=True)
    me(False, web)
    for m in (False, True):
        login(m, expected=403, token='')
        login(m, expected=403, token='invalid')
        login(m, expected=401, wrong=True)
        login(m, expected=401, name=prefix+'unknown')
        login(m, expected=401, role='inactive')
    login(expected=403, origin='https://example.invalid')
    for role in ('student','admin','pending','rejected','none'):
        login(role=role, expected=403)
    users['alias'].email = users['teacher'].email
    users['alias'].save(update_fields=['email'])
    for m in (True, False):
        login(m, name=users['teacher'].email, expected=401)
    users['alias'].email = users['alias'].username+'@example.invalid'
    users['alias'].save(update_fields=['email'])
    print('PASS credentials, role exclusions, ambiguity, pre-boundary web session, CSRF', flush=True)
    for role in ('teacher','student','admin'):
        other, oc = login(False, role, name=users[role].email.upper())
        me(False, other, role=role)
        logout(False, other, oc)
        me(False, other, 403)
    mobile, mc = login(name=users['teacher'].email.upper())
    me(True, mobile)
    logout(True, mobile, mc, 403, csrf[True][1])
    logout(True, mobile, mc, 403, '')
    mv, wv = mobile.split('=')[1], web.split('=')[1]
    raw = mv.split(':')[0]
    require(raw.startswith('m1_') and len(raw)==35 and len(wv)==32, 'namespace')
    for foreign in (mobile, WS+'='+mv, WS+'='+raw, web+'; '+mobile, web+'; '+web):
        me(False, foreign, 403)
        login(False, expected=403, session=foreign)
        logout(False, foreign, wc, 403)
        me(True, mobile)
        me(False, web)
    for foreign, status in ((web,403),(MS+'='+wv,401),(MS+'='+raw,401),(mobile+'x',401),
                            (mobile+'; '+web,403),(mobile+'; '+mobile,403)):
        me(True, foreign, status)
        login(expected=status, session=foreign) if status==403 else call(True,'login',status,cookies=foreign,data={})
        logout(True, foreign, mc, status)
        me(False, web)
        me(True, mobile)
    refreshed, rc = login(session=mobile)
    require(refreshed.split(':')[0] != mobile.split(':')[0], 'rotation')
    me(True, mobile, 401)
    logout(True, refreshed, rc)
    me(True, refreshed, 401)
    me(False, web)
    print('PASS website roles, email, logout; cookie attributes, rotation, cross-replay and survival', flush=True)
    life = users['life']
    for event in ('expired', 'password', 'inactive', 'revoked'):
        s, _ = login(role='life')
        if event=='expired':
            Session.objects.filter(pk=s.split('=')[1].split(':')[0]).update(expire_date=timezone.now()-timedelta(seconds=1))
        elif event=='password':
            life.set_password(password)
            life.save(update_fields=['password'])
        elif event=='inactive':
            User.objects.filter(pk=life.pk).update(is_active=False)
        else:
            TeacherProfile.objects.filter(user=life).update(approval_status='rejected')
        me(True,s,401)
        User.objects.filter(pk=life.pk).update(is_active=True)
        TeacherProfile.objects.filter(user=life).update(approval_status='approved')
        me(True,s,401)
    print('PASS DB expiry, password rehash, deactivation, approval revocation and no revival', flush=True)
    for fixture in ('authentication_context', 'mobile_issued_at', 'signature_age', 'decode'):
        s, _ = login(role='life')
        pipe.send(dict(fixture=fixture, wire=s.split('=')[1]))
        bad = MS+'='+pipe.recv()
        me(True, bad, 401)
        call(True, 'login', 401, cookies=bad, data={})
        me(False, web)
    from django.conf import settings
    ledger = settings.LOGIN_LIMIT_DIRECTORY/'limits'
    active, _ = login()
    original = ledger.read_bytes()
    try:
        ledger.write_bytes(b'invalid')
        for m in (True, False):
            login(m, expected=503)
            me(m, active if m else web)
    finally:
        ledger.write_bytes(original)
    print('PASS namespace, absolute age, signed expiry, corrupt session, fail-closed login/session survival', flush=True)
    for identifier in ('limit','unknown'):
        for i in range(12):
            name = (users['limit'].email.upper() if i%2 else users['limit'].username) if identifier=='limit' else prefix+'missing'
            login(bool(i%2), name=name, wrong=True, expected=401 if i<10 else 429)
    ip = '192.168.137.201'
    for i in range(4):
        login(bool(i%2), wrong=True, name=prefix+'ip', ip=ip, expected=401)
    pipe.send(login(ip=ip, name=prefix+'ip', wrong=True, defer=True))
    result = request(False, **login(False, ip=ip, name=prefix+'ip', wrong=True, defer=True, session=web))
    require(sorted([result[0],pipe.recv()[0]]) == [401,429], 'concurrent IP cap')
    login(False, ip=ip, session=web, expected=429)
    login(ip=ip, expected=429)
    me(False, web)
    logout(False, web, wc)
    print('PASS shared aliases, unresolved names, concurrent fifth slot, authenticated IP cap', flush=True)


def run():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)/'SmartBoardPhysical'/'BT33C'
        root.mkdir(parents=True)
        (root/'limit.key').write_bytes(secrets.token_bytes(64))
        (root/'mobile.key').write_text(secrets.token_hex(64), encoding='ascii')
        setup(tmp, False)
        from django.contrib.auth.models import User
        from django.contrib.sessions.models import Session
        from django.db import connections
        baseline = counts()
        print('baseline',baseline,flush=True)
        require(baseline['auth_user']==baseline['django_session']==0, 'nonempty auth fixtures')
        prefix = 'c2_'+secrets.token_hex(12)+'_'
        users = {}
        pipe, peer = mp.Pipe()
        worker = mp.get_context('spawn').Process(target=child,args=(tmp,peer))
        worker.start()
        peer.close()
        try:
            require(pipe.recv()=='ready','worker')
            suite(pipe, prefix, users)
        finally:
            try:
                if worker.is_alive():
                    pipe.send(None)
                keys = pipe.recv()
                require(isinstance(keys,set),'session tracking')
                owned.update(keys)
            finally:
                worker.join(10)
                Session.objects.filter(pk__in=owned).delete()
                User.objects.filter(pk__in=[u.pk for u in users.values()], username__startswith=prefix).delete()
                after = counts()
                connections.close_all()
                print('cleanup',len(users),'users',len(owned),'session IDs tracked; count differences',
                      {k:v for k,v in after.items() if baseline.get(k)!=v},flush=True)
                require(after==baseline and worker.exitcode==0,'cleanup')


if __name__ == '__main__':
    require(sys.argv[1:]==['--disposable-c2'] and sys.dont_write_bytecode, 'explicit opt-in required')
    try:
        run()
    except Exception as exc:
        report(exc)
        sys.exit(1)
    print('C2 integration PASS')
