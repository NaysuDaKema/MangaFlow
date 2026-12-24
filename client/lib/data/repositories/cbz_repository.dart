import 'dart:io';
import 'dart:isolate';
import 'dart:typed_data';

import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/storage/cbz.dart';
import 'package:mangaflow/core/storage/download_manager.dart';
import 'package:mangaflow/core/storage/local_store.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:path_provider/path_provider.dart';

/// Everything the exporter needs about one chapter.
///
/// A value object instead of eight positional parameters: the CBZ screen builds
/// it from a [DownloadRecord], and a caller that has the real models fills in
/// the richer ComicInfo fields.
class CbzExportRequest {
  const CbzExportRequest({
    required this.chapterId,
    required this.seriesTitle,
    this.titleId = '',
    this.chapterTitle,
    this.chapterNumber,
    this.volume,
    this.chaptersCount,
    this.description,
    this.uploader,
    this.language = '',
    this.contentType = '',
    this.year,
    this.rightToLeft,
    this.pages = const <ChapterPage>[],
    this.allowNetworkFallback = false,
  });

  final String chapterId;
  final String titleId;
  final String seriesTitle;
  final String? chapterTitle;
  final double? chapterNumber;
  final int? volume;
  final int? chaptersCount;
  final String? description;
  final String? uploader;
  final String language;
  final String contentType;
  final int? year;

  /// `null` derives the value from [contentType] (`YesAndRightToLeft` for manga).
  final bool? rightToLeft;

  /// Page descriptors; only needed for the network fallback and extensions.
  final List<ChapterPage> pages;

  final bool allowNetworkFallback;

  /// Builds a request from a downloaded chapter, which is the offline case.
  factory CbzExportRequest.fromRecord(
    DownloadRecord record, {
    String contentType = '',
    String language = '',
    bool allowNetworkFallback = false,
  }) =>
      CbzExportRequest(
        chapterId: record.chapterId,
        titleId: record.titleId,
        seriesTitle: record.titleName,
        chapterNumber: record.chapterNumber,
        contentType: contentType,
        language: language,
        allowNetworkFallback: allowNetworkFallback,
      );
}

/// Offline CBZ export/import (`docs/DECISIONS.md` D-13).
///
/// Export writes `<appSupport>/downloads/exports/<series> - Глава <n>.cbz` with
/// an embedded `ComicInfo.xml`. Import accepts any CBZ, unpacks its images into
/// the same on-disk layout a downloaded chapter uses and registers a
/// [DownloadRecord] under a `localfolder:` chapter id, i.e. the client half of
/// the `localfolder` source flow.
class CbzRepository {
  CbzRepository({
    required ApiClient api,
    required LocalStore store,
    required DownloadManager downloads,
    Future<Directory> Function()? supportDirectory,
  })  : _api = api,
        _store = store,
        _downloads = downloads,
        _supportDirectory = supportDirectory ?? getApplicationSupportDirectory;

  final ApiClient _api;
  final LocalStore _store;
  final DownloadManager _downloads;
  final Future<Directory> Function() _supportDirectory;

  /// Archives above this size are parsed in a background isolate.
  static const int isolateThresholdBytes = 4 * 1024 * 1024;

  static const String _exportsDirName = 'exports';

  /// `true` when the title reads right-to-left, which is what
  /// `ComicInfo/Manga` records (`YesAndRightToLeft` for manga).
  static bool defaultRightToLeftFor(String contentType) =>
      defaultRtlForContentType(contentType);

  Future<Directory> exportsDirectory() async {
    final support = await _supportDirectory();
    final directory = Directory(
      '${support.path}${Platform.pathSeparator}downloads'
      '${Platform.pathSeparator}$_exportsDirName',
    );
    if (!await directory.exists()) {
      await directory.create(recursive: true);
    }
    return directory;
  }

