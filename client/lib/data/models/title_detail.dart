import 'chapter.dart';
import 'title_card.dart';

/// `TitleDetail` — `TitleCard` plus the extra fields of `GET /titles/{id}`.
///
/// The backend returns a **flattened** object: every [TitleCard] field sits at
/// the top level next to `authors`/`artists`/`tags`/`source_url`/`chapters`/
/// `related`, so the card is parsed from the very same map.
class TitleDetail {
  const TitleDetail({
    this.card = const TitleCard(),
    this.authors = const <String>[],
    this.artists = const <String>[],
    this.tags = const <String>[],
    this.sourceUrl,
    this.chapters = const <Chapter>[],
    this.related = const <TitleCard>[],
  });

  final TitleCard card;
  final List<String> authors;
  final List<String> artists;
  final List<String> tags;
  final String? sourceUrl;
  final List<Chapter> chapters;
  final List<TitleCard> related;

  factory TitleDetail.fromJson(Map<String, dynamic> json) => TitleDetail(
        card: TitleCard.fromJson(json),
        authors: _asStringList(json['authors']),
        artists: _asStringList(json['artists']),
        tags: _asStringList(json['tags']),
        sourceUrl: _asStringOrNull(json['source_url']),
        chapters: _asList(json['chapters'], Chapter.fromJson),
        related: _asList(json['related'], TitleCard.fromJson),
      );

  /// Flattened again, so `TitleDetail.fromJson(toJson())` round-trips.
  Map<String, dynamic> toJson() => <String, dynamic>{
        ...card.toJson(),
        'authors': authors,
        'artists': artists,
        'tags': tags,
        'source_url': sourceUrl,
        'chapters': chapters.map((c) => c.toJson()).toList(growable: false),
        'related': related.map((t) => t.toJson()).toList(growable: false),
      };

  TitleDetail copyWith({
    TitleCard? card,
    List<String>? authors,
    List<String>? artists,
    List<String>? tags,
    String? sourceUrl,
    List<Chapter>? chapters,
    List<TitleCard>? related,
  }) =>
      TitleDetail(
        card: card ?? this.card,
        authors: authors ?? this.authors,
        artists: artists ?? this.artists,
        tags: tags ?? this.tags,
        sourceUrl: sourceUrl ?? this.sourceUrl,
        chapters: chapters ?? this.chapters,
        related: related ?? this.related,
      );
}

String? _asStringOrNull(Object? value) {
  if (value is! String) return null;
  final trimmed = value.trim();
  return trimmed.isEmpty ? null : trimmed;
}

List<String> _asStringList(Object? value) {
  if (value is! List) return const <String>[];
  final out = <String>[];
  for (final item in value) {
    if (item is String && item.isNotEmpty) out.add(item);
  }
  return out;
}

List<T> _asList<T>(Object? value, T Function(Map<String, dynamic>) parse) {
  if (value is! List) return <T>[];
  final out = <T>[];
  for (final item in value) {
    if (item is Map) out.add(parse(item.cast<String, dynamic>()));
  }
  return out;
}
