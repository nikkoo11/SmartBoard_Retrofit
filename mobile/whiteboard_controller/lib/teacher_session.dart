import 'dart:async';
import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';

import 'secure_health.dart';

typedef Teacher = ({int id, String username, String name});

typedef AssignedClass = ({
  int id,
  String code,
  String name,
  String section,
  String yearLevel,
});

List<AssignedClass> parseClasses(Map<String, dynamic> body) {
  final rows = body['classes'];
  if (body.length != 1 || rows is! List) throw const FormatException();
  final ids = <int>{};
  return List<AssignedClass>.unmodifiable(
    rows.map((row) {
      if (row is! Map<String, dynamic> || row.length != 5) {
        throw const FormatException();
      }
      final id = row['id'];
      if (id is! int || id <= 0 || !ids.add(id)) throw const FormatException();
      String field(String key, int max, {bool optional = false}) {
        final value = row[key];
        if (value is! String ||
            (!optional && value.trim().isEmpty) ||
            value.runes.length > max) {
          throw const FormatException();
        }
        return value;
      }

      return (
        id: id,
        code: field('code', 50),
        name: field('name', 200),
        section: field('section', 100, optional: true),
        yearLevel: field('year_level', 50, optional: true),
      );
    }),
  );
}

enum AuthProblem implements Exception {
  credentials('Incorrect username, email or password.'),
  approval(
    'Only approved teachers can sign in. If approval is pending, wait for your administrator. Otherwise, contact them about access.',
  ),
  expired('Session expired or access revoked. Sign in again.'),
  csrf('Security check failed. Start a new sign-in.'),
  limited('Too many attempts. Wait before signing in again.'),
  unavailable('Sign-in is temporarily unavailable. Try again later.'),
  network('Server unreachable. Check the laptop hotspot and try again.'),
  certificate('Could not verify the server certificate. Do not sign in.'),
  denied('The server refused this request. Check your access.'),
  invalid('Unexpected secure server response. Sign-in stopped.');

  const AuthProblem(this.message);
  final String message;
}

const _csrf = '__Host-wb-csrf', _session = '__Host-wb-session';
const _maxLife = Duration(hours: 8);
typedef _Stored = ({String value, DateTime until});

class _Cookies {
  final _values = <String, _Stored>{};
  DateTime? ceiling;

  String? read(String name) {
    final entry = _values[name];
    if (entry == null) return null;
    if (!DateTime.now().isBefore(entry.until)) {
      _values.remove(name);
      return null;
    }
    return entry.value;
  }

  String get header => [
    for (final key in [_csrf, _session])
      if (read(key) case final value?) '$key=$value',
  ].join('; ');

  void accept(List<String> headers, DateTime sent) {
    final seen = <String>{};
    for (final raw in headers) {
      final parts = raw.split(';').map((p) => p.trim()).toList();
      final pair = parts.removeAt(0).split('=');
      if (pair.length != 2 ||
          !{_csrf, _session}.contains(pair.first) ||
          !seen.add(pair.first)) {
        throw AuthProblem.invalid;
      }
      final name = pair.first;
      final attrs = <String, String>{};
      for (final field in parts) {
        final kv = field.split('=');
        final key = kv.first.toLowerCase();
        if (attrs.containsKey(key) ||
            !{
              'secure',
              'httponly',
              'samesite',
              'path',
              'max-age',
              'expires',
            }.contains(key) ||
            kv.length != (key == 'secure' || key == 'httponly' ? 1 : 2)) {
          throw AuthProblem.invalid;
        }
        attrs[key] = kv.last;
      }
      if (!attrs.containsKey('secure') ||
          attrs['path'] != '/' ||
          attrs['samesite']?.toLowerCase() != 'lax') {
        throw AuthProblem.invalid;
      }
      final age = int.tryParse(attrs['max-age'] ?? '', radix: 10);
      if (age == null || age > 31536000 || !attrs.containsKey('expires')) {
        throw AuthProblem.invalid;
      }
      final expires = HttpDate.parse(attrs['expires']!);
      if (age <= 0 || !expires.isAfter(DateTime.now())) {
        // Django's deletion tombstone omits HttpOnly and may quote the empty value.
        _values.remove(name);
        continue;
      }
      final value = pair.last;
      if (!attrs.containsKey('httponly') ||
          !(name == _csrf
                  ? RegExp(r'^[a-zA-Z0-9]{32}$')
                  : RegExp(r'^m1_[a-z0-9]{32}:[A-Za-z0-9]+:[A-Za-z0-9_-]{43}$'))
              .hasMatch(value)) {
        throw AuthProblem.invalid;
      }
      var until = sent.add(Duration(seconds: age));
      if (expires.isBefore(until)) until = expires;
      if (name == _session) {
        if (age > _maxLife.inSeconds) throw AuthProblem.invalid;
        ceiling ??= sent.add(_maxLife);
        if (ceiling!.isBefore(until)) until = ceiling!;
        ceiling = until;
      }
      _values[name] = (value: value, until: until);
    }
  }
}

