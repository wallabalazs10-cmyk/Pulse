import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/errors/app_exception.dart';
import 'package:pulse_client/core/network/beta_pause_client.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';

/// The server's beta stop switch, seen from the phone.
///
/// While it is on, every call but `/health` answers 503 with
/// `{"error": "SERVICE_PAUSED"}`. The client turns that one answer into a
/// sentence for the person, in one place, and leaves every other response --
/// an ordinary 503 included -- exactly as it was.
void main() {
  limitTests();

  const AppConfig config = AppConfig(
    environment: AppEnvironment.development,
    apiBaseUrl: 'http://localhost:8000',
  );

  final String pausedBody = jsonEncode(<String, String>{
    'error': 'SERVICE_PAUSED',
    'message': 'Pulse is paused for now. Please try again later.',
  });

  group('BetaPauseAwareClient', () {
    test('a paused answer becomes BetaPausedException', () async {
      final BetaPauseAwareClient client = BetaPauseAwareClient(
        MockClient((_) async => http.Response(pausedBody, 503)),
      );

      await expectLater(
        client.get(Uri.parse('http://localhost:8000/v1/memories')),
        throwsA(isA<BetaPausedException>()),
      );
    });

    test('an ordinary 503 passes through with its body', () async {
      final BetaPauseAwareClient client = BetaPauseAwareClient(
        MockClient((_) async => http.Response('upstream down', 503)),
      );

      final http.Response response =
          await client.get(Uri.parse('http://localhost:8000/v1/memories'));

      expect(response.statusCode, 503);
      expect(response.body, 'upstream down');
    });

    test('a 503 carrying another error code passes through', () async {
      final String other = jsonEncode(<String, String>{'error': 'SOMETHING'});
      final BetaPauseAwareClient client = BetaPauseAwareClient(
        MockClient((_) async => http.Response(other, 503)),
      );

      final http.Response response =
          await client.get(Uri.parse('http://localhost:8000/x'));

      expect(response.statusCode, 503);
      expect(response.body, other);
    });

    test('a paused code on any other status is not treated as paused', () async {
      final BetaPauseAwareClient client = BetaPauseAwareClient(
        MockClient((_) async => http.Response(pausedBody, 200)),
      );

      final http.Response response =
          await client.get(Uri.parse('http://localhost:8000/x'));

      expect(response.statusCode, 200);
    });

    test('a normal answer is untouched', () async {
      final BetaPauseAwareClient client = BetaPauseAwareClient(
        MockClient((_) async => http.Response('{"ok":true}', 200)),
      );

      final http.Response response =
          await client.get(Uri.parse('http://localhost:8000/x'));

      expect(response.statusCode, 200);
      expect(response.body, '{"ok":true}');
    });

    test('a streamed request is recognised the same way', () async {
      final BetaPauseAwareClient client = BetaPauseAwareClient(
        MockClient.streaming(
          (http.BaseRequest request, http.ByteStream body) async =>
              http.StreamedResponse(
            Stream<List<int>>.value(utf8.encode(pausedBody)),
            503,
          ),
        ),
      );

      await expectLater(
        client.send(http.Request('POST', Uri.parse('http://localhost:8000/x'))),
        throwsA(isA<BetaPausedException>()),
      );
    });
  });

  group('PulseApiClient while the beta is paused', () {
    test('says the beta is paused, not "status 503"', () async {
      final PulseApiClient client = PulseApiClient(
        config: config,
        httpClient: MockClient((_) async => http.Response(pausedBody, 503)),
      );

      await expectLater(
        client.fetchHealth(),
        throwsA(
          isA<BetaPausedException>().having(
            (BetaPausedException e) => e.message,
            'message',
            'Pulse is paused for now. Please try again later.',
          ),
        ),
      );
    });

    test('is still an ApiUnavailableException for existing handlers', () {
      expect(const BetaPausedException(), isA<ApiUnavailableException>());
    });

    test('an ordinary 503 is still the usual unavailable error', () async {
      final PulseApiClient client = PulseApiClient(
        config: config,
        httpClient: MockClient((_) async => http.Response('nope', 503)),
      );

      await expectLater(
        client.fetchHealth(),
        throwsA(
          isA<ApiUnavailableException>()
              .having((e) => e is BetaPausedException, 'paused', isFalse),
        ),
      );
    });
  });
}

