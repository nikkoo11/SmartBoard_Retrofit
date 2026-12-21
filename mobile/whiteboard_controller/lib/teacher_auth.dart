import 'dart:async';
import 'dart:io';

import 'package:flutter/foundation.dart';

import 'teacher_session.dart';

enum Phase { signedOut, signingIn, teacher, verifying, signingOut }

class TeacherAuth extends ChangeNotifier {
  TeacherAuth({TeacherSession Function()? create})
    : _create = create ?? TeacherSession.new;
  final TeacherSession Function() _create;
  TeacherSession? _session;
  Teacher? _teacher;
  Teacher? get teacher => phase == Phase.teacher ? _teacher : null;
  Phase phase = Phase.signedOut;
  String? message;
  Timer? _expiry;
  int _generation = 0;
  bool _disposed = false;
  Future<void>? _pending;
  List<AssignedClass> _classes = const [];
  List<AssignedClass> get classes => teacher == null ? const [] : _classes;
  int? _selected;
  int? get selectedId => classes.isEmpty ? null : _selected;
  bool loadingClasses = false;
  String? classError;

  void selectClass(int id) {
    if (!classes.any((c) => c.id == id)) return;
    _selected = id;
    notifyListeners();
  }

  void _clearClasses({bool keepId = false}) {
    _classes = const [];
    if (!keepId) _selected = null;
    classError = null;
    loadingClasses = false;
  }

  Future<void> refreshClasses() async {
    if (teacher == null || loadingClasses || _disposed) return;
    final generation = _generation;
    final session = _session!;
    _clearClasses(keepId: true);
    loadingClasses = true;
    notifyListeners();
    try {
      final latest = await session.assignedClasses();
      if (generation != _generation) return;
      _classes = latest;
      if (!latest.any((c) => c.id == _selected)) _selected = null;
    } catch (error) {
      if (generation != _generation) return;
      if (error == AuthProblem.expired ||
          error == AuthProblem.denied ||
          error == AuthProblem.approval) {
        ++_generation;
        _clear();
        _set(
          Phase.signedOut,
          error == AuthProblem.expired ? AuthProblem.expired.message : 'Class access denied. Sign in again with an approved teacher account.',
        );
        return;
      }
      classError = switch (error) {
        TlsException() => AuthProblem.certificate.message,
        SocketException() ||
        TimeoutException() ||
        HttpException() => AuthProblem.network.message,
        AuthProblem.unavailable => 'Classes are temporarily unavailable.',
        _ => 'Could not verify the class list. Please retry.',
      };
    }
    loadingClasses = false;
    notifyListeners();
  }

  static const warning =
      'Server sign-out could not be confirmed. The session may remain active for up to eight hours.';
  void _set(Phase next, [String? error]) {
    phase = next;
    message = error;
    if (!_disposed) notifyListeners();
  }

  Future<void> signIn(String username, String password) async {
    if (phase != Phase.signedOut || _disposed) return;
    final session = _session = _create();
    _set(Phase.signingIn);
    await (_pending = _check(session, session.login(username, password)));
    if (_session == session) await refreshClasses();
  }

  Future<void> _check(TeacherSession session, Future<Teacher> result) async {
    final generation = ++_generation;
    try {
      final user = await result;
      if (generation != _generation) return;
      final remaining = session.expiry!.difference(DateTime.now());
      if (remaining <= Duration.zero) throw AuthProblem.expired;
      _teacher = user;
      _expiry?.cancel();
      _expiry = Timer(remaining, () {
        if (_session == session) {
          ++_generation;
          _clear();
          _set(Phase.signedOut, AuthProblem.expired.message);
        }
      });
      _set(Phase.teacher);
    } catch (error) {
      if (generation != _generation) return;
      final problem = switch (error) {
        AuthProblem p => p,
        TlsException() => AuthProblem.certificate,
        SocketException() ||
        TimeoutException() ||
        HttpException() => AuthProblem.network,
        _ => AuthProblem.invalid,
      };
      final uncertain =
          session.mayHaveSession &&
          problem != AuthProblem.expired &&
          !await session.logout();
      if (generation != _generation) return;
      _clear();
      _set(Phase.signedOut, problem.message + (uncertain ? ' $warning' : ''));
    }
  }

  Future<void> resume() async {
    if (phase != Phase.teacher) return;
    final user = _teacher!, session = _session!;
    _clearClasses(keepId: true);
    _set(Phase.verifying);
    await (_pending = _check(session, session.verify(user).then((_) => user)));
    if (_session == session) await refreshClasses();
  }

  Future<void> signOut() async {
    if (phase == Phase.signedOut || phase == Phase.signingOut) return;
    ++_generation;
    _expiry?.cancel();
    final session = _session!;
    _teacher = null;
    _clearClasses();
    _set(Phase.signingOut);
    // A late login can still issue a cookie; let it finish solely for revocation.
    await _pending;
    if (_disposed) return;
    final confirmed = !session.mayHaveSession || await session.logout();
    if (_disposed) return;
    _clear();
    _set(Phase.signedOut, confirmed ? null : warning);
  }

  void _clear() {
    _clearClasses();
    _expiry?.cancel();
    _session?.clear();
    _session = null;
    _teacher = null;
    _pending = null;
  }

  @override
  void dispose() {
    _disposed = true;
    ++_generation;
    _clear();
    super.dispose();
  }
}
