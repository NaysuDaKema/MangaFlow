import 'package:flutter_test/flutter_test.dart';
import 'package:mangaflow/data/models/models.dart';
import 'package:mangaflow/data/repositories/updates_repository.dart';

/// `UpdateEntry` — `docs/CONTRACTS.md` §2.4.
Map<String, dynamic> updateEntryJson() => <String, dynamic>{
  'id': 'upd_01HZX',
  'kind': 'chapter',
  'title_id': 'merged:8f14e45f',
  'title_name': 'Example Title',
  'cover_url': 'https://uploads.mangadex.org/covers/example/512.jpg',
  'chapter_id': 'mangadex:chapter-uuid',
  'chapter_number': 121,
  'chapter_title': 'The meeting',
  'source_id': 'mangadex',
  'detected_at': '2026-01-05T18:20:00Z',
  'notified': false,
};

/// `Subscription` — `docs/CONTRACTS.md` §2.5.
Map<String, dynamic> subscriptionJson() => <String, dynamic>{
  'title_id': 'merged:8f14e45f',
  'title_name': 'Example Title',
  'cover_url': 'https://uploads.mangadex.org/covers/example/512.jpg',
  'created_at': '2026-01-01T00:00:00Z',
  'notify_mode': 'new_chapters',
  'chapters_filter': <String, dynamic>{
    'min_number': 12.5,
    'language': 'ru',
    'skip_fillers': true,
  },
  'last_notified_at': '2026-01-04T09:15:00Z',
  'unread_count': 3,
};

