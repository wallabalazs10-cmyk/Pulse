import 'dart:typed_data';

import 'package:image/image.dart' as img;

/// A picture of pure noise, as a JPEG at the highest quality: far over the
/// 3 MB limit (noise does not compress) and deterministic, so a test never
/// depends on a file in the repository.
Uint8List noisyJpeg({int width = 2000, int height = 1500}) {
  final img.Image image = img.Image(width: width, height: height);
  int seed = 12345;
  for (final img.Pixel pixel in image) {
    seed = (seed * 1103515245 + 12345) & 0x7fffffff;
    pixel
      ..r = seed & 0xff
      ..g = (seed >> 8) & 0xff
      ..b = (seed >> 16) & 0xff;
  }
  return Uint8List.fromList(img.encodeJpg(image, quality: 100));
}
