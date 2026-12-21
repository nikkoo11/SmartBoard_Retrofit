import 'dart:async';
import 'dart:math';

import 'package:flutter/foundation.dart';
import 'package:universal_ble/universal_ble.dart';

import 'protocol.dart';

const service = '7b900001-4a7c-4e8e-9b1f-3c8a6d2e1000';
const command = '7b900002-4a7c-4e8e-9b1f-3c8a6d2e1000';
const status = '7b900003-4a7c-4e8e-9b1f-3c8a6d2e1000';

class Controller extends ChangeNotifier {
  final devices = <String, String>{};
  String? peer, error;
  String phase = 'Disconnected';
  bool busy = false, ready = false, disposed = false;
  Pong? pong;
  int generation = 0, serial = Random.secure().nextInt(65535);
  StreamSubscription<bool>? link;
  StreamSubscription<List<int>>? notifications;
  StreamSubscription<BleDevice>? scanner;
  Completer<Pong>? pending;
  void show(String value) {
    phase = value;
    if (!disposed) notifyListeners();
  }

  void check(int g) {
    if (g != generation || disposed) throw StateError('Connection ended');
  }

  Future<void> scan() async {
    if (busy || peer != null) return;
    final g = ++generation;
    busy = true;
    error = null;
    devices.clear();
    show('Checking Bluetooth');
    try {
      await UniversalBle.requestPermissions();
      if (!await UniversalBle.hasPermissions()) {
        throw StateError('Allow Nearby devices in Android settings and retry.');
      }
      final state = await UniversalBle.getBluetoothAvailabilityState();
      if (state != AvailabilityState.poweredOn) {
        throw StateError('Bluetooth: ${state.name}. Check Bluetooth settings.');
      }
      check(g);
      scanner = UniversalBle.scanStream.listen((d) {
        if (g != generation) return;
        devices[d.deviceId] = d.name ?? 'Unnamed device';
        show('Scanning');
      });
      show('Scanning');
      await UniversalBle.startScan(
        scanFilter: ScanFilter(withServices: [service]),
      ).timeout(const Duration(seconds: 5));
      await Future<void>.delayed(const Duration(seconds: 10));
      if (devices.isEmpty) {
        error =
            'No compatible advertisement found. Check board power and retry.';
      }
    } catch (e) {
      error = 'Scan failed: $e';
    } finally {
      await scanner?.cancel();
      scanner = null;
      try {
        await UniversalBle.stopScan();
      } catch (e) {
        error ??= 'Could not stop scan: $e';
      }
      busy = false;
      show('Disconnected');
    }
  }

  Future<void> connect(String id) async {
    if (busy || peer != null) return;
    final g = ++generation;
    busy = true;
    peer = id;
    error = null;
    show('Connecting');
    try {
      await UniversalBle.connect(id, timeout: const Duration(seconds: 15));
      check(g);
      link = UniversalBle.connectionStream(id).listen((connected) {
        if (!connected && generation == g) {
          disconnect('Bluetooth link lost. Retry connection.');
        }
      });
      show('Checking services');
      final services = await UniversalBle.discoverServices(id);
      check(g);
      final chars = services
          .singleWhere(
            (s) => s.uuid.toLowerCase() == service,
            orElse: () => throw StateError('Missing whiteboard service'),
          )
          .characteristics;
      bool has(String uuid, CharacteristicProperty prop) => chars.any(
        (c) => c.uuid.toLowerCase() == uuid && c.properties.contains(prop),
      );
      if (!has(command, CharacteristicProperty.write) ||
          !has(status, CharacteristicProperty.read) ||
          !has(status, CharacteristicProperty.notify)) {
        throw StateError('Incompatible GATT characteristics');
      }
      show('Confirm pairing on phone');
      if (defaultTargetPlatform == TargetPlatform.android &&
          await UniversalBle.isPaired(id) != true) {
        check(g);
        await UniversalBle.pair(id, timeout: const Duration(seconds: 40));
      }
      check(g);
      await UniversalBle.read(id, service, status);
      check(g);
      show('Enabling notifications');
      notifications =
          UniversalBle.characteristicValueStream(
            id,
            status,
            serviceId: service,
          ).listen(
            (frame) => receive(frame, g),
            onError: (Object e) {
              if (g == generation) disconnect('Notification error: $e');
            },
          );
      await UniversalBle.subscribeNotifications(id, service, status);
      check(g);
      if (await UniversalBle.getConnectionState(id) !=
          BleConnectionState.connected) {
        throw StateError('Link lost');
      }
      check(g);
      ready = true;
      busy = false;
      show('GATT linked');
    } catch (e) {
      if (g == generation) await disconnect('Connection failed: $e');
    }
  }

  void receive(List<int> frame, int g) {
    final request = pending;
    if (g != generation || request == null || request.isCompleted) return;
    // Late packets from an earlier ping must not fail a new request.
    if (frame.length >= 3 && frame[1] * 256 + frame[2] != reply.id) return;
    try {
      final value = reply.accept(frame, g, clock.elapsed);
      if (value != null) request.complete(value);
    } catch (e) {
      request.completeError(e);
    }
  }

  @protected
  Future<void> writePing(String id, Uint8List f) =>
      UniversalBle.write(id, service, command, f, withoutResponse: false);

  late Reply reply;
  final clock = Stopwatch();
  Future<void> diagnose() async {
    if (!ready || busy) return;
    final g = generation, id = peer!;
    busy = true;
    error = null;
    pong = null;
    show('GATT linked');
    serial = serial % 65535 + 1;
    reply = Reply(serial, g);
    final result = pending = Completer<Pong>();
    clock
      ..reset()
      ..start();
    Future<void> send() async {
      for (final f in ping(serial)) {
        check(g);
        await writePing(id, f);
      }
    }

    try {
      final values = await Future.wait<Object?>([
        result.future,
        send(),
      ], eagerError: true).timeout(Reply.timeout);
      check(g);
      pong = values.first as Pong;
      pending = null;
      busy = false;
      show('GATT linked');
    } catch (e) {
      if (g == generation) await disconnect('Diagnostic failed: $e');
    }
  }

  Future<void> disconnect([String? reason]) async {
    final id = peer;
    ++generation;
    peer = null;
    ready = false;
    busy = true;
    pong = null;
    error = reason;
    if (pending != null && !pending!.isCompleted) {
      pending!.completeError(StateError('Disconnected'));
    }
    pending = null;
    show('Disconnecting');
    await link?.cancel();
    await notifications?.cancel();
    link = null;
    notifications = null;
    try {
      if (id != null) await UniversalBle.disconnect(id);
    } catch (e) {
      error ??= 'Disconnect failed: $e';
    }
    busy = false;
    show(error == null ? 'Disconnected' : 'Not verified');
  }

  @override
  void dispose() {
    disposed = true;
    if (scanner != null) {
      scanner?.cancel();
      UniversalBle.stopScan().ignore();
    }
    unawaited(disconnect());
    super.dispose();
  }
}
