import 'dart:convert';

import 'package:whiteboard_controller/teacher_auth.dart';
import 'package:whiteboard_controller/teacher_session.dart';

import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:whiteboard_controller/secure_health.dart';

void main() {
  late Directory fixtures;
  late List<int> ca;
  setUpAll(() async {
    // Use the existing backend venv. Never write private fixtures to the project.
    fixtures = await Directory.systemTemp.createTemp('whiteboard-tls-');
    final python = Platform.isWindows
        ? '../../backend/venv/Scripts/python.exe'
        : '../../backend/venv/bin/python';
    final result = await Process.run(File(python).absolute.path, [
      '-B',
      'test/tls_fixtures.py',
      fixtures.path,
    ]);
    expect(result.exitCode, 0, reason: result.stderr.toString());
    ca = File('${fixtures.path}/fixture-ca.pem').readAsBytesSync();
  });
  tearDownAll(() async {
    await fixtures.delete(recursive: true);
  });

  const csrf = '__Host-wb-csrf', sid = '__Host-wb-session';
  final first = 'a' * 32,
      second = 'b' * 32,
      wire = 'm1_${'c' * 32}:123abc:${'d' * 43}';
  String cookie(String name, String value, {int age = 900}) =>
      '$name=$value; expires=${HttpDate.format(DateTime.now().toUtc().add(Duration(seconds: age)))}; HttpOnly; Max-Age=$age; Path=/; SameSite=Lax; Secure';

  Future<TeacherAuth> fixture(
    String mode, {
    String certificate = 'valid',
    String user = 'demo',
  }) async {
    final path = '${fixtures.path}/$certificate';
    final trust = SecurityContext()
      ..useCertificateChain('$path.pem')
      ..usePrivateKey('$path.key');
    final server = await HttpServer.bindSecure(
      InternetAddress.loopbackIPv4,
      0,
      trust,
    );
    var logins = 0, checks = 0, logouts = 0;
    final requests = <String>[];
    addTearDown(() async {
      await server.close(force: true);
      expect(logins, lessThanOrEqualTo(mode == 'isolation' ? 2 : 1));
      if (certificate != 'valid') expect(requests, isEmpty);
      if (mode.startsWith('redirect')) {
        expect(requests, ['/api/health/', '/api/csrf-token/']);
      }
      if ([
        'mismatch',
        'malformed',
        'revoked',
        'pending',
        'rejected',
        'role',
        'no-rotation',
      ].contains(mode)) {
        expect(logouts, 1);
      }
    });
    server.listen(
      (request) async {
        final route = request.uri.path;
        requests.add(route);
        final r = request.response;
        r.headers.contentType = ContentType.json;
        final cookies = request.headers.value('cookie') ?? '';
        final profile = {
          'id': 7,
          'username': 'demo',
          'display_name': 'Demo Teacher',
          'role': 'teacher',
          'teacher_approval_status': 'approved',
        };
        void set(String value) =>
            r.headers.add(HttpHeaders.setCookieHeader, value);
        void error(int status, String code) {
          r.statusCode = status;
          r.write(jsonEncode({'code': code}));
        }

        if (request.method == 'POST') {
          expect(
            request.headers.value('origin'),
            'https://127.0.0.1:${server.port}',
          );
        }
        switch (route) {
          case '/api/health/':
            expect(cookies, isEmpty);
            r.write('{"status":"ok","service":"SmartBoard Retrofit backend"}');
          case '/api/csrf-token/':
            if (mode.startsWith('redirect')) {
              r.statusCode = 307;
              r.headers.set(
                'location',
                mode == 'redirect-http' ? 'http://127.0.0.1:1/' : '/other',
              );
              break;
            }
            final rotated = cookies.isNotEmpty;
            if (rotated) expect(cookies, '$csrf=$second; $sid=$wire');
            final value = rotated ? second : first;
            set(cookie(csrf, value));
            r.write(
              jsonEncode({
                'csrfToken': mode == 'bad-token'
                    ? second + second + first
                    : first + value,
              }),
            );
          case '/api/auth/login/':
            logins++;
            expect(request.method, 'POST');
            expect(cookies, '$csrf=$first');
            expect(request.headers.value('x-csrftoken'), first + first);
            expect(jsonDecode(await utf8.decoder.bind(request).join()), {
              'username': user,
              'password': 'synthetic',
            });
            if (mode.startsWith('error:')) {
              final parts = mode.split(':');
              error(int.parse(parts[1]), parts[2]);
              break;
            }
            set(cookie(csrf, mode == 'no-rotation' ? first : second));
            final normal = cookie(sid, wire);
            set(switch (mode) {
              'domain' => '$normal; Domain=127.0.0.1',
              'insecure' => normal.replaceFirst('; Secure', ''),
              'path' => normal.replaceFirst('Path=/', 'Path=/api'),
              'name' => normal.replaceFirst(sid, 'sessionid'),
              'bad-cookie' => cookie(sid, 'unexpected'),
              'expired-cookie' => cookie(sid, wire, age: -1),
              'too-long' => cookie(sid, wire, age: 28801),
              'http-only' => normal.replaceFirst('; HttpOnly', ''),
              _ => normal,
            });
            if (mode == 'duplicate') set(normal);
            if (mode == 'malformed') {
              r.write('[]');
              break;
            }
            if (mode == 'oversize') {
              r.write('x' * 16385);
              break;
            }
            if (mode == 'role') profile['role'] = 'student';
            if (mode == 'pending' || mode == 'rejected') {
              profile['teacher_approval_status'] = mode;
            }
            r.write(jsonEncode({'authenticated': true, 'user': profile}));
          case '/api/auth/me/':
            checks++;
            expect(cookies, '$csrf=$second; $sid=$wire');
            if (mode == 'mismatch') profile['id'] = 8;
            if (mode == 'deleted') {
              set(cookie(sid, '""', age: 0).replaceFirst('; HttpOnly', ''));
            }
            if (checks > 1 && mode == 'expired') {
              error(401, 'session_invalid');
            } else {
              if (checks > 1 && mode == 'revoked') {
                profile['teacher_approval_status'] = 'rejected';
              }
              r.write(jsonEncode({...profile, 'is_authenticated': true}));
            }
          case '/api/my-classes/':
            expect(request.method, 'GET');
            expect(request.uri.query, isEmpty);
            expect(checks, greaterThan(0));
            expect(cookies, '$csrf=$second; $sid=$wire');
            if (mode == 'classes-expired') {
              error(401, 'session_invalid');
            } else if (mode == 'classes-revoked') {
              error(403, 'teacher_required');
            } else if (mode == 'classes-redirect') {
              r.statusCode = 302;
              r.headers.set('location', 'http://127.0.0.1:1/');
            } else {
              r.write(
                jsonEncode({
                  'classes': [
                    if (mode == 'classes')
                      {
                        'id': 14,
                        'name': 'Circuits',
                        'code': 'EE',
                        'year_level': '2',
                        'section': 'B',
                      },
                    if (mode == 'classes-extra')
                      {
                        'id': 14,
                        'name': 'Circuits',
                        'code': 'EE',
                        'year_level': '2',
                        'section': 'B',
                        'student_count': 1,
                      },
                  ],
                }),
              );
            }
          case '/api/auth/logout/':
            logouts++;
            expect(cookies.contains('$sid=$wire'), isTrue);
            expect(request.headers.value('x-csrftoken'), isNotNull);
            if (mode == 'remote-failure') {
              error(503, 'temporarily_unavailable');
              break;
            }
            set(cookie(sid, '""', age: 0).replaceFirst('; HttpOnly', ''));
            r.write('{"logged_out":true}');
          default:
            fail('Unexpected path');
        }
        await r.close();
      },
      onError: (Object e) {
        if (e is! TlsException) throw e;
      },
    );
    final auth = TeacherAuth(
      create: () => TeacherSession.loopback(
        server.port,
        ca,
        HealthProbe.loopback(server.port),
      ),
    );
    addTearDown(auth.dispose);
    await auth.signIn(user, 'synthetic');
    return auth;
  }

  test('assigned classes via authenticated HTTPS after me', () async {
    final auth = await fixture('classes');
    expect(auth.classes.single, (
      id: 14,
      name: 'Circuits',
      code: 'EE',
      yearLevel: '2',
      section: 'B',
    ));
  });
  test('empty class response is not an error', () async {
    final auth = await fixture('success');
    expect(auth.classes, isEmpty);
    expect(auth.classError, isNull);
  });
  for (final mode in ['classes-expired', 'classes-revoked']) {
    test('class authorization failure clears teacher: $mode', () async {
      final auth = await fixture(mode);
      expect(auth.phase, Phase.signedOut);
      expect(auth.classes, isEmpty);
      expect(auth.message, isNotNull);
    });
  }
  for (final mode in ['classes-extra', 'classes-redirect']) {
    test('reject unexpected class data: $mode', () async {
      final auth = await fixture(mode);
      expect(auth.classError, isNotNull);
      expect(auth.classes, isEmpty);
    });
  }
  test('reject malformed fields, duplicates and wrong containers', () {
    final row = {
      'id': 1,
      'name': 'Test',
      'code': 'A',
      'section': '',
      'year_level': '',
    };
    for (final rows in [
      null,
      {},
      [row, row],
      [
        {...row, 'id': '1'},
      ],
      [
        {...row, 'year_level': null},
      ],
      [
        {...row, 'name': ''},
      ],
      [
        {...row, 'code': 123},
      ],
      [
        {...row, 'section': false},
      ],
    ]) {
      expect(() => parseClasses({'classes': rows}), throwsFormatException);
    }
  });
  for (final name in ['demo', 'demo@example.invalid']) {
    test('verified login, rotation, me and logout: $name', () async {
      final auth = await fixture('success', user: name);
      expect(auth.teacher?.id, 7, reason: auth.message);
      await auth.signOut();
      expect(auth.phase, Phase.signedOut);
      expect(auth.message, isNull);
    });
  }
  test('new in-memory jar after logout', () async {
    final auth = await fixture('isolation');
    expect(auth.teacher, isNotNull);
    await auth.signOut();
    await auth.signIn('demo', 'synthetic');
    expect(auth.teacher, isNotNull);
  });
  for (final entry in {
    '401:invalid_credentials': AuthProblem.credentials,
    '403:teacher_required': AuthProblem.approval,
    '403:csrf_failed': AuthProblem.csrf,
    '403:request_denied': AuthProblem.denied,
    '429:rate_limited': AuthProblem.limited,
    '503:temporarily_unavailable': AuthProblem.unavailable,
  }.entries) {
    test('map ${entry.key} without retry', () async {
      final auth = await fixture('error:${entry.key}');
      expect(auth.message, entry.value.message);
      expect(auth.teacher, isNull);
    });
  }
  for (final mode in [
    'domain',
    'insecure',
    'path',
    'name',
    'bad-cookie',
    'expired-cookie',
    'deleted',
    'too-long',
    'http-only',
    'duplicate',
    'bad-token',
    'no-rotation',
    'malformed',
    'oversize',
    'mismatch',
    'role',
    'pending',
    'rejected',
    'redirect-http',
    'redirect-relative',
  ]) {
    test('fail closed: $mode', () async {
      final auth = await fixture(mode);
      expect(auth.phase, Phase.signedOut);
      expect(auth.message, isNotNull);
    });
  }
  for (final cert in ['unknown', 'expired', 'wrong-ip']) {
    test('auth rejects $cert TLS', () async {
      final auth = await fixture('tls', certificate: cert);
      expect(auth.message, AuthProblem.certificate.message);
    });
  }
  for (final mode in ['expired', 'revoked']) {
    test('resume rejects $mode', () async {
      final auth = await fixture(mode);
      expect(auth.teacher, isNotNull);
      await auth.resume();
      expect(auth.teacher, isNull);
      expect(auth.phase, Phase.signedOut);
    });
  }
  test('remote logout failure clears local session and warns', () async {
    final auth = await fixture('remote-failure');
    await auth.signOut();
    expect(auth.teacher, isNull);
    expect(auth.message, TeacherAuth.warning);
  });
}
