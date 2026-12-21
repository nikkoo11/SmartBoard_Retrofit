import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

Future<String> checkSecureHealth() async {
  try {
    final ca = await rootBundle.load('assets/whiteboard-ca.pem');
    await HealthProbe().check(
      ca.buffer.asUint8List(ca.offsetInBytes, ca.lengthInBytes),
    );
    return 'Verified';
  } on TlsException {
    return 'TLS verification failed';
  } on TimeoutException {
    return 'Timed out';
  } on SocketException {
    return 'Check hotspot connection';
  } catch (_) {
    return 'Health check failed';
  }
}

class HealthProbe {
  HealthProbe() : _url = Uri.https('192.168.137.1:8443', '/api/health/');

  @visibleForTesting
  HealthProbe.loopback(int port)
    : _url = Uri.https('127.0.0.1:$port', '/api/health/');
  final Uri _url;

  Future<void> check(List<int> ca) async {
    final trust = SecurityContext(withTrustedRoots: false)
      ..setTrustedCertificatesBytes(ca);
    final client = HttpClient(context: trust)
      ..connectionTimeout = const Duration(seconds: 4)
      ..autoUncompress = false
      ..findProxy = (_) => 'DIRECT';
    try {
      await _get(client).timeout(const Duration(seconds: 7));
    } finally {
      client.close(force: true);
    }
  }

  Future<void> _get(HttpClient client) async {
    final request = await client.getUrl(_url);
    request.followRedirects = false;
    final response = await request.close();
    if (response.statusCode != HttpStatus.ok ||
        response.headers.contentType?.mimeType != 'application/json' ||
        response.headers[HttpHeaders.setCookieHeader] != null) {
      throw const FormatException('Unexpected health response');
    }
    final bytes = <int>[];
    await for (final chunk in response) {
      if (bytes.length + chunk.length > 1024) {
        throw const FormatException('Oversized health response');
      }
      bytes.addAll(chunk);
    }
    final body = jsonDecode(utf8.decode(bytes));
    if (body is! Map ||
        body['status'] != 'ok' ||
        body['service'] != 'SmartBoard Retrofit backend') {
      throw const FormatException('Wrong service');
    }
  }
}
