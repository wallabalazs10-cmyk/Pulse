import 'dart:isolate';
import 'dart:typed_data';

import 'package:image/image.dart' as img;

/// The steps tried, in order, when a picture is too large to send: the longest
/// side in pixels and the JPEG quality. 2200 px keeps the small print of a
/// receipt or an invoice readable; the later steps only run for pictures that
/// are still too heavy (a lot of fine detail compresses badly).
const List<(int, int)> _steps = <(int, int)>[
  (2200, 85),
  (1800, 75),
  (1400, 70),
];

/// [bytes] as a JPEG of at most [maxBytes], or null when that cannot be done
/// (the bytes are not a picture, or even the smallest step is still too big).
///
/// Always re-encodes: whether a picture needs shrinking is the caller's
/// decision (the controller calls this only for a file over the limit). The
/// work runs on its own isolate: decoding a 12-megapixel photo takes seconds,
/// and the screen must not freeze while it does.
Future<Uint8List?> downscaleImage(Uint8List bytes, {required int maxBytes}) =>
    Isolate.run(() => _downscale(bytes, maxBytes));

Uint8List? _downscale(Uint8List bytes, int maxBytes) {
  try {
    final img.Image? decoded = img.decodeImage(bytes);
    if (decoded == null) {
      return null;
    }
    // Phones store photos sideways and record the turn in the EXIF block; a
    // re-encoded JPEG drops that block, so the turn is applied to the pixels.
    final img.Image upright = img.bakeOrientation(decoded);
    for (final (int side, int quality) in _steps) {
      final img.Image resized = upright.width >= upright.height
          ? (upright.width > side ? img.copyResize(upright, width: side) : upright)
          : (upright.height > side ? img.copyResize(upright, height: side) : upright);
      final Uint8List encoded = img.encodeJpg(resized, quality: quality);
      if (encoded.length <= maxBytes) {
        return encoded;
      }
    }
    return null;
  } catch (_) {
    // A damaged file is "not a usable picture", not a crash.
    return null;
  }
}