enum _Route {
  csrf('/api/csrf-token/'),
  login('/api/auth/login/'),
  me('/api/auth/me/'),
  classes('/api/my-classes/'),
  logout('/api/auth/logout/');

  const _Route(this.path);
  final String path;
}

class TeacherSession {
  TeacherSession()
    : _origin = Uri.https('192.168.137.1:8443', ''),
      _fixture = null,
      _probe = HealthProbe();
  @visibleForTesting
  TeacherSession.loopback(int port, List<int> ca, this._probe)
    : _origin = Uri.https('127.0.0.1:$port', ''),
      _fixture = ca;
  final Uri _origin;
  final HealthProbe _probe;
  final List<int>? _fixture;
  final _jar = _Cookies();
  String? _token;
  List<int>? _trust;
  bool _closed = false;
  bool _submitted = false;
  DateTime? get expiry => _jar.ceiling;
  bool get mayHaveSession => _submitted;

  Future<void> _csrfToken() async {
    final body = await _call(_Route.csrf);
    final token = body['csrfToken'];
    final secret = _jar.read(_csrf);
    if (token is! String ||
        !RegExp(r'^[a-zA-Z0-9]{64}$').hasMatch(token) ||
        secret == null) {
      throw AuthProblem.csrf;
    }
    // Django masks each character with a random shift in this alphabet.
    const chars =
        'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789';
    for (var i = 0; i < 32; i++) {
      if (chars[(chars.indexOf(token[i + 32]) - chars.indexOf(token[i])) %
              62] !=
          secret[i]) {
        throw AuthProblem.csrf;
      }
    }
    _token = token;
  }

  Future<Teacher> login(String username, String password) async {
    if (_closed || _trust != null) throw AuthProblem.invalid;
    if (_fixture == null) {
      final asset = await rootBundle.load('assets/whiteboard-ca.pem');
      _trust = asset.buffer.asUint8List(
        asset.offsetInBytes,
        asset.lengthInBytes,
      );
    } else {
      _trust = _fixture;
    }
    await _probe.check(_trust!);
    await _csrfToken();
    final first = _jar.read(_csrf);
    if (_jar.read(_session) != null) throw AuthProblem.invalid;
    final response = await _call(_Route.login, {
      'username': username.trim(),
      'password': password,
    });
    if (response['authenticated'] != true || _jar.read(_session) == null) {
      throw AuthProblem.invalid;
    }
    final user = _profile(response['user']);
    final rotated = _jar.read(_csrf);
    if (rotated == null || rotated == first) throw AuthProblem.csrf;
    await _csrfToken();
    if (_jar.read(_csrf) != rotated) throw AuthProblem.csrf;
    await verify(user);
    return user;
  }

  Teacher _profile(dynamic data) {
    if (data is! Map ||
        data['id'] is! int ||
        data['id'] <= 0 ||
        data['username'] is! String ||
        data['username'].trim().isEmpty ||
        data['display_name'] is! String ||
        data['display_name'].trim().isEmpty) {
      throw AuthProblem.invalid;
    }
    if (data['role'] != 'teacher' ||
        data['teacher_approval_status'] != 'approved') {
      throw AuthProblem.approval;
    }
    return (
      id: data['id'] as int,
      username: data['username'] as String,
      name: data['display_name'] as String,
    );
  }

  Future<void> verify(Teacher expected) async {
    final body = await _call(_Route.me);
    if (body['is_authenticated'] != true || _profile(body) != expected) {
      throw AuthProblem.invalid;
    }
    if (_jar.read(_session) == null) throw AuthProblem.expired;
  }

