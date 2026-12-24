import 'dart:convert';

import 'package:dio/dio.dart';

/// Coarse classification of every failure the API layer can produce.
///
/// [warmingUp] is not a failure of the request but of the *deployment*: the
/// free-tier backend (Render Free) is asleep and has not answered yet. It is a
/// separate value instead of a string match so the UI can branch on it.
enum ApiErrorKind {
  network,
  timeout,
  warmingUp,
  notFound,
  rateLimited,
  server,
  badResponse,
  cancelled,
  unknown,
}

/// Uniform, user-presentable transport error.
class ApiException implements Exception {
  const ApiException(this.kind, this.message, {this.statusCode, this.detail});

  /// Shared text for [ApiErrorKind.warmingUp]. The screens render their own
  /// localised equivalent; this is the fallback used by non-UI callers (the
  /// reader controller stores messages, for example).
  static const String warmingUpMessage =
      'Сервер просыпается, это может занять до 30 секунд.';

  final ApiErrorKind kind;

  /// User-facing, already localised-ish.
  final String message;

  final int? statusCode;

  /// Raw `detail` from the backend envelope.
  final String? detail;

  /// Maps a raw [DioException] onto the shared taxonomy.
  factory ApiException.fromDio(DioException error) {
    switch (error.type) {
      case DioExceptionType.connectionTimeout:
      case DioExceptionType.sendTimeout:
      case DioExceptionType.receiveTimeout:
      // `transformTimeout` появился в dio 5.5 (таймаут декодирования ответа).
      case DioExceptionType.transformTimeout:
        return const ApiException(
          ApiErrorKind.timeout,
          'Сервер не ответил вовремя. Проверьте соединение и повторите попытку.',
        );
      case DioExceptionType.connectionError:
        return const ApiException(
          ApiErrorKind.network,
          'Не удалось подключиться к серверу. Проверьте адрес и сеть.',
        );
      case DioExceptionType.badCertificate:
        return const ApiException(
          ApiErrorKind.network,
          'Не удалось проверить сертификат сервера.',
        );
      case DioExceptionType.cancel:
        return const ApiException(ApiErrorKind.cancelled, 'Запрос отменён.');
      case DioExceptionType.badResponse:
        final response = error.response;
        if (response != null) {
          return ApiException.fromResponse(response.statusCode ?? 0, response.data);
        }
        return const ApiException(ApiErrorKind.badResponse, 'Сервер вернул некорректный ответ.');
      case DioExceptionType.unknown:
        final cause = error.error;
        if (cause is ApiException) return cause;
        return ApiException(ApiErrorKind.unknown, 'Неизвестная ошибка сети.', detail: error.message);
    }
  }

  /// Maps a non-2xx HTTP status plus its (already decoded) body.
  factory ApiException.fromResponse(int statusCode, Object? body) {
    final detail = _detailOf(body);

    // Render Free отдаёт 503 со СВОЕЙ HTML-страницей загрузки, пока инстанс
    // поднимается после сна (и со страницей «сервис недоступен», пока он
    // остановлен). Это не ошибка сервера, а холодный старт: правильная реакция —
    // показать «сервер просыпается» и повторить запрос, а не ErrorView.
    //
    // Признак надёжный: собственный 503 бэкенда всегда приходит JSON-конвертом
    // `{"detail": …}` (см. app/core/errors.py), поэтому неразобранное в Map
    // тело — это страница Render, а не наш ответ.
    if (statusCode == 503 && !_isJsonEnvelope(body)) {
      return ApiException(
        ApiErrorKind.warmingUp,
        warmingUpMessage,
        statusCode: statusCode,
        detail: detail,
      );
    }

    final kind = _kindOf(statusCode);
    return ApiException(
      kind,
      _messageFor(kind, statusCode, detail),
      statusCode: statusCode,
      detail: detail,
    );
  }

  /// Тело — JSON-конверт нашего API (`{"detail": …}`), а не HTML/текст Render.
  ///
  /// Dio отдаёт HTML строкой, поэтому `Map` — это разобранный JSON, а строка,
  /// начинающаяся с `{`, — ещё не разобранный, но всё же наш конверт.
  static bool _isJsonEnvelope(Object? body) {
    if (body is Map) return true;
    if (body is String) {
      final trimmed = body.trim();
      return trimmed.startsWith('{') && trimmed.endsWith('}');
    }
    return false;
  }

