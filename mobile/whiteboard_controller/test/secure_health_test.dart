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

  Future<void> probe(
    String certificate, {
    String? redirect,
    bool invalid = false,
  }) async {
    final path = '${fixtures.path}/$certificate';
    final context = SecurityContext()
      ..useCertificateChain('$path.pem')
      ..usePrivateKey('$path.key');
    final server = await HttpServer.bindSecure(
      InternetAddress.loopbackIPv4,
      0,
      context,
    );
    var hits = 0;
    server.listen(
      (request) {
        hits++;
        expect(request.uri.path, '/api/health/');
        expect(request.headers['authorization'], isNull);
        expect(request.headers['cookie'], isNull);
        final response = request.response;
        if (redirect != null) {
          response.statusCode = 302;
          response.headers.set('location', redirect);
        } else {
          response.headers.contentType = ContentType.json;
          response.write(
            invalid
                ? '{}'
                : '{"status":"ok","service":"SmartBoard Retrofit backend"}',
          );
        }
        response.close();
      },
      onError: (Object e) {
        if (e is! TlsException) throw e;
      },
    );
    try {
      await HealthProbe.loopback(server.port).check(ca);
    } finally {
      await server.close(force: true);
      expect(hits, certificate == 'valid' ? 1 : 0);
    }
  }

  test('trusted loopback chain and matching IP', () => probe('valid'));
  for (final name in ['wrong-ip', 'expired', 'unknown']) {
    test('reject $name certificate', () async {
      await expectLater(probe(name), throwsA(isA<TlsException>()));
    });
  }
  for (final location in [
    'http://127.0.0.1:1/',
    'https://127.0.0.1:1/',
    '/other',
  ]) {
    test('refuse redirect $location', () async {
      await expectLater(
        probe('valid', redirect: location),
        throwsFormatException,
      );
    });
  }
  test('reject invalid service response', () async {
    await expectLater(probe('valid', invalid: true), throwsFormatException);
  });
}
