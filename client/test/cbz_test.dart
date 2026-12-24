import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:mangaflow/core/storage/cbz.dart';

/// Minimal PNG-shaped payload (1×1) with a valid IHDR header — enough for the
/// header probe and for an archive member that must survive the ZIP round trip.
/// The trailing bytes stand in for IDAT; the CBZ layer never decodes pixels.
Uint8List pngBytes({int width = 1, int height = 1}) {
  return Uint8List.fromList(<int>[
    0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, // signature
    0x00, 0x00, 0x00, 0x0D, // IHDR length
    0x49, 0x48, 0x44, 0x52, // "IHDR"
    (width >> 24) & 0xFF,
    (width >> 16) & 0xFF,
    (width >> 8) & 0xFF,
    width & 0xFF,
    (height >> 24) & 0xFF,
    (height >> 16) & 0xFF,
    (height >> 8) & 0xFF,
    height & 0xFF,
    0x08, 0x06, 0x00, 0x00, 0x00, // bit depth, colour type, ...
    0x00, 0x01, 0x02, 0x03, 0x04, 0x05, // stand-in payload
  ]);
}

ComicInfo mangaComicInfo() => ComicInfo(
      title: 'The meeting',
      series: 'Example Title',
      number: '121',
      volume: '12',
      count: '240',
      summary: 'Краткое описание & <итог>',
      writer: 'scanlation-group',
      languageIso: 'ru',
      manga: ComicInfo.mangaValue(rightToLeft: true),
      pageCount: 3,
      year: 2023,
      scanInformation: 'MangaFlow mangadex',
      notes: 'Экспортировано MangaFlow.',
    );

