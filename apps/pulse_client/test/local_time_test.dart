import 'package:flutter_test/flutter_test.dart';
import 'package:pulse_client/core/time/local_time.dart';

/// The person's clock as the server hears it. The tests hold for any time
/// zone the machine runs in: they check the shape and that the stamp names
/// the very same moment, not a fixed offset.
void main() {
  final RegExp shape =
      RegExp(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$');

  group('localTimeStamp', () {
    test('is ISO 8601 with the offset written out', () {
      final String stamp = localTimeStamp(DateTime(2026, 11, 22, 17, 43, 5));

      expect(stamp, matches(shape));
      expect(stamp, startsWith('2026-11-22T17:43:05'));
    });

    test('names the same moment it was given', () {
      final DateTime moment = DateTime.utc(2026, 3, 8, 23, 59, 7);

      expect(
        DateTime.parse(localTimeStamp(moment)).isAtSameMomentAs(moment),
        isTrue,
      );
    });

    test('pads single digits, and shows the moment on the local clock', () {
      final DateTime local = DateTime(2026, 1, 2, 3, 4, 5);
      final String stamp = localTimeStamp(local);

      expect(stamp, startsWith('2026-01-02T03:04:05'));
      expect(stamp, matches(shape));
    });
  });

  group('withLocalTime', () {
    final DateTime moment = DateTime(2026, 11, 22, 17, 43, 5);

    test('adds local_time and keeps the other parameters', () {
      final Uri url = withLocalTime(
        Uri.parse('wss://api.example/v1/voice/session?self_language=hu'),
        moment,
      );

      expect(url.queryParameters['self_language'], 'hu');
      expect(url.queryParameters['local_time'], localTimeStamp(moment));
      expect(url.path, '/v1/voice/session');
    });

    test('works on a URL with no query at all', () {
      final Uri url =
          withLocalTime(Uri.parse('wss://api.example/v1/voice/session'), moment);

      expect(url.queryParameters.keys, <String>['local_time']);
    });

    test('never leaves a bare plus for the server to read as a space', () {
      final Uri url =
          withLocalTime(Uri.parse('wss://api.example/v1/voice/session'), moment);

      expect(url.query.contains('+'), isFalse);
      expect(
        Uri.parse(url.toString()).queryParameters['local_time'],
        localTimeStamp(moment),
      );
    });
  });
}
