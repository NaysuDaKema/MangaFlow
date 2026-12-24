import 'package:flutter/foundation.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/api_exception.dart';

/// Where the (free-tier) backend is in its sleep/wake cycle.
///
/// The backend is deployed to Render Free, which **sleeps after 15 minutes of
/// inactivity**; the first request after a sleep needs 10–30 seconds. Those
/// 30 seconds are a normal state of the deployment, not an error.
enum ServerWarmupPhase {
  /// Never probed in this session.
  unchecked,

  /// A probe is in flight, or the last diagnosed failure was a wake-up — the
  /// server is expected to answer within ~30 seconds.
  warming,

  /// `/health` answered; [ServerWarmupStatus.version] carries the build.
  ready,

  /// The server answered with an error, or failed for a reason that is provably
  /// not a wake-up (a 5xx, for example).
  unavailable,
}

/// Immutable snapshot of the warm-up state machine.
@immutable
class ServerWarmupStatus {
  const ServerWarmupStatus({
    this.phase = ServerWarmupPhase.unchecked,
    this.version,
    this.message,
    this.checkedAt,
    this.attempts = 0,
  });

  final ServerWarmupPhase phase;

  /// `version` field of the `/health` payload, when the server answered.
  final String? version;

  /// Human-readable reason for [ServerWarmupPhase.unavailable].
  final String? message;

  final DateTime? checkedAt;

  /// How many probes have run in this session.
  final int attempts;

  bool get isWarming => phase == ServerWarmupPhase.warming;

  bool get isReady => phase == ServerWarmupPhase.ready;

  bool get isUnavailable => phase == ServerWarmupPhase.unavailable;

  bool get isUnchecked => phase == ServerWarmupPhase.unchecked;

  ServerWarmupStatus copyWith({
    ServerWarmupPhase? phase,
    String? version,
    String? message,
    bool clearMessage = false,
    DateTime? checkedAt,
    int? attempts,
  }) {
    return ServerWarmupStatus(
      phase: phase ?? this.phase,
      version: version ?? this.version,
      message: clearMessage ? null : (message ?? this.message),
      checkedAt: checkedAt ?? this.checkedAt,
      attempts: attempts ?? this.attempts,
    );
  }

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is ServerWarmupStatus &&
          other.phase == phase &&
          other.version == version &&
          other.message == message &&
          other.attempts == attempts;

  @override
  int get hashCode => Object.hash(phase, version, message, attempts);

  @override
  String toString() =>
      'ServerWarmupStatus(${phase.name}, version: $version, '
      'attempts: $attempts)';
}

/// Outcome of one [ServerWarmup.warmUp] call.
///
/// [health] is the raw `/health` payload so callers (the server settings
/// screen) can read extra fields such as the translator status; it is null when
/// the probe failed or when the answer was not a map.
@immutable
class ServerWarmupResult {
  const ServerWarmupResult({required this.status, this.health, this.error});

  final ServerWarmupStatus status;
  final Map<String, dynamic>? health;
  final ApiException? error;

  bool get isReady => status.isReady;

  bool get isWarming => status.isWarming;

  /// Version reported by the server, `''` when unknown.
  String get version => status.version ?? '';

  @override
  String toString() => 'ServerWarmupResult($status, error: $error)';
}

/// App-wide cold-start state of the backend.
///
/// `main()`/the first frame calls [warmUp] once in the background, so the
/// instance is already waking up by the time the user opens the catalog. The
/// probe is never fatal: a sleeping or unreachable backend only changes the
/// status, it never stops the app — the library is offline-first.
class ServerWarmup extends ChangeNotifier {
  ServerWarmup({required ApiClient Function() api}) : _api = api;

  final ApiClient Function() _api;

  ServerWarmupStatus _status = const ServerWarmupStatus();
  bool _inFlight = false;
  bool _disposed = false;

  ServerWarmupStatus get status => _status;

  bool get isWarming => _status.isWarming;

  bool get isReady => _status.isReady;

  bool get isProbing => _inFlight;

  String? get version => _status.version;

  /// Sends one `/health` probe.
  ///
  /// [client] overrides the shared API client (the server settings screen probes
  /// an address the user is editing). Idempotent while a probe is in flight, and
  /// it **never throws**: every failure is folded into [status].
  Future<ServerWarmupResult> warmUp({ApiClient? client}) async {
    if (_disposed || _inFlight) {
      return ServerWarmupResult(status: _status);
    }
    _inFlight = true;
    _set(_status.copyWith(
      phase: ServerWarmupPhase.warming,
      attempts: _status.attempts + 1,
      checkedAt: DateTime.now(),
      clearMessage: true,
    ));

    try {
      final health = await (client ?? _api()).health();
      if (_disposed) {
        return ServerWarmupResult(status: _status);
      }
      final next = _status.copyWith(
        phase: ServerWarmupPhase.ready,
        version: _versionOf(health),
        checkedAt: DateTime.now(),
        clearMessage: true,
      );
      _set(next);
      return ServerWarmupResult(status: next, health: health);
    } on ApiException catch (error) {
      if (_disposed) {
        return ServerWarmupResult(status: _status, error: error);
      }
      // A wake-up diagnosis keeps «просыпается»; anything else (a 5xx, an HTTP
      // error status, a cancelled request) is a real failure.
      final next = _status.copyWith(
        phase: error.isWarmingUp
            ? ServerWarmupPhase.warming
            : ServerWarmupPhase.unavailable,
        message: error.message,
        checkedAt: DateTime.now(),
      );
      _set(next);
      return ServerWarmupResult(status: next, error: error);
    } catch (error) {
      if (_disposed) {
        return ServerWarmupResult(status: _status);
      }
      final next = _status.copyWith(
        phase: ServerWarmupPhase.unavailable,
        message: '$error',
        checkedAt: DateTime.now(),
      );
      _set(next);
      return ServerWarmupResult(status: next);
    } finally {
      _inFlight = false;
    }
  }

  /// `true` when a failure of [kind] must be presented as «сервер просыпается».
  ///
  /// A dedicated [ApiErrorKind.warmingUp] is authoritative. A plain
  /// network/timeout failure also qualifies while the start-up probe is still
  /// waiting for the same instance — the user sees one story, not two.
  bool presentsAsWarming(ApiErrorKind? kind) {
    if (kind == null) return false;
    if (kind == ApiErrorKind.warmingUp) return true;
    if (!isWarming) return false;
    return kind == ApiErrorKind.timeout || kind == ApiErrorKind.network;
  }

  /// [ApiException] convenience wrapper around [presentsAsWarming].
  bool shouldPresentAsWarming(ApiException? error) =>
      presentsAsWarming(error?.kind);

  void _set(ServerWarmupStatus next) {
    if (_disposed) return;
    _status = next;
    notifyListeners();
  }

  static String? _versionOf(Map<String, dynamic> health) {
    final raw = health['version'];
    final value = raw is String ? raw : raw?.toString();
    if (value == null || value.trim().isEmpty) return null;
    return value;
  }

  @override
  void dispose() {
    _disposed = true;
    super.dispose();
  }
}
