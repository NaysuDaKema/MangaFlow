import 'title_card.dart';

/// `CatalogPage` — the paginated envelope of `GET /catalog` (and of
/// `GET /library/favorites`), `docs/API.md` §3.
class CatalogPage {
  const CatalogPage({
    required this.items,
    required this.total,
    required this.page,
    required this.pageSize,
    required this.hasMore,
  });

  final List<TitleCard> items;
  final int total;
  final int page;
  final int pageSize;
  final bool hasMore;

  factory CatalogPage.fromJson(Map<String, dynamic> json) => CatalogPage(
        items: _asList(json['items'], TitleCard.fromJson),
        total: _asInt(json['total']) ?? 0,
        page: _asInt(json['page']) ?? 1,
        pageSize: _asInt(json['page_size']) ?? 24,
        hasMore: _asBool(json['has_more']),
      );

  Map<String, dynamic> toJson() => <String, dynamic>{
        'items': items.map((t) => t.toJson()).toList(growable: false),
        'total': total,
        'page': page,
        'page_size': pageSize,
        'has_more': hasMore,
      };

  /// The contract freezes this to the fields a "load more" merge changes.
  CatalogPage copyWith({List<TitleCard>? items, bool? hasMore, int? page}) =>
      CatalogPage(
        items: items ?? this.items,
        total: total,
        page: page ?? this.page,
        pageSize: pageSize,
        hasMore: hasMore ?? this.hasMore,
      );

  static const CatalogPage empty = CatalogPage(
    items: [],
    total: 0,
    page: 1,
    pageSize: 24,
    hasMore: false,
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

int? _asInt(Object? value) {
  if (value is num) return value.toInt();
  if (value is String) return int.tryParse(value.trim());
  return null;
}

bool _asBool(Object? value) {
  if (value is bool) return value;
  if (value is num) return value != 0;
  if (value is String) {
    final raw = value.trim().toLowerCase();
    return raw == 'true' || raw == '1';
  }
  return false;
}