  /// Builds the archive for one downloaded chapter.
  ///
  /// Pages are read from the local download directory. When
  /// [CbzExportRequest.allowNetworkFallback] is true and a page is missing on
  /// disk, it is fetched once through the API (only possible when the request
  /// carries page urls), so a partially cached chapter still exports instead of
  /// failing halfway.
  Future<CbzExportResult> export(
    CbzExportRequest request, {
    void Function(int done, int total)? onProgress,
  }) async {
    final record = _store.downloadFor(request.chapterId);
    final total = request.pages.isNotEmpty
        ? request.pages.length
        : (record?.pagesCount ?? record?.files.length ?? 0);
    if (total <= 0) {
      throw const CbzExportException(
        'Глава не скачана: экспортировать нечего. Скачайте главу целиком.',
      );
    }

    final entries = <CbzEntry>[];
    for (var index = 0; index < total; index++) {
      Uint8List? bytes = await _downloads.pageBytes(request.chapterId, index);

      if (bytes == null && record != null && index < record.files.length) {
        final file = File(record.files[index]);
        if (await file.exists()) {
          try {
            bytes = await file.readAsBytes();
          } catch (_) {
            bytes = null;
          }
        }
      }

      if (bytes == null &&
          request.allowNetworkFallback &&
          index < request.pages.length) {
        final page = request.pages[index];
        final url = page.proxyUrl?.isNotEmpty == true ? page.proxyUrl! : page.url;
        if (url.isNotEmpty) {
          try {
            bytes = await _api.getBytes(url);
          } catch (_) {
            bytes = null;
          }
        }
      }

      if (bytes == null) {
        throw CbzExportException(
          'Страница ${index + 1} из $total не найдена локально. Скачайте главу '
          'целиком или включите догрузку недостающих страниц.',
        );
      }

      entries.add(
        CbzEntry(
          name: cbzPageFileName(index, _extensionForPage(request, index)),
          bytes: bytes,
        ),
      );
      onProgress?.call(index + 1, total);
    }

    final rtl = request.rightToLeft ??
        defaultRightToLeftFor(request.contentType);
    final info = ComicInfo(
      title: request.chapterTitle,
      series: request.seriesTitle,
      number: _numberText(request.chapterNumber),
      volume: request.volume?.toString(),
      count: request.chaptersCount?.toString(),
      summary: request.description,
      writer: request.uploader,
      languageIso: request.language.isEmpty ? null : request.language,
      manga: ComicInfo.mangaValue(rightToLeft: rtl),
      pageCount: entries.length,
      year: request.year,
      scanInformation: 'MangaFlow',
      notes: 'Экспортировано MangaFlow. Офлайн-копия главы.',
    );

    final archive = CbzArchive(entries: entries, comicInfo: info);
    final bytes = archive.toBytes();
    final directory = await exportsDirectory();
    final file = File(
      '${directory.path}${Platform.pathSeparator}${_fileName(request.seriesTitle, request.chapterNumber, request.chapterTitle)}',
    );
    final part = File('${file.path}.part');
    await part.writeAsBytes(bytes, flush: true);
    if (await file.exists()) await file.delete();
    await part.rename(file.path);

    return CbzExportResult(
      file: file,
      pages: entries.length,
      sizeBytes: bytes.length,
      comicInfo: info,
    );
  }

  String _extensionForPage(CbzExportRequest request, int index) {
    if (index < request.pages.length) {
      final page = request.pages[index];
      return _extensionOfName(
        page.proxyUrl?.isNotEmpty == true ? page.proxyUrl! : page.url,
      );
    }
    final record = _store.downloadFor(request.chapterId);
    if (record != null && index < record.files.length) {
      return _extensionOfName(record.files[index]);
    }
    return 'jpg';
  }

  /// Parses [file] and stores its images as an offline chapter.
  Future<CbzImportResult> importFile(File file) async {
    final raw = await file.readAsBytes();
    return importBytes(raw, fallbackName: file.uri.pathSegments.last);
  }

  /// Parses a CBZ from memory. [fallbackName] names the chapter when the archive
  /// carries no `ComicInfo.xml`.
  Future<CbzImportResult> importBytes(
    List<int> raw, {
    String fallbackName = 'import.cbz',
  }) async {
    final bytes = raw is Uint8List ? raw : Uint8List.fromList(raw);
    final CbzArchive archive;
    try {
      // A large archive is unzipped off the UI thread; a small one is faster to
      // parse inline than to schedule on another isolate.
      archive = bytes.length > isolateThresholdBytes
          ? await Isolate.run(() => CbzArchive.fromBytes(bytes))
          : CbzArchive.fromBytes(bytes);
    } on FormatException catch (error) {
      throw CbzImportException(error.message);
    }

    final images = archive.imageEntries;
    if (images.isEmpty) {
      throw const CbzImportException(
        'В архиве нет изображений — импортировать нечего.',
      );
    }

    final info = archive.comicInfo;
    final series = (info?.series ?? _stemOf(fallbackName)).trim();
    final numberText = info?.number?.trim();
    final number = numberText == null ? null : double.tryParse(numberText);
    final titleId = 'localfolder:${series.isEmpty ? 'import' : series}';
    final chapterId = '$titleId:${numberText ?? _stemOf(fallbackName)}';
    final rtl = (info?.manga ?? '').toLowerCase().contains('righttoleft');

    final pages = <({List<int> bytes, String extension})>[
      for (final entry in images)
        (bytes: entry.bytes, extension: _extensionOfName(entry.name)),
    ];

    final record = await _downloads.savePages(
      chapterId: chapterId,
      titleId: titleId,
      titleName: series.isEmpty ? _stemOf(fallbackName) : series,
      chapterNumber: number,
      pages: pages,
    );

    return CbzImportResult(
      record: record,
      comicInfo: info,
      rightToLeft: rtl,
      fileName: fallbackName,
    );
  }

