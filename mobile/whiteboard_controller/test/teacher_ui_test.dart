import 'dart:async';
import 'dart:io';

import 'package:material_ui/material_ui.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:whiteboard_controller/main.dart';
import 'package:whiteboard_controller/teacher_auth.dart';
import 'package:whiteboard_controller/teacher_session.dart';

const demo = (id: 1, username: 'demo', name: 'Demo Teacher');
const math = (id: 1, code: 'M1', name: 'Math', section: 'A', yearLevel: '1');
const physics = (
  id: 2,
  code: 'P2',
  name: 'Physics',
  section: 'B',
  yearLevel: '2',
);

class FakeSession extends TeacherSession {
  Future<List<AssignedClass>> Function() fetch = () async => [];
  @override
  Future<List<AssignedClass>> assignedClasses() => fetch();
  final response = Completer<Teacher>();
  int attempts = 0, checks = 0, logouts = 0;
  @override
  DateTime get expiry => DateTime.now().add(const Duration(hours: 8));
  @override
  bool get mayHaveSession => true;
  @override
  Future<Teacher> login(String username, String password) {
    attempts++;
    return response.future;
  }

  @override
  Future<void> verify(Teacher expected) async {
    checks++;
  }

  @override
  Future<bool> logout() async {
    logouts++;
    return true;
  }
}

void main() {
  test('resume rechecks eligibility and removes stale selection', () async {
    final f = FakeSession()
      ..response.complete(demo)
      ..fetch = () async => [math, physics];
    final auth = TeacherAuth(create: () => f);
    addTearDown(auth.dispose);
    await auth.signIn('demo', 'synthetic');
    auth.selectClass(2);
    await auth.resume();
    expect(auth.selectedId, 2);
    f.fetch = () async => [math];
    await auth.resume();
    expect(f.checks, 2);
    expect(auth.selectedId, isNull);
    expect(auth.classes, [math]);
    auth.selectClass(1);
    await auth.signOut();
    expect(auth.classes, isEmpty);
    expect(auth.selectedId, isNull);
  });
  test(
    'late response cannot repopulate after logout and replacement',
    () async {
      final delayed = Completer<List<AssignedClass>>();
      final first = FakeSession()
        ..response.complete(demo)
        ..fetch = () => delayed.future;
      final second = FakeSession()
        ..response.complete(demo)
        ..fetch = () async => [physics];
      final sessions = [first, second];
      final auth = TeacherAuth(create: () => sessions.removeAt(0));
      addTearDown(auth.dispose);
      final old = auth.signIn('demo', 'synthetic');
      await Future<void>.delayed(Duration.zero);
      expect(auth.loadingClasses, isTrue);
      await auth.signOut();
      expect(auth.classes, isEmpty);
      await auth.signIn('demo', 'synthetic');
      delayed.complete([math]);
      await old;
      expect(auth.classes, [physics]);
    },
  );
  testWidgets(
    'class loading, network retry, local selection, refresh and empty state',
    (t) async {
      final pending = Completer<List<AssignedClass>>();
      final f = FakeSession()
        ..response.complete(demo)
        ..fetch = () => pending.future;
      final auth = TeacherAuth(create: () => f);
      await t.pumpWidget(App(auth: auth));
      final signIn = auth.signIn('demo', 'synthetic');
      await t.pump();
      await t.pump();
      expect(find.text('Loading classes…'), findsOneWidget);
      pending.completeError(const SocketException('offline'));
      await signIn;
      await t.pumpAndSettle();
      expect(find.text(AuthProblem.network.message), findsOneWidget);
      f.fetch = () async => [math, physics];
      Future<void> tap(Finder finder) async {
        await t.ensureVisible(finder);
        await t.pumpAndSettle();
        await t.tap(finder);
        await t.pumpAndSettle();
      }

      await tap(find.text('Retry classes'));
      await tap(find.text('Math'));
      expect(auth.selectedId, 1);
      await tap(find.text('Physics'));
      expect(auth.selectedId, 2);
      expect(find.text('Selected'), findsOneWidget);
      f.fetch = () async => [];
      await tap(find.byTooltip('Refresh classes'));
      expect(find.text('No classes are assigned to you yet.'), findsOneWidget);
      expect(auth.selectedId, isNull);
      await auth.signOut();
      await t.pumpAndSettle();
      expect(find.text('My Classes'), findsNothing);
    },
  );
  test('duplicate submission and logout before a late response', () async {
    final f = FakeSession();
    final auth = TeacherAuth(create: () => f);
    addTearDown(auth.dispose);
    final first = auth.signIn('demo', 'synthetic');
    await auth.signIn('demo', 'synthetic');
    expect(f.attempts, 1);
    final end = auth.signOut();
    f.response.complete(demo);
    await Future.wait([first, end]);
    expect(auth.teacher, isNull);
    expect(auth.phase, Phase.signedOut);
    expect(f.logouts, 1);
  });

  testWidgets(
    'empty form, visibility, progress, verified home, resume and sign out',
    (t) async {
      final f = FakeSession();
      await t.pumpWidget(App(auth: TeacherAuth(create: () => f)));
      final fields = find.byType(TextField);
      expect(t.widget<TextField>(fields.last).obscureText, isTrue);
      await t.tap(find.byTooltip('Show password'));
      await t.pump();
      expect(t.widget<TextField>(fields.last).obscureText, isFalse);
      await t.tap(find.text('Sign in'));
      await t.pump();
      expect(find.text('Enter your password.'), findsOneWidget);
      expect(f.attempts, 0);
      await t.enterText(fields.first, 'demo');
      await t.enterText(fields.last, 'synthetic');
      await t.testTextInput.receiveAction(TextInputAction.done);
      await t.pump();
      expect(find.byType(LinearProgressIndicator), findsOneWidget);
      expect(find.text('Approved teacher'), findsNothing);
      f.response.complete(demo);
      await t.pumpAndSettle();
      expect(find.text('Demo Teacher'), findsOneWidget);
      expect(find.text('Approved teacher'), findsOneWidget);
      expect(find.text('Bluetooth diagnostics'), findsOneWidget);
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.inactive);
      await t.pump();
      expect(find.text('Demo Teacher'), findsNothing);
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.paused);
      t.binding.handleAppLifecycleStateChanged(AppLifecycleState.resumed);
      await t.pumpAndSettle();
      expect(f.checks, 1);
      await t.tap(find.text('Sign out'));
      await t.pumpAndSettle();
      expect(find.text('Sign in'), findsOneWidget);
      expect(t.widget<TextField>(fields.last).controller!.text, isEmpty);
      expect(f.logouts, 1);
    },
  );

  testWidgets('small screen scrolls to sign-in', (t) async {
    await t.binding.setSurfaceSize(const Size(320, 380));
    addTearDown(() => t.binding.setSurfaceSize(null));
    await t.pumpWidget(const App());
    await t.ensureVisible(find.text('Sign in'));
    await t.pumpAndSettle();
    await t.tap(find.text('Sign in'));
    await t.pump();
    expect(find.text('Enter your password.'), findsOneWidget);
    expect(t.takeException(), isNull);
  });
}