  /// network | timeout | server | rateLimited.
  bool get isRetryable =>
      kind == ApiErrorKind.network ||
      kind == ApiErrorKind.timeout ||
      kind == ApiErrorKind.warmingUp ||
      kind == ApiErrorKind.server ||
      kind == ApiErrorKind.rateLimited;

  /// The backend is waking up after its free-tier sleep; retrying in a moment
  /// is the correct reaction, so this must never be shown as a plain error.
  bool get isWarmingUp => kind == ApiErrorKind.warmingUp;

  @override
  String toString() {
    final buffer = StringBuffer('ApiException(${kind.name}: $message');
    if (statusCode != null) buffer.write(', statusCode: $statusCode');
    if (detail != null && detail!.isNotEmpty) buffer.write(', detail: $detail');
    buffer.write(')');
    return buffer.toString();
  }

  static ApiErrorKind _kindOf(int statusCode) {
    if (statusCode == 404) return ApiErrorKind.notFound;
    if (statusCode == 429) return ApiErrorKind.rateLimited;
    if (statusCode == 408 || statusCode == 504) return ApiErrorKind.timeout;
    if (statusCode >= 500) return ApiErrorKind.server;
    if (statusCode == 0) return ApiErrorKind.network;
    if (statusCode == 499) return ApiErrorKind.cancelled;
    return ApiErrorKind.badResponse;
  }

  static String _messageFor(ApiErrorKind kind, int statusCode, [String? detail]) {
    switch (kind) {
      case ApiErrorKind.network:
        return 'Нет соединения с сервером.';
      case ApiErrorKind.timeout:
        return 'Сервер не ответил вовремя.';
      case ApiErrorKind.warmingUp:
        return warmingUpMessage;
      case ApiErrorKind.notFound:
        return 'Запрашиваемые данные не найдены.';
      case ApiErrorKind.rateLimited:
        return 'Слишком много запросов. Попробуйте позже.';
      case ApiErrorKind.server:
        final base = 'Ошибка на стороне сервера ($statusCode).';
        // Собственный 503 бэкенда (например, разомкнутый предохранитель
        // источника) приходит с человекочитаемым `detail`. Без него
        // пользователь видит голый код и не понимает, что произошло.
        if (detail != null && detail.isNotEmpty) return '$base $detail';
        return base;
      case ApiErrorKind.badResponse:
        return 'Сервер отклонил запрос ($statusCode).';
      case ApiErrorKind.cancelled:
        return 'Запрос отменён.';
      case ApiErrorKind.unknown:
        return 'Неизвестная ошибка.';
    }
  }

  /// Pulls the backend `detail` (or a `message`/`error` fallback) out of a response body.
  static String? _detailOf(Object? body) {
    if (body == null) return null;

    Object? raw = body;
    if (raw is String) {
      final trimmed = raw.trim();
      if (trimmed.isEmpty) return null;
      try {
        raw = jsonDecode(trimmed);
      } on FormatException {
        return trimmed;
      }
    }

    if (raw is Map) {
      final value = raw['detail'] ?? raw['message'] ?? raw['error'];
      if (value == null) return null;
      if (value is String) return value.isEmpty ? null : value;
      if (value is List) {
        // FastAPI validation errors arrive as a list of objects:
        // [{"loc": ["body","page"], "msg": "field required", "type": "missing"}]
        // Show the first human-readable message instead of the raw list.
        final messages = value
            .whereType<Map>()
            .map((e) => e['msg'] ?? e['message'] ?? e['detail'])
            .whereType<Object>()
            .map((e) => e.toString())
            .where((e) => e.isNotEmpty)
            .toList(growable: false);
        if (messages.isEmpty) return null;
        return messages.length == 1
            ? messages.first
            : '${messages.first} (+${messages.length - 1})';
      }
      if (value is Map) {
        final nested = value['message'] ?? value['msg'] ?? value['detail'];
        if (nested != null) return nested.toString();
      }
      return value.toString();
    }

    if (raw is List && raw.isNotEmpty) return raw.first.toString();
    return null;
  }
}
