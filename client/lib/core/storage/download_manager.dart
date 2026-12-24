import 'dart:io';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/network/api_exception.dart';
import 'package:mangaflow/core/storage/local_store.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:path_provider/path_provider.dart';

/// Downloads chapter pages to `<appSupport>/downloads/<chapterId>/<index>.<ext>`
/// and keeps the matching [DownloadRecord] in [LocalStore].
class DownloadManager {
  DownloadManager({required ApiClient api, required LocalStore store})
      : _api = api,
        _store = store;

  final ApiClient _api;
  final LocalStore _store;

  static const String _downloadsDirName = 'downloads';
  static const String _partSuffix = '.part';
  static const String _fallbackExtension = 'jpg';
  static const Set<String> _knownExtensions = <String>{
    'png',
    'jpg',
    'jpeg',
    'webp',
    'gif',
    'avif',
  };

  /// Downloads every page of [chapter]. Already-present files are kept, so the
  /// method is resumable. Reports progress through [onProgress] after each page.
  ///
  /// On any failure the partially written chapter directory is removed and an
  /// [ApiException] is thrown.
  Future<DownloadRecord> downloadChapter({
    required Chapter chapter,
    required TitleCard title,
    required List<ChapterPage> pages,
    void Function(int done, int total)? onProgress,
    CancelToken? cancelToken,
  }) async {
    final directory = await _chapterDir(chapter.id);
    final total = pages.length;
    var done = 0;

    try {
      if (!await directory.exists()) {
        await directory.create(recursive: true);
      }

      final files = <String>[];
      var sizeBytes = 0;

      for (var index = 0; index < pages.length; index++) {
        final page = pages[index];
        final extension = _extensionFor(page);
        final file = File(
          '${directory.path}${Platform.pathSeparator}$index.$extension',
        );

        if (!await file.exists()) {
          final url = _urlFor(page);
          final bytes = await _api.getBytes(url, cancelToken: cancelToken);

          final part = File('${file.path}$_partSuffix');
          await part.writeAsBytes(bytes, flush: true);
          if (await file.exists()) {
            await file.delete();
          }
          await part.rename(file.path);
        }

        if (await file.exists()) {
          sizeBytes += await file.length();
        }
        files.add(file.path);

        done++;
        onProgress?.call(done, total);
      }

      final record = DownloadRecord(
        chapterId: chapter.id,
        titleId: title.id,
        titleName: title.title,
        chapterNumber: chapter.number,
        pagesCount: pages.length,
        files: files,
        cachedAt: DateTime.now(),
        sizeBytes: sizeBytes,
      );
      await _store.saveDownload(record);
      return record;
    } catch (error) {
      await _deleteDirectory(directory);
      if (error is ApiException) rethrow;
      if (error is DioException) throw ApiException.fromDio(error);
      throw ApiException(
        ApiErrorKind.unknown,
        'Не удалось скачать главу: $error',
        detail: '$error',
      );
    }
  }

  /// Removes the chapter directory and its [DownloadRecord].
  Future<void> deleteChapter(String chapterId) async {
    final directory = await _chapterDir(chapterId);
    await _deleteDirectory(directory);
    await _store.removeDownload(chapterId);
  }

  /// Persists already-obtained page bytes as an offline chapter.
  ///
  /// Used by the CBZ importer: the pages come out of a container instead of the
  /// network, but the on-disk layout and the [DownloadRecord] are identical to a
  /// downloaded chapter, so the reader needs no special case to open them.
  Future<DownloadRecord> savePages({
    required String chapterId,
    required String titleId,
    required String titleName,
    required List<({List<int> bytes, String extension})> pages,
    double? chapterNumber,
  }) async {
    if (chapterId.isEmpty) {
      throw const ApiException(
        ApiErrorKind.badResponse,
        'Не удалось импортировать главу: пустой идентификатор.',
      );
    }
    if (pages.isEmpty) {
      throw const ApiException(
        ApiErrorKind.badResponse,
        'В архиве не найдено ни одной страницы-изображения.',
      );
    }

    final directory = await _chapterDir(chapterId);
    try {
      if (!await directory.exists()) {
        await directory.create(recursive: true);
      }

      final files = <String>[];
      var sizeBytes = 0;
      for (var index = 0; index < pages.length; index++) {
        final page = pages[index];
        final extension = _sanitiseExtension(page.extension);
        final file = File(
          '${directory.path}${Platform.pathSeparator}$index.$extension',
        );
        final bytes = page.bytes is Uint8List
            ? page.bytes as Uint8List
            : Uint8List.fromList(page.bytes);
        final part = File('${file.path}$_partSuffix');
        await part.writeAsBytes(bytes, flush: true);
        if (await file.exists()) {
          await file.delete();
        }
        await part.rename(file.path);
        sizeBytes += bytes.length;
        files.add(file.path);
      }

      final record = DownloadRecord(
        chapterId: chapterId,
        titleId: titleId,
        titleName: titleName,
        chapterNumber: chapterNumber,
        pagesCount: pages.length,
        files: files,
        cachedAt: DateTime.now(),
        sizeBytes: sizeBytes,
      );
      await _store.saveDownload(record);
      return record;
    } catch (error) {
      await _deleteDirectory(directory);
      if (error is ApiException) rethrow;
      throw ApiException(
        ApiErrorKind.unknown,
        'Не удалось сохранить страницы главы: $error',
        detail: '$error',
      );
    }
  }

