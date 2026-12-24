import 'dart:convert';
import 'dart:typed_data';

import 'package:archive/archive.dart';

// CBZ = ZIP + `ComicInfo.xml` (`docs/DECISIONS.md` D-13).
//
// This file is deliberately free of Flutter and of the app's data models: it is
// pure Dart, so `test/cbz_test.dart` exercises the whole format without a
// device, a backend or a widget tree. Mapping `Chapter`/`TitleCard` onto
// [ComicInfo] happens in `CbzRepository`.

/// Name of the metadata file inside the archive (frozen by the ComicInfo spec).
const String comicInfoFileName = 'ComicInfo.xml';

/// One member of a CBZ archive.
class CbzEntry {
  const CbzEntry({required this.name, required this.bytes});

  final String name;
  final Uint8List bytes;

  int get length => bytes.length;
}

/// `ComicInfo.xml` fields this client reads and writes.
///
/// Only the subset the spec actually uses here is modelled; unknown elements in
/// an imported file are preserved verbatim in [extraElements] so an import →
/// export round trip never silently drops metadata written by another tool.
class ComicInfo {
  const ComicInfo({
    this.title,
    this.series,
    this.number,
    this.volume,
    this.count,
    this.summary,
    this.writer,
    this.publisher,
    this.languageIso,
    this.manga,
    this.pageCount,
    this.scanInformation,
    this.notes,
    this.year,
    this.genre,
    this.extraElements = const <String, String>{},
  });

  /// `Title` — the chapter title.
  final String? title;

  /// `Series` — the title name.
  final String? series;

  /// `Number` — the chapter number, kept as text to preserve `12.5`.
  final String? number;

  final String? volume;

  /// `Count` — number of chapters in the series, when known.
  final String? count;

  final String? summary;

  /// `Writer` — the uploader / scanlation group.
  final String? writer;

  final String? publisher;

  /// `LanguageISO` — ISO-639-1 code, e.g. `ru`.
  final String? languageIso;

  /// `Manga` — `YesAndRightToLeft` | `No` | `Yes` | `Unknown`.
  final String? manga;

  /// `PageCount` — number of images in the archive.
  final int? pageCount;

  final String? scanInformation;
  final String? notes;
  final int? year;
  final String? genre;

  /// Elements the model does not know, kept so a round trip is lossless.
  final Map<String, String> extraElements;

  /// `YesAndRightToLeft` for right-to-left reading (manga), `No` otherwise.
  ///
  /// `docs/DECISIONS.md` D-13 fixes the manga value; manhwa/manhua are
  /// left-to-right, which is why this is a parameter and not a constant.
  static String mangaValue({required bool rightToLeft}) =>
      rightToLeft ? 'YesAndRightToLeft' : 'No';

  /// Element order of the emitted XML (stable, spec-like).
  static const List<String> elementOrder = <String>[
    'Title',
    'Series',
    'Number',
    'Volume',
    'Count',
    'Summary',
    'Year',
    'Writer',
    'Publisher',
    'Genre',
    'LanguageISO',
    'Manga',
    'PageCount',
    'ScanInformation',
    'Notes',
  ];

  Map<String, String> toElements() {
    final out = <String, String>{};
    void put(String key, Object? value) {
      if (value == null) return;
      final text = value.toString();
      if (text.isEmpty) return;
      out[key] = text;
    }

    put('Title', title);
    put('Series', series);
    put('Number', number);
    put('Volume', volume);
    put('Count', count);
    put('Summary', summary);
    put('Year', year);
    put('Writer', writer);
    put('Publisher', publisher);
    put('Genre', genre);
    put('LanguageISO', languageIso);
    put('Manga', manga);
    put('PageCount', pageCount);
    put('ScanInformation', scanInformation);
    put('Notes', notes);
    extraElements.forEach((key, value) => out.putIfAbsent(key, () => value));
    return out;
  }

