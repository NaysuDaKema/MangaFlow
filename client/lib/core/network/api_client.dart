import 'dart:convert';

import 'package:dio/dio.dart';
import 'package:flutter/foundation.dart';
import 'package:mangaflow/core/config/app_config.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/endpoints.dart';

/// One raw HTTP answer: status, response headers we care about and the decoded
/// JSON body.
///
/// Needed by the v2 sync client, where `304 Not Modified` and the `ETag` value
/// are part of the contract (`docs/CONTRACTS.md` §1.7) rather than errors, and
/// where `POST /sync/push` reports an optimistic-locking conflict.
class ApiResponse {
  const ApiResponse({
    required this.statusCode,
    this.etag,
    this.data = const <String, dynamic>{},
  });

  final int statusCode;

  /// Normalised `ETag` response header, quotes stripped, or null.
  final String? etag;

  /// Decoded body; empty for `304`.
  final Map<String, dynamic> data;

  bool get isSuccess => statusCode >= 200 && statusCode < 300;

  /// `304 Not Modified` — only reachable from the conditional helpers.
  bool get isNotModified => statusCode == 304;

  /// Reached the endpoint and got an answer, whatever the status.
  bool get hasEtag => etag != null && etag!.isNotEmpty;

  @override
  String toString() => 'ApiResponse($statusCode, etag: $etag)';
}

/// Thin, typed REST client around [Dio].
///
/// Security: the bearer token, the `Authorization` header and full upstream URLs are
/// never written to the log — only the request method and the target host.
class ApiClient {
  ApiClient({
    required String baseUrl,
    Dio? dio,
    Duration? warmUpThreshold,
  })  : _baseUrl = _normalise(baseUrl),
        _dio = dio ?? Dio(),
        _warmUpThreshold = warmUpThreshold ?? ApiClient.warmUpThreshold {
    _dio.options
      ..connectTimeout = connectTimeout
      ..sendTimeout = sendTimeout
      ..receiveTimeout = receiveTimeout
      ..responseType = ResponseType.json;
  }

  /// Timeouts are sized for the Render Free deployment target, which **sleeps
  /// after 15 minutes of inactivity** and needs up to 50 seconds to answer the
  /// first request after such a sleep.
  ///
  /// The proxy accepts the TCP connection immediately, so the waiting happens
  /// *after* the request is on the wire — a short connect timeout would only
  /// fire on a slow mobile handshake and be reported as "no connection":
  ///
  /// - connect: 30 s (was 10 s) — 3× the old value, comfortable for a cold TLS
  ///   handshake on mobile, and still far below an OS-level socket timeout;
  /// - send: 60 s (was 30 s) — above the 45 s floor the wake-up window needs;
  /// - receive: 60 s (was 45 s) — this is the timeout a sleeping instance
  ///   actually hits, so it must outlast the whole 30 s wake-up window.
  ///
  /// No timeout therefore fires before 45 s, which is what keeps a cold start
  /// from turning into a user-visible error.
  static const Duration connectTimeout = Duration(seconds: 30);
  static const Duration sendTimeout = Duration(seconds: 60);
  // Render документирует подъём уснувшего бесплатного инстанса как «около
  // минуты» (docs/free.md: "This process takes about one minute"), а панель
  // Render пишет про «50 seconds or more». 60 с — ровно на границе, поэтому
  // держим двукратный запас: иначе первый запрос после простоя превращается
  // в ошибку, хотя сервер просто ещё не поднялся.
  static const Duration receiveTimeout = Duration(seconds: 120);

  /// A transport failure that took at least this long is read as "the free
  /// instance is still waking up" rather than as a hard failure.
  static const Duration warmUpThreshold = Duration(seconds: 3);

  static const List<String> _absoluteSchemes = <String>['http://', 'https://', 'file://'];

  final Dio _dio;
  final Duration _warmUpThreshold;
  String _baseUrl;
  String? _token;

  /// `true` once any HTTP answer — including a `4xx`/`5xx` — has arrived from
  /// this base URL. An answered request proves the instance is awake, so a later
  /// fast transport failure is a real error, not a wake-up.
  bool _serverAnswered = false;

  /// `true` when a transport failure has already happened on this client. Used
  /// by [looksLikeWarmUp]: only the *first* fast failure can be the cold start.
  bool _transportFailureSeen = false;

  /// The last diagnosed failure was a cold-start wake-up.
  bool _warmingUp = false;

  /// `true` once the backend answered at least one request in this session.
  bool get serverAnswered => _serverAnswered;

  /// `true` while the last classified failure was [ApiErrorKind.warmingUp].
  bool get isWarmingUp => _warmingUp;

  /// The threshold this instance uses (overridable in tests).
  Duration get warmUpDetectionThreshold => _warmUpThreshold;