  /// Reads a downloaded page back as raw bytes (used by CBZ export).
  Future<Uint8List?> pageBytes(String chapterId, int index) async {
    final file = await pageFile(chapterId, index);
    if (file == null) return null;
    try {
      return await file.readAsBytes();
    } catch (_) {
      return null;
    }
  }

  /// Local file for page [index] when the chapter is downloaded and the file is
  /// still on disk, otherwise null. Prefers the recorded path, then scans the
  /// chapter directory for `<index>.*`.
  Future<File?> pageFile(String chapterId, int index) async {
    if (index < 0) return null;

    final record = _store.downloadFor(chapterId);
    if (record != null && index < record.files.length) {
      final recorded = File(record.files[index]);
      if (await recorded.exists()) return recorded;
      return null;
    }

    final directory = await _chapterDir(chapterId);
    if (!await directory.exists()) return null;
    await for (final entity in directory.list()) {
      if (entity is! File) continue;
      final name = entity.path.split(Platform.pathSeparator).last;
      final dot = name.lastIndexOf('.');
      final stem = dot > 0 ? name.substring(0, dot) : name;
      if (stem == '$index') return entity;
    }
    return null;
  }

  /// Total size of the downloads root in bytes.
  Future<int> cacheSizeBytes() async {
    final root = await _downloadsRoot();
    if (!await root.exists()) return 0;
    var total = 0;
    await for (final entity in root.list(recursive: true, followLinks: false)) {
      if (entity is File) {
        try {
          total += await entity.length();
        } catch (_) {
          // File vanished mid-walk — ignore.
        }
      }
    }
    return total;
  }

  /// Deletes every downloaded file and its [DownloadRecord]. Favourites,
  /// history and bookmarks are left untouched.
  Future<void> clearCache() async {
    final root = await _downloadsRoot();
    await _deleteDirectory(root);
    for (final record in _store.downloads) {
      await _store.removeDownload(record.chapterId);
    }
  }

  // ------------------------------------------------------------------ helpers

  Future<Directory> _downloadsRoot() async {
    final support = await getApplicationSupportDirectory();
    return Directory(
      '${support.path}${Platform.pathSeparator}$_downloadsDirName',
    );
  }

  Future<Directory> _chapterDir(String chapterId) async {
    final root = await _downloadsRoot();
    return Directory(
      '${root.path}${Platform.pathSeparator}${_safeSegment(chapterId)}',
    );
  }

  /// Plausible source url for a page: the proxy when present, the original else.
  String _urlFor(ChapterPage page) {
    final proxy = page.proxyUrl;
    if (proxy != null && proxy.trim().isNotEmpty) return proxy;
    return page.url;
  }

  String _extensionFor(ChapterPage page) => _extensionFromUrl(_urlFor(page));

  /// Normalises an extension coming from a CBZ member name.
  String _sanitiseExtension(String raw) {
    final value = raw.trim().toLowerCase().replaceAll(RegExp(r'[^a-z0-9]'), '');
    if (value.isEmpty) return _fallbackExtension;
    if (value == 'jpeg') return 'jpeg';
    return _knownExtensions.contains(value) ? value : _fallbackExtension;
  }

  String _extensionFromUrl(String url) {
    final uri = Uri.tryParse(url);
    final path = uri != null ? uri.path : url;
    final segments = path.split('/');
    if (segments.isEmpty) return _fallbackExtension;
    final segment = segments.last;
    final dot = segment.lastIndexOf('.');
    if (dot >= 0 && dot < segment.length - 1) {
      final extension = segment.substring(dot + 1).toLowerCase();
      if (_knownExtensions.contains(extension)) return extension;
    }
    return _fallbackExtension;
  }

  /// Chapter ids look like `mangadex:80145cd2-…`; `:` and `/` are illegal in
  /// Windows file names, so anything outside `[A-Za-z0-9._-]` becomes `_`.
  /// The mapping is deterministic, so lookups stay stable across restarts.
  String _safeSegment(String value) {
    final buffer = StringBuffer();
    for (final unit in value.codeUnits) {
      final isDigit = unit >= 0x30 && unit <= 0x39;
      final isUpper = unit >= 0x41 && unit <= 0x5A;
      final isLower = unit >= 0x61 && unit <= 0x7A;
      final isSafe = unit == 0x2E || unit == 0x5F || unit == 0x2D;
      buffer.writeCharCode(
        (isDigit || isUpper || isLower || isSafe) ? unit : 0x5F,
      );
    }
    final safe = buffer.toString();
    return safe.isEmpty ? '_' : safe;
  }

  Future<void> _deleteDirectory(Directory directory) async {
    try {
      if (await directory.exists()) {
        await directory.delete(recursive: true);
      }
    } catch (_) {
      // Best effort: a locked file must not mask the original error.
    }
  }
}