/// The two 429 answers that explain themselves: the day's allowance used up,
/// and the rate limiter asking for a moment.
void limitTests() {
  const AppConfig config = AppConfig(
    environment: AppEnvironment.development,
    apiBaseUrl: 'http://localhost:8000',
  );
  final String dailyBody = jsonEncode(<String, Object>{
    'detail': <String, String>{
      'error': 'DAILY_LIMIT_REACHED',
      'message': "You have reached today's limit. Try again tomorrow.",
      'kind': 'turn',
    },
  });
  final String rateBody = jsonEncode(<String, String>{
    'error': 'RATE_LIMITED',
    'message': 'Too many requests. Try again shortly.',
  });

  group('BetaPauseAwareClient and the 429 answers', () {
    test('a used-up day becomes DailyLimitException', () async {
      final BetaPauseAwareClient client = BetaPauseAwareClient(
        MockClient((_) async => http.Response(dailyBody, 429)),
      );

      await expectLater(
        client.post(Uri.parse('http://localhost:8000/v1/documents/ask')),
        throwsA(
          isA<DailyLimitException>().having(
            (DailyLimitException e) => e.message,
            'message',
            "You have reached today's limit. Try again tomorrow.",
          ),
        ),
      );
    });

    test('the rate limiter becomes RateLimitedException', () async {
      final BetaPauseAwareClient client = BetaPauseAwareClient(
        MockClient((_) async => http.Response(rateBody, 429)),
      );

      await expectLater(
        client.get(Uri.parse('http://localhost:8000/v1/memories')),
        throwsA(isA<RateLimitedException>()),
      );
    });

    test('both are still ApiUnavailableException for existing handlers', () {
      expect(const DailyLimitException(), isA<ApiUnavailableException>());
      expect(const RateLimitedException(), isA<ApiUnavailableException>());
    });

    test('any other 429 passes through with its body', () async {
      final BetaPauseAwareClient client = BetaPauseAwareClient(
        MockClient((_) async => http.Response('slow down', 429)),
      );

      final http.Response response =
          await client.get(Uri.parse('http://localhost:8000/x'));

      expect(response.statusCode, 429);
      expect(response.body, 'slow down');
    });

    test('a 429 carrying another code passes through', () async {
      final String other = jsonEncode(<String, Object>{
        'detail': <String, String>{'error': 'SOMETHING_ELSE'},
      });
      final BetaPauseAwareClient client = BetaPauseAwareClient(
        MockClient((_) async => http.Response(other, 429)),
      );

      final http.Response response =
          await client.get(Uri.parse('http://localhost:8000/x'));

      expect(response.statusCode, 429);
      expect(response.body, other);
    });

    test('the paused code on a 429 is not treated as paused', () async {
      final String paused = jsonEncode(<String, String>{'error': 'SERVICE_PAUSED'});
      final BetaPauseAwareClient client = BetaPauseAwareClient(
        MockClient((_) async => http.Response(paused, 429)),
      );

      final http.Response response =
          await client.get(Uri.parse('http://localhost:8000/x'));

      expect(response.statusCode, 429);
    });
  });

  group('PulseApiClient when the day is used up', () {
    test('shows the sentence, not "status 429"', () async {
      final PulseApiClient client = PulseApiClient(
        config: config,
        httpClient: MockClient((_) async => http.Response(dailyBody, 429)),
      );

      await expectLater(
        client.fetchHealth(),
        throwsA(
          isA<DailyLimitException>().having(
            (DailyLimitException e) => e.message,
            'message',
            contains('limit'),
          ),
        ),
      );
    });
  });
}
