import 'package:mangaflow/core/utils/json_utils.dart';

/// How loud a subscription is (`docs/CONTRACTS.md` §2.5).
enum NotifyMode {
  /// Every detected change, including chapters below the filter.
  all('all'),

  /// Only chapters matching `chapters_filter` — the backend default.
  newChapters('new_chapters'),

  /// Tracked, but silent.
  muted('muted');

  const NotifyMode(this.wire);

  /// Exact value the API expects.
  final String wire;

  static NotifyMode fromWire(Object? value) {
    final raw = value is String ? value.trim().toLowerCase() : '';
    for (final mode in NotifyMode.values) {
      if (mode.wire == raw) return mode;
    }
    return NotifyMode.newChapters;
  }
}

/// `chapters_filter` of a subscription: which new chapters are interesting.
class ChaptersFilter {
  const ChaptersFilter({
    this.minNumber,
    this.language,
    this.skipFillers = false,
  });

  /// Ignore chapters with a lower number; `null` means "no lower bound".
  final double? minNumber;

  /// Only chapters in this language; `null` means "any language".
  final String? language;

  /// Skip `.5` / filler chapters.
  final bool skipFillers;

  static const ChaptersFilter none = ChaptersFilter();

  bool get isEmpty =>
      minNumber == null &&
      (language == null || language!.isEmpty) &&
      !skipFillers;

  factory ChaptersFilter.fromJson(Map<String, dynamic> json) => ChaptersFilter(
        minNumber: Json.asDouble(json['min_number']),
        language: Json.stringOrNull(json['language']),
        skipFillers: Json.bool_(json['skip_fillers']),
      );

  Map<String, dynamic> toJson() => <String, dynamic>{
        'min_number': minNumber,
        'language': language,
        'skip_fillers': skipFillers,
      };

  ChaptersFilter copyWith({
    double? minNumber,
    String? language,
    bool? skipFillers,
    bool clearMinNumber = false,
    bool clearLanguage = false,
  }) =>
      ChaptersFilter(
        minNumber: clearMinNumber ? null : (minNumber ?? this.minNumber),
        language: clearLanguage ? null : (language ?? this.language),
        skipFillers: skipFillers ?? this.skipFillers,
      );

  /// `true` when [number] in [language] passes this filter.
  ///
  /// Mirrors the backend rule so the UI can preview the effect of a filter the
  /// user is editing; it never replaces server-side filtering.
  bool allows({double? number, String? language, bool? isFiller}) {
    final min = minNumber;
    if (min != null && number != null && number < min) return false;
    final wanted = this.language;
    if (wanted != null && wanted.isNotEmpty) {
      final actual = (language ?? '').trim().toLowerCase();
      if (actual.isNotEmpty && actual != wanted.toLowerCase()) return false;
    }
    if (skipFillers && (isFiller ?? false)) return false;
    return true;
  }

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is ChaptersFilter &&
          other.minNumber == minNumber &&
          other.language == language &&
          other.skipFillers == skipFillers;

  @override
  int get hashCode => Object.hash(minNumber, language, skipFillers);

  @override
  String toString() =>
      'ChaptersFilter(min: $minNumber, lang: $language, skipFillers: $skipFillers)';
}

/// One row of `GET /subscriptions` (`docs/CONTRACTS.md` §2.5).
class Subscription {
  const Subscription({
    this.titleId = '',
    this.titleName = '',
    this.coverUrl,
    this.createdAtRaw,
    this.createdAt,
    this.notifyMode = NotifyMode.newChapters,
    this.chaptersFilter = ChaptersFilter.none,
    this.lastNotifiedAtRaw,
    this.lastNotifiedAt,
    this.unreadCount = 0,
  });

  final String titleId;
  final String titleName;
  final String? coverUrl;
  final String? createdAtRaw;
  final DateTime? createdAt;
  final NotifyMode notifyMode;
  final ChaptersFilter chaptersFilter;
  final String? lastNotifiedAtRaw;
  final DateTime? lastNotifiedAt;
  final int unreadCount;

  bool get isMuted => notifyMode == NotifyMode.muted;

  factory Subscription.fromJson(Map<String, dynamic> json) {
    final rawCreated = json['created_at'];
    final rawNotified = json['last_notified_at'];
    return Subscription(
      titleId: Json.string(json['title_id']),
      titleName: Json.string(json['title_name']),
      coverUrl: Json.stringOrNull(json['cover_url']),
      createdAtRaw: Json.stringOrNull(rawCreated),
      createdAt: Json.date(rawCreated),
      notifyMode: NotifyMode.fromWire(json['notify_mode']),
      chaptersFilter: ChaptersFilter.fromJson(Json.map(json['chapters_filter'])),
      lastNotifiedAtRaw: Json.stringOrNull(rawNotified),
      lastNotifiedAt: Json.date(rawNotified),
      unreadCount: Json.asInt(json['unread_count']) ?? 0,
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'title_id': titleId,
        'title_name': titleName,
        'cover_url': coverUrl,
        'created_at': createdAtRaw ?? Json.dateToIso(createdAt),
        'notify_mode': notifyMode.wire,
        'chapters_filter': chaptersFilter.toJson(),
        'last_notified_at': lastNotifiedAtRaw ?? Json.dateToIso(lastNotifiedAt),
        'unread_count': unreadCount,
      };

  Subscription copyWith({
    String? titleId,
    String? titleName,
    String? coverUrl,
    String? createdAtRaw,
    DateTime? createdAt,
    NotifyMode? notifyMode,
    ChaptersFilter? chaptersFilter,
    String? lastNotifiedAtRaw,
    DateTime? lastNotifiedAt,
    int? unreadCount,
  }) =>
      Subscription(
        titleId: titleId ?? this.titleId,
        titleName: titleName ?? this.titleName,
        coverUrl: coverUrl ?? this.coverUrl,
        createdAtRaw: createdAtRaw ?? this.createdAtRaw,
        createdAt: createdAt ?? this.createdAt,
        notifyMode: notifyMode ?? this.notifyMode,
        chaptersFilter: chaptersFilter ?? this.chaptersFilter,
        lastNotifiedAtRaw: lastNotifiedAtRaw ?? this.lastNotifiedAtRaw,
        lastNotifiedAt: lastNotifiedAt ?? this.lastNotifiedAt,
        unreadCount: unreadCount ?? this.unreadCount,
      );

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is Subscription &&
          other.titleId == titleId &&
          other.titleName == titleName &&
          other.coverUrl == coverUrl &&
          other.createdAtRaw == createdAtRaw &&
          other.notifyMode == notifyMode &&
          other.chaptersFilter == chaptersFilter &&
          other.lastNotifiedAtRaw == lastNotifiedAtRaw &&
          other.unreadCount == unreadCount;

  @override
  int get hashCode => Object.hash(
        titleId,
        titleName,
        coverUrl,
        createdAtRaw,
        notifyMode,
        chaptersFilter,
        lastNotifiedAtRaw,
        unreadCount,
      );

  @override
  String toString() =>
      'Subscription($titleId, ${notifyMode.wire}, unread: $unreadCount)';
}
