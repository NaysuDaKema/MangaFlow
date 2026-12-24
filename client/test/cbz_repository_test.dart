import 'dart:io';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:mangaflow/core/network/api_client.dart';
import 'package:mangaflow/core/storage/download_manager.dart';
import 'package:mangaflow/core/storage/local_store.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/repositories/cbz_repository.dart';

/// End-to-end offline check of D-13: a downloaded chapter is exported to a real
/// CBZ on disk and then imported back as an offline chapter.
///
/// No backend is involved — that is the point of an offline export. `ApiClient`
/// points at a host that is never contacted, and `path_provider` is answered by a
/// mock channel so the test does not need a device.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late Directory root;
  late LocalStore store;
  late CbzRepository repository;

  /// Two "pages" with valid PNG headers so the extension sniffing is realistic.
  Uint8List pageBytes(int seed, {int width = 40, int height = 60}) {
    return Uint8List.fromList(<int>[
      0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A,
      0x00, 0x00, 0x00, 0x0D, 0x49, 0x48, 0x44, 0x52,
      (width >> 24) & 0xFF, (width >> 16) & 0xFF, (width >> 8) & 0xFF, width & 0xFF,
      (height >> 24) & 0xFF, (height >> 16) & 0xFF, (height >> 8) & 0xFF, height & 0xFF,
      0x08, 0x06, 0x00, 0x00, 0x00,
      seed, seed, seed,
    ]);
  }

  setUpAll(() async {
    root = await Directory.systemTemp.createTemp('mangaflow_cbz_test_');
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
      const MethodChannel('plugins.flutter.io/path_provider'),
      (MethodCall call) async => root.path,
    );
    store = await LocalStore.open(directory: '${root.path}/hive');
  });

  setUp(() async {
    final api = ApiClient(baseUrl: 'http://127.0.0.1:9');
    final downloads = DownloadManager(api: api, store: store);
    repository = CbzRepository(
      api: api,
      store: store,
      downloads: downloads,
      supportDirectory: () async => root,
    );
  });

  tearDownAll(() async {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
      const MethodChannel('plugins.flutter.io/path_provider'),
      null,
    );
    await store.close();
    if (await root.exists()) {
      await root.delete(recursive: true);
    }
  });

  /// Stores a chapter the way the downloader would, so export has real files.
  Future<DownloadRecord> seedChapter({
    required String chapterId,
    required String titleId,
    String titleName = 'Example Title',
    double? number = 121,
  }) async {
    final downloads = DownloadManager(
      api: ApiClient(baseUrl: 'http://127.0.0.1:9'),
      store: store,
    );
    return downloads.savePages(
      chapterId: chapterId,
      titleId: titleId,
      titleName: titleName,
      chapterNumber: number,
      pages: <({List<int> bytes, String extension})>[
        (bytes: pageBytes(1), extension: 'png'),
        (bytes: pageBytes(2), extension: 'png'),
      ],
    );
  }

  test('export writes a CBZ with ComicInfo.xml and the pages, in order',
      () async {
    final record = await seedChapter(
      chapterId: 'mangadex:export-me',
      titleId: 'merged:8f14e45f',
    );

    final result = await repository.export(
      CbzExportRequest.fromRecord(record, contentType: 'manga', language: 'ru'),
    );

    expect(await result.file.exists(), isTrue);
    expect(result.file.path, endsWith('.cbz'));
    expect(result.pages, 2);
    expect(result.sizeBytes, greaterThan(0));
    expect(result.comicInfo?.series, 'Example Title');
    expect(result.comicInfo?.number, '121');
    expect(
      result.comicInfo?.manga,
      'YesAndRightToLeft',
      reason: 'manga reads right to left (D-13)',
    );
    expect(result.comicInfo?.pageCount, 2);
  });

  test('a manhwa export is left-to-right', () async {
    final record = await seedChapter(
      chapterId: 'mangadex:manhwa',
      titleId: 'merged:manhwa',
      titleName: 'Manhwa Title',
      number: 3,
    );

    final result = await repository.export(
      CbzExportRequest.fromRecord(record, contentType: 'manhwa'),
    );

    expect(result.comicInfo?.manga, 'No');
  });

  test('export refuses when the chapter was never downloaded', () async {
    expect(
      () => repository.export(
        const CbzExportRequest(
          chapterId: 'mangadex:never-downloaded',
          seriesTitle: 'Nothing',
        ),
      ),
      throwsA(isA<CbzExportException>()),
    );
  });

  test('export → import returns the chapter as a localfolder offline chapter',
      () async {
    final record = await seedChapter(
      chapterId: 'mangadex:round-trip',
      titleId: 'merged:8f14e45f',
      titleName: 'Round Trip',
      number: 7.5,
    );
    final exported = await repository.export(
      CbzExportRequest.fromRecord(record, contentType: 'manga', language: 'ru'),
    );

    final imported = await repository.importFile(exported.file);

    expect(imported.pages, 2);
    expect(imported.record.chapterId, startsWith('localfolder:Round Trip:'));
    expect(imported.record.titleId, 'localfolder:Round Trip');
    expect(imported.record.chapterNumber, 7.5);
    expect(imported.record.titleName, 'Round Trip');
    expect(imported.comicInfo?.series, 'Round Trip');
    expect(imported.rightToLeft, isTrue);

    // The imported chapter is readable offline: the files exist and the store
    // knows about it.
    final persisted = store.downloadFor(imported.record.chapterId);
    expect(persisted, isNotNull);
    expect(persisted!.files, hasLength(2));
    for (final path in persisted.files) {
      expect(await File(path).exists(), isTrue);
    }
  });

  test('import stores bytes in page order', () async {
    final record = await seedChapter(
      chapterId: 'mangadex:order',
      titleId: 'merged:order',
      titleName: 'Order',
      number: 1,
    );
    final exported = await repository.export(
      CbzExportRequest.fromRecord(record, contentType: 'manga'),
    );

    final imported = await repository.importFile(exported.file);

    final first = await File(imported.record.files[0]).readAsBytes();
    final second = await File(imported.record.files[1]).readAsBytes();
    expect(first[first.length - 1], 1);
    expect(second[second.length - 1], 2);
  });

  test('import rejects a file that is not a CBZ', () async {
    final bogus = File('${root.path}/not-a-cbz.cbz');
    await bogus.writeAsBytes(<int>[1, 2, 3, 4, 5]);

    expect(
      () => repository.importFile(bogus),
      throwsA(isA<CbzImportException>()),
    );
  });

  test('an exported archive carries no credential-shaped field', () async {
    final record = await seedChapter(
      chapterId: 'mangadex:secret-scan',
      titleId: 'merged:secret-scan',
      titleName: 'Secret Scan',
    );
    final exported = await repository.export(
      CbzExportRequest.fromRecord(record, contentType: 'manga'),
    );

    final bytes = await exported.file.readAsBytes();
    final text = String.fromCharCodes(bytes.where((b) => b > 0x1F || b == 0x0A));
    for (final forbidden in <String>['token', 'password', 'cookie', 'secret']) {
      expect(text.toLowerCase(), isNot(contains(forbidden)));
    }
  });

  test('listImportCandidates finds the exported archive', () async {
    final record = await seedChapter(
      chapterId: 'mangadex:listed',
      titleId: 'merged:listed',
      titleName: 'Listed',
      number: 2,
    );
    final exported = await repository.export(
      CbzExportRequest.fromRecord(record, contentType: 'manga'),
    );

    final candidates = await repository.listImportCandidates();

    expect(
      candidates.map((file) => file.path),
      contains(exported.file.path),
    );
    expect(
      candidates.every((file) => file.path.toLowerCase().endsWith('.cbz')),
      isTrue,
    );
  });

  test('defaultRightToLeftFor mirrors the reader default', () {
    expect(CbzRepository.defaultRightToLeftFor('manga'), isTrue);
    expect(CbzRepository.defaultRightToLeftFor('manhwa'), isFalse);
    expect(CbzRepository.defaultRightToLeftFor('manhua'), isFalse);
  });

  test('export overwrites its own file rather than duplicating it', () async {
    final record = await seedChapter(
      chapterId: 'mangadex:idempotent',
      titleId: 'merged:idempotent',
      titleName: 'Idempotent',
      number: 1,
    );
    final first = await repository.export(
      CbzExportRequest.fromRecord(record, contentType: 'manga'),
    );
    final second = await repository.export(
      CbzExportRequest.fromRecord(record, contentType: 'manga'),
    );

    expect(second.file.path, first.file.path);

    final matches = (await repository.listImportCandidates())
        .where((file) => file.path == first.file.path)
        .length;
    expect(matches, 1);
  });
}
