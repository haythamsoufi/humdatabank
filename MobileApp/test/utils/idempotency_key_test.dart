import 'package:flutter_test/flutter_test.dart';
import 'package:hum_databank_app/utils/idempotency_key.dart';

/// The backend accepts `Idempotency-Key` values of 8-128 characters from
/// `[A-Za-z0-9._:-]` (Backoffice `app/utils/mobile/idempotency.py`).
final RegExp _serverKeyPattern = RegExp(r'^[A-Za-z0-9._:\-]{8,128}$');

void main() {
  group('newIdempotencyKey', () {
    test('matches the server key format and is unique', () {
      final keys = {for (var i = 0; i < 50; i++) newIdempotencyKey()};
      expect(keys.length, 50);
      for (final key in keys) {
        expect(_serverKeyPattern.hasMatch(key), isTrue, reason: key);
      }
    });

    test('header name is the one the server reads', () {
      expect(idempotencyKeyHeader, 'Idempotency-Key');
    });
  });

  group('IdempotencyKeyHolder', () {
    test('reuses the key while the same action is retried', () {
      final holder = IdempotencyKeyHolder();
      final first = holder.keyFor({'score': 7});
      expect(holder.keyFor({'score': 7}), first);
      expect(holder.current, first);
    });

    test('a different payload is a different action', () {
      final holder = IdempotencyKeyHolder();
      final first = holder.keyFor({'score': 7});
      expect(holder.keyFor({'score': 8}), isNot(first));
    });

    test('clear() ends the action: the next one gets a new key', () {
      final holder = IdempotencyKeyHolder();
      final first = holder.keyFor(['title', 'body']);
      holder.clear();
      expect(holder.current, isNull);
      expect(holder.keyFor(['title', 'body']), isNot(first));
    });
  });
}
