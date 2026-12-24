import 'package:mangaflow/core/utils/json_utils.dart';

/// What an update entry refers to (`docs/CONTRACTS.md` §2.4).
enum UpdateKind {
  chapter('chapter'),
  title('title'),
  unknown('unknown');

  const UpdateKind(this.wire);

  /// Value on the wire; [unknown] is only ever produced locally.
  final String wire;

  static UpdateKind fromWire(Object? value) {
    final raw = value is String ? value.trim().toLowerCase() : '';
    for (final kind in UpdateKind.values) {
      if (kind.wire == raw) return kind;
    }
    return UpdateKind.unknown;
  }
}

/// One row of `GET /updates` — a new chapter or a newly detected title.
///
/// **Deduplication happens on the backend (D-07).** The client never merges,
/// groups or filters duplicates out of the feed; it displays exactly what the
/// backend returns, decorated with a local "new" badge driven by `notified`.
class UpdateEntry {
  const UpdateEntry({
    this.id = '',
    this.kind = UpdateKind.chapter,
    this.titleId = '',
    this.titleName = '',
    this.coverUrl,
    this.chapterId,
    this.chapterNumber,
    this.chapterTitle,
    this.sourceId = '',
    this.detectedAtRaw,
    this.detectedAt,
    this.notified = false,
  });

  /// Server-side id (`upd_01H…`); also the ack token.
  final String id;

  final UpdateKind kind;

  /// Global title id (`merged:8f14e45f`).
  final String titleId;
  final String titleName;
  final String? coverUrl;

  /// Present when [kind] is [UpdateKind.chapter].
  final String? chapterId;
  final double? chapterNumber;
  final String? chapterTitle;

  final String sourceId;

  /// `detected_at` exactly as received.
  final String? detectedAtRaw;
  final DateTime? detectedAt;

  /// `true` once the backend has already delivered this entry to a device.
  final bool notified;

  /// Drives the "new" badge: an update the user has not seen yet.
  bool get isNew => !notified;

  bool get hasChapter => chapterId != null && chapterId!.isNotEmpty;

  /// Short human label, e.g. `Глава 121 — The meeting` or the title name.
  String get displayName {
    final n = chapterNumber;
    final chapterTitle_ = chapterTitle?.trim();
    final hasChapterTitle = chapterTitle_ != null && chapterTitle_.isNotEmpty;
    if (n == null) {
      return hasChapterTitle ? chapterTitle_ : titleName;
    }
    final number = n == n.roundToDouble()
        ? n.toInt().toString()
        : n.toString();
    return hasChapterTitle ? 'Глава $number — $chapterTitle' : 'Глава $number';
  }

