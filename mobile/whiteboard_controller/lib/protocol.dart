import 'dart:convert';
import 'dart:typed_data';

Iterable<Uint8List> ping(int id) sync* {
  if (id < 1 || id > 65535) throw RangeError.value(id);
  final data = utf8.encode('{"action":"ping"}');
  // Always fit ATT MTU 23: three bytes ATT overhead and six header bytes.
  for (var i = 0; i < data.length; i += 14) {
    yield Uint8List.fromList([
      1,
      id >> 8,
      id & 255,
      i ~/ 14,
      0,
      data.length,
      ...data.skip(i).take(14),
    ]);
  }
}

typedef Pong = ({bool wifi, bool server});

class Reply {
  Reply(this.id, this.generation);
  final int id, generation;
  static const timeout = Duration(seconds: 3);
  bool acknowledged = false;
  bool closed = false;
  _Message _message = _Message();

  Pong? accept(List<int> f, int epoch, Duration elapsed) {
    if (closed || epoch != generation || elapsed >= timeout) {
      throw const FormatException('Expired response');
    }
    // Fail closed on any malformed fragment or complete message.
    closed = true;
    final raw = _message.add(f, id);
    if (raw == null) {
      closed = false;
      return null;
    }
    final m = jsonDecode(raw);
    if (m is! Map || m['v'] != 1 || m['corr'] != id) {
      throw const FormatException('Invalid response envelope');
    }
    if (m['kind'] == 'transport') {
      if (m['status'] != 'queued') {
        throw const FormatException('Board rejected diagnostic transport');
      }
      if (acknowledged ||
          raw !=
              jsonEncode({
                'v': 1,
                'corr': id,
                'kind': 'transport',
                'status': 'queued',
                'code': 202,
                'detail': 'Command queued',
              })) {
        throw const FormatException('Invalid or duplicate acknowledgement');
      }
      acknowledged = true;
      _message = _Message();
      closed = false;
      return null;
    }
    return _pong(raw, m);
  }

  Pong _pong(String raw, Map m) {
    if (m['kind'] != 'diagnostic' || m['status'] != 'pong') {
      throw const FormatException('Unexpected diagnostic response');
    }
    if (m['screen'] is! int || m['wifi'] is! bool || m['server'] is! bool) {
      throw const FormatException('Missing diagnostic fields');
    }
    // Match the firmware's fixed snprintf output, including duplicate-key rejection.
    if (raw !=
        jsonEncode({
          'v': 1,
          'corr': id,
          'kind': 'diagnostic',
          'status': 'pong',
          'mobile_enabled': false,
          'wifi': m['wifi'],
          'server': m['server'],
          'screen': m['screen'],
        })) {
      throw const FormatException('Unexpected diagnostic response');
    }
    return (wifi: m['wifi'] as bool, server: m['server'] as bool);
  }
}

class _Message {
  final bytes = <int>[];
  int? total;
  int next = 0;
  String? add(List<int> f, int id) {
    if (f.length < 7 ||
        f.length > 244 ||
        f[0] != 1 ||
        id == 0 ||
        f[1] * 256 + f[2] != id ||
        f[3] != next ||
        next > 31) {
      throw const FormatException('Unexpected diagnostic fragment');
    }
    final size = f[4] * 256 + f[5];
    total ??= size;
    if (size != total || size > 223 || bytes.length + f.length - 6 > size) {
      throw const FormatException('Invalid payload length');
    }
    bytes.addAll(f.skip(6));
    next++;
    if (bytes.length < size) {
      if (next >= 32) throw const FormatException('Too many fragments');
      return null;
    }
    return utf8.decode(bytes);
  }
}