  /// Every `.cbz` file the app can see without a system file picker: the export
  /// directory, the app documents directory and the downloads root.
  Future<List<File>> listImportCandidates() async {
    final roots = <Directory>[];
    roots.add(await exportsDirectory());
    try {
      roots.add(await _supportDirectory());
    } catch (_) {
      // Support directory unavailable — keep the export directory.
    }
    try {
      roots.add(await getApplicationDocumentsDirectory());
    } catch (_) {
      // Documents directory unavailable (desktop without XDG dirs).
    }

    final seen = <String>{};
    final out = <File>[];
    for (final root in roots) {
      if (!await root.exists()) continue;
      try {
        await for (final entity in root.list(followLinks: false)) {
          if (entity is! File) continue;
          if (!entity.path.toLowerCase().endsWith('.cbz')) continue;
          if (seen.add(entity.path)) out.add(entity);
        }
      } catch (_) {
        // Unreadable root — skip it rather than failing the whole listing.
      }
    }
    out.sort((a, b) => b.path.compareTo(a.path));
    return out;
  }

  // ------------------------------------------------------------------ helpers

  String _extensionOfName(String name) {
    final dot = name.lastIndexOf('.');
    if (dot < 0 || dot == name.length - 1) return 'jpg';
    final value = name.substring(dot + 1).toLowerCase();
    return RegExp(r'^[a-z0-9]{2,5}$').hasMatch(value) ? value : 'jpg';
  }

  static String _stemOf(String name) {
    final base = name.split(RegExp(r'[\\/]')).last;
    final dot = base.lastIndexOf('.');
    return dot > 0 ? base.substring(0, dot) : base;
  }

  static String? _numberText(double? value) {
    if (value == null) return null;
    return value == value.roundToDouble()
        ? value.toInt().toString()
        : value.toString();
  }

  /// `<Series> - Глава <n> - <title>.cbz`, with filesystem-illegal characters
  /// replaced. Deterministic, so re-exporting overwrites rather than duplicating.
  static String _fileName(String series, double? number, String? chapterTitle) {
    final buffer = StringBuffer(_safe(series));
    if (number != null) buffer.write(' - Глава ${_numberText(number)}');
    final title = chapterTitle?.trim();
    if (title != null && title.isNotEmpty) buffer.write(' - ${_safe(title)}');
    final name = buffer.toString().trim();
    final shortened = name.length > 120 ? name.substring(0, 120).trim() : name;
    return '${shortened.isEmpty ? 'chapter' : shortened}.cbz';
  }

  static String _safe(String value) => value
      .replaceAll(RegExp(r'[<>:"/\\|?*\x00-\x1F]'), '_')
      .replaceAll(RegExp(r'\s+'), ' ')
      .trim();
}

/// Outcome of a successful export.
class CbzExportResult {
  const CbzExportResult({
    required this.file,
    required this.pages,
    required this.sizeBytes,
    this.comicInfo,
  });

  final File file;
  final int pages;
  final int sizeBytes;
  final ComicInfo? comicInfo;

  String get path => file.path;
}

/// Outcome of a successful import.
class CbzImportResult {
  const CbzImportResult({
    required this.record,
    this.comicInfo,
    this.rightToLeft = false,
    this.fileName = '',
  });

  final DownloadRecord record;
  final ComicInfo? comicInfo;
  final bool rightToLeft;
  final String fileName;

  int get pages => record.pagesCount;
  String get chapterId => record.chapterId;
}

/// Export refused to run (a page is missing locally).
class CbzExportException implements Exception {
  const CbzExportException(this.message);

  final String message;

  @override
  String toString() => 'CbzExportException($message)';
}

/// The uploaded file is not a usable CBZ.
class CbzImportException implements Exception {
  const CbzImportException(this.message);

  final String message;

  @override
  String toString() => 'CbzImportException($message)';
}
