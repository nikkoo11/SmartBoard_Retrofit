import 'dart:typed_data';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:material_ui/material_ui.dart';
import 'package:whiteboard_controller/main.dart';
import 'package:whiteboard_controller/controller.dart';
import 'package:whiteboard_controller/protocol.dart';

const raw =
    '{"v":1,"corr":258,"kind":"diagnostic","status":"pong","mobile_enabled":false,"wifi":true,"server":false,"screen":2}';
List<List<int>> frames([String text = raw]) {
  final data = utf8.encode(text);
  return [
    for (int i = 0; i < data.length; i += 14)
      [1, 1, 2, i ~/ 14, 0, data.length, ...data.skip(i).take(14)],
  ];
}

class FakeController extends Controller {
  @override
  Future<void> writePing(String id, Uint8List f) async {}
}

const captured =
    '{"v":1,"corr":31574,"kind":"transport","status":"queued","code":202,"detail":"Command queued"}';
final ack = captured.replaceFirst('31574', '258');
Pong? feed(Reply r, String text) {
  Pong? value;
  for (final f in frames(text)) {
    value = r.accept(f, 1, Duration.zero);
  }
  return value;
}

void main() {
  test(
    'physical 94-byte ACK in seven MTU 23 fragments, then pong from index zero',
    () {
      final r = Reply(31574, 1);
      final parts = frames(captured);
      expect(parts.length, 7);
      expect(parts.last.length, 16);
      expect(parts.first[5], 94);
      for (final f in parts) {
        f[1] = 123;
        f[2] = 86;
        expect(r.accept(f, 1, Duration.zero), isNull);
      }
      expect(r.acknowledged, isTrue);
      final response = frames(raw.replaceFirst('258', '31574'));
      expect(response.first[3], 0);
      Pong? result;
      for (final f in response) {
        f[1] = 123;
        f[2] = 86;
        result = r.accept(f, 1, Duration.zero);
      }
      expect(result, (wifi: true, server: false));
    },
  );
  test('reject duplicate ACK and invalidate failed request', () {
    final r = Reply(258, 1);
    feed(r, ack);
    expect(() => feed(r, ack), throwsFormatException);
    expect(() => feed(r, raw), throwsFormatException);
  });
  test('reject malformed, unrelated or failed transport messages', () {
    for (final text in [
      ack.replaceFirst('258', '259'),
      ack.replaceFirst('202', '"202"'),
      ack.replaceFirst('202', '400'),
      ack.replaceFirst('Command queued', ''),
      ack.replaceFirst('queued', 'timeout'),
      ack.replaceFirst('transport', 'exec'),
      ack.replaceFirst('1,', '2,'),
      ack.replaceFirst('{', '{"v":1,'),
    ]) {
      expect(() => feed(Reply(258, 1), text), throwsFormatException);
    }
  });
  test('strict pong fields, id and generation after ACK', () {
    for (final text in [
      raw.replaceFirst('258', '259'),
      raw.replaceFirst('"wifi":true,', ''),
      raw.replaceFirst('true', '1'),
      raw.replaceFirst('false', 'true'),
      raw.replaceFirst('2}', '"2"}'),
      raw.replaceFirst('diagnostic', 'exec'),
    ]) {
      final r = Reply(258, 1);
      feed(r, ack);
      expect(() => feed(r, text), throwsFormatException);
    }
    final r = Reply(258, 1);
    feed(r, ack);
    expect(
      () => r.accept(frames().first, 2, Duration.zero),
      throwsFormatException,
    );
  });
  testWidgets(
    'ACK stays unverified and cannot restart the three second timeout',
    (t) async {
      final c = FakeController()
        ..serial = 257
        ..ready = true
        ..peer = 'fake';
      await t.pumpWidget(App(controller: c));
      final request = c.diagnose();
      await t.pump(const Duration(seconds: 2));
      for (final f in frames(ack)) {
        c.receive(f, 0);
      }
      await t.pump();
      expect(c.reply.acknowledged, isTrue);
      expect(find.text('Waiting for pong'), findsOneWidget);
      expect(find.text('Pong verified'), findsNothing);
      c.peer = null;
      await t.pump(const Duration(seconds: 1));
      await request;
      expect(c.error, contains('TimeoutException'));
      expect(c.pong, isNull);
    },
  );
  testWidgets(
    'old generation and previous id cannot complete a later request',
    (t) async {
      final c = FakeController()
        ..serial = 256
        ..ready = true
        ..peer = 'fake';
      final first = c.diagnose();
      await t.pump();
      c.peer = null;
      await c.disconnect();
      await first;
      c.ready = true;
      c.peer = 'fake';
      final second = c.diagnose();
      await t.pump();
      for (final f in frames()) {
        c.receive(f, 0);
        c.receive([...f]..[2] = 1, 1);
      }
      expect(c.pending!.isCompleted, isFalse);
      for (final f in [...frames(ack), ...frames()]) {
        c.receive(f, 1);
      }
      await second;
      expect(c.pong, (wifi: true, server: false));
      c.peer = null;
      c.dispose();
    },
  );
  test('MTU 23 ping uses big endian id and two acknowledged chunks', () {
    final f = ping(258).toList();
    expect(f.map((e) => e.length), [20, 9]);
    expect(f.last.take(6), [1, 1, 2, 1, 0, 17]);
    expect(
      utf8.decode(f.expand((e) => e.skip(6)).toList()),
      '{"action":"ping"}',
    );
    expect(() => ping(0).toList(), throwsRangeError);
  });
  test('MTU 23 reassembly, replay rejection', () {
    final r = Reply(258, 1);
    final values = frames()
        .map((e) => r.accept(e, 1, Duration.zero))
        .whereType<Pong>()
        .toList();
    expect(values.single, (wifi: true, server: false));
    expect(
      () => r.accept(frames().first, 1, Duration.zero),
      throwsFormatException,
    );
  });
  test('invalid headers, correlation, order and lengths', () {
    for (final f in [
      <int>[],
      frames()[1],
      for (int i = 0; i < 6; i++) frames().first..[i] = 255,
    ]) {
      expect(
        () => Reply(258, 1).accept(f, 1, Duration.zero),
        throwsFormatException,
      );
    }
    final r = Reply(258, 1)..accept(frames().first, 1, Duration.zero);
    expect(
      () => r.accept(frames()[1]..[5] = 120, 1, Duration.zero),
      throwsFormatException,
    );
  });
  test('stale generation and timeout', () {
    expect(
      () => Reply(258, 1).accept(frames().first, 2, Duration.zero),
      throwsFormatException,
    );
    expect(
      () => Reply(258, 1).accept(frames().first, 1, const Duration(seconds: 3)),
      throwsFormatException,
    );
  });
  test('reject unrelated JSON, wrong id, malformed and enabled responses', () {
    for (final text in [
      '{',
      '{}',
      raw.replaceFirst('258', '259'),
      raw.replaceFirst('pong', 'ok'),
      raw.replaceFirst('false', 'true'),
      raw.replaceFirst('true', '1'),
    ]) {
      final r = Reply(258, 1);
      expect(() {
        for (final f in frames(text)) {
          r.accept(f, 1, Duration.zero);
        }
      }, throwsFormatException);
    }
  });
  testWidgets('link alone never verifies protocol', (t) async {
    final c = Controller();
    await t.pumpWidget(App(controller: c));
    expect(
      t
          .widget<FilledButton>(
            find.widgetWithText(FilledButton, 'Diagnostic ping'),
          )
          .onPressed,
      isNull,
    );
    c.ready = true;
    c.show('GATT linked');
    await t.pump();
    expect(find.text('Ping required'), findsOneWidget);
    c.pong = (wifi: true, server: false);
    c.show('GATT linked');
    await t.pump();
    expect(find.text('Pong verified'), findsOneWidget);
    expect(find.text('Unreachable'), findsOneWidget);
    await c.disconnect('Lost');
    await t.pump();
    expect(find.text('Retry scan'), findsOneWidget);
    expect(find.text('Not reported'), findsNWidgets(2));
  });
}
