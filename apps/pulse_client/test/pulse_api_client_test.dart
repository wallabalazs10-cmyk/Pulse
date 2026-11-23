import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/errors/app_exception.dart';
import 'package:pulse_client/core/network/health_status.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';

void main() {
  const AppConfig config = AppConfig(
    environment: AppEnvironment.development,
    apiBaseUrl: 'http://localhost:8000',
  );

  test('parses a healthy response', () async {
    final PulseApiClient client = PulseApiClient(
      config: config,
      httpClient: MockClient((http.Request request) async {
        expect(request.url.path, '/health');
        return http.Response(
          jsonEncode(<String, String>{
            'status': 'ok',
            'service': 'pulse-api',
            'version': '0.1.0',
            'environment': 'development',
          }),
          200,
        );
      }),
    );

    final HealthStatus status = await client.fetchHealth();

    expect(status.isHealthy, isTrue);
    expect(status.service, 'pulse-api');
    expect(status.environment, 'development');
  });

  test('throws ApiUnavailableException on a non-200 response', () async {
    final PulseApiClient client = PulseApiClient(
      config: config,
      httpClient: MockClient((_) async => http.Response('nope', 503)),
    );

    expect(
      () => client.fetchHealth(),
      throwsA(isA<ApiUnavailableException>()),
    );
  });

  test('throws ApiUnavailableException on a malformed body', () async {
    final PulseApiClient client = PulseApiClient(
      config: config,
      httpClient: MockClient((_) async => http.Response('[]', 200)),
    );

    expect(
      () => client.fetchHealth(),
      throwsA(isA<ApiUnavailableException>()),
    );
  });

  group('streamTurn turn identity (M8.2)', () {
    // Deterministic on purpose: the client must transmit what it is given,
    // byte for byte, so a fixed value is the strongest possible check.
    const String turnId = '9f1c2b3a-4d5e-4f60-8a71-b2c3d4e5f607';
    const String sse = 'event: response_completed\ndata: {}\n\n';

    Future<(Map<String, Object?>, http.BaseRequest)> capture() async {
      late final Map<String, Object?> body;
      late final http.BaseRequest seen;
      final PulseApiClient client = PulseApiClient(
        config: config,
        httpClient: MockClient.streaming(
          (http.BaseRequest request, http.ByteStream bodyStream) async {
            seen = request;
            body = jsonDecode(await bodyStream.bytesToString())
                as Map<String, Object?>;
            return http.StreamedResponse(
              Stream<List<int>>.value(utf8.encode(sse)),
              200,
            );
          },
        ),
      );
      await client
          .streamTurn(conversationId: 'conv-1', text: 'hello', turnId: turnId)
          .toList();
      return (body, seen);
    }

    test('sends turn_id', () async {
      final (Map<String, Object?> body, _) = await capture();

      expect(body.containsKey('turn_id'), isTrue);
    });

    test('transmits the supplied turn_id unchanged', () async {
      final (Map<String, Object?> body, _) = await capture();

      expect(body['turn_id'], turnId);
    });

    test('keeps the existing request fields as they were', () async {
      final (Map<String, Object?> body, http.BaseRequest request) =
          await capture();

      expect(body['text'], 'hello');
      expect(body.keys.toSet(), <String>{'text', 'turn_id', 'local_time'});
      expect(request.method, 'POST');
      expect(request.url.path, '/v1/conversations/conv-1/turns/stream');
      expect(request.headers['accept'], 'text/event-stream');
      expect(request.headers['content-type'], startsWith('application/json'));
    });
  });

  group('streamTurn local time', () {
    test('sends the person\'s own date and offset with the turn', () async {
      late final Map<String, Object?> body;
      final PulseApiClient client = PulseApiClient(
        config: config,
        now: () => DateTime(2026, 11, 22, 17, 43, 5),
        httpClient: MockClient.streaming(
          (http.BaseRequest request, http.ByteStream bodyStream) async {
            body = jsonDecode(await bodyStream.bytesToString())
                as Map<String, Object?>;
            return http.StreamedResponse(
              Stream<List<int>>.value(
                utf8.encode('event: response_completed\ndata: {}\n\n'),
              ),
              200,
            );
          },
        ),
      );

      await client
          .streamTurn(conversationId: 'conv-1', text: 'hello', turnId: 't-1')
          .toList();

      expect(
        body['local_time'],
        matches(RegExp(r'^2026-11-22T17:43:05[+-]\d{2}:\d{2}$')),
      );
    });
  });
}
