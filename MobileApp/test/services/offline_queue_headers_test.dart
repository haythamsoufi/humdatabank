import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:hum_databank_app/services/offline_queue_service.dart';

Map<String, dynamic> _row({Object? headers = const _Absent()}) {
  final row = <String, dynamic>{
    'id': 7,
    'method': 'POST',
    'endpoint': '/api/mobile/v1/quiz/submit-score',
    'query_params': null,
    'body': jsonEncode({'score': 10}),
    'include_auth': 1,
    'content_type': 'application/json',
    'owner_key': 'user:1',
    'created_at': '2026-01-01T00:00:00.000',
    'retry_count': 0,
    'error_message': null,
  };
  if (headers is! _Absent) row['headers'] = headers;
  return row;
}

class _Absent {
  const _Absent();
}

void main() {
  group('sanitizeQueuedHeaders', () {
    test('keeps Idempotency-Key and drops credentials/session headers', () {
      final safe = sanitizeQueuedHeaders({
        'Idempotency-Key': 'abc12345-key',
        'Authorization': 'Bearer secret.jwt',
        'authorization': 'Bearer other',
        'Cookie': 'session=abc',
        'X-CSRFToken': 'csrf',
        'X-Device-Token': 'dev',
        'X-App-Version': '1.2.3',
        'X-Api-Key': 'k',
        'X-Session-Id': 's',
        'X-Custom-Secret': 'x',
      });
      expect(safe, {'Idempotency-Key': 'abc12345-key'});
    });

    test('keeps benign custom headers', () {
      final safe = sanitizeQueuedHeaders({
        'Idempotency-Key': 'abc12345-key',
        'X-Client-Request-Id': 'req-1',
      });
      expect(safe, {
        'Idempotency-Key': 'abc12345-key',
        'X-Client-Request-Id': 'req-1',
      });
    });

    test('returns null when nothing is safe to store', () {
      expect(sanitizeQueuedHeaders(null), isNull);
      expect(sanitizeQueuedHeaders({}), isNull);
      expect(sanitizeQueuedHeaders({'Authorization': 'Bearer x'}), isNull);
    });
  });

  group('QueuedRequest headers persistence', () {
    test('round-trips the Idempotency-Key through toMap/fromMap', () {
      final original = QueuedRequest(
        method: 'POST',
        endpoint: '/api/mobile/v1/quiz/submit-score',
        body: {'score': 10},
        contentType: 'application/json',
        ownerKey: 'user:1',
        headers: {'Idempotency-Key': 'abc12345-key'},
      );
      final map = original.toMap();
      expect(jsonDecode(map['headers'] as String),
          {'Idempotency-Key': 'abc12345-key'});

      final restored = QueuedRequest.fromMap({...map, 'id': 3});
      expect(restored.headers, {'Idempotency-Key': 'abc12345-key'});
      expect(restored.body, {'score': 10});
    });

    test('never persists secret headers, even if passed to the constructor',
        () {
      final request = QueuedRequest(
        method: 'POST',
        endpoint: '/x',
        ownerKey: 'user:1',
        headers: {
          'Idempotency-Key': 'abc12345-key',
          'Authorization': 'Bearer secret.jwt',
          'Cookie': 'session=abc',
        },
      );
      final stored = request.toMap()['headers'] as String;
      expect(stored, isNot(contains('secret.jwt')));
      expect(stored, isNot(contains('session=abc')));
      expect(request.headers, {'Idempotency-Key': 'abc12345-key'});
    });

    test('stores null when there are no headers', () {
      final request =
          QueuedRequest(method: 'DELETE', endpoint: '/x', ownerKey: 'g');
      expect(request.toMap()['headers'], isNull);
    });

    test('rows queued before the column existed (key missing) still load', () {
      final restored = QueuedRequest.fromMap(_row());
      expect(restored.headers, isNull);
      expect(restored.method, 'POST');
      expect(restored.body, {'score': 10});
    });

    test('null or malformed stored headers load as null', () {
      expect(QueuedRequest.fromMap(_row(headers: null)).headers, isNull);
      expect(QueuedRequest.fromMap(_row(headers: '')).headers, isNull);
      expect(QueuedRequest.fromMap(_row(headers: 'not json')).headers, isNull);
      expect(QueuedRequest.fromMap(_row(headers: '[1,2]')).headers, isNull);
    });

    test('a stored secret header (tampered/legacy) is dropped on load', () {
      final restored = QueuedRequest.fromMap(_row(
        headers: jsonEncode({
          'Idempotency-Key': 'abc12345-key',
          'Authorization': 'Bearer leaked',
        }),
      ));
      expect(restored.headers, {'Idempotency-Key': 'abc12345-key'});
    });
  });
}