void main() {
  group('ComicInfo.xml', () {
    test('manga flag is YesAndRightToLeft for right-to-left series (D-13)', () {
      expect(ComicInfo.mangaValue(rightToLeft: true), 'YesAndRightToLeft');
      expect(ComicInfo.mangaValue(rightToLeft: false), 'No');
    });

    test('emits the fields a comic reader expects', () {
      final xml = mangaComicInfo().toXml();

      expect(xml, startsWith('<?xml version="1.0" encoding="utf-8"?>'));
      expect(xml, contains('<ComicInfo'));
      expect(xml, contains('<Series>Example Title</Series>'));
      expect(xml, contains('<Number>121</Number>'));
      expect(xml, contains('<Volume>12</Volume>'));
      expect(xml, contains('<Writer>scanlation-group</Writer>'));
      expect(xml, contains('<LanguageISO>ru</LanguageISO>'));
      expect(xml, contains('<Manga>YesAndRightToLeft</Manga>'));
      expect(xml, contains('<PageCount>3</PageCount>'));
    });

    test('escapes XML-unsafe characters so the document stays parseable', () {
      final xml = mangaComicInfo().toXml();

      expect(xml, contains('&amp;'));
      expect(xml, contains('&lt;итог&gt;'));
      expect(xml, isNot(contains('<итог>')));
      expect(escapeXml('a & b < c > d " e \' f'),
          'a &amp; b &lt; c &gt; d &quot; e &apos; f');
      expect(unescapeXml(escapeXml('a & b < c > d " e \' f')),
          'a & b < c > d " e \' f');
    });

    test('round-trips through fromXml', () {
      final original = mangaComicInfo();
      final restored = ComicInfo.fromXml(original.toXml());

      expect(restored.series, original.series);
      expect(restored.title, original.title);
      expect(restored.number, original.number);
      expect(restored.volume, original.volume);
      expect(restored.writer, original.writer);
      expect(restored.languageIso, original.languageIso);
      expect(restored.manga, 'YesAndRightToLeft');
      expect(restored.pageCount, 3);
      expect(restored.summary, original.summary);
    });

    test('unknown elements from a foreign archive are preserved', () {
      final restored = ComicInfo.fromXml(
        '<ComicInfo><Series>X</Series><CommunityRating>4.5</CommunityRating></ComicInfo>',
      );

      expect(restored.series, 'X');
      expect(restored.extraElements['CommunityRating'], '4.5');
      expect(restored.toXml(), contains('<CommunityRating>4.5</CommunityRating>'));
    });

    test('an unreadable document degrades to an empty ComicInfo', () {
      final restored = ComicInfo.fromXml('not xml at all');
      expect(restored.series, isNull);
      expect(restored.pageCount, isNull);
    });

    test('list-of-pages is emitted with zero-based indices', () {
      final xml =
          mangaComicInfo().toXml(pageTypes: <String>['FrontCover', '', '']);
      expect(xml, contains('<Page Image="0" Type="FrontCover"/>'));
      expect(xml, contains('<Page Image="1"/>'));
      expect(xml, contains('<Page Image="2"/>'));
    });
  });

  group('CbzArchive', () {
    CbzArchive buildArchive() => CbzArchive(
          comicInfo: mangaComicInfo(),
          entries: <CbzEntry>[
            CbzEntry(name: '001.jpg', bytes: Uint8List.fromList(<int>[1, 2, 3])),
            CbzEntry(name: '002.jpg', bytes: Uint8List.fromList(<int>[4, 5])),
            CbzEntry(name: '003.png', bytes: pngBytes()),
          ],
        );

    test('round-trips members and metadata through the ZIP container', () {
      final original = buildArchive();
      final parsed = CbzArchive.fromBytes(original.toBytes());

      expect(parsed.comicInfo?.series, 'Example Title');
      expect(parsed.comicInfo?.manga, 'YesAndRightToLeft');
      expect(parsed.imageEntries, hasLength(3));
      expect(parsed.pageBytes[0], <int>[1, 2, 3]);
      expect(parsed.pageBytes[2], pngBytes());
    });

    test('re-encoding is idempotent: metadata is not duplicated', () {
      final once = CbzArchive.fromBytes(buildArchive().toBytes());
      final twice = CbzArchive.fromBytes(once.toBytes());

      expect(twice.metadataEntries, hasLength(1),
          reason: 'two ComicInfo.xml entries would make the reader guess');
      expect(twice.imageEntries, hasLength(3));
    });

    test('page order is natural, not lexicographic', () {
      final archive = CbzArchive(
        entries: <CbzEntry>[
          CbzEntry(name: '10.jpg', bytes: Uint8List.fromList(<int>[10])),
          CbzEntry(name: '2.jpg', bytes: Uint8List.fromList(<int>[2])),
          CbzEntry(name: '1.jpg', bytes: Uint8List.fromList(<int>[1])),
        ],
      );

      expect(
        archive.imageEntries.map((entry) => entry.name).toList(),
        <String>['1.jpg', '2.jpg', '10.jpg'],
      );
      expect(archive.pageBytes.map((bytes) => bytes.first).toList(),
          <int>[1, 2, 10]);
    });

    test('non-image members are ignored on import', () {
      final archive = CbzArchive(
        entries: <CbzEntry>[
          CbzEntry(name: 'readme.txt', bytes: Uint8List.fromList(<int>[65])),
          CbzEntry(name: '001.jpg', bytes: Uint8List.fromList(<int>[1])),
        ],
      );

      expect(archive.imageEntries, hasLength(1));
      expect(archive.imageEntries.single.name, '001.jpg');
    });

    test('a non-ZIP payload is rejected with a FormatException', () {
      expect(
        () => CbzArchive.fromBytes(<int>[1, 2, 3, 4, 5]),
        throwsA(isA<FormatException>()),
      );
    });

    test('an empty archive is rejected', () {
      expect(
        () => CbzArchive.fromBytes(CbzArchive(entries: const <CbzEntry>[]).toBytes()),
        throwsA(isA<FormatException>()),
      );
    });

    test('cbzPageFileName zero-pads so a naive reader keeps the order', () {
      expect(cbzPageFileName(0, 'jpg'), '001.jpg');
      expect(cbzPageFileName(9, 'PNG'), '010.png');
      expect(cbzPageFileName(0, ''), '001.jpg');
      expect(cbzPageFileName(0, '??'), '001.jpg');
    });

    test('exported XML carries no credential-looking field', () {
      final xml = mangaComicInfo().toXml();
      for (final forbidden in <String>[
        'token',
        'secret',
        'password',
        'cookie',
      ]) {
        expect(xml.toLowerCase(), isNot(contains(forbidden)));
      }
    });

    test('comparePageNames is stable for equal numbers', () {
      expect(comparePageNames('a/1.jpg', 'b/1.png'), lessThan(0));
      expect(comparePageNames('1.jpg', '1.jpg'), 0);
    });

    test('utf8 round trip of the metadata survives', () {
      final bytes = mangaComicInfo().toXmlBytes();
      final text = utf8.decode(bytes);
      expect(text, contains('Краткое описание'));
    });
  });
}
