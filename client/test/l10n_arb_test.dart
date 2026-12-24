import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

/// `docs/DECISIONS.md` D-15: `ru` and `en` must be complete and the key sets must
/// be identical. A hand-run script would be forgotten after the next edit, so the
/// invariant is enforced by the test suite instead.
///
/// Every `{placeholder}` in the ARB becomes a **positional** parameter
/// (`String readerPage(int current, int total)`), never a named one — that is why
/// a missing or renamed placeholder is a compile error rather than a silent
/// `null` in the UI.
void main() {
  Map<String, dynamic> readArb(String locale) {
    final file = File('lib/l10n/app_$locale.arb');
    // No `expect` here: this runs at the top level of `main()`, outside a test.
    if (!file.existsSync()) {
      throw StateError('missing ARB file: ${file.path}');
    }
    final decoded = jsonDecode(file.readAsStringSync());
    return (decoded as Map).map<String, dynamic>(
      (key, value) => MapEntry<String, dynamic>(key.toString(), value),
    );
  }

  final en = readArb('en');
  final ru = readArb('ru');

  Set<String> keysOf(Map<String, dynamic> arb) => arb.keys
      .where((key) => !key.startsWith('@'))
      .toSet();

  Set<String> metaOf(Map<String, dynamic> arb) => arb.keys
      .where((key) => key.startsWith('@') && key != '@@locale')
      .toSet();

  group('ARB completeness', () {
    test('ru and en expose exactly the same message keys', () {
      final missingInRu = keysOf(en).difference(keysOf(ru)).toList()..sort();
      final missingInEn = keysOf(ru).difference(keysOf(en)).toList()..sort();

      expect(missingInRu, isEmpty, reason: 'keys missing from app_ru.arb');
      expect(missingInEn, isEmpty, reason: 'keys missing from app_en.arb');
      expect(keysOf(en), isNotEmpty);
    });

    test('ru and en expose exactly the same placeholder metadata', () {
      expect(
        metaOf(en).difference(metaOf(ru)),
        isEmpty,
        reason: 'metadata missing from app_ru.arb',
      );
      expect(
        metaOf(ru).difference(metaOf(en)),
        isEmpty,
        reason: 'metadata missing from app_en.arb',
      );
    });

    test('no translation is left empty or untranslated', () {
      for (final arb in <String, Map<String, dynamic>>{'en': en, 'ru': ru}.entries) {
        for (final key in keysOf(arb.value)) {
          final value = arb.value[key];
          expect(value, isA<String>(), reason: '${arb.key}: $key');
          expect(
            (value as String).trim(),
            isNotEmpty,
            reason: '${arb.key}: $key is blank',
          );
        }
      }
    });

    test('ru strings are actually translated, not copied from English', () {
      // A handful of user-visible strings that must differ between locales.
      for (final key in <String>[
        'updatesTitle',
        'subscriptionsTitle',
        'syncTitle',
        'pluginsTitle',
        'cbzTitle',
        'notificationsTitle',
      ]) {
        expect(ru[key], isNot(equals(en[key])), reason: '$key is untranslated');
      }
    });

    test('every placeholder used in a message is declared (positional params)',
        () {
      final placeholderPattern = RegExp(r'\{([A-Za-z0-9_]+)\}');
      for (final entry in <String, Map<String, dynamic>>{'en': en, 'ru': ru}.entries) {
        for (final key in keysOf(entry.value)) {
          final message = entry.value[key] as String;
          final used = placeholderPattern
              .allMatches(message)
              .map((match) => match.group(1)!)
              .toSet();
          if (used.isEmpty) continue;

          final meta = entry.value['@$key'];
          expect(
            meta,
            isA<Map>(),
            reason: '${entry.key}: $key uses $used but declares no @$key',
          );
          final declared = ((meta as Map)['placeholders'] as Map?)?.keys
                  .map((name) => name.toString())
                  .toSet() ??
              <String>{};
          expect(
            declared,
            containsAll(used),
            reason: '${entry.key}: $key declares $declared but uses $used',
          );
        }
      }
    });

    test('placeholder metadata declares only the supported types', () {
      const supported = <String>{'String', 'int', 'double', 'num', 'DateTime'};
      for (final entry in <String, Map<String, dynamic>>{'en': en, 'ru': ru}.entries) {
        for (final key in metaOf(entry.value)) {
          final meta = entry.value[key];
          if (meta is! Map) continue;
          final placeholders = meta['placeholders'];
          if (placeholders is! Map) continue;
          placeholders.forEach((name, spec) {
            expect(spec, isA<Map>(), reason: '${entry.key}: $key/$name');
            final type = (spec as Map)['type'];
            expect(
              supported,
              contains(type),
              reason: '${entry.key}: $key/$name has type $type',
            );
          });
        }
      }
    });
  });
}
