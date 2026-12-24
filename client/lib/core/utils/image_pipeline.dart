import 'dart:collection';
import 'dart:isolate';
import 'dart:typed_data';

import 'package:image/image.dart' as img;

/// Result of reading just the header of an encoded image.
class ImageProbe {
  const ImageProbe({
    required this.format,
    required this.width,
    required this.height,
  });

  /// `png` | `jpeg` | `gif` | `webp` | `bmp`.
  final String format;
  final int width;
  final int height;

  bool get isValid => width > 0 && height > 0;

  @override
  String toString() => 'ImageProbe($format, ${width}x$height)';
}

/// What the pipeline decided to do with one page.
class ImageWorkPlan {
  const ImageWorkPlan({
    required this.decode,
    required this.reencode,
    required this.targetWidth,
    required this.targetHeight,
    this.reason = '',
  });

  /// The bytes must be decoded in an isolate.
  final bool decode;

  /// The result has to be re-encoded (true whenever a resize happened).
  final bool reencode;

  final int targetWidth;
  final int targetHeight;

  /// Why the plan looks the way it does — surfaced in tests and in debug logs.
  final String reason;

  bool get isPassThrough => !decode && !reencode;

  static const ImageWorkPlan passThrough = ImageWorkPlan(
    decode: false,
    reencode: false,
    targetWidth: 0,
    targetHeight: 0,
    reason: 'already small enough',
  );

  @override
  String toString() =>
      'ImageWorkPlan(decode: $decode, reencode: $reencode, '
      '${targetWidth}x$targetHeight, $reason)';
}

/// Reads PNG/JPEG/GIF/WebP/BMP dimensions straight from the byte header.
///
/// Pure Dart with no dependency and no decode: that is the whole point, because
/// it lets the reader decide whether a heavy decode is needed *before* paying for
/// it. Returns `null` for an unrecognised container.
ImageProbe? probeImageHeader(Uint8List bytes) {
  if (bytes.length < 12) return null;

  // PNG: 89 50 4E 47 0D 0A 1A 0A, then an IHDR chunk.
  if (bytes[0] == 0x89 &&
      bytes[1] == 0x50 &&
      bytes[2] == 0x4E &&
      bytes[3] == 0x47) {
    if (bytes.length < 24) return null;
    return ImageProbe(
      format: 'png',
      width: _u32be(bytes, 16),
      height: _u32be(bytes, 20),
    );
  }

  // JPEG: SOI, then segments; SOFn carries the dimensions.
  if (bytes[0] == 0xFF && bytes[1] == 0xD8) {
    final size = _jpegSize(bytes);
    if (size == null) return null;
    return ImageProbe(format: 'jpeg', width: size.$1, height: size.$2);
  }

  // GIF87a / GIF89a, little-endian dimensions.
  if (bytes[0] == 0x47 && bytes[1] == 0x49 && bytes[2] == 0x46) {
    return ImageProbe(
      format: 'gif',
      width: bytes[6] | (bytes[7] << 8),
      height: bytes[8] | (bytes[9] << 8),
    );
  }

  // BMP.
  if (bytes[0] == 0x42 && bytes[1] == 0x4D) {
    if (bytes.length < 26) return null;
    return ImageProbe(
      format: 'bmp',
      width: _u32le(bytes, 18),
      height: _u32le(bytes, 22),
    );
  }

  // WebP: RIFF....WEBP, then VP8 / VP8L / VP8X.
  if (bytes[0] == 0x52 &&
      bytes[1] == 0x49 &&
      bytes[2] == 0x46 &&
      bytes[3] == 0x46 &&
      bytes[8] == 0x57 &&
      bytes[9] == 0x45 &&
      bytes[10] == 0x42 &&
      bytes[11] == 0x50 &&
      bytes.length >= 30) {
    final chunk = String.fromCharCodes(bytes.sublist(12, 16));
    if (chunk == 'VP8X') {
      return ImageProbe(
        format: 'webp',
        width: 1 + (bytes[24] | (bytes[25] << 8) | (bytes[26] << 16)),
        height: 1 + (bytes[27] | (bytes[28] << 8) | (bytes[29] << 16)),
      );
    }
    if (chunk == 'VP8 ') {
      return ImageProbe(
        format: 'webp',
        width: (bytes[26] | (bytes[27] << 8)) & 0x3FFF,
        height: (bytes[28] | (bytes[29] << 8)) & 0x3FFF,
      );
    }
    if (chunk == 'VP8L') {
      final bits = bytes[21] |
          (bytes[22] << 8) |
          (bytes[23] << 16) |
          (bytes[24] << 24);
      return ImageProbe(
        format: 'webp',
        width: (bits & 0x3FFF) + 1,
        height: ((bits >> 14) & 0x3FFF) + 1,
      );
    }
  }

  return null;
}

