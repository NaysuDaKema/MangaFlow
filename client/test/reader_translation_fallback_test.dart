import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/features/reader/widgets/isolated_page_image.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';

/// PNG 1×1: минимальный валидный файл, чтобы декодер не ругался.
final Uint8List _tinyPng = base64Decode(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
);

/// Отдаёт картинку всем, кроме путей из [failing] — они падают с 503, как
/// отвечает `/api/v1/translate/{page_hash}`, когда воркер перевода спит.
class _FakeApi extends ApiClient {
  _FakeApi(this.failing) : super(baseUrl: 'https://example.org');

  final List<String> failing;
  final List<String> requested = <String>[];

  @override
  Future<Uint8List> getBytes(String url, {CancelToken? cancelToken}) async {
    requested.add(url);
    if (failing.any(url.contains)) {
      throw const ApiException(
        ApiErrorKind.server,
        'Ошибка на стороне сервера (503).',
        statusCode: 503,
      );
    }
    return _tinyPng;
  }
}

Widget _host(ApiClient api, {String? fallbackUrl}) {
  return ProviderScope(
    overrides: <Override>[apiClientProvider.overrideWithValue(api)],
    child: MaterialApp(
      localizationsDelegates: AppLocalizations.localizationsDelegates,
      supportedLocales: AppLocalizations.supportedLocales,
      home: Scaffold(
        body: Center(
          child: SizedBox(
            width: 320,
            height: 480,
            child: IsolatedPageImage(
              cacheKey: '/api/v1/translate/hash',
              url: '/api/v1/translate/hash',
              fallbackUrl: fallbackUrl,
              fit: BoxFit.contain,
              decodeWidth: 320,
            ),
          ),
        ),
      ),
    ),
  );
}

void main() {
  testWidgets('перевод не загрузился — показывается оригинал, а не ошибка',
      (WidgetTester tester) async {
    final api = _FakeApi(<String>['/translate/']);
    await tester.pumpWidget(_host(api, fallbackUrl: '/api/v1/image?url=orig'));

    for (int i = 0; i < 12; i++) {
      await tester.pump(const Duration(milliseconds: 120));
    }

    expect(
      api.requested.any((String u) => u.contains('/translate/')),
      isTrue,
      reason: 'сначала клиент обязан попробовать перевод',
    );
    expect(
      api.requested.any((String u) => u.contains('/image?url=orig')),
      isTrue,
      reason: 'после 503 обязан быть запрошен оригинал страницы',
    );
    // Ошибка не должна занимать весь экран: картинка есть.
    expect(find.byType(Image), findsWidgets);
  });

  testWidgets('обе ссылки мертвы — тогда честная ошибка с повтором',
      (WidgetTester tester) async {
    final api = _FakeApi(<String>['/translate/', '/image?url=orig']);
    await tester.pumpWidget(_host(api, fallbackUrl: '/api/v1/image?url=orig'));

    for (int i = 0; i < 12; i++) {
      await tester.pump(const Duration(milliseconds: 120));
    }

    expect(api.requested.length, greaterThanOrEqualTo(2));
    expect(find.byType(Image), findsNothing);
  });

  testWidgets('без fallbackUrl поведение прежнее: сразу ошибка',
      (WidgetTester tester) async {
    final api = _FakeApi(<String>['/translate/']);
    await tester.pumpWidget(_host(api, fallbackUrl: null));

    for (int i = 0; i < 12; i++) {
      await tester.pump(const Duration(milliseconds: 120));
    }

    expect(api.requested.length, 1);
    expect(find.byType(Image), findsNothing);
  });
}