  /// `ComicInfo.xml` document, UTF-8 ready.
  String toXml({List<String> pageTypes = const <String>[]}) {
    final elements = toElements();
    final buffer = StringBuffer()
      ..writeln('<?xml version="1.0" encoding="utf-8"?>')
      ..writeln(
        '<ComicInfo xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xmlns:xsd="http://www.w3.org/2001/XMLSchema">',
      );

    final emitted = <String>{};
    for (final key in elementOrder) {
      final value = elements[key];
      if (value == null) continue;
      emitted.add(key);
      buffer.writeln('  <$key>${escapeXml(value)}</$key>');
    }
    // Unknown keys last, so their position is at least deterministic.
    final rest = elements.keys.where((key) => !emitted.contains(key)).toList()
      ..sort();
    for (final key in rest) {
      if (!_isValidElementName(key)) continue;
      buffer.writeln('  <$key>${escapeXml(elements[key]!)}</$key>');
    }

    if (pageTypes.isNotEmpty) {
      buffer.writeln('  <Pages>');
      for (var i = 0; i < pageTypes.length; i++) {
        final type = pageTypes[i];
        buffer.writeln(
          type.isEmpty
              ? '    <Page Image="$i"/>'
              : '    <Page Image="$i" Type="${escapeXml(type)}"/>',
        );
      }
      buffer.writeln('  </Pages>');
    }

    buffer.writeln('</ComicInfo>');
    return buffer.toString();
  }

  Uint8List toXmlBytes({List<String> pageTypes = const <String>[]}) =>
      Uint8List.fromList(utf8.encode(toXml(pageTypes: pageTypes)));

  /// Tolerant parser: an unreadable document yields an empty [ComicInfo] rather
  /// than failing the whole import.
  ///
  /// The root element is stripped first. Without that, a document written as a
  /// bare `<ComicInfo>` (no attributes) would match as one big element and
  /// swallow every child — `<ComicInfo xmlns:xsi="…">` happens to avoid the
  /// pattern, so the bug would only appear on foreign archives.
  factory ComicInfo.fromXml(String xml) {
    var body = xml
        .replaceFirst(
          RegExp(r'<\s*ComicInfo[^>]*>', caseSensitive: false),
          '',
        )
        .replaceFirst(
          RegExp(r'</\s*ComicInfo\s*>', caseSensitive: false),
          '',
        );
    // `<Pages>` is re-derived from the archive on export, so it is dropped here.
    body = body.replaceAll(
      RegExp(r'<\s*Pages\s*>.*?</\s*Pages\s*>',
          dotAll: true, caseSensitive: false),
      '',
    );

    final values = <String, String>{};
    for (final match in _elementPattern.allMatches(body)) {
      final name = match.group(1);
      final raw = match.group(2);
      if (name == null || raw == null) continue;
      if (name == 'Page' || name == 'Pages') continue;
      values[name] = unescapeXml(raw);
    }

    String? pick(String key) {
      final value = values.remove(key);
      if (value == null) return null;
      final trimmed = value.trim();
      return trimmed.isEmpty ? null : trimmed;
    }

    return ComicInfo(
      title: pick('Title'),
      series: pick('Series'),
      number: pick('Number'),
      volume: pick('Volume'),
      count: pick('Count'),
      summary: pick('Summary'),
      writer: pick('Writer'),
      publisher: pick('Publisher'),
      languageIso: pick('LanguageISO'),
      manga: pick('Manga'),
      pageCount: int.tryParse(pick('PageCount') ?? ''),
      scanInformation: pick('ScanInformation'),
      notes: pick('Notes'),
      year: int.tryParse(pick('Year') ?? ''),
      genre: pick('Genre'),
      extraElements: values,
    );
  }

  ComicInfo copyWith({
    String? title,
    String? series,
    String? number,
    String? volume,
    String? count,
    String? summary,
    String? writer,
    String? publisher,
    String? languageIso,
    String? manga,
    int? pageCount,
    String? scanInformation,
    String? notes,
    int? year,
    String? genre,
    Map<String, String>? extraElements,
  }) =>
      ComicInfo(
        title: title ?? this.title,
        series: series ?? this.series,
        number: number ?? this.number,
        volume: volume ?? this.volume,
        count: count ?? this.count,
        summary: summary ?? this.summary,
        writer: writer ?? this.writer,
        publisher: publisher ?? this.publisher,
        languageIso: languageIso ?? this.languageIso,
        manga: manga ?? this.manga,
        pageCount: pageCount ?? this.pageCount,
        scanInformation: scanInformation ?? this.scanInformation,
        notes: notes ?? this.notes,
        year: year ?? this.year,
        genre: genre ?? this.genre,
        extraElements: extraElements ?? this.extraElements,
      );

