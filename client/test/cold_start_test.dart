import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mangaflow/core/config/app_config.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/network/server_warmup.dart';
import 'package:mangaflow/core/storage/settings_store.dart';
import 'package:mangaflow/data/providers.dart';
import 'package:mangaflow/data/repositories/home_repository.dart';
import 'package:mangaflow/features/home/home_screen.dart';
import 'package:mangaflow/l10n/generated/app_localizations.dart';
import 'package:mangaflow/widgets/error_view.dart';
import 'package:mangaflow/widgets/warming_up_view.dart';
import 'package:shared_preferences/shared_preferences.dart';

/// One canned answer of [_ScriptedAdapter].
class _Step {
  const _Step({
    this.status = 200,
    this.type,
    this.delay = Duration.zero,
    this.body = const <String, dynamic>{},
  });

  final int status;

  /// When set, the request fails at the transport layer with this Dio type
  /// instead of producing an HTTP answer.
  final DioExceptionType? type;

  final Duration delay;
  final Map<String, dynamic> body;
}

/// Test double for the whole network: **no socket is ever opened**, and every
/// failure the cold-start logic must classify is fabricated here.
///
/// The last step repeats once the script is exhausted, which is how "the server
/// is still asleep on every attempt" is expressed.
class _ScriptedAdapter implements HttpClientAdapter {
  _ScriptedAdapter(this.script) : assert(script.isNotEmpty);

  final List<_Step> script;

  final List<RequestOptions> requests = <RequestOptions>[];

  int _call = 0;

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<void>? cancelFuture,
  ) async {
    requests.add(options);
    final step = script[_call < script.length ? _call : script.length - 1];
    _call++;
    if (step.delay > Duration.zero) {
      await Future<void>.delayed(step.delay);
    }
    final type = step.type;
    if (type != null) {
      // Dio propagates a typed DioException thrown by the adapter unchanged, so
      // the client sees a genuine receive/connect timeout.
      throw DioException(
        requestOptions: options,
        type: type,
        message: 'simulated ${type.name}',
      );
    }
    return ResponseBody.fromString(
      jsonEncode(step.body),
      step.status,
      headers: <String, List<String>>{
        Headers.contentTypeHeader: <String>[Headers.jsonContentType],
      },
    );
  }

  @override
  void close({bool force = false}) {}
}

ApiClient _buildClient(_ScriptedAdapter adapter, {Duration? warmUpThreshold}) {
  final dio = Dio()
    ..httpClientAdapter = adapter
    ..options.responseType = ResponseType.json;
  return ApiClient(
    baseUrl: 'http://cold-start.test:10000',
    dio: dio,
    warmUpThreshold: warmUpThreshold,
  );
}

