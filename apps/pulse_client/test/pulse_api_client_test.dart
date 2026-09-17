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
}