  /// `true` when [kind] plus the request timing mean "the free instance is
  /// still waking up" rather than a genuine failure.
  ///
  /// Render Free sleeps after 15 minutes idle and needs up to 50 s for the first
  /// answer. While it wakes, the proxy holds the connection open, so the
  /// failure arrives as a timeout or a connection error — never as an HTTP
  /// status. A 5xx (or any other status) means the instance answered and is
  /// therefore **not** a wake-up.
  ///
  /// The rule, matching the product requirement:
  /// - the request ran for at least [threshold] and failed on the transport, or
  /// - it is the first transport failure of this client and the server has
  ///   never answered — nothing to compare the failure against yet.
  static bool looksLikeWarmUp({
    required ApiErrorKind kind,
    required Duration elapsed,
    required bool serverAnswered,
    required bool transportFailureSeen,
    Duration threshold = warmUpThreshold,
  }) {
    if (kind != ApiErrorKind.timeout && kind != ApiErrorKind.network) {
      return false;
    }
    if (elapsed >= threshold) {
      return true;
    }
    return !serverAnswered && !transportFailureSeen;
  }

  /// Always normalised, never ends with '/'.
  String get baseUrl => _baseUrl;

  void setBaseUrl(String baseUrl) {
    _baseUrl = _normalise(baseUrl);
  }

  void setToken(String? token) {
    _token = (token == null || token.isEmpty) ? null : token;
  }

  bool get hasToken => _token != null;

  /// GET `/health`. Returns `false` instead of throwing.
  Future<bool> ping() async {
    try {
      await health();
      return true;
    } catch (_) {
      return false;
    }
  }

  /// `GET /health` — the versioned path (`/api/v1/health`, which the rate limiter
  /// exempts); the backend also serves the unversioned alias `/health` for
  /// container probes (`backend/app/main.py`), and the payload is identical.
  ///
  /// Used as the cold-start probe: `/health` never fails on the backend side, so
  /// any transport failure here means the instance is still asleep or waking.
  Future<Map<String, dynamic>> health() => getJson(Endpoints.health);

  Future<Map<String, dynamic>> getJson(
    String path, {
    Map<String, dynamic>? query,
    CancelToken? cancelToken,
  }) async {
    final response = await _perform(
      method: 'GET',
      url: path,
      query: _cleanQuery(query),
      cancelToken: cancelToken,
    );
    return _asMap(response.data);
  }

  /// Accepts a bare JSON array (`[...]`) or an envelope (`{"items": [...]}`).
  Future<List<dynamic>> getJsonList(
    String path, {
    Map<String, dynamic>? query,
    CancelToken? cancelToken,
  }) async {
    final response = await _perform(
      method: 'GET',
      url: path,
      query: _cleanQuery(query),
      cancelToken: cancelToken,
    );
    return _asList(response.data);
  }

  Future<Map<String, dynamic>> postJson(
    String path, {
    Object? body,
    CancelToken? cancelToken,
  }) async {
    final response = await _perform(
      method: 'POST',
      url: path,
      body: body,
      cancelToken: cancelToken,
    );
    return _asMap(response.data);
  }

  Future<Map<String, dynamic>> putJson(
    String path, {
    Object? body,
    CancelToken? cancelToken,
  }) async {
    final response = await _perform(
      method: 'PUT',
      url: path,
      body: body,
      cancelToken: cancelToken,
    );
    return _asMap(response.data);
  }

  Future<Map<String, dynamic>> deleteJson(
    String path, {
    Map<String, dynamic>? query,
    CancelToken? cancelToken,
  }) async {
    final response = await _perform(
      method: 'DELETE',
      url: path,
      query: _cleanQuery(query),
      cancelToken: cancelToken,
    );
    return _asMap(response.data);
  }

  /// PATCH with a JSON body — `PATCH /subscriptions/{title_id}`.
  Future<Map<String, dynamic>> patchJson(
    String path, {
    Object? body,
    CancelToken? cancelToken,
  }) async {
    final response = await _perform(
      method: 'PATCH',
      url: path,
      body: body,
      cancelToken: cancelToken,
    );
    return _asMap(response.data);
  }

