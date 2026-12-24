import 'package:flutter_test/flutter_test.dart';
import 'package:mangaflow/data/models/catalog_page.dart';
import 'package:mangaflow/data/models/chapter.dart';
import 'package:mangaflow/data/models/chapter_page.dart';
import 'package:mangaflow/data/models/history_entry.dart';
import 'package:mangaflow/data/models/source_info.dart';
import 'package:mangaflow/data/models/title_card.dart';

/// One item of `GET /catalog` — `docs/API.md` §3.
Map<String, dynamic> titleCardJson() => <String, dynamic>{
  'id': 'mangadex:80145cd2-6f4e-4f5a-9a1e-2f1a6a3f9d10',
  'source_id': 'mangadex',
  'source_name': 'MangaDex',
  'title': 'Example Title',
  'alt_titles': <String>['Пример'],
  'cover_url': 'https://uploads.mangadex.org/covers/example/512.jpg',
  'cover_proxy_url':
      '/api/v1/image?url=https%3A%2F%2Fuploads.mangadex.org%2Fcovers%2Fexample%2F512.jpg&w=512',
  'type': 'manhwa',
  'status': 'ongoing',
  'year': 2023,
  'original_language': 'ko',
  'rating': 8.4,
  'genres': <String>['action', 'drama'],
  'chapters_count': 120,
  'description': 'Short synopsis...',
  'is_favorite': false,
  'translation_status': 'none',
  'updated_at': '2026-01-05T18:22:31Z',
};

/// `Chapter` — `docs/API.md` §4.
Map<String, dynamic> chapterJson() => <String, dynamic>{
  'id': 'mangadex:chapter-uuid',
  'title_id': 'mangadex:title-uuid',
  'source_id': 'mangadex',
  'number': 12.5,
  'volume': 2,
  'title': 'The meeting',
  'language': 'ru',
  'pages_count': 24,
  'published_at': '2025-11-02T10:00:00Z',
  'uploader': 'scanlation-group',
  'is_bookmarked': false,
  'is_downloaded': false,
  'read': false,
  'progress': 0.35,
};

/// `Page` — `docs/API.md` §4.
Map<String, dynamic> pageJson() => <String, dynamic>{
  'index': 0,
  'url': 'https://cdn.example/1.png',
  'proxy_url': '/api/v1/image?url=https%3A%2F%2Fcdn.example%2F1.png',
  'width': 800,
  'height': 1200,
  'translated': false,
  'translation_url': null,
  'page_hash': null,
};

/// `HistoryEntry` — `docs/API.md` §8.
Map<String, dynamic> historyJson() => <String, dynamic>{
  'title_id': 'mangadex:title-uuid',
  'chapter_id': 'mangadex:chapter-uuid',
  'title_name': 'Example Title',
  'cover_url': 'https://uploads.mangadex.org/covers/example/512.jpg',
  'chapter_number': 12.5,
  'page': 7,
  'pages_count': 24,
  'progress': 0.29,
  'updated_at': '2026-01-05T18:22:31Z',
};

/// `SourceInfo` — `docs/API.md` §2.
Map<String, dynamic> sourceJson() => <String, dynamic>{
  'id': 'mangadex',
  'name': 'MangaDex',
  'version': '1.0.0',
  'icon_url': null,
  'homepage': 'https://mangadex.org',
  'languages': <String>['ja', 'ko', 'zh', 'en'],
  'content_types': <String>['manga', 'manhwa', 'manhua'],
  'enabled': true,
  'requires_config': false,
  'config_schema': <String, dynamic>{},
  'legal_note': 'Official public API.',
  'healthy': true,
};

