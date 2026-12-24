import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:mangaflow/core/utils/image_pipeline.dart';

/// A real, decodable PNG built with the same pure-Dart encoder the pipeline uses
/// — generated rather than checked in, so there is no binary fixture to rot.
Uint8List realPng(int width, int height) {
  final image = img.Image(width: width, height: height);
  img.fill(image, color: img.ColorRgb8(10, 20, 30));
  return Uint8List.fromList(img.encodePng(image));
}

void main() {
  group('probeImageHeader', () {
    test('reads PNG dimensions from IHDR without decoding', () {
      final probe = probeImageHeader(realPng(800, 1200));

      expect(probe, isNotNull);
      expect(probe!.format, 'png');
      expect(probe.width, 800);
      expect(probe.height, 1200);
      expect(probe.isValid, isTrue);
    });

    test('reads GIF dimensions', () {
      final bytes = Uint8List.fromList(<int>[
        0x47, 0x49, 0x46, 0x38, 0x39, 0x61, // GIF89a
        0x40, 0x01, // 320 little-endian
        0xC8, 0x00, // 200 little-endian
        0x00, 0x00,
      ]);
      final probe = probeImageHeader(bytes);

      expect(probe?.format, 'gif');
      expect(probe?.width, 320);
      expect(probe?.height, 200);
    });

    test('reads WebP VP8X dimensions', () {
      final bytes = Uint8List.fromList(<int>[
        0x52, 0x49, 0x46, 0x46, // RIFF
        0x00, 0x00, 0x00, 0x00,
        0x57, 0x45, 0x42, 0x50, // WEBP
        0x56, 0x50, 0x38, 0x58, // VP8X
        0x0A, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00,
        0xBF, 0x02, 0x00, // width-1 = 703
        0x2B, 0x01, 0x00, // height-1 = 299
      ]);
      final probe = probeImageHeader(bytes);

      expect(probe?.format, 'webp');
      expect(probe?.width, 704);
      expect(probe?.height, 300);
    });

    test('reads JPEG dimensions from the SOF segment', () {
      final bytes = Uint8List.fromList(<int>[
        0xFF, 0xD8, // SOI
        0xFF, 0xE0, 0x00, 0x04, 0x00, 0x00, // APP0, length 4
        0xFF, 0xC0, 0x00, 0x11, 0x08, // SOF0, length 17, precision 8
        0x04, 0xB0, // height 1200
        0x03, 0x20, // width 800
        0x03, 0x00, 0x00, 0x00,
      ]);
      final probe = probeImageHeader(bytes);

      expect(probe?.format, 'jpeg');
      expect(probe?.width, 800);
      expect(probe?.height, 1200);
    });

    test('returns null for an unrecognised container', () {
      expect(probeImageHeader(Uint8List.fromList(<int>[0, 1, 2, 3])), isNull);
      expect(
        probeImageHeader(Uint8List.fromList(List<int>.filled(64, 0x7A))),
        isNull,
      );
    });
  });

  group('planImageWork', () {
    test('passes a viewport-sized image through untouched', () {
      final plan = planImageWork(
        width: 800,
        height: 1200,
        byteLength: 100 * 1024,
        maxWidth: 1080,
      );

      expect(plan.isPassThrough, isTrue);
      expect(plan.decode, isFalse);
      expect(plan.reencode, isFalse);
    });

    test('resizes an image wider than the viewport', () {
      final plan = planImageWork(
        width: 2400,
        height: 3600,
        byteLength: 3 * 1024 * 1024,
        maxWidth: 1200,
      );

      expect(plan.isPassThrough, isFalse);
      expect(plan.decode, isTrue);
      expect(plan.reencode, isTrue);
      expect(plan.targetWidth, 1200);
      expect(plan.targetHeight, 1800,
          reason: 'the aspect ratio must be preserved');
      expect(plan.reason, contains('wider'));
    });

    test('an unknown-size small image is passed through (no needless decode)',
        () {
      final plan = planImageWork(
        width: 0,
        height: 0,
        byteLength: 64 * 1024,
        maxWidth: 1080,
      );

      expect(plan.isPassThrough, isTrue);
      expect(plan.reason, contains('unknown'));
    });

    test('an unknown-size large image is resized once decoded', () {
      final plan = planImageWork(
        width: 0,
        height: 0,
        byteLength: 4 * 1024 * 1024,
        maxWidth: 1000,
      );

      expect(plan.decode, isTrue);
      expect(plan.targetWidth, 1000);
    });

    test('an exact-width image is not resized', () {
      final plan = planImageWork(
        width: 1080,
        height: 1920,
        byteLength: 500 * 1024,
        maxWidth: 1080,
      );

      expect(plan.isPassThrough, isTrue);
    });
  });

  group('decodeAndResizeInIsolate', () {
    test('returns small viewport-sized bytes unchanged (no re-encode)', () async {
      final bytes = realPng(200, 200);
      final result = await decodeAndResizeInIsolate(bytes, maxWidth: 1080);

      expect(result, isNotNull);
      expect(result, same(bytes),
          reason: 'a pass-through must not burn CPU or lose quality');
    });

    test('downscales a wide PNG inside a spawned isolate', () async {
      final bytes = realPng(600, 900);
      final result = await decodeAndResizeInIsolate(bytes, maxWidth: 300);

      expect(result, isNotNull);
      final probe = probeImageHeader(result!);
      expect(probe, isNotNull);
      expect(probe!.width, 300);
      expect(probe.height, 450, reason: 'aspect ratio 2:3 is preserved');
    });

    test('undecodable bytes yield null so the caller can fall back', () async {
      final bogus = Uint8List.fromList(<int>[
        0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, // PNG magic
        0x00, 0x00, 0x00, 0x0D, 0x49, 0x48, 0x44, 0x52,
        0x00, 0x00, 0x10, 0x00, // claims 4096 px wide
        0x00, 0x00, 0x10, 0x00,
        0x08, 0x06, 0x00, 0x00, 0x00,
        0x00, 0x01, 0x02, // truncated: no IDAT at all
      ]);

      final result = await decodeAndResizeInIsolate(bogus, maxWidth: 100);
      expect(result, isNull);
    });

    test('empty input is rejected cheaply', () async {
      expect(
        await decodeAndResizeInIsolate(Uint8List(0), maxWidth: 100),
        isNull,
      );
    });
  });

  group('PageImageCache', () {
    test('evicts the least recently used entry when full', () {
      final cache = PageImageCache(maxEntries: 2, maxBytes: 1024);
      cache.put('a', Uint8List.fromList(<int>[1]));
      cache.put('b', Uint8List.fromList(<int>[2]));

      // Touch "a" so "b" becomes the least recently used.
      expect(cache.get('a'), isNotNull);
      cache.put('c', Uint8List.fromList(<int>[3]));

      expect(cache.contains('a'), isTrue);
      expect(cache.contains('b'), isFalse);
      expect(cache.contains('c'), isTrue);
      expect(cache.length, 2);
    });

    test('respects the byte budget', () {
      final cache = PageImageCache(maxEntries: 100, maxBytes: 10);
      cache.put('a', Uint8List.fromList(List<int>.filled(6, 0)));
      cache.put('b', Uint8List.fromList(List<int>.filled(6, 1)));

      expect(cache.bytes, lessThanOrEqualTo(10));
      expect(cache.length, 1);
      expect(cache.contains('b'), isTrue);
    });

    test('replacing a key does not double-count its bytes', () {
      final cache = PageImageCache(maxEntries: 4, maxBytes: 100);
      cache.put('a', Uint8List.fromList(List<int>.filled(10, 0)));
      cache.put('a', Uint8List.fromList(List<int>.filled(4, 0)));

      expect(cache.bytes, 4);
      expect(cache.length, 1);
    });

    test('remove and clear release the budget', () {
      final cache = PageImageCache(maxEntries: 4, maxBytes: 100);
      cache.put('a', Uint8List.fromList(List<int>.filled(10, 0)));
      cache.remove('a');
      expect(cache.bytes, 0);
      expect(cache.isEmpty, isTrue);

      cache.put('b', Uint8List.fromList(List<int>.filled(10, 0)));
      cache.clear();
      expect(cache.bytes, 0);
      expect(cache.isEmpty, isTrue);
    });

    test('a missing key returns null without disturbing the order', () {
      final cache = PageImageCache();
      expect(cache.get('nope'), isNull);
      expect(cache.length, 0);
    });
  });
}