  /// Generic JSON request that surfaces status and `ETag` instead of hiding them.
  ///
  /// [ifNoneMatch] / [ifMatch] implement the conditional-request contract:
  /// - `GET` with `If-None-Match` answers `304` with no body;
  /// - `POST` with `If-Match` answers `412` when the revision moved on.
  ///
  /// `304` is returned as [ApiResponse.isNotModified] rather than thrown; every
  /// other non-2xx status still raises [ApiException], so callers keep the v1
  /// error taxonomy.
  Future<ApiResponse> sendJson(
    String method,
    String path, {
    Object? body,
    Map<String, dynamic>? query,
    String? ifNoneMatch,
    String? ifMatch,
    Map<String, String>? extraHeaders,
    CancelToken? cancelToken,
  }) async {
    final headers = <String, String>{
      if (ifNoneMatch != null && ifNoneMatch.isNotEmpty)
        'If-None-Match': ifNoneMatch,
      if (ifMatch != null && ifMatch.isNotEmpty) 'If-Match': ifMatch,
      ...?extraHeaders,
    };

    final response = await _perform(
      method: method,
      url: path,
      query: _cleanQuery(query),
      body: body,
      cancelToken: cancelToken,
      extraHeaders: headers.isEmpty ? null : headers,
      allowNotModified: true,
    );

    final status = response.statusCode ?? 0;
    if (status == 304) {
      return ApiResponse(
        statusCode: status,
        etag: _etagOf(response.headers),
      );
    }
    return ApiResponse(
      statusCode: status,
      etag: _etagOf(response.headers),
      data: _asMap(response.data),
    );
  }

  /// `GET` with `If-None-Match` (`docs/CONTRACTS.md` §1.7).
  Future<ApiResponse> getConditional(
    String path, {
    String? etag,
    Map<String, dynamic>? query,
    CancelToken? cancelToken,
  }) =>
      sendJson(
        'GET',
        path,
        query: query,
        ifNoneMatch: etag,
        cancelToken: cancelToken,
      );

  /// `POST` with `If-Match` — optimistic locking for `/sync/push`.
  Future<ApiResponse> postConditional(
    String path, {
    Object? body,
    String? etag,
    CancelToken? cancelToken,
  }) =>
      sendJson(
        'POST',
        path,
        body: body,
        ifMatch: etag,
        cancelToken: cancelToken,
      );

  /// `multipart/form-data` upload — `POST /plugins/install`
  /// (`manifest.json` + `module.wasm` / `index.js`).
  ///
  /// [files] maps the form field name to the raw file bytes and the file name
  /// the backend expects.
  Future<Map<String, dynamic>> postMultipart(
    String path, {
    required Map<String, ({List<int> bytes, String filename})> files,
    Map<String, String> fields = const <String, String>{},
    CancelToken? cancelToken,
  }) async {
    final form = FormData();
    fields.forEach((key, value) => form.fields.add(MapEntry(key, value)));
    files.forEach((field, file) {
      form.files.add(
        MapEntry(
          field,
          MultipartFile.fromBytes(file.bytes, filename: file.filename),
        ),
      );
    });

    final response = await _perform(
      method: 'POST',
      url: path,
      body: form,
      cancelToken: cancelToken,
    );
    return _asMap(response.data);
  }

  Future<Uint8List> getBytes(String url, {CancelToken? cancelToken}) async {
    final response = await _perform(
      method: 'GET',
      url: url,
      cancelToken: cancelToken,
      responseType: ResponseType.bytes,
    );

    final data = response.data;
    if (data == null) {
      throw const ApiException(ApiErrorKind.badResponse, 'Сервер вернул пустой ответ.');
    }
    if (data is Uint8List) return data;
    if (data is List<int>) return Uint8List.fromList(data);
    if (data is List) return Uint8List.fromList(data.cast<int>());
    throw const ApiException(ApiErrorKind.badResponse, 'Сервер вернул не бинарные данные.');
  }

  /// `/api/v1` + path, or an absolute URL passed through unchanged.
  String absoluteUrl(String pathOrUrl) {
    final value = pathOrUrl.trim();
    if (_absoluteSchemes.any(value.startsWith)) return pathOrUrl;
    if (value == Endpoints.apiPrefix || value.startsWith('${Endpoints.apiPrefix}/')) {
      return '$baseUrl$value';
    }
    if (value.startsWith('/')) return '$baseUrl${Endpoints.apiPrefix}$value';
    return '$baseUrl/$value';
  }

  void close() {
    _dio.close(force: true);
  }

  // ---------------------------------------------------------------------------

  static String _normalise(String raw) {
    final normalised = AppConfig.normaliseBaseUrl(raw);
    if (normalised != null) return normalised;

    var value = raw.trim();
    while (value.endsWith('/')) {
      value = value.substring(0, value.length - 1);
    }
    return value;
  }

  Map<String, dynamic> _headers() {
    final headers = <String, dynamic>{'Accept': 'application/json'};
    final token = _token;
    if (token != null) headers['Authorization'] = 'Bearer $token';
    return headers;
  }

  /// Drops `null`, `''` and empty collections before the request is built.
  static Map<String, dynamic>? _cleanQuery(Map<String, dynamic>? query) {
    if (query == null || query.isEmpty) return null;
    final cleaned = <String, dynamic>{};
    query.forEach((key, value) {
      if (value == null) return;
      if (value is String && value.isEmpty) return;
      if (value is Iterable && value.isEmpty) return;
      if (value is Map && value.isEmpty) return;
      cleaned[key] = value;
    });
    return cleaned.isEmpty ? null : cleaned;
  }