/// Decides whether an image needs decoding/resizing off the UI thread.
///
/// Two outcomes only, so the rule stays reviewable:
/// * **pass through** — the image is already viewport-sized and below
///   [passThroughBytes]; decoding it would cost CPU and quality for nothing;
/// * **decode + resize** — wider than [maxWidth], or of unknown size and large
///   enough that a full-size decode would be worth doing off the UI thread.
ImageWorkPlan planImageWork({
  required int width,
  required int height,
  required int byteLength,
  required int maxWidth,
  int passThroughBytes = 160 * 1024,
}) {
  final target = maxWidth > 0 ? maxWidth : width;
  if (width > 0 && height > 0 && width <= target) {
    return ImageWorkPlan(
      decode: false,
      reencode: false,
      targetWidth: width,
      targetHeight: height,
      reason: 'fits the viewport ($width <= $target)',
    );
  }
  if (width <= 0 || height <= 0) {
    if (byteLength <= passThroughBytes || target <= 0) {
      return ImageWorkPlan(
        decode: false,
        reencode: false,
        targetWidth: 0,
        targetHeight: 0,
        reason: 'unknown size but small ($byteLength bytes)',
      );
    }
    return ImageWorkPlan(
      decode: true,
      reencode: true,
      targetWidth: target,
      targetHeight: 0,
      reason: 'unknown size, $byteLength bytes — resizing to $target px',
    );
  }
  final scale = target / width;
  return ImageWorkPlan(
    decode: true,
    reencode: true,
    targetWidth: target,
    targetHeight: (height * scale).round().clamp(1, 1 << 20),
    reason: 'wider than the viewport ($width > $target)',
  );
}

/// Decodes [bytes] and, when it is wider than [maxWidth], scales it down —
/// **inside a spawned isolate**.
///
/// `dart:ui`'s codecs are not callable from a spawned isolate, so the pixel work
/// is done by the pure-Dart `image` package instead. Returns the original bytes
/// unchanged when no resize is needed, and `null` when the payload cannot be
/// decoded (the caller then falls back to the engine decoder).
Future<Uint8List?> decodeAndResizeInIsolate(
  Uint8List bytes, {
  required int maxWidth,
  int jpegQuality = 82,
  bool forcePng = false,
}) async {
  if (bytes.isEmpty) return null;
  final probe = probeImageHeader(bytes);
  final plan = planImageWork(
    width: probe?.width ?? 0,
    height: probe?.height ?? 0,
    byteLength: bytes.length,
    maxWidth: maxWidth,
  );
  if (plan.isPassThrough) return bytes;

  final keepPng = forcePng || probe?.format == 'png' || probe?.format == 'gif';

  try {
    return await Isolate.run(
      () => _decodeResizeEncode(
        bytes,
        width: plan.targetWidth,
        jpegQuality: jpegQuality,
        keepPng: keepPng,
      ),
    );
  } catch (_) {
    // An isolate failure must never break the reader: fall back to raw bytes and
    // let the engine's own (off-thread) decoder handle them.
    return null;
  }
}

