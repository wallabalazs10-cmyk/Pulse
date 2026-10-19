import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:image/image.dart' as img;
import 'package:pulse_client/features/documents/document_models.dart';
import 'package:pulse_client/features/documents/image_downscale.dart';

import 'image_test_support.dart';

void main() {
  test('a picture over the limit comes back as a smaller upright JPEG',
      () async {
    final Uint8List original = noisyJpeg();
    expect(original.length, greaterThan(maxImageBytes)); // the premise

    final Uint8List? result =
        await downscaleImage(original, maxBytes: maxImageBytes);

    expect(result, isNotNull);
    expect(result!.length, lessThanOrEqualTo(maxImageBytes));
    // A JPEG, whatever went in.
    expect(result.sublist(0, 3), <int>[0xff, 0xd8, 0xff]);
    final img.Image? shown = img.decodeJpg(result);
    expect(shown, isNotNull);
    expect(shown!.width, lessThanOrEqualTo(2200));
    // The shape of the picture is kept.
    expect(shown.width / shown.height, closeTo(4 / 3, 0.02));
  });

  test('a small picture comes back as a JPEG within the limit too', () async {
    final Uint8List small = noisyJpeg(width: 64, height: 48);

    final Uint8List? result =
        await downscaleImage(small, maxBytes: maxImageBytes);

    expect(result, isNotNull);
    expect(result!.length, lessThanOrEqualTo(maxImageBytes));
    expect(result.sublist(0, 3), <int>[0xff, 0xd8, 0xff]);
  });

  test('bytes that are not a picture are not shrunk into one', () async {
    final Uint8List? result = await downscaleImage(
      Uint8List.fromList(<int>[1, 2, 3]),
      maxBytes: maxImageBytes,
    );

    expect(result, isNull);
  });
}