  Future<List<AssignedClass>> assignedClasses() async {
    final body = await _call(_Route.classes);
    if (_closed || _jar.read(_session) == null) throw AuthProblem.expired;
    return parseClasses(body);
  }

  Future<bool> logout() async {
    try {
      if (_jar.read(_session) == null || _jar.read(_csrf) == null) return false;
      final body = await _call(_Route.logout, {});
      return body['logged_out'] == true && _jar.read(_session) == null;
    } catch (_) {
      return false;
    } finally {
      clear();
    }
  }

  void clear() {
    _closed = true;
    _token = null;
    _jar._values.clear();
  }

  Future<Map<String, dynamic>> _call(
    _Route route, [
    Map<String, String>? data,
  ]) async {
    if (_closed) throw AuthProblem.expired;
    final context = SecurityContext(withTrustedRoots: false)
      ..setTrustedCertificatesBytes(_trust!);
    final client = HttpClient(context: context)
      ..connectionTimeout = const Duration(seconds: 4)
      ..autoUncompress = false
      ..findProxy = (_) => 'DIRECT';
    var active = true;
    Future<Map<String, dynamic>> send() async {
      final sent = DateTime.now();
      final request = await client.openUrl(
        data == null ? 'GET' : 'POST',
        _origin.replace(path: route.path),
      );
      if (_closed || !active) throw AuthProblem.expired;
      request.followRedirects = false;
      if ((route == _Route.me ||
              route == _Route.logout ||
              route == _Route.classes) &&
          _jar.read(_session) == null) {
        throw AuthProblem.expired;
      }
      final cookies = _jar.header;
      if (cookies.isNotEmpty) request.headers.set('Cookie', cookies);
      if (data != null) {
        final secret = _jar.read(_csrf);
        if (secret == null) throw AuthProblem.csrf;
        request.headers
          ..contentType = ContentType.json
          ..set('Origin', _origin.origin)
          ..set('X-CSRFToken', _token ?? secret);
        request.add(utf8.encode(jsonEncode(data)));
        if (route == _Route.login) _submitted = true;
      }
      final r = await request.close();
      if (!active || _closed) throw AuthProblem.expired;
      if (r.statusCode >= 300 && r.statusCode < 400) throw AuthProblem.invalid;
      // A read-only response must never race logout or rotate credentials.
      if (route == _Route.classes) {
        if (r.statusCode == 401) throw AuthProblem.expired;
        if (r.statusCode == 403) throw AuthProblem.denied;
        if (r.headers['set-cookie'] != null) throw AuthProblem.invalid;
      } else {
        final previous = _jar.read(_csrf);
        _jar.accept(r.headers['set-cookie'] ?? [], sent);
        if (_jar.read(_csrf) != previous) _token = null;
      }
      final limit = route == _Route.classes ? 1024 * 1024 : 16384;
      if (r.headers.contentType?.mimeType != 'application/json' ||
          r.contentLength > limit) {
        throw AuthProblem.invalid;
      }
      final bytes = <int>[];
      await for (final chunk in r) {
        if (chunk.length + bytes.length > limit) throw AuthProblem.invalid;
        bytes.addAll(chunk);
      }
      final body = jsonDecode(utf8.decode(bytes));
      if (body is! Map<String, dynamic>) throw AuthProblem.invalid;
      if (r.statusCode != 200) {
        if (route == _Route.login &&
            _jar.read(_session) == null &&
            [400, 401, 403, 429, 503].contains(r.statusCode)) {
          _submitted = false;
        }
        throw switch ((r.statusCode, body['code'])) {
          (401, 'invalid_credentials') => AuthProblem.credentials,
          (401, 'session_invalid') => AuthProblem.expired,
          (403, 'teacher_required') => AuthProblem.approval,
          (403, 'csrf_failed') => AuthProblem.csrf,
          (403, _) => AuthProblem.denied,
          (429, _) => AuthProblem.limited,
          (503, _) => AuthProblem.unavailable,
          _ => AuthProblem.invalid,
        };
      }
      return body;
    }

    try {
      return await send().timeout(const Duration(seconds: 7));
    } finally {
      active = false;
      client.close(force: true);
    }
  }
}