void main() {
  group('TitleCard', () {
    test('fromJson maps every §3 field', () {
      final TitleCard card = TitleCard.fromJson(titleCardJson());
      expect(card.id, 'mangadex:80145cd2-6f4e-4f5a-9a1e-2f1a6a3f9d10');
      expect(card.sourceId, 'mangadex');
      expect(card.sourceName, 'MangaDex');
      expect(card.title, 'Example Title');
      expect(card.type, 'manhwa');
      expect(card.status, 'ongoing');
      expect(card.originalLanguage, 'ko');
      expect(card.translationStatus, 'none');
      expect(card.altTitles, equals(<String>['Пример']));
      expect(card.genres, equals(<String>['action', 'drama']));
      expect(
        card.coverUrl,
        'https://uploads.mangadex.org/covers/example/512.jpg',
      );
      expect(card.coverProxyUrl, isNotNull);
      expect(card.coverProxyUrl!.contains('%3A%2F%2F'), isTrue);
      expect(card.description, 'Short synopsis...');
      expect(card.updatedAtRaw, '2026-01-05T18:22:31Z');
      expect(card.updatedAt, DateTime.utc(2026, 1, 5, 18, 22, 31));
      expect(card.year, 2023);
      expect(card.chaptersCount, 120);
      expect(card.rating, 8.4);
      expect(card.isFavorite, isFalse);
      expect(card.isWebtoon, isTrue);
    });

    test('toJson → fromJson round-trip is stable', () {
      final TitleCard card = TitleCard.fromJson(titleCardJson());
      final TitleCard reparsed = TitleCard.fromJson(card.toJson());
      expect(reparsed.toJson(), equals(card.toJson()));
      expect(reparsed.updatedAt, card.updatedAt);
      expect(reparsed.coverProxyUrl, card.coverProxyUrl);
      expect(reparsed.year, card.year);
      expect(reparsed.rating, card.rating);
    });

    test('translationStatus round-trips for partial and full', () {
      for (final String status in <String>['partial', 'full']) {
        final Map<String, dynamic> json = titleCardJson()
          ..['translation_status'] = status;
        final TitleCard card = TitleCard.fromJson(json);
        expect(card.translationStatus, status);
        expect(
          TitleCard.fromJson(card.toJson()).translationStatus,
          status,
        );
      }
    });

    test('nullable fields are null when absent', () {
      final TitleCard card = TitleCard.fromJson(<String, dynamic>{
        'id': 'mangadex:x',
      });
      expect(card.year, isNull);
      expect(card.rating, isNull);
      expect(card.coverUrl, isNull);
      expect(card.coverProxyUrl, isNull);
      expect(card.description, isNull);
      expect(card.updatedAt, isNull);
      expect(card.updatedAtRaw, isNull);
      expect(card.chaptersCount, isNull);
    });

    test('an empty map parses with the documented defaults', () {
      final TitleCard card = TitleCard.fromJson(<String, dynamic>{});
      expect(card.id, '');
      expect(card.type, 'manga');
      expect(card.status, 'unknown');
      expect(card.originalLanguage, 'other');
      expect(card.translationStatus, 'none');
      expect(card.altTitles.length, 0);
      expect(card.genres.length, 0);
      expect(card.isFavorite, isFalse);
      expect(card.isWebtoon, isFalse);
    });
  });

  group('Chapter', () {
    test('fromJson maps every §4 field', () {
      final Chapter chapter = Chapter.fromJson(chapterJson());
      expect(chapter.id, 'mangadex:chapter-uuid');
      expect(chapter.titleId, 'mangadex:title-uuid');
      expect(chapter.sourceId, 'mangadex');
      expect(chapter.language, 'ru');
      expect(chapter.number, 12.5);
      expect(chapter.volume, 2);
      expect(chapter.pagesCount, 24);
      expect(chapter.title, 'The meeting');
      expect(chapter.uploader, 'scanlation-group');
      expect(chapter.publishedAtRaw, '2025-11-02T10:00:00Z');
      expect(chapter.publishedAt, DateTime.utc(2025, 11, 2, 10));
      expect(chapter.isBookmarked, isFalse);
      expect(chapter.isDownloaded, isFalse);
      expect(chapter.read, isFalse);
      expect(chapter.progress, 0.35);
    });

    test('progress defaults to 0.0 and round-trips when present', () {
      final Chapter absent = Chapter.fromJson(<String, dynamic>{'id': 'c1'});
      expect(absent.progress, 0.0);

      final Chapter chapter = Chapter.fromJson(chapterJson());
      final Chapter reparsed = Chapter.fromJson(chapter.toJson());
      expect(reparsed.toJson(), equals(chapter.toJson()));
      expect(reparsed.progress, 0.35);
      expect(reparsed.publishedAt, chapter.publishedAt);
    });

    test('nullable fields present and absent', () {
      final Chapter full = Chapter.fromJson(chapterJson());
      expect(full.number, isNotNull);
      expect(full.volume, isNotNull);
      expect(full.pagesCount, isNotNull);
      expect(full.title, isNotNull);
      expect(full.uploader, isNotNull);
      expect(full.publishedAt, isNotNull);

      final Chapter bare = Chapter.fromJson(<String, dynamic>{});
      expect(bare.id, '');
      expect(bare.number, isNull);
      expect(bare.volume, isNull);
      expect(bare.pagesCount, isNull);
      expect(bare.title, isNull);
      expect(bare.uploader, isNull);
      expect(bare.publishedAt, isNull);
      expect(bare.progress, 0.0);
    });
  });

  group('ChapterPage', () {
    test('fromJson maps every §4 Page field', () {
      final ChapterPage page = ChapterPage.fromJson(pageJson());
      expect(page.index, 0);
      expect(page.url, 'https://cdn.example/1.png');
      expect(page.proxyUrl, isNotNull);
      expect(page.translationUrl, isNull);
      expect(page.pageHash, isNull);
      expect(page.width, 800);
      expect(page.height, 1200);
      expect(page.translated, isFalse);
    });

    test('toJson → fromJson round-trip is stable', () {
      final ChapterPage page = ChapterPage.fromJson(pageJson());
      final ChapterPage reparsed = ChapterPage.fromJson(page.toJson());
      expect(reparsed.toJson(), equals(page.toJson()));
      expect(reparsed.index, page.index);
      expect(reparsed.url, page.url);
      expect(reparsed.width, page.width);
      expect(reparsed.height, page.height);
    });

    test('translation fields round-trip and defaults hold', () {
      final ChapterPage translated = ChapterPage.fromJson(<String, dynamic>{
        'index': 3,
        'url': 'https://cdn.example/4.png',
        'translated': true,
        'translation_url': '/api/v1/translate/abc',
        'page_hash': 'abc',
      });
      expect(translated.translated, isTrue);
      expect(translated.translationUrl, '/api/v1/translate/abc');
      expect(translated.pageHash, 'abc');
      expect(
        ChapterPage.fromJson(translated.toJson()).translationUrl,
        '/api/v1/translate/abc',
      );

      final ChapterPage bare = ChapterPage.fromJson(<String, dynamic>{});
      expect(bare.index, 0);
      expect(bare.url, '');
      expect(bare.proxyUrl, isNull);
      expect(bare.translationUrl, isNull);
      expect(bare.pageHash, isNull);
      expect(bare.width, isNull);
      expect(bare.height, isNull);
      expect(bare.translated, isFalse);
    });
  });

  group('HistoryEntry', () {
    test('fromJson maps every §8 field', () {
      final HistoryEntry entry = HistoryEntry.fromJson(historyJson());
      expect(entry.titleId, 'mangadex:title-uuid');
      expect(entry.chapterId, 'mangadex:chapter-uuid');
      expect(entry.titleName, 'Example Title');
      expect(
        entry.coverUrl,
        'https://uploads.mangadex.org/covers/example/512.jpg',
      );
      expect(entry.chapterNumber, 12.5);
      expect(entry.page, 7);
      expect(entry.pagesCount, 24);
      expect(entry.progress, 0.29);
      expect(entry.updatedAt, DateTime.utc(2026, 1, 5, 18, 22, 31));
    });

    test('toJson → fromJson round-trip is stable', () {
      final HistoryEntry entry = HistoryEntry.fromJson(historyJson());
      final HistoryEntry reparsed = HistoryEntry.fromJson(entry.toJson());
      expect(reparsed.toJson(), equals(entry.toJson()));
      expect(reparsed.updatedAt, entry.updatedAt);
      expect(reparsed.progress, entry.progress);
    });

    test('nullable cover, chapter number and updated_at are null when absent', () {
      final HistoryEntry bare = HistoryEntry.fromJson(<String, dynamic>{});
      expect(bare.titleId, '');
      expect(bare.chapterId, '');
      expect(bare.titleName, '');
      expect(bare.coverUrl, isNull);
      expect(bare.chapterNumber, isNull);
      expect(bare.updatedAt, isNull);
      expect(bare.page, 0);
      expect(bare.pagesCount, 0);
      expect(bare.progress, 0.0);
    });
  });

  group('SourceInfo', () {
    test('fromJson maps every §2 field', () {
      final SourceInfo source = SourceInfo.fromJson(sourceJson());
      expect(source.id, 'mangadex');
      expect(source.name, 'MangaDex');
      expect(source.version, '1.0.0');
      expect(source.iconUrl, isNull);
      expect(source.homepage, 'https://mangadex.org');
      expect(source.legalNote, 'Official public API.');
      expect(source.languages, equals(<String>['ja', 'ko', 'zh', 'en']));
      expect(
        source.contentTypes,
        equals(<String>['manga', 'manhwa', 'manhua']),
      );
      expect(source.enabled, isTrue);
      expect(source.requiresConfig, isFalse);
      expect(source.configSchema.length, 0);
      expect(source.healthy, isTrue);
    });

    test('toJson → fromJson round-trip is stable', () {
      final SourceInfo source = SourceInfo.fromJson(sourceJson());
      final SourceInfo reparsed = SourceInfo.fromJson(source.toJson());
      expect(reparsed.toJson(), equals(source.toJson()));
      expect(reparsed.languages, equals(source.languages));
      expect(reparsed.enabled, source.enabled);
      expect(reparsed.healthy, source.healthy);
    });

    test('an empty map parses without throwing', () {
      final SourceInfo bare = SourceInfo.fromJson(<String, dynamic>{});
      expect(bare.id, '');
      expect(bare.name, '');
      expect(bare.version, '');
      expect(bare.iconUrl, isNull);
      expect(bare.homepage, isNull);
      expect(bare.legalNote, isNull);
      expect(bare.languages.length, 0);
      expect(bare.contentTypes.length, 0);
      expect(bare.enabled, isFalse);
      expect(bare.requiresConfig, isFalse);
      expect(bare.configSchema.length, 0);
      expect(bare.healthy, isNull);
    });
  });

  group('CatalogPage', () {
    test('fromJson maps items and the pagination envelope', () {
      final Map<String, dynamic> json = <String, dynamic>{
        'items': <Map<String, dynamic>>[titleCardJson()],
        'total': 1284,
        'page': 1,
        'page_size': 24,
        'has_more': true,
      };
      final CatalogPage catalog = CatalogPage.fromJson(json);
      expect(catalog.items.length, 1);
      expect(catalog.items.first.id, 'mangadex:80145cd2-6f4e-4f5a-9a1e-2f1a6a3f9d10');
      expect(catalog.items.first.title, 'Example Title');
      expect(catalog.total, 1284);
      expect(catalog.page, 1);
      expect(catalog.pageSize, 24);
      expect(catalog.hasMore, isTrue);
    });

    test('hasMore is false at the end of the list', () {
      final CatalogPage catalog = CatalogPage.fromJson(<String, dynamic>{
        'items': <Map<String, dynamic>>[],
        'total': 1284,
        'page': 54,
        'page_size': 24,
        'has_more': false,
      });
      expect(catalog.hasMore, isFalse);
      expect(catalog.items.length, 0);
      expect(catalog.page, 54);
    });

    test('toJson → fromJson round-trip is stable', () {
      final CatalogPage catalog = CatalogPage.fromJson(<String, dynamic>{
        'items': <Map<String, dynamic>>[titleCardJson()],
        'total': 1284,
        'page': 2,
        'page_size': 24,
        'has_more': true,
      });
      final CatalogPage reparsed = CatalogPage.fromJson(catalog.toJson());
      expect(reparsed.toJson(), equals(catalog.toJson()));
      expect(reparsed.hasMore, catalog.hasMore);
      expect(reparsed.items.first.toJson(), equals(catalog.items.first.toJson()));
    });

    test('an empty map falls back to the documented defaults', () {
      final CatalogPage empty = CatalogPage.fromJson(<String, dynamic>{});
      expect(empty.items.length, 0);
      expect(empty.total, 0);
      expect(empty.page, 1);
      expect(empty.pageSize, 24);
      expect(empty.hasMore, isFalse);
      expect(CatalogPage.empty.hasMore, isFalse);
      expect(CatalogPage.empty.pageSize, 24);
    });
  });
}
