import 'title_card.dart' show parseApiDate;

/// `Profile` — `POST /auth/local` / `GET /auth/me` (`docs/API.md` §7).
class Profile {
  const Profile({this.id = '', this.nickname = '', this.createdAt});

  final String id;
  final String nickname;
  final DateTime? createdAt;

  factory Profile.fromJson(Map<String, dynamic> json) => Profile(
        id: _asString(json['id']),
        nickname: _asString(json['nickname']),
        createdAt: parseApiDate(json['created_at']),
      );

  Map<String, dynamic> toJson() => <String, dynamic>{
        'id': id,
        'nickname': nickname,
        'created_at': createdAt?.toIso8601String(),
      };

  Profile copyWith({String? id, String? nickname, DateTime? createdAt}) =>
      Profile(
        id: id ?? this.id,
        nickname: nickname ?? this.nickname,
        createdAt: createdAt ?? this.createdAt,
      );
}

String _asString(Object? value, {String fallback = ''}) =>
    value is String ? value : fallback;