void main() {
  group('UpdateEntry', () {
    test('fromJson reads every contract field', () {
      final entry = UpdateEntry.fromJson(updateEntryJson());

      expect(entry.id, 'upd_01HZX');
      expect(entry.kind, UpdateKind.chapter);
      expect(entry.titleId, 'merged:8f14e45f');
      expect(entry.titleName, 'Example Title');
      expect(entry.chapterId, 'mangadex:chapter-uuid');
      expect(entry.chapterNumber, 121);
      expect(entry.chapterTitle, 'The meeting');
      expect(entry.sourceId, 'mangadex');
      expect(entry.detectedAt?.toUtc().toIso8601String(),
          '2026-01-05T18:20:00.000Z');
      expect(entry.notified, isFalse);
      expect(entry.isNew, isTrue, reason: 'notified=false is the "new" badge');
    });

    test('round-trips through toJson', () {
      final original = UpdateEntry.fromJson(updateEntryJson());
      final restored = UpdateEntry.fromJson(original.toJson());

      expect(restored, original);
      expect(restored.toJson(), original.toJson());
    });

    test('degrades without throwing on an unknown kind and missing fields', () {
      final entry = UpdateEntry.fromJson(<String, dynamic>{
        'id': 'u1',
        'kind': 'something-new',
      });

      expect(entry.kind, UpdateKind.unknown);
      expect(entry.hasChapter, isFalse);
      expect(entry.isNew, isTrue);
    });

    test('displayName formats the chapter number', () {
      expect(
        UpdateEntry.fromJson(updateEntryJson()).displayName,
        'Глава 121 — The meeting',
      );
      expect(
        UpdateEntry.fromJson(<String, dynamic>{
          'chapter_number': 12.5,
        }).displayName,
        'Глава 12.5',
      );
      expect(
        UpdateEntry.fromJson(<String, dynamic>{'title_name': 'Only a title'})
            .displayName,
        'Only a title',
      );
    });
  });

  group('Subscription', () {
    test('fromJson reads notify_mode and chapters_filter', () {
      final subscription = Subscription.fromJson(subscriptionJson());

      expect(subscription.titleId, 'merged:8f14e45f');
      expect(subscription.notifyMode, NotifyMode.newChapters);
      expect(subscription.chaptersFilter.minNumber, 12.5);
      expect(subscription.chaptersFilter.language, 'ru');
      expect(subscription.chaptersFilter.skipFillers, isTrue);
      expect(subscription.unreadCount, 3);
      expect(subscription.createdAt?.toUtc().toIso8601String(),
          '2026-01-01T00:00:00.000Z');
    });

    test('round-trips through toJson', () {
      final original = Subscription.fromJson(subscriptionJson());
      final restored = Subscription.fromJson(original.toJson());

      expect(restored, original);
      expect(restored.toJson(), original.toJson());
    });

    test('an unknown notify_mode falls back to new_chapters, not to silence',
        () {
      expect(
        NotifyMode.fromWire('weekly-digest'),
        NotifyMode.newChapters,
        reason: 'a new server value must not silently mute a subscription',
      );
    });

    test('every notify_mode survives the round trip', () {
      for (final mode in NotifyMode.values) {
        final subscription =
            Subscription.fromJson(subscriptionJson()).copyWith(notifyMode: mode);
        expect(Subscription.fromJson(subscription.toJson()).notifyMode, mode);
      }
    });

    test('ChaptersFilter.allows mirrors the backend rule', () {
      const filter = ChaptersFilter(minNumber: 50, language: 'ru');

      expect(filter.allows(number: 60, language: 'ru'), isTrue);
      expect(filter.allows(number: 49, language: 'ru'), isFalse);
      expect(filter.allows(number: 60, language: 'en'), isFalse);
      expect(const ChaptersFilter().allows(number: 1, language: 'en'), isTrue);
    });

    test('clearing the filter fields drops them from the payload', () {
      final filter = ChaptersFilter.fromJson(subscriptionJson()['chapters_filter']!)
          .copyWith(clearMinNumber: true, clearLanguage: true);

      expect(filter.minNumber, isNull);
      expect(filter.language, isNull);
      expect(filter.skipFillers, isTrue);
      expect(filter.toJson()['min_number'], isNull);
    });
  });

  group('UpdateJob', () {
    test('reads progress and terminal states', () {
      final job = UpdateJob.fromJson(<String, dynamic>{
        'job_id': 'job-1',
        'status': 'running',
        'sources_total': 4,
        'sources_done': 1,
        'new_entries': 2,
      });

      expect(job.id, 'job-1');
      expect(job.status, UpdateJobStatus.running);
      expect(job.progress, closeTo(0.25, 1e-9));
      expect(job.isTerminal, isFalse);
    });

    test('done and failed are terminal', () {
      expect(
        UpdateJob.fromJson(<String, dynamic>{'status': 'done'}).isTerminal,
        isTrue,
      );
      expect(
        UpdateJob.fromJson(<String, dynamic>{'status': 'failed'}).isTerminal,
        isTrue,
      );
    });
  });

  group('UpdatesFeed', () {
    test('badgeCount falls back to counting the new entries', () {
      final feed = UpdatesFeed(
        entries: <UpdateEntry>[
          UpdateEntry.fromJson(updateEntryJson()),
          UpdateEntry.fromJson(updateEntryJson())
              .copyWith(id: 'u2', notified: true),
        ],
      );

      expect(feed.badgeCount, 1);
    });

    test('badgeCount prefers the server counter', () {
      final feed = UpdatesFeed(
        entries: <UpdateEntry>[UpdateEntry.fromJson(updateEntryJson())],
        unreadCount: 7,
      );

      expect(feed.badgeCount, 7);
    });

    test('acknowledged clears the badge locally', () {
      final feed = UpdatesFeed(
        entries: <UpdateEntry>[UpdateEntry.fromJson(updateEntryJson())],
        unreadCount: 1,
      );

      final acked = feed.acknowledged(<String>{'upd_01HZX'});

      expect(acked.entries.single.isNew, isFalse);
      expect(acked.badgeCount, 0);
      expect(feed.entries.single.isNew, isTrue,
          reason: 'the original feed is immutable');
    });
  });

  group('PluginInfo', () {
    Map<String, dynamic> pluginJson() => <String, dynamic>{
      'apiVersion': '1.0',
      'id': 'example_source',
      'name': 'Example Source',
      'version': '1.2.0',
      'author': 'Jane Doe',
      'description': 'Что делает плагин',
      'sourceUrl': 'https://example.org',
      'allowedDomains': <String>['example.org', '*.example.org'],
      'integrityHash': 'sha256:3f9c1a',
      'runtime': 'wasm',
      'entry': 'module.wasm',
      'permissions': <String>['net', 'cache', 'config'],
      'languages': <String>['ja', 'ko'],
      'contentTypes': <String>['manga', 'manhwa'],
      'configSchema': <String, dynamic>{
        'type': 'object',
        'required': <String>['token_field'],
        'properties': <String, dynamic>{
          'token_field': <String, dynamic>{
            'type': 'string',
            'title': 'API token',
            'description': 'Из настроек хоста',
          },
          'per_page': <String, dynamic>{'type': 'integer', 'default': 20},
          'mirror': <String, dynamic>{
            'type': 'string',
            'enum': <String>['a', 'b'],
          },
        },
      },
      'legalNote': 'Пользовательский источник. Ответственность на пользователе.',
      'enabled': true,
      'degraded': false,
      'built_in': false,
    };

    test('reads the manifest fields the card shows', () {
      final plugin = PluginInfo.fromJson(pluginJson());

      expect(plugin.id, 'example_source');
      expect(plugin.version, '1.2.0');
      expect(plugin.author, 'Jane Doe');
      expect(plugin.apiVersion, '1.0');
      expect(plugin.sourceUrl, 'https://example.org');
      expect(plugin.legalNote, isNotEmpty);
      expect(plugin.runtime, PluginRuntime.wasm);
      expect(plugin.allowedDomains, contains('*.example.org'));
      expect(plugin.health, PluginHealth.ok);
    });

    test('round-trips through toJson', () {
      final original = PluginInfo.fromJson(pluginJson());
      final restored = PluginInfo.fromJson(original.toJson());

      expect(restored, original);
    });

    test('accepts a manifest nested under "manifest"', () {
      final plugin = PluginInfo.fromJson(<String, dynamic>{
        'enabled': true,
        'manifest': pluginJson(),
      });

      expect(plugin.id, 'example_source');
      expect(plugin.version, '1.2.0');
      expect(plugin.enabled, isTrue);
    });

    test('configSchema becomes typed fields with required flags', () {
      final plugin = PluginInfo.fromJson(pluginJson());
      final fields = plugin.configFields;

      expect(plugin.hasConfig, isTrue);
      expect(fields.length, 3);
      final byKey = <String, PluginConfigField>{
        for (final field in fields) field.key: field,
      };
      expect(byKey['token_field']!.type, PluginConfigFieldType.text);
      expect(byKey['token_field']!.required, isTrue);
      expect(byKey['per_page']!.type, PluginConfigFieldType.number);
      expect(byKey['mirror']!.options, <String>['a', 'b']);
      expect(byKey['per_page']!.coerce('42'), 42);
      expect(byKey['token_field']!.coerce('  x  '), 'x');
    });

    test('apiVersion compatibility follows D-16 (major match, minor <= host)',
        () {
      expect(isPluginApiVersionCompatible('1.0'), isTrue);
      expect(isPluginApiVersionCompatible('1'), isFalse);
      expect(isPluginApiVersionCompatible('2.0'), isFalse);
      expect(isPluginApiVersionCompatible('1.1'), isFalse);
      expect(isPluginApiVersionCompatible('nonsense'), isFalse);
    });

    test('health reports degraded and incompatible plugins', () {
      expect(
        PluginInfo.fromJson(<String, dynamic>{'degraded': true, 'enabled': true})
            .health,
        PluginHealth.degraded,
      );
      expect(
        PluginInfo.fromJson(<String, dynamic>{
          'apiVersion': '2.0',
          'enabled': true,
        }).health,
        PluginHealth.incompatible,
      );
      expect(
        PluginInfo.fromJson(<String, dynamic>{'enabled': false}).health,
        PluginHealth.disabled,
      );
    });

    test('audit rows keep level, url and duration', () {
      final entry = PluginAuditEntry.fromJson(<String, dynamic>{
        'at': '2026-01-05T18:20:00Z',
        'level': 'error',
        'method': 'getPages',
        'message': 'timeout',
        'url': 'https://example.org/ch/1',
        'code': 'timeout',
        'duration_ms': 10,
      });

      expect(entry.isError, isTrue);
      expect(entry.method, 'getPages');
      expect(entry.durationMs, 10);
      expect(entry.at, DateTime.utc(2026, 1, 5, 18, 20));
    });
  });

  group('PerSeriesReaderSettings', () {
    test('an empty object inherits everything', () {
      const settings = PerSeriesReaderSettings.empty;

      expect(settings.isEmpty, isTrue);
      expect(settings.overrideCount, 0);
      final resolved = settings.resolve(
        globalMode: ReaderModePreference.auto,
        globalFit: ReaderFit.contain,
        globalBrightness: 1,
        globalRtl: true,
        globalPreloadCount: 3,
      );
      expect(resolved.mode, ReaderModePreference.auto);
      expect(resolved.fit, ReaderFit.contain);
      expect(resolved.rtl, isTrue);
      expect(resolved.preloadCount, 3);
    });

    test('set fields win over the globals, unset ones fall back', () {
      const settings = PerSeriesReaderSettings(
        titleId: 'merged:1',
        fit: ReaderFit.width,
        brightness: 0.6,
        preloadCount: 8,
      );

      final resolved = settings.resolve(
        globalMode: ReaderModePreference.webtoon,
        globalFit: ReaderFit.contain,
        globalBrightness: 1,
        globalRtl: false,
        globalPreloadCount: 2,
      );

      expect(resolved.mode, ReaderModePreference.webtoon);
      expect(resolved.fit, ReaderFit.width);
      expect(resolved.brightness, 0.6);
      expect(resolved.preloadCount, 8);
      expect(resolved.rtl, isFalse);
      expect(settings.overrideCount, 3);
    });

    test('brightness and preload are clamped to the supported range', () {
      final resolved = const PerSeriesReaderSettings(brightness: 0.05, preloadCount: 99)
          .resolve(
        globalMode: ReaderModePreference.auto,
        globalFit: ReaderFit.contain,
        globalBrightness: 1,
        globalRtl: false,
        globalPreloadCount: 3,
      );

      expect(resolved.brightness, 0.2);
      expect(resolved.preloadCount, 8);
    });

    test('round-trips through toJson, preserving nulls as "inherit"', () {
      const original = PerSeriesReaderSettings(
        titleId: 'merged:1',
        mode: ReaderModePreference.paged,
        rtl: true,
      );
      final restored = PerSeriesReaderSettings.fromJson(original.toJson());

      expect(restored, original);
      expect(restored.fit, isNull);
      expect(original.toJson()['fit'], isNull);
      expect(restored.toJson()['mode'], 'paged');
    });

    test('cleared() drops every override but keeps the title id', () {
      final cleared =
          const PerSeriesReaderSettings(titleId: 't', brightness: 0.5).cleared();

      expect(cleared.titleId, 't');
      expect(cleared.isEmpty, isTrue);
    });

    test('defaultRtlForContentType follows the reading direction', () {
      expect(defaultRtlForContentType('manga'), isTrue);
      expect(defaultRtlForContentType('manhwa'), isFalse);
      expect(defaultRtlForContentType('manhua'), isFalse);
      expect(defaultRtlForContentType(''), isTrue);
    });
  });
}