/// Body of the isolate. Top-level and free of Flutter so it is sendable.
///
/// Always re-encodes: reaching this function means a resize (or a size check on
/// an unknown container) is genuinely needed.
Uint8List? _decodeResizeEncode(
  Uint8List bytes, {
  required int width,
  required int jpegQuality,
  required bool keepPng,
}) {
  final decoded = img.decodeImage(bytes);
  if (decoded == null) return null;

  var result = decoded;
  if (width > 0 && decoded.width > width) {
    result = img.copyResize(
      decoded,
      width: width,
      interpolation: img.Interpolation.average,
    );
  }
  if (keepPng) return img.encodePng(result, level: 6);
  return img.encodeJpg(result, quality: jpegQuality.clamp(1, 100));
}

/// Byte-bounded LRU cache for decoded page images.
///
/// "Bounded" is the operative word: a 24-page chapter of 3 MB WebP files is
/// ~72 MB of raw pixels if kept decoded, which is exactly what makes a long
/// webtoon janky. Insertion evicts the least recently used entries until both
/// [maxEntries] and [maxBytes] hold again.
class PageImageCache {
  PageImageCache({this.maxEntries = 24, this.maxBytes = 64 * 1024 * 1024});

  final int maxEntries;
  final int maxBytes;

  final LinkedHashMap<String, Uint8List> _entries =
      LinkedHashMap<String, Uint8List>();
  int _bytes = 0;

  int get length => _entries.length;
  int get bytes => _bytes;
  bool get isEmpty => _entries.isEmpty;

  bool contains(String key) => _entries.containsKey(key);

  /// Returns the cached bytes and marks the entry as most recently used.
  Uint8List? get(String key) {
    final value = _entries.remove(key);
    if (value == null) return null;
    _entries[key] = value; // re-insert at the tail = most recent
    return value;
  }

  void put(String key, Uint8List value) {
    final previous = _entries.remove(key);
    if (previous != null) _bytes -= previous.length;
    _entries[key] = value;
    _bytes += value.length;
    _evict();
  }

  void remove(String key) {
    final previous = _entries.remove(key);
    if (previous != null) _bytes -= previous.length;
  }

  void clear() {
    _entries.clear();
    _bytes = 0;
  }

  void _evict() {
    while (_entries.isNotEmpty &&
        (_entries.length > maxEntries || _bytes > maxBytes)) {
      final oldest = _entries.keys.first;
      final removed = _entries.remove(oldest);
      if (removed != null) _bytes -= removed.length;
    }
  }
}

// ---------------------------------------------------------------------------
// header helpers
// ---------------------------------------------------------------------------

int _u32be(Uint8List bytes, int offset) =>
    (bytes[offset] << 24) |
    (bytes[offset + 1] << 16) |
    (bytes[offset + 2] << 8) |
    bytes[offset + 3];

int _u32le(Uint8List bytes, int offset) =>
    bytes[offset] |
    (bytes[offset + 1] << 8) |
    (bytes[offset + 2] << 16) |
    (bytes[offset + 3] << 24);

/// Walks the JPEG segment chain looking for a start-of-frame marker.
(int, int)? _jpegSize(Uint8List bytes) {
  var offset = 2;
  while (offset + 9 < bytes.length) {
    if (bytes[offset] != 0xFF) {
      offset++;
      continue;
    }
    final marker = bytes[offset + 1];
    if (marker == 0xD8 || marker == 0x01 || (marker >= 0xD0 && marker <= 0xD7)) {
      offset += 2;
      continue;
    }
    final length = (bytes[offset + 2] << 8) | bytes[offset + 3];
    if (length < 2) return null;
    // SOF0..SOF15, excluding DHT (C4), JPG (C8) and DAC (CC).
    final isSof = marker >= 0xC0 &&
        marker <= 0xCF &&
        marker != 0xC4 &&
        marker != 0xC8 &&
        marker != 0xCC;
    if (isSof) {
      final height = (bytes[offset + 5] << 8) | bytes[offset + 6];
      final width = (bytes[offset + 7] << 8) | bytes[offset + 8];
      return (width, height);
    }
    offset += 2 + length;
  }
  return null;
}
