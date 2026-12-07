import 'dart:convert';

/// Helpers for `/api/mobile/v1` JSON and legacy Flask `json_ok` shapes.
///
/// Mobile success envelope: `{ "success": true, "data": ... }`
/// See Backoffice `app/utils/mobile/mobile_responses.py`.

Map<String, dynamic> decodeJsonObject(String body) {
  final decoded = jsonDecode(body);
  if (decoded is! Map<String, dynamic>) {
    throw const FormatException('Expected JSON object');
  }
  return decoded;
}

/// Human-readable text of an error body, wherever the server put it.
///
/// `/api/mobile/v1` errors carry the same text in `error` and `message`
/// (`{success:false, error, message, error_code}`); older routes and the
/// Flask global handlers may send only one of them, and `error` may be a title
/// while `message` has the detail. Every client reads errors through this one
/// parser so a missing key never degrades to a generic fallback.
///
/// Order: `message`, then `error` (when it is a string), then `detail`; blank
/// values are skipped. Returns [fallback] when none is usable.
String mobileErrorMessage(Object? body, {String fallback = ''}) {
  if (body is! Map) return fallback;
  for (final key in const ['message', 'error', 'detail']) {
    final raw = body[key];
    if (raw is String && raw.trim().isNotEmpty) return raw.trim();
  }
  return fallback;
}

/// Machine-readable `error_code` as a string (the server sends strings on the
/// mobile surface; some global handlers send the HTTP status integer).
String? mobileErrorCode(Object? body) {
  if (body is! Map) return null;
  final raw = body['error_code'];
  if (raw == null) return null;
  final text = raw.toString().trim();
  return text.isEmpty ? null : text;
}

/// Whole seconds from a `Retry-After` header, or `null` when the header is absent,
/// not a positive integer (HTTP-date values are not interpreted) or blank.
int? mobileRetryAfterHeaderSeconds(String? retryAfterHeader) {
  final seconds = int.tryParse((retryAfterHeader ?? '').trim());
  return seconds != null && seconds > 0 ? seconds : null;
}

/// Seconds to wait after a 429: the `Retry-After` header when present and
/// numeric, else the body's `retry_after`, else [fallbackSeconds] (short, so a
/// missing hint never locks the UI for an hour).
int mobileRetryAfterSeconds(
  Object? body, {
  String? retryAfterHeader,
  int fallbackSeconds = 60,
}) {
  final fromHeader = mobileRetryAfterHeaderSeconds(retryAfterHeader);
  if (fromHeader != null) return fromHeader;
  if (body is Map) {
    final raw = body['retry_after'];
    final fromBody = raw is num ? raw.toInt() : int.tryParse('${raw ?? ''}');
    if (fromBody != null && fromBody > 0) return fromBody;
  }
  return fallbackSeconds;
}

bool mobileResponseIsSuccess(Map<String, dynamic> root) {
  return root['status'] == 'success' || root['success'] == true;
}

/// Strict [mobile_ok]: returns [root['data']] when the response is successful
/// and `data` is a [Map]. Otherwise returns `null`.
Map<String, dynamic>? unwrapMobileDataMap(Map<String, dynamic> root) {
  if (!mobileResponseIsSuccess(root)) return null;
  final data = root['data'];
  return data is Map<String, dynamic> ? data : null;
}

/// Public/read-only endpoints that always store the payload under `data` as a map.
Map<String, dynamic> mobileDataMapLoose(Map<String, dynamic> root) {
  final data = root['data'];
  if (data is Map<String, dynamic>) return data;
  return {};
}

/// List stored on `meta` (catalogs returned next to a page of rows).
List<dynamic> mobileMetaList(Map<String, dynamic> root, String key) {
  final meta = root['meta'];
  if (meta is! Map) return const [];
  final raw = meta[key];
  if (raw is List) return raw;
  return const [];
}

/// `meta.total_pages` from [mobile_paginated]. Missing meta is a single page.
int mobileTotalPages(Map<String, dynamic> root) {
  final meta = root['meta'];
  if (meta is Map) {
    final raw = meta['total_pages'];
    if (raw is int && raw > 0) return raw;
    final parsed = int.tryParse('${raw ?? ''}');
    if (parsed != null && parsed > 0) return parsed;
  }
  return 1;
}

List<Map<String, dynamic>> mobileDataMaps(Map<String, dynamic> root) {
  return mobileDataListLoose(root)
      .whereType<Map>()
      .map((row) => Map<String, dynamic>.from(row))
      .toList();
}

/// List payload under `data` (e.g. paginated indicator bank).
List<dynamic> mobileDataListLoose(Map<String, dynamic> root) {
  final data = root['data'];
  if (data is List<dynamic>) return data;
  if (data is List) return List<dynamic>.from(data);
  return [];
}

/// Single-indicator detail: prefer `data.indicator`, then `data`, then the root map.
Map<String, dynamic> resolveIndicatorDetailPayload(Map<String, dynamic> root) {
  final rawData = root['data'];
  if (rawData is Map<String, dynamic>) {
    final inner = rawData['indicator'];
    if (inner is Map<String, dynamic>) {
      return inner;
    }
    return rawData;
  }
  return root;
}

/// Access-requests style: `data` map when present, else top-level map.
Map<String, dynamic> mobileNestedDataOrRootMap(Map<String, dynamic> decoded) {
  final data = decoded['data'];
  if (data is Map<String, dynamic>) return data;
  return decoded;
}

/// Admin dashboard stats / activity: payload may live under `data` or merged at top level
/// (Flask `json_ok` vs `mobile_ok`).
Map<String, dynamic> mergeMobileOrJsonOkPayload(Map<String, dynamic> decoded) {
  if (!mobileResponseIsSuccess(decoded)) {
    return {};
  }
  final nested = decoded['data'];
  final map = Map<String, dynamic>.from(
    nested is Map ? nested as Map<String, dynamic> : decoded,
  );
  if (nested is! Map) {
    map.remove('success');
    map.remove('status');
    map.remove('message');
  }
  return map;
}