  @override
  bool operator ==(Object other) =>
      identical(this, other) ||
      other is ComicInfo &&
          other.title == title &&
          other.series == series &&
          other.number == number &&
          other.volume == volume &&
          other.count == count &&
          other.summary == summary &&
          other.writer == writer &&
          other.publisher == publisher &&
          other.languageIso == languageIso &&
          other.manga == manga &&
          other.pageCount == pageCount &&
          other.scanInformation == scanInformation &&
          other.notes == notes &&
          other.year == year &&
          other.genre == genre &&
          other.extraElements.length == extraElements.length;

  @override
  int get hashCode => Object.hash(
        title,
        series,
        number,
        volume,
        count,
        summary,
        writer,
        publisher,
        languageIso,
        manga,
        pageCount,
        scanInformation,
        notes,
        year,
        genre,
      );

  @override
  String toString() => 'ComicInfo(series: $series, number: $number, '
      'manga: $manga, pages: $pageCount)';
}

/// In-memory CBZ archive: an ordered list of members plus optional metadata.
class CbzArchive {
  const CbzArchive({required this.entries, this.comicInfo});

  final List<CbzEntry> entries;
  final ComicInfo? comicInfo;

  /// Members that are images, in reading order.
  ///
  /// Ordering is natural (numeric prefix first, then name), so `2.jpg` precedes
  /// `10.jpg` — plain lexicographic sorting gets that wrong and silently
  /// scrambles a chapter.
  List<CbzEntry> get imageEntries {
    final images = entries
        .where((entry) => !_isMetadata(entry.name) && _isImage(entry.name))
        .toList();
    images.sort((a, b) => comparePageNames(a.name, b.name));
    return images;
  }

  List<CbzEntry> get metadataEntries =>
      entries.where((entry) => _isMetadata(entry.name)).toList();

  /// Builds the ZIP container. `ComicInfo.xml` is written first so a streaming
  /// reader finds the metadata without scanning the whole archive.
  ///
  /// A metadata member already present in [entries] (the shape produced by
  /// [CbzArchive.fromBytes]) is not written twice: the archive would otherwise
  /// carry two `ComicInfo.xml` entries, and a reader would pick one at random.
  Uint8List toBytes() {
    final archive = Archive();
    final info = comicInfo;
    if (info != null) {
      final bytes = info.toXmlBytes();
      archive.addFile(ArchiveFile(comicInfoFileName, bytes.length, bytes));
    }
    for (final entry in entries) {
      if (info != null && _isMetadata(entry.name)) continue;
      archive.addFile(ArchiveFile(entry.name, entry.bytes.length, entry.bytes));
    }
    final encoded = ZipEncoder().encode(archive);
    if (encoded == null) {
      throw const FormatException('Не удалось собрать CBZ: кодировщик ZIP вернул null.');
    }
    return Uint8List.fromList(encoded);
  }

  /// Parses a CBZ. Throws [FormatException] when the container is not a ZIP.
  factory CbzArchive.fromBytes(List<int> bytes) {
    final Archive archive;
    try {
      archive = ZipDecoder().decodeBytes(bytes);
    } catch (error) {
      throw FormatException('Файл не является корректным CBZ/ZIP: $error');
    }

    final entries = <CbzEntry>[];
    ComicInfo? info;
    for (final file in archive) {
      if (!file.isFile) continue;
      final name = file.name;
      final data = _readMember(file);
      if (data == null) continue;
      if (_isMetadata(name)) {
        try {
          info = ComicInfo.fromXml(utf8.decode(data, allowMalformed: true));
        } catch (_) {
          info = null;
        }
        entries.add(CbzEntry(name: name, bytes: data));
        continue;
      }
      entries.add(CbzEntry(name: name, bytes: data));
    }

    if (entries.isEmpty) {
      throw const FormatException('Архив CBZ пуст.');
    }
    return CbzArchive(entries: entries, comicInfo: info);
  }

