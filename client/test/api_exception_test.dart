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
}