  factory UpdateEntry.fromJson(Map<String, dynamic> json) {
    final rawDetected = json['detected_at'];
    return UpdateEntry(
      id: Json.string(json['id']),
      kind: UpdateKind.fromWire(json['kind']),
      titleId: Json.string(json['title_id']),
      titleName: Json.string(json['title_name']),
      coverUrl: Json.stringOrNull(json['cover_url']),
      chapterId: Json.stringOrNull(json['chapter_id']),
      chapterNumber: Json.asDouble(json['chapter_number']),
      chapterTitle: Json.stringOrNull(json['chapter_title']),
      sourceId: Json.string(json['source_id']),
      detectedAtRaw: Json.stringOrNull(rawDetected),
      detectedAt: Json.date(rawDetected),
      notified: Json.bool_(json['notified']),
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'id': id,
        'kind': kind.wire,
        'title_id': titleId,
        'title_name': titleName,
        'cover_url': coverUrl,
        'chapter_id': chapterId,
        'chapter_number': chapterNumber,
        'chapter_title': chapterTitle,
        'source_id': sourceId,
        'detected_at': detectedAtRaw ?? Json.dateToIso(detectedAt),
        'notified': notified,
      };

  UpdateEntry copyWith({
    String? id,
    UpdateKind? kind,
    String? titleId,
    String? titleName,
    String? coverUrl,
    String? chapterId,
    double? chapterNumber,
    String? chapterTitle,
    String? sourceId,
    String? detectedAtRaw,
    DateTime? detectedAt,
    bool? notified,
  }) =>
      UpdateEntry(
        id: id ?? this.id,
        kind: kind ?? this.kind,
        titleId: titleId ?? this.titleId,
        titleName: titleName ?? this.titleName,
        coverUrl: coverUrl ?? this.coverUrl,
        chapterId: chapterId ?? this.chapterId,
        chapterNumber: chapterNumber ?? this.chapterNumber,
        chapterTitle: chapterTitle ?? this.chapterTitle,
        sourceId: sourceId ?? this.sourceId,
        detectedAtRaw: detectedAtRaw ?? this.detectedAtRaw,
        detectedAt: detectedAt ?? this.detectedAt,
        notified: notified ?? this.notified,
      );

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is UpdateEntry &&
          other.id == id &&
          other.kind == kind &&
          other.titleId == titleId &&
          other.titleName == titleName &&
          other.coverUrl == coverUrl &&
          other.chapterId == chapterId &&
          other.chapterNumber == chapterNumber &&
          other.chapterTitle == chapterTitle &&
          other.sourceId == sourceId &&
          other.detectedAtRaw == detectedAtRaw &&
          other.notified == notified;

  @override
  int get hashCode => Object.hash(
        id,
        kind,
        titleId,
        titleName,
        coverUrl,
        chapterId,
        chapterNumber,
        chapterTitle,
        sourceId,
        detectedAtRaw,
        notified,
      );

  @override
  String toString() =>
      'UpdateEntry($id, ${kind.wire}, title: $titleId, notified: $notified)';
}

/// Status of `POST /updates/refresh` (`GET /updates/jobs/{job_id}`).
enum UpdateJobStatus { queued, running, done, failed, unknown }

/// One update-worker job. The refresh call is asynchronous on the backend, so
/// the UI polls until the status is terminal.
class UpdateJob {
  const UpdateJob({
    this.id = '',
    this.status = UpdateJobStatus.unknown,
    this.sourcesTotal = 0,
    this.sourcesDone = 0,
    this.newEntries = 0,
    this.error,
  });

  final String id;
  final UpdateJobStatus status;
  final int sourcesTotal;
  final int sourcesDone;
  final int newEntries;
  final String? error;

  bool get isTerminal =>
      status == UpdateJobStatus.done ||
      status == UpdateJobStatus.failed ||
      status == UpdateJobStatus.unknown;

  double get progress {
    if (sourcesTotal <= 0) return status == UpdateJobStatus.done ? 1 : 0;
    return (sourcesDone / sourcesTotal).clamp(0.0, 1.0).toDouble();
  }

  factory UpdateJob.fromJson(Map<String, dynamic> json) => UpdateJob(
        id: Json.string(json['job_id'] ?? json['id']),
        status: _statusFrom(json['status']),
        sourcesTotal: Json.asInt(json['sources_total']) ?? 0,
        sourcesDone: Json.asInt(json['sources_done']) ?? 0,
        newEntries: Json.asInt(json['new_entries'] ?? json['new']) ?? 0,
        error: Json.stringOrNull(json['error']),
      );

  static UpdateJobStatus _statusFrom(Object? value) {
    final raw = value is String ? value.trim().toLowerCase() : '';
    switch (raw) {
      case 'queued':
      case 'pending':
        return UpdateJobStatus.queued;
      case 'running':
      case 'in_progress':
        return UpdateJobStatus.running;
      case 'done':
      case 'success':
      case 'completed':
        return UpdateJobStatus.done;
      case 'failed':
      case 'error':
        return UpdateJobStatus.failed;
      default:
        return UpdateJobStatus.unknown;
    }
  }
}
