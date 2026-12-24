import 'package:flutter_test/flutter_test.dart';
import 'package:mangaflow/core/network/api_exception.dart';

Map<String, dynamic> _boom() => <String, dynamic>{'detail': 'boom'};

void main() {
  group('ApiException.fromResponse — status mapping', () {
    test('400 → badResponse, not retryable', () {
      final ApiException error = ApiException.fromResponse(400, _boom());
      expect(error.kind, ApiErrorKind.badResponse);
      expect(error.statusCode, 400);
      expect(error.detail, 'boom');
      expect(error.isRetryable, isFalse);
      expect(error.message.length > 0, isTrue);
    });

    test('404 → notFound, not retryable', () {
      final ApiException error = ApiException.fromResponse(404, _boom());
      expect(error.kind, ApiErrorKind.notFound);
      expect(error.statusCode, 404);
      expect(error.detail, 'boom');
      expect(error.isRetryable, isFalse);
    });

    test('409 → badResponse, not retryable', () {
      final ApiException error = ApiException.fromResponse(409, _boom());
      expect(error.kind, ApiErrorKind.badResponse);
      expect(error.statusCode, 409);
      expect(error.detail, 'boom');
      expect(error.isRetryable, isFalse);
    });

    test('422 → badResponse, not retryable', () {
      final ApiException error = ApiException.fromResponse(422, _boom());
      expect(error.kind, ApiErrorKind.badResponse);
      expect(error.statusCode, 422);
      expect(error.detail, 'boom');
      expect(error.isRetryable, isFalse);
    });

    test('429 → rateLimited, retryable', () {
      final ApiException error = ApiException.fromResponse(429, _boom());
      expect(error.kind, ApiErrorKind.rateLimited);
      expect(error.statusCode, 429);
      expect(error.detail, 'boom');
      expect(error.isRetryable, isTrue);
    });

    test('500 → server, retryable', () {
      final ApiException error = ApiException.fromResponse(500, _boom());
      expect(error.kind, ApiErrorKind.server);
      expect(error.statusCode, 500);
      expect(error.detail, 'boom');
      expect(error.isRetryable, isTrue);
      expect(error.message.contains('500'), isTrue);
    });

    test('503 → server, retryable', () {
      final ApiException error = ApiException.fromResponse(503, _boom());
      expect(error.kind, ApiErrorKind.server);
      expect(error.statusCode, 503);
      expect(error.detail, 'boom');
      expect(error.isRetryable, isTrue);
    });
  });

  group('ApiException.isRetryable — only network/timeout/server/rateLimited', () {
    test('retryable kinds', () {
      const List<ApiErrorKind> retryable = <ApiErrorKind>[
        ApiErrorKind.network,
        ApiErrorKind.timeout,
        ApiErrorKind.server,
        ApiErrorKind.rateLimited,
      ];
      for (final ApiErrorKind kind in retryable) {
        expect(ApiException(kind, 'x').isRetryable, isTrue);
      }
    });

    test('non-retryable kinds', () {
      const List<ApiErrorKind> permanent = <ApiErrorKind>[
        ApiErrorKind.notFound,
        ApiErrorKind.badResponse,
        ApiErrorKind.cancelled,
        ApiErrorKind.unknown,
      ];
      for (final ApiErrorKind kind in permanent) {
        expect(ApiException(kind, 'x').isRetryable, isFalse);
      }
    });
  });

  group('ApiException.fromResponse — defensive body handling', () {
    test('null body does not throw and yields no detail', () {
      final ApiException error = ApiException.fromResponse(500, null);
      expect(error.kind, ApiErrorKind.server);
      expect(error.detail, isNull);
    });

    test('a bare string body becomes the detail', () {
      final ApiException error = ApiException.fromResponse(500, 'plain failure');
      expect(error.detail, 'plain failure');
      expect(error.kind, ApiErrorKind.server);
    });

    test('a JSON-encoded string body is decoded', () {
      final ApiException error = ApiException.fromResponse(
        400,
        '{"detail": "boom"}',
      );
      expect(error.detail, 'boom');
      expect(error.kind, ApiErrorKind.badResponse);
    });

    test('message and error are fallbacks for detail', () {
      expect(
        ApiException.fromResponse(400, <String, dynamic>{'message': 'nope'}).detail,
        'nope',
      );
      expect(
        ApiException.fromResponse(400, <String, dynamic>{'error': 'bad'}).detail,
        'bad',
      );
    });

    test('non-map, non-string bodies do not throw', () {
      final ApiException number = ApiException.fromResponse(500, 42);
      expect(number.detail, isNull);

      final ApiException flag = ApiException.fromResponse(500, true);
      expect(flag.detail, isNull);

      final ApiException emptyList = ApiException.fromResponse(500, <Object?>[]);
      expect(emptyList.detail, isNull);

      final ApiException list = ApiException.fromResponse(
        500,
        <Object?>['first problem'],
      );
      expect(list.detail, 'first problem');

      final ApiException emptyMap = ApiException.fromResponse(
        500,
        <String, dynamic>{},
      );
      expect(emptyMap.detail, isNull);
    });

    test('detailOf trims and ignores an empty detail', () {
      expect(
        ApiException.fromResponse(400, <String, dynamic>{'detail': ''}).detail,
        isNull,
      );
      expect(ApiException.fromResponse(400, '   ').detail, isNull);
    });

    test('toString never throws and mentions the kind', () {
      final ApiException error = ApiException.fromResponse(404, _boom());
      expect(error.toString().contains('notFound'), isTrue);
      expect(error.toString().contains('boom'), isTrue);
    });
  });

  // Render Free во время холодного старта отдаёт 503 со СВОЕЙ HTML-страницей
  // загрузки. Раньше это классифицировалось как `server`, и пользователь видел
  // «Ошибка на стороне сервера (503)» вместо «сервер просыпается» — именно так
  // выглядел баг в читалке: страница главы не грузилась, хотя прокси изображений
  // работал. Наш собственный 503 всегда приходит JSON-конвертом {"detail": …}.
  group('Render spin-up 503 → warmingUp, собственный 503 → server', () {
    const String renderLoadingPage = '<!DOCTYPE html><html><head>'
        '<title>Application loading</title></head>'
        '<body>This application is currently unavailable.</body></html>';

    test('503 с HTML-страницей Render — это холодный старт, а не ошибка', () {
      final ApiException error = ApiException.fromResponse(503, renderLoadingPage);
      expect(error.kind, ApiErrorKind.warmingUp);
      expect(error.statusCode, 503);
      expect(error.isWarmingUp, isTrue);
      expect(error.message, ApiException.warmingUpMessage);
      expect(error.isRetryable, isTrue);
    });

    test('пустое/непонятное тело на 503 тоже считается холодным стартом', () {
      expect(ApiException.fromResponse(503, null).kind, ApiErrorKind.warmingUp);
      expect(ApiException.fromResponse(503, '').kind, ApiErrorKind.warmingUp);
      expect(ApiException.fromResponse(503, '<html></html>').kind, ApiErrorKind.warmingUp);
    });

    test('503 с JSON-конвертом остаётся ошибкой сервера и показывает detail', () {
      final ApiException error = ApiException.fromResponse(503, <String, dynamic>{
        'detail': 'Источник mangadex временно недоступен.',
      });
      expect(error.kind, ApiErrorKind.server);
      expect(error.statusCode, 503);
      expect(error.isWarmingUp, isFalse);
      expect(error.message.contains('503'), isTrue);
      expect(error.message.contains('mangadex'), isTrue,
          reason: 'detail обязан попадать в сообщение, иначе пользователь видит голый код');
    });

    test('остальные 5xx не затронуты', () {
      expect(ApiException.fromResponse(500, '<html>oops</html>').kind, ApiErrorKind.server);
      expect(ApiException.fromResponse(502, '<html>bad gateway</html>').kind, ApiErrorKind.server);
    });

    test('JSON-строка без разбора тоже распознаётся как наш конверт', () {
      final ApiException error =
          ApiException.fromResponse(503, '{"detail": "предохранитель разомкнут"}');
      expect(error.kind, ApiErrorKind.server);
      expect(error.detail, 'предохранитель разомкнут');
    });
  });
}