  Future<Response<dynamic>> _perform({
    required String method,
    required String url,
    Map<String, dynamic>? query,
    Object? body,
    CancelToken? cancelToken,
    Map<String, String>? extraHeaders,
    bool allowNotModified = false,
    ResponseType responseType = ResponseType.json,
  }) async {
    final target = absoluteUrl(url);
    _log('$method ${_hostOf(target)}');

    final headers = _headers();
    if (extraHeaders != null) headers.addAll(extraHeaders);

    final stopwatch = Stopwatch()..start();
    try {
      final response = await _dio.request<dynamic>(
        target,
        data: body,
        queryParameters: query,
        cancelToken: cancelToken,
        options: Options(
          method: method,
          headers: headers,
          responseType: responseType,
          // `304` is a successful answer for a conditional GET, so it must not
          // be turned into a `badResponse` DioException.
          validateStatus: allowNotModified
              ? (int? status) =>
                    status == 304 || (status != null && status >= 200 && status < 300)
              : null,
        ),
      );
      // Any answer at all — even `404`/`503` — proves the instance is awake.
      _serverAnswered = true;
      _warmingUp = false;
      return response;
    } on DioException catch (error) {
      stopwatch.stop();
      _log('$method ${_hostOf(target)} failed: ${error.type.name}');

      final answeredBefore = _serverAnswered;
      if (error.response != null) {
        _serverAnswered = true;
      }

      final api = ApiException.fromDio(error);
      if (looksLikeWarmUp(
        kind: api.kind,
        elapsed: stopwatch.elapsed,
        serverAnswered: answeredBefore,
        transportFailureSeen: _transportFailureSeen,
        threshold: _warmUpThreshold,
      )) {
        // A sleeping Render Free instance is not an error: rethrow the dedicated
        // kind so the UI shows «сервер просыпается» instead of an ErrorView.
        _transportFailureSeen = true;
        _warmingUp = true;
        throw ApiException(
          ApiErrorKind.warmingUp,
          ApiException.warmingUpMessage,
          detail: api.detail,
        );
      }

      if (api.kind == ApiErrorKind.timeout || api.kind == ApiErrorKind.network) {
        _transportFailureSeen = true;
      }
      _warmingUp = false;
      throw api;
    } on ApiException {
      rethrow;
    } catch (error) {
      throw ApiException(ApiErrorKind.unknown, 'Непредвиденная ошибка запроса.', detail: '$error');
    }
  }

  /// `ETag` response header without the surrounding quotes, or null.
  static String? _etagOf(Headers headers) {
    final raw = headers.value('etag');
    if (raw == null) return null;
    var value = raw.trim();
    if (value.startsWith('W/')) value = value.substring(2).trim();
    if (value.length >= 2 && value.startsWith('"') && value.endsWith('"')) {
      value = value.substring(1, value.length - 1);
    }
    return value.isEmpty ? null : value;
  }

  static Map<String, dynamic> _asMap(Object? data) {
    if (data == null) return <String, dynamic>{};
    if (data is Map<String, dynamic>) return data;
    if (data is Map) {
      return data.map((key, value) => MapEntry(key.toString(), value));
    }
    if (data is String) {
      final decoded = _tryDecode(data);
      if (decoded is Map) {
        return decoded.map((key, value) => MapEntry(key.toString(), value));
      }
      if (data.trim().isEmpty) return <String, dynamic>{};
    }
    throw const ApiException(ApiErrorKind.badResponse, 'Сервер вернул некорректный ответ.');
  }

  static List<dynamic> _asList(Object? data) {
    if (data == null) return const <dynamic>[];
    if (data is List) return data;
    if (data is String) {
      final decoded = _tryDecode(data);
      if (decoded != null) return _asList(decoded);
      if (data.trim().isEmpty) return const <dynamic>[];
    }
    if (data is Map) {
      for (final key in const <String>['items', 'data', 'results']) {
        final value = data[key];
        if (value is List) return value;
      }
    }
    throw const ApiException(ApiErrorKind.badResponse, 'Сервер вернул некорректный список.');
  }

  static Object? _tryDecode(String source) {
    try {
      return jsonDecode(source);
    } on FormatException {
      return null;
    }
  }

  /// Host (and port) only — never the token and never the full upstream URL.
  static String _hostOf(String url) {
    final uri = Uri.tryParse(url);
    if (uri == null) return '<invalid-url>';
    if (uri.host.isEmpty) return uri.path.isEmpty ? '<relative>' : uri.path;
    return uri.hasPort ? '${uri.host}:${uri.port}' : uri.host;
  }

  static void _log(String message) {
    if (kDebugMode) debugPrint('[ApiClient] $message');
  }
}
