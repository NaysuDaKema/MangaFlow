/// `Genre` — `GET /genres` (`docs/API.md` §3).
class Genre {
  const Genre({this.id = '', this.name = '', this.nameRu = ''});

  final String id;
  final String name;
  final String nameRu;

  factory Genre.fromJson(Map<String, dynamic> json) => Genre(
        id: _asString(json['id']),
        name: _asString(json['name']),
        nameRu: _asString(json['name_ru']),
      );

  Map<String, dynamic> toJson() => <String, dynamic>{
        'id': id,
        'name': name,
        'name_ru': nameRu,
      };

  /// Localised label; falls back to the English name when the Russian one is
  /// missing. Any `ru*` locale (`ru`, `ru-RU`) uses [nameRu].
  String label(String locale) {
    final russian = locale.toLowerCase().startsWith('ru');
    if (russian) return nameRu.isNotEmpty ? nameRu : name;
    return name.isNotEmpty ? name : nameRu;
  }

  Genre copyWith({String? id, String? name, String? nameRu}) => Genre(
        id: id ?? this.id,
        name: name ?? this.name,
        nameRu: nameRu ?? this.nameRu,
      );
}

String _asString(Object? value, {String fallback = ''}) =>
    value is String ? value : fallback;
