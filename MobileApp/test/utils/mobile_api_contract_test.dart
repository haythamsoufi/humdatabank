import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:hum_databank_app/utils/mobile_api_json.dart';

/// Consumes the fixtures shared with Backoffice/tests/api/test_api_contracts.py.
/// The pytest side proves the server still produces these exact bodies; this side
/// proves the app's shared parsers read them.
void main() {
  final fixtureFile = File('test/fixtures/mobile_api_envelopes.json');
  final cases = (jsonDecode(fixtureFile.readAsStringSync())
          as Map<String, dynamic>)['cases'] as List<dynamic>;

  group('mobile API envelope fixtures', () {
    for (final raw in cases) {
      final c = raw as Map<String, dynamic>;
      final name = c['name'] as String;
      final body = c['body'];
      final expected = c['expect'] as Map<String, dynamic>;
      final headers = (c['headers'] as Map<String, dynamic>)
          .map((k, v) => MapEntry(k.toLowerCase(), v.toString()));

      test(name, () {
        if (expected.containsKey('error_message')) {
          expect(mobileErrorMessage(body, fallback: 'FALLBACK'),
              expected['error_message']);
          expect(mobileErrorCode(body), expected['error_code']);
        }
        if (expected.containsKey('retry_after_seconds')) {
          expect(
            mobileRetryAfterSeconds(body,
                retryAfterHeader: headers['retry-after']),
            expected['retry_after_seconds'],
          );
        }
        if (expected['success'] == true) {
          final root = body as Map<String, dynamic>;
          expect(mobileResponseIsSuccess(root), isTrue);
          if (expected.containsKey('total_pages')) {
            expect(mobileTotalPages(root), expected['total_pages']);
          }
        }
      });
    }
  });

  group('mobileErrorMessage', () {
    test('falls back when nothing usable', () {
      expect(mobileErrorMessage(<String, dynamic>{}, fallback: 'x'), 'x');
      expect(mobileErrorMessage(null, fallback: 'x'), 'x');
      expect(mobileErrorMessage('plain', fallback: 'x'), 'x');
    });
  });

  group('mobileRetryAfterHeaderSeconds', () {
    test('reads whole seconds, ignores everything else', () {
      expect(mobileRetryAfterHeaderSeconds('45'), 45);
      expect(mobileRetryAfterHeaderSeconds(' 7 '), 7);
      expect(mobileRetryAfterHeaderSeconds(null), isNull);
      expect(mobileRetryAfterHeaderSeconds(''), isNull);
      expect(mobileRetryAfterHeaderSeconds('0'), isNull);
      expect(mobileRetryAfterHeaderSeconds('Wed, 21 Oct 2026 07:28:00 GMT'),
          isNull);
    });
  });

  group('mobileRetryAfterSeconds', () {
    test('ignores a non-numeric header and a missing body', () {
      expect(mobileRetryAfterSeconds(null, retryAfterHeader: 'soon'), 60);
      expect(
          mobileRetryAfterSeconds(null,
              retryAfterHeader: 'soon', fallbackSeconds: 15),
          15);
    });
  });
}
