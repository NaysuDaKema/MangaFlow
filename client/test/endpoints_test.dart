import 'package:flutter_test/flutter_test.dart';
import 'package:mangaflow/core/network/endpoints.dart';

void main() {
  group('Endpoints — static paths', () {
    test('meta and source constants', () {
      expect(Endpoints.apiPrefix, '/api/v1');
      expect(Endpoints.health, '/health');
      expect(Endpoints.sources, '/sources');
      expect(Endpoints.sourcesReload, '/sources/reload');
    });

    test('catalog, genres, pages, home, settings', () {
      expect(Endpoints.catalog, '/catalog');
      expect(Endpoints.genres, '/genres');
      expect(Endpoints.pages, '/pages');
      expect(Endpoints.home, '/home');
      expect(Endpoints.settings, '/settings');
    });

    test('translation and auth constants', () {
      expect(Endpoints.translate, '/translate');
      expect(Endpoints.translateBatch, '/translate/batch');
      expect(Endpoints.translateCache, '/translate/cache');
      expect(Endpoints.authLocal, '/auth/local');
      expect(Endpoints.authMe, '/auth/me');
    });

    test('library constants', () {
      expect(Endpoints.favorites, '/library/favorites');
      expect(Endpoints.history, '/library/history');
      expect(Endpoints.progress, '/library/progress');
      expect(Endpoints.bookmarks, '/library/bookmarks');
      expect(Endpoints.downloads, '/library/downloads');
    });
  });

  group('Endpoints — source builders', () {
    test('config / enable / check', () {
      expect(Endpoints.sourcesConfig('abc'), '/sources/abc/config');
      expect(Endpoints.sourcesEnable('abc'), '/sources/abc/enable');
      expect(Endpoints.sourcesCheck('abc'), '/sources/abc/check');
    });

    test('percent-encodes the source id', () {
      expect(Endpoints.sourcesCheck('a b'), '/sources/a%20b/check');
      expect(Endpoints.sourcesConfig('a/b'), '/sources/a%2Fb/config');
    });
  });

  group('Endpoints — title and chapter builders', () {
    test('namespaced ids are percent-encoded', () {
      expect(Endpoints.title('mangadex:1'), '/title/mangadex%3A1');
      expect(
        Endpoints.titleChapters('mangadex:1'),
        '/title/mangadex%3A1/chapters',
      );
      expect(Endpoints.chapter('mangadex:1'), '/chapter/mangadex%3A1');
    });

    test('translateImage', () {
      expect(Endpoints.translateImage('h'), '/translate/image/h');
      expect(Endpoints.translateImage('a/b'), '/translate/image/a%2Fb');
    });
  });

  group('Endpoints — library builders', () {
    test('favorite / historyItem / bookmark / download', () {
      expect(Endpoints.favorite('mangadex:1'), '/library/favorites/mangadex%3A1');
      expect(
        Endpoints.historyItem('mangadex:1'),
        '/library/history/mangadex%3A1',
      );
      expect(
        Endpoints.bookmark('mangadex:1'),
        '/library/bookmarks/mangadex%3A1',
      );
      expect(
        Endpoints.download('mangadex:1'),
        '/library/downloads/mangadex%3A1',
      );
    });
  });

  group('Endpoints.imageProxy', () {
    test('encodes url, carries w and omits referer', () {
      final String url = Endpoints.imageProxy(
        'https://x/y.png?a=1&b=2',
        width: 512,
      );
      expect(url.startsWith('/api/v1/image?url='), isTrue);
      expect(url.contains('%3A%2F%2F'), isTrue);
      expect(url.contains('w=512'), isTrue);
      expect(url.contains('referer'), isFalse);
      expect(
        url,
        '/api/v1/image?url=https%3A%2F%2Fx%2Fy.png%3Fa%3D1%26b%3D2&w=512',
      );
    });

    test('omits referer when null and when empty', () {
      final String withNull = Endpoints.imageProxy(
        'https://x/y.png',
        referer: null,
      );
      expect(withNull.contains('referer'), isFalse);
      expect(withNull, '/api/v1/image?url=https%3A%2F%2Fx%2Fy.png');

      final String withEmpty = Endpoints.imageProxy(
        'https://x/y.png',
        referer: '',
      );
      expect(withEmpty.contains('referer'), isFalse);
      expect(withEmpty, '/api/v1/image?url=https%3A%2F%2Fx%2Fy.png');
    });

    test('includes an encoded referer when non-empty', () {
      final String url = Endpoints.imageProxy(
        'https://x/y.png',
        width: 256,
        referer: 'https://a/b',
      );
      expect(
        url,
        '/api/v1/image?url=https%3A%2F%2Fx%2Fy.png&w=256'
        '&referer=https%3A%2F%2Fa%2Fb',
      );
    });

    test('omits w when width is null', () {
      final String url = Endpoints.imageProxy('https://x/y.png');
      expect(url.contains('w='), isFalse);
      expect(url, '/api/v1/image?url=https%3A%2F%2Fx%2Fy.png');
    });
  });
}
