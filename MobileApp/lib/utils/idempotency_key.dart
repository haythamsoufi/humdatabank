import 'dart:convert';

import 'package:uuid/uuid.dart';

/// Request header the backend reads on additive writes (quiz score, indicator
/// suggestion, admin push). See Backoffice `app/utils/mobile/idempotency.py`.
const String idempotencyKeyHeader = 'Idempotency-Key';

/// A fresh opaque key (a UUID v4 is 36 characters, inside the server's 8-128 limit).
String newIdempotencyKey() => const Uuid().v4();

/// One key per user action: the same key is reused while that action is retried
/// (a lost response, a 5xx, a timeout) so the server applies the write once, and a
/// new key is issued once the action finished ([clear]) or its input changed.
class IdempotencyKeyHolder {
  String? _key;
  String? _fingerprint;

  /// The key for the action described by [payload]. A different payload is a
  /// different action and gets a new key.
  String keyFor(Object? payload) {
    final fingerprint = jsonEncode(payload);
    if (_key == null || _fingerprint != fingerprint) {
      _key = newIdempotencyKey();
      _fingerprint = fingerprint;
    }
    return _key!;
  }

  /// Forget the key (the action succeeded or was rejected for good).
  void clear() {
    _key = null;
    _fingerprint = null;
  }

  /// The key currently held, if any (for tests and diagnostics).
  String? get current => _key;
}
