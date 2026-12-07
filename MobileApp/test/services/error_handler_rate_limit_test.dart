import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:hum_databank_app/services/error_handler.dart';

http.Response _response(int status, Object body, {Map<String, String>? headers}) =>
    http.Response(jsonEncode(body), status, headers: headers ?? const {});

void main() {
  final handler = ErrorHandler();

  group('429 becomes a RateLimitError with the server wait', () {
    test('Retry-After header wins over the body', () {
      final error = handler.parseError(
        error: 'rate limited',
        response: _response(
          429,
          {
            'success': false,
            'error': 'Too many requests.',
            'message': 'Too many requests.',
            'error_code': 'RATE_LIMIT_EXCEEDED',
            'retry_after': 600,
          },
          headers: {'retry-after': '45'},
        ),
      );
      expect(error, isA<RateLimitError>());
      expect((error as RateLimitError).retryAfter, const Duration(seconds: 45));
      expect(error.getUserMessage(), contains('45 seconds'));
    });

    test('falls back to the body, then to a short default', () {
      final fromBody = handler.parseError(
        error: 'rate limited',
        response: _response(429, {'success': false, 'retry_after': 120}),
      ) as RateLimitError;
      expect(fromBody.retryAfter, const Duration(seconds: 120));

      final fallback = handler.parseError(
        error: 'rate limited',
        response: _response(429, {'success': false}),
      ) as RateLimitError;
      expect(fallback.retryAfter, const Duration(seconds: 60));
    });

    test('a non-JSON 429 body still yields the header wait', () {
      final error = handler.parseError(
        error: 'rate limited',
        response: http.Response('<html>slow down</html>', 429,
            headers: {'retry-after': '10'}),
      ) as RateLimitError;
      expect(error.retryAfter, const Duration(seconds: 10));
    });
  });

  group('RateLimitError retry policy', () {
    test('short waits are retried automatically, long ones are not', () {
      final short = RateLimitError(
          message: 'x', retryAfter: const Duration(seconds: 5));
      final long = RateLimitError(
          message: 'x', retryAfter: const Duration(hours: 1));
      expect(short.isRetryable, isTrue);
      expect(long.isRetryable, isFalse);
      expect(long.getUserMessage(), contains('60 minutes'));
    });
  });
}