/// Runs [request] and returns the [ApiException] it must throw.
Future<ApiException> _captureFailure(Future<void> Function() request) async {
  try {
    await request();
  } on ApiException catch (error) {
    return error;
  }
  fail('the request was expected to fail');
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('timeouts survive a Render Free cold start', () {
    test('no timeout fires before the 45-second wake-up window', () {
      expect(
        ApiClient.connectTimeout.inSeconds,
        greaterThanOrEqualTo(30),
        reason: 'a 10 s connect timeout fires while the instance is still asleep',
      );
      expect(
        ApiClient.sendTimeout.inSeconds,
        greaterThanOrEqualTo(45),
        reason: 'the response of a waking instance needs 10-30 s',
      );
      expect(
        ApiClient.receiveTimeout.inSeconds,
        greaterThanOrEqualTo(45),
        reason: 'receiveTimeout is the timeout a sleeping instance actually hits',
      );
      expect(
        ApiClient.receiveTimeout.inSeconds,
        greaterThanOrEqualTo(ApiClient.connectTimeout.inSeconds),
      );
    });

    test('the warm-up threshold stays far below every timeout', () {
      expect(ApiClient.warmUpThreshold.inSeconds, 3);
      expect(
        ApiClient.warmUpThreshold.inSeconds,
        lessThan(ApiClient.receiveTimeout.inSeconds),
      );
    });
  });

  group('cold-start classification', () {
    test('a long request that fails on the transport is a warm-up', () async {
      final adapter = _ScriptedAdapter(<_Step>[
        const _Step(
          delay: Duration(milliseconds: 60),
          type: DioExceptionType.receiveTimeout,
        ),
      ]);
      final api = _buildClient(
        adapter,
        warmUpThreshold: const Duration(milliseconds: 20),
      );

      final error = await _captureFailure(api.health);

      expect(error.kind, ApiErrorKind.warmingUp);
      expect(error.isWarmingUp, isTrue);
      expect(error.isRetryable, isTrue);
    });

    test('the first transport failure after start is a warm-up, however fast',
        () async {
      final adapter = _ScriptedAdapter(<_Step>[
        const _Step(type: DioExceptionType.connectionError),
      ]);
      final api = _buildClient(adapter);

      final error = await _captureFailure(api.health);

      expect(error.kind, ApiErrorKind.warmingUp);
      expect(api.isWarmingUp, isTrue);
    });

    test('a repeated fast failure is no longer a cold start', () async {
      final adapter = _ScriptedAdapter(<_Step>[
        const _Step(type: DioExceptionType.connectionError),
      ]);
      final api = _buildClient(adapter);

      expect((await _captureFailure(api.health)).kind, ApiErrorKind.warmingUp);
      final second = await _captureFailure(api.health);

      expect(second.kind, ApiErrorKind.network);
      expect(second.isWarmingUp, isFalse);
    });

    test('a 5xx from a server that answered is never a warm-up', () async {
      final adapter = _ScriptedAdapter(<_Step>[const _Step(status: 503)]);
      final api = _buildClient(adapter);

      final error = await _captureFailure(api.health);

      expect(error.kind, ApiErrorKind.server);
      expect(error.statusCode, 503);
      expect(error.isWarmingUp, isFalse);
      expect(api.serverAnswered, isTrue);
    });

    test('a transport failure after a successful /health is a real error',
        () async {
      final adapter = _ScriptedAdapter(<_Step>[
        const _Step(body: <String, dynamic>{'version': '1.4.0'}),
        const _Step(type: DioExceptionType.connectionError),
      ]);
      final api = _buildClient(adapter);

      await api.health();
      final error = await _captureFailure(api.health);

      expect(error.kind, ApiErrorKind.network);
      expect(error.isWarmingUp, isFalse);
    });

    test('looksLikeWarmUp keeps status-carrying failures out of the branch', () {
      // A 5xx after ten seconds is a real server error, not a wake-up.
      expect(
        ApiClient.looksLikeWarmUp(
          kind: ApiErrorKind.server,
          elapsed: const Duration(seconds: 10),
          serverAnswered: true,
          transportFailureSeen: true,
        ),
        isFalse,
      );
      // A slow transport failure is a wake-up even for a server that answered
      // earlier in the session.
      expect(
        ApiClient.looksLikeWarmUp(
          kind: ApiErrorKind.timeout,
          elapsed: const Duration(seconds: 10),
          serverAnswered: true,
          transportFailureSeen: true,
        ),
        isTrue,
      );
      // A fast failure with no history at all is the classic cold start.
      expect(
        ApiClient.looksLikeWarmUp(
          kind: ApiErrorKind.network,
          elapsed: const Duration(milliseconds: 5),
          serverAnswered: false,
          transportFailureSeen: false,
        ),
        isTrue,
      );
      // …but not when the client already failed once.
      expect(
        ApiClient.looksLikeWarmUp(
          kind: ApiErrorKind.network,
          elapsed: const Duration(milliseconds: 5),
          serverAnswered: false,
          transportFailureSeen: true,
        ),
        isFalse,
      );
    });
  });

  group('start-up health check', () {
    test('a sleeping server leaves the state warming, it never throws',
        () async {
      final adapter = _ScriptedAdapter(<_Step>[
        const _Step(
          delay: Duration(milliseconds: 40),
          type: DioExceptionType.receiveTimeout,
        ),
      ]);
      final api = _buildClient(
        adapter,
        warmUpThreshold: const Duration(milliseconds: 10),
      );
      final warmup = ServerWarmup(api: () => api);

      final result = await warmup.warmUp();

      expect(result.status.phase, ServerWarmupPhase.warming);
      expect(result.error, isNotNull);
      expect(warmup.isWarming, isTrue);
      expect(warmup.status.attempts, 1);
    });

    test('an unreachable backend does not stop the application', () async {
      // Every request fails at the transport layer — the worst case for a cold
      // start: `warmUp` must complete instead of throwing into `main()`.
      final adapter = _ScriptedAdapter(<_Step>[
        const _Step(type: DioExceptionType.connectionError),
      ]);
      final api = _buildClient(adapter);
      final warmup = ServerWarmup(api: () => api);

      await expectLater(warmup.warmUp(), completes);
      await expectLater(warmup.warmUp(), completes);

      expect(
        warmup.status.phase,
        anyOf(ServerWarmupPhase.warming, ServerWarmupPhase.unavailable),
      );
      expect(warmup.status.attempts, greaterThanOrEqualTo(1));
    });

    test('an answered /health reports the version', () async {
      final adapter = _ScriptedAdapter(<_Step>[
        const _Step(body: <String, dynamic>{'version': '2.4.0', 'status': 'ok'}),
      ]);
      final api = _buildClient(adapter);
      final warmup = ServerWarmup(api: () => api);

      final result = await warmup.warmUp();

      expect(result.isReady, isTrue);
      expect(result.version, '2.4.0');
      expect(warmup.version, '2.4.0');
      expect(warmup.status.checkedAt, isNotNull);
      expect(result.health?['status'], 'ok');
    });

    test('a 5xx /health is unavailable, not a warm-up', () async {
      final adapter = _ScriptedAdapter(<_Step>[const _Step(status: 500)]);
      final api = _buildClient(adapter);
      final warmup = ServerWarmup(api: () => api);

      final result = await warmup.warmUp();

      expect(result.status.phase, ServerWarmupPhase.unavailable);
      expect(result.status.message, contains('500'));
      expect(warmup.isWarming, isFalse);
    });

    test('presentsAsWarming covers the dedicated kind and the shared probe', () {
      final adapter = _ScriptedAdapter(<_Step>[const _Step()]);
      final warmup = ServerWarmup(api: () => _buildClient(adapter));

      // Nothing probed yet: a plain network failure is not a wake-up.
      expect(warmup.presentsAsWarming(ApiErrorKind.network), isFalse);

      expect(warmup.presentsAsWarming(ApiErrorKind.warmingUp), isTrue);
      expect(
        warmup.shouldPresentAsWarming(
          const ApiException(ApiErrorKind.warmingUp, 'x'),
        ),
        isTrue,
      );
      expect(warmup.presentsAsWarming(ApiErrorKind.server), isFalse);
      expect(warmup.presentsAsWarming(null), isFalse);
    });
  });

  group('MANGAFLOW_API_BASE_URL from --dart-define', () {
    test('the build-time address is the default on a first launch', () async {
      SharedPreferences.setMockInitialValues(<String, Object>{});

      final store = await SettingsStore.create(
        envBaseUrl: 'https://mangaflow.onrender.com',
      );

      expect(store.settings.baseUrl, 'https://mangaflow.onrender.com');
      expect(store.settings.baseUrlUserSet, isFalse);
    });

    test('the build-time address outranks a previously auto-filled default',
        () async {
      // A launch without the define persisted the platform default; the next CI
      // build with --dart-define must win.
      SharedPreferences.setMockInitialValues(<String, Object>{
        SettingsStore.prefsKey: jsonEncode(<String, dynamic>{
          'baseUrl': 'http://127.0.0.1:8000',
        }),
      });

      final store = await SettingsStore.create(
        envBaseUrl: 'https://mangaflow.onrender.com',
      );

      expect(store.settings.baseUrl, 'https://mangaflow.onrender.com');
    });

    test('an address typed in Settings wins over the build-time value',
        () async {
      SharedPreferences.setMockInitialValues(<String, Object>{
        SettingsStore.prefsKey: jsonEncode(<String, dynamic>{
          'baseUrl': 'http://192.168.1.7:8000',
          'baseUrlUserSet': true,
        }),
      });

      final store = await SettingsStore.create(
        envBaseUrl: 'https://mangaflow.onrender.com',
      );

      expect(store.settings.baseUrl, 'http://192.168.1.7:8000');
      expect(store.settings.baseUrlUserSet, isTrue);
    });

    test('without the define the platform default is used', () async {
      SharedPreferences.setMockInitialValues(<String, Object>{});

      final store = await SettingsStore.create(envBaseUrl: '');

      expect(store.settings.baseUrl, AppConfig.defaultBaseUrl);
    });

    test('AppConfig exposes the define when the build passes one', () {
      // A plain `flutter test` has no define, so the mechanism is pinned through
      // `SettingsStore.create(envBaseUrl:)` above; running the suite with
      // `flutter test --dart-define=MANGAFLOW_API_BASE_URL=https://cold-start-test.example`
      // exercises this branch (that run is part of the task report).
      if (!AppConfig.hasEnvBaseUrl) {
        expect(AppConfig.envBaseUrl, isEmpty);
        expect(AppConfig.defaultBaseUrl, isNot(contains('cold-start-test')));
        return;
      }
      expect(AppConfig.envBaseUrl, 'https://cold-start-test.example');
      expect(AppConfig.defaultBaseUrl, 'https://cold-start-test.example');
    });
  });

  group('warm-up UI', () {
    testWidgets('the waking-up view shows the 30-second window and a retry',
        (WidgetTester tester) async {
      var retries = 0;
      await tester.pumpWidget(
        MaterialApp(
          localizationsDelegates: AppLocalizations.localizationsDelegates,
          supportedLocales: AppLocalizations.supportedLocales,
          locale: const Locale('ru'),
          home: Scaffold(body: WarmingUpView(onRetry: () => retries++)),
        ),
      );
      await tester.pump(const Duration(seconds: 2));

      expect(find.text('Сервер просыпается'), findsOneWidget);
      expect(find.textContaining('до 30 секунд'), findsOneWidget);
      expect(find.byType(LinearProgressIndicator), findsOneWidget);
      expect(find.text('2 с'), findsOneWidget);

      await tester.tap(find.text('Повторить сейчас'));
      await tester.pump();
      expect(retries, 1);
    });

    testWidgets('the library banner keeps the offline content in place',
        (WidgetTester tester) async {
      await tester.pumpWidget(
        MaterialApp(
          localizationsDelegates: AppLocalizations.localizationsDelegates,
          supportedLocales: AppLocalizations.supportedLocales,
          locale: const Locale('ru'),
          home: const Scaffold(
            body: Column(
              children: <Widget>[
                WarmingUpBanner(),
                Expanded(child: Text('offline library')),
              ],
            ),
          ),
        ),
      );
      await tester.pump();

      expect(find.text('Сервер просыпается'), findsOneWidget);
      expect(find.text('offline library'), findsOneWidget);
    });

    testWidgets('a failing home feed shows the waking-up state, not ErrorView',
        (WidgetTester tester) async {
      final adapter = _ScriptedAdapter(<_Step>[
        const _Step(
          delay: Duration(milliseconds: 50),
          type: DioExceptionType.receiveTimeout,
        ),
      ]);
      final api = _buildClient(
        adapter,
        warmUpThreshold: const Duration(milliseconds: 10),
      );

      await tester.pumpWidget(
        ProviderScope(
          overrides: <Override>[
            homeRepositoryProvider.overrideWithValue(HomeRepository(api)),
          ],
          child: MaterialApp(
            localizationsDelegates: AppLocalizations.localizationsDelegates,
            supportedLocales: AppLocalizations.supportedLocales,
            locale: const Locale('ru'),
            home: const HomeScreen(),
          ),
        ),
      );
      await tester.pump(const Duration(milliseconds: 100));
      await tester.pump();

      expect(find.byType(WarmingUpView), findsOneWidget);
      expect(find.byType(ErrorView), findsNothing);
      expect(find.text('Повторить сейчас'), findsOneWidget);
    });
  });
}