  /// Convenience: the reading-order page bytes.
  List<Uint8List> get pageBytes =>
      imageEntries.map((entry) => entry.bytes).toList(growable: false);

  /// `archive` 3.x exposes decompressed bytes through [ArchiveFile.content]
  /// (there is no `readBytes` before 4.x); both a typed list and a plain list are
  /// accepted, and a failure yields null so one bad member cannot sink the import.
  static Uint8List? _readMember(ArchiveFile file) {
    try {
      final content = file.content;
      if (content is Uint8List) return content;
      if (content is List<int>) return Uint8List.fromList(content);
      if (content is List) return Uint8List.fromList(content.cast<int>());
    } catch (_) {
      return null;
    }
    return null;
  }
}

/// Natural comparison of two member names (`page_2.jpg` < `page_10.jpg`).
int comparePageNames(String left, String right) {
  final a = _pageSortKey(left);
  final b = _pageSortKey(right);
  final byNumber = a.$1.compareTo(b.$1);
  if (byNumber != 0) return byNumber;
  final byText = a.$2.compareTo(b.$2);
  if (byText != 0) return byText;
  return left.compareTo(right);
}

/// `(leadingNumber, normalisedName)`. A name without a number sorts after one
/// with a number, using a sentinel that keeps the order deterministic.
(int, String) _pageSortKey(String path) {
  final name = path.split('/').last.split('\\').last;
  final match = RegExp(r'(\d+)').firstMatch(name);
  final number = match == null ? 1 << 30 : int.tryParse(match.group(1)!) ?? (1 << 30);
  return (number, name.toLowerCase());
}

/// `true` for `ComicInfo.xml` (any case, any directory).
bool _isMetadata(String name) =>
    name.split('/').last.toLowerCase() == comicInfoFileName.toLowerCase();

const Set<String> _imageExtensions = <String>{
  'jpg',
  'jpeg',
  'png',
  'webp',
  'gif',
  'bmp',
  'avif',
  'jxl',
};

/// Extension sniffing; a member without a known image extension is skipped on
/// import rather than passed to the decoder.
bool _isImage(String name) {
  final dot = name.lastIndexOf('.');
  if (dot < 0 || dot == name.length - 1) return false;
  return _imageExtensions.contains(name.substring(dot + 1).toLowerCase());
}

/// Zero-padded page file name, e.g. `007.jpg`. Padding keeps a naive
/// lexicographic reader in the correct order as well.
String cbzPageFileName(int index, String extension) {
  final safe = extension.trim().toLowerCase().replaceAll(RegExp(r'[^a-z0-9]'), '');
  final ext = safe.isEmpty ? 'jpg' : safe;
  return '${(index + 1).toString().padLeft(3, '0')}.$ext';
}

// ---------------------------------------------------------------------------
// XML helpers (no dependency: CBZ write/read stays pure Dart)
// ---------------------------------------------------------------------------

final RegExp _elementPattern = RegExp(
  r'<([A-Za-z_][A-Za-z0-9_.\-]*)\s*>(.*?)</\1>',
  dotAll: true,
);

final RegExp _validElementName = RegExp(r'^[A-Za-z_][A-Za-z0-9_.\-]*$');

bool _isValidElementName(String name) => _validElementName.hasMatch(name);

/// Escapes `& < > " '` for element text.
String escapeXml(String value) => value
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&apos;');

/// Reverses [escapeXml], including numeric character references.
String unescapeXml(String value) {
  var out = value
      .replaceAll('&lt;', '<')
      .replaceAll('&gt;', '>')
      .replaceAll('&quot;', '"')
      .replaceAll('&apos;', "'")
      .replaceAll('&amp;', '&');
  out = out.replaceAllMapped(
    RegExp(r'&#(x?[0-9A-Fa-f]+);'),
    (match) {
      final raw = match.group(1)!;
      final code = raw.startsWith('x') || raw.startsWith('X')
          ? int.tryParse(raw.substring(1), radix: 16)
          : int.tryParse(raw);
      if (code == null || code < 0 || code > 0x10FFFF) return match.group(0)!;
      return String.fromCharCode(code);
    },
  );
  return out;
}
