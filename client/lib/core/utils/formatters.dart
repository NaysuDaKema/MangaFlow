import 'package:intl/intl.dart';

/// Presentation helpers shared by every screen. Stateless, locale-agnostic.
class Formatters {
  const Formatters._();

  static final DateFormat _absoluteDate = DateFormat('dd.MM.yyyy');

  /// `12.0 -> "12"`, `12.5 -> "12.5"`, `null -> ""`.
  static String chapterNumber(double? number) {
    if (number == null) return '';
    if (number == number.roundToDouble()) return number.toStringAsFixed(0);
    return _trimZeros(number.toStringAsFixed(1));
  }

  /// `"только что"`, `"N мин назад"`, `"N ч назад"`, `"N дн назад"`, `"N мес назад"`,
  /// else `dd.MM.yyyy`.
  static String relativeDate(DateTime? date) {
    if (date == null) return '';
    final difference = DateTime.now().difference(date);
    if (difference.isNegative) return _absoluteDate.format(date);
    if (difference.inMinutes < 1) return 'только что';
    if (difference.inMinutes < 60) return '${difference.inMinutes} мин назад';
    if (difference.inHours < 24) return '${difference.inHours} ч назад';
    if (difference.inDays < 30) return '${difference.inDays} дн назад';
    if (difference.inDays < 365) return '${difference.inDays ~/ 30} мес назад';
    return _absoluteDate.format(date);
  }

  /// `734 МБ`, `1.5 ГБ`, `512 КБ`, `0 Б`.
  static String fileSize(int bytes) {
    if (bytes <= 0) return '0 Б';
    const units = <String>['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
    var value = bytes.toDouble();
    var unit = 0;
    while (value >= 1024 && unit < units.length - 1) {
      value /= 1024;
      unit++;
    }
    if (unit == 0) return '${bytes.round()} Б';
    final text = value >= 100 ? value.toStringAsFixed(0) : value.toStringAsFixed(1);
    return '${_trimZeros(text)} ${units[unit]}';
  }

  /// `8.4`, `—` when absent.
  static String rating(double? value) {
    if (value == null) return '—';
    return value.toStringAsFixed(1);
  }

  /// `35%` — values in `0..1` are treated as a fraction, larger ones as percent.
  static String progressPercent(double value) {
    final percent = value <= 1 ? value * 100 : value;
    final clamped = percent.clamp(0, 100);
    return '${clamped.round()}%';
  }

  /// `1,2 тыс.`, `3,4 млн`, `512`.
  static String compactCount(int? value) {
    if (value == null) return '0';
    final magnitude = value.abs();
    if (magnitude >= 1000000000) return _compact(value / 1000000000, 'млрд');
    if (magnitude >= 1000000) return _compact(value / 1000000, 'млн');
    if (magnitude >= 1000) return _compact(value / 1000, 'тыс.');
    return '$value';
  }

  static String _compact(double value, String suffix) {
    final text = value >= 100 ? value.toStringAsFixed(0) : value.toStringAsFixed(1);
    return '${_trimZeros(text).replaceAll('.', ',')} $suffix';
  }

  static String _trimZeros(String text) {
    if (!text.contains('.')) return text;
    var trimmed = text;
    while (trimmed.endsWith('0')) {
      trimmed = trimmed.substring(0, trimmed.length - 1);
    }
    if (trimmed.endsWith('.')) trimmed = trimmed.substring(0, trimmed.length - 1);
    return trimmed;
  }
}
