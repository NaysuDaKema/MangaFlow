import 'package:flutter_test/flutter_test.dart';
import 'package:mangaflow/data/models/app_settings.dart' show ReaderModePreference;
import 'package:mangaflow/data/models/chapter_page.dart';
import 'package:mangaflow/data/models/title_card.dart';
import 'package:mangaflow/features/reader/reader_controller.dart';

const TitleCard titleA = TitleCard(id: 'title-1', title: 'Example Title');
const TitleCard titleB = TitleCard(id: 'title-1', title: 'Another Name');
const TitleCard titleC = TitleCard(id: 'title-2', title: 'Example Title');

void main() {
  group('resolveReaderMode — explicit preference always wins', () {
    test('paged wins for every content type', () {
      for (final String type in <String>['manga', 'manhwa', 'manhua', '', 'novel']) {
        expect(
          resolveReaderMode(type, ReaderModePreference.paged),
          ReaderMode.paged,
        );
      }
    });

    test('webtoon wins for every content type', () {
      for (final String type in <String>['manga', 'manhwa', 'manhua', '', 'novel']) {
        expect(
          resolveReaderMode(type, ReaderModePreference.webtoon),
          ReaderMode.webtoon,
        );
      }
    });
  });

  group('resolveReaderMode — auto', () {
    test('manhwa and manhua become webtoon', () {
      expect(resolveReaderMode('manhwa', ReaderModePreference.auto), ReaderMode.webtoon);
      expect(resolveReaderMode('manhua', ReaderModePreference.auto), ReaderMode.webtoon);
    });

    test('the content type is trimmed and lower-cased', () {
      expect(resolveReaderMode('MANHWA', ReaderModePreference.auto), ReaderMode.webtoon);
      expect(resolveReaderMode('  Manhua ', ReaderModePreference.auto), ReaderMode.webtoon);
      expect(resolveReaderMode('MANGA', ReaderModePreference.auto), ReaderMode.paged);
    });

    test('manga and unknown/empty types become paged', () {
      expect(resolveReaderMode('manga', ReaderModePreference.auto), ReaderMode.paged);
      expect(resolveReaderMode('', ReaderModePreference.auto), ReaderMode.paged);
      expect(resolveReaderMode('   ', ReaderModePreference.auto), ReaderMode.paged);
      expect(resolveReaderMode('novel', ReaderModePreference.auto), ReaderMode.paged);
    });
  });

  group('clampPageIndex', () {
    test('negative indexes collapse to 0', () {
      expect(clampPageIndex(-1, 10), 0);
      expect(clampPageIndex(-100, 10), 0);
    });

    test('in-range indexes are unchanged', () {
      expect(clampPageIndex(0, 10), 0);
      expect(clampPageIndex(5, 10), 5);
      expect(clampPageIndex(9, 10), 9);
    });

    test('indexes at or past pageCount collapse to pageCount - 1', () {
      expect(clampPageIndex(10, 10), 9);
      expect(clampPageIndex(99, 10), 9);
      expect(clampPageIndex(1, 1), 0);
    });

    test('an empty chapter always yields 0', () {
      expect(clampPageIndex(0, 0), 0);
      expect(clampPageIndex(5, 0), 0);
      expect(clampPageIndex(-5, 0), 0);
    });
  });

  group('readerProgressFor', () {
    test('0 total is 0.0', () {
      expect(readerProgressFor(0, 0), 0.0);
      expect(readerProgressFor(5, 0), 0.0);
      expect(readerProgressFor(-5, 0), 0.0);
    });

    test('boundaries', () {
      expect(readerProgressFor(0, 4), 0.0);
      expect(readerProgressFor(1, 1), closeTo(1.0, 1e-9));
      expect(readerProgressFor(4, 4), closeTo(1.0, 1e-9));
    });

    test('mid-range values', () {
      expect(readerProgressFor(1, 4), closeTo(0.25, 1e-9));
      expect(readerProgressFor(2, 4), closeTo(0.5, 1e-9));
      expect(readerProgressFor(3, 4), closeTo(0.75, 1e-9));
      expect(readerProgressFor(1, 3), closeTo(1 / 3, 1e-9));
    });

    test('out-of-range values are clamped to 0..1', () {
      expect(readerProgressFor(-3, 4), 0.0);
      expect(readerProgressFor(9, 4), closeTo(1.0, 1e-9));
    });
  });

  group('ReaderArgs equality and hashCode', () {
    test('same chapterId and no title are equal', () {
      const ReaderArgs a = ReaderArgs(chapterId: 'chapter-1');
      const ReaderArgs b = ReaderArgs(chapterId: 'chapter-1');
      expect(a == b, isTrue);
      expect(a.hashCode, b.hashCode);
    });

    test('same chapterId and same title id are equal', () {
      const ReaderArgs a = ReaderArgs(chapterId: 'chapter-1', title: titleA);
      const ReaderArgs b = ReaderArgs(chapterId: 'chapter-1', title: titleB);
      expect(a == b, isTrue);
      expect(a.hashCode, b.hashCode);
    });

    test('same chapterId and title instance is equal to itself', () {
      const ReaderArgs a = ReaderArgs(chapterId: 'chapter-1', title: titleA);
      expect(a == a, isTrue);
      expect(a == ReaderArgs(chapterId: 'chapter-1', title: titleA), isTrue);
    });

    test('differing chapterIds are not equal', () {
      const ReaderArgs a = ReaderArgs(chapterId: 'chapter-1', title: titleA);
      const ReaderArgs b = ReaderArgs(chapterId: 'chapter-2', title: titleA);
      expect(a == b, isFalse);
    });

    test('differing title ids are not equal', () {
      const ReaderArgs a = ReaderArgs(chapterId: 'chapter-1', title: titleA);
      const ReaderArgs b = ReaderArgs(chapterId: 'chapter-1', title: titleC);
      expect(a == b, isFalse);
    });

    test('a missing title is not equal to a present one', () {
      const ReaderArgs a = ReaderArgs(chapterId: 'chapter-1');
      const ReaderArgs b = ReaderArgs(chapterId: 'chapter-1', title: titleA);
      expect(a == b, isFalse);
      expect(b == a, isFalse);
    });

    test('a non-ReaderArgs object is not equal', () {
      const ReaderArgs a = ReaderArgs(chapterId: 'chapter-1');
      expect(a == 'chapter-1', isFalse);
      expect(a == Object(), isFalse);
    });
  });

  group('ReaderState value type', () {
    const ReaderPageState first = ReaderPageState(
      page: ChapterPage(index: 0, url: 'https://cdn.example/1.png'),
    );
    const ReaderPageState second = ReaderPageState(
      page: ChapterPage(
        index: 1,
        url: 'https://cdn.example/2.png',
        proxyUrl: '/api/v1/image?url=u',
      ),
    );

    test('an empty state reports no pages', () {
      const ReaderState state = ReaderState();
      expect(state.hasPages, isFalse);
      expect(state.pageCount, 0);
      expect(state.currentPageNumber, 0);
      expect(state.progress, 0.0);
      expect(state.currentPage, isNull);
      expect(state.isTranslating, isFalse);
      expect(state.mode, ReaderMode.paged);
      expect(state.preloadCount, 3);
    });

    test('a populated state derives page number and progress', () {
      const ReaderState state = ReaderState(
        pages: <ReaderPageState>[first, second],
        currentIndex: 1,
      );
      expect(state.hasPages, isTrue);
      expect(state.pageCount, 2);
      expect(state.currentPageNumber, 2);
      expect(state.progress, closeTo(1.0, 1e-9));
      expect(state.currentPage, isNotNull);
      expect(state.currentPage!.page.url, 'https://cdn.example/2.png');
      expect(state.isTranslating, isFalse);
    });

    test('an out-of-range currentIndex yields no current page', () {
      const ReaderState state = ReaderState(
        pages: <ReaderPageState>[first],
        currentIndex: 5,
      );
      expect(state.currentPage, isNull);
      expect(state.currentPageNumber, 6);
      expect(state.progress, closeTo(1.0, 1e-9));
    });

    test('isTranslating follows the page flags', () {
      const ReaderState state = ReaderState(
        pages: <ReaderPageState>[
          first,
          ReaderPageState(page: ChapterPage(index: 1), isLoading: true),
        ],
      );
      expect(state.isTranslating, isTrue);
    });
  });
}
