import 'genre.dart';
import 'history_entry.dart';
import 'title_card.dart';

/// `HomeFeed` — `GET /home` (`docs/API.md` §9).
///
/// Sections that cannot be produced come back as `[]`, never `null`.
class HomeFeed {
  const HomeFeed({
    this.continueReading = const <HistoryEntry>[],
    this.latest = const <TitleCard>[],
    this.popular = const <TitleCard>[],
    this.genres = const <Genre>[],
  });

  final List<HistoryEntry> continueReading;
  final List<TitleCard> latest;
  final List<TitleCard> popular;
  final List<Genre> genres;

  factory HomeFeed.fromJson(Map<String, dynamic> json) => HomeFeed(
        continueReading:
            _asList(json['continue_reading'], HistoryEntry.fromJson),
        latest: _asList(json['latest'], TitleCard.fromJson),
        popular: _asList(json['popular'], TitleCard.fromJson),
        genres: _asList(json['genres'], Genre.fromJson),
      );

  Map<String, dynamic> toJson() => <String, dynamic>{
        'continue_reading':
            continueReading.map((e) => e.toJson()).toList(growable: false),
        'latest': latest.map((t) => t.toJson()).toList(growable: false),
        'popular': popular.map((t) => t.toJson()).toList(growable: false),
        'genres': genres.map((g) => g.toJson()).toList(growable: false),
      };

  HomeFeed copyWith({
    List<HistoryEntry>? continueReading,
    List<TitleCard>? latest,
    List<TitleCard>? popular,
    List<Genre>? genres,
  }) =>
      HomeFeed(
        continueReading: continueReading ?? this.continueReading,
        latest: latest ?? this.latest,
        popular: popular ?? this.popular,
        genres: genres ?? this.genres,
      );

  static const HomeFeed empty = HomeFeed(
    continueReading: [],
    latest: [],
    popular: [],
    genres: [],
  );
}

List<T> _asList<T>(Object? value, T Function(Map<String, dynamic>) parse) {
  if (value is! List) return <T>[];
  final out = <T>[];
  for (final item in value) {
    if (item is Map) out.add(parse(item.cast<String, dynamic>()));
  }
  return out;
}
