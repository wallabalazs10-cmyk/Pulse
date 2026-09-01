import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/auth/auth_token_provider.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';

const AppConfig _configured = AppConfig(
  environment: AppEnvironment.development,
  apiBaseUrl: 'http://127.0.0.1:8000',
  supabaseUrl: 'https://project.supabase.co',
  supabaseAnonKey: 'anon-key',
);

const AppConfig _unconfigured = AppConfig(
  environment: AppEnvironment.development,
  apiBaseUrl: 'http://127.0.0.1:8000',
);

void main() {
  test('a build without Supabase configuration cannot authenticate', () {
    expect(_unconfigured.canAuthenticate, isFalse);
    expect(_configured.canAuthenticate, isTrue);
  });

  test('the token is attached to outbound requests', () async {
    String? seen;
    final PulseApiClient client = PulseApiClient(
      config: _configured,
      tokens: StaticAuthTokenProvider('token-abc'),
      httpClient: MockClient((http.Request request) async {
        seen = request.headers['authorization'];
        return http.Response(jsonEncode(<Object?>[]), 200);
      }),
    );

    await client.listMemories();

    expect(seen, 'Bearer token-abc');
  });

  test('no header is sent when signed out', () async {
    String? seen = 'unset';
    final PulseApiClient client = PulseApiClient(
      config: _configured,
      tokens: const NoAuthTokenProvider(),
      httpClient: MockClient((http.Request request) async {
        seen = request.headers['authorization'];
        return http.Response(jsonEncode(<Object?>[]), 200);
      }),
    );

    await client.listMemories();

    // Absent rather than empty: an empty Bearer would be a malformed token.
    expect(seen, isNull);
  });

  test('the token is read per request, so a refresh takes effect', () async {
    final StaticAuthTokenProvider tokens = StaticAuthTokenProvider('first');
    final List<String?> seen = <String?>[];
    final PulseApiClient client = PulseApiClient(
      config: _configured,
      tokens: tokens,
      httpClient: MockClient((http.Request request) async {
        seen.add(request.headers['authorization']);
        return http.Response(jsonEncode(<Object?>[]), 200);
      }),
    );

    await client.listMemories();
    tokens.token = 'second';
    await client.listMemories();

    expect(seen, <String>['Bearer first', 'Bearer second']);
  });

  test('establishSession posts a supported platform and returns the user id',
      () async {
    Map<String, dynamic>? body;
    final PulseApiClient client = PulseApiClient(
      config: _configured,
      tokens: StaticAuthTokenProvider('token'),
      httpClient: MockClient((http.Request request) async {
        body = jsonDecode(request.body) as Map<String, dynamic>;
        return http.Response(
          jsonEncode(<String, Object?>{'user_id': 'user-1'}),
          200,
        );
      }),
    );

    final String userId = await client.establishSession();

    expect(userId, 'user-1');
    expect(
      body!['platform'],
      isIn(<String>['android', 'ios', 'windows', 'macos', 'linux', 'web']),
    );
  });

  test('a failed session establishment is surfaced, not swallowed', () async {
    final PulseApiClient client = PulseApiClient(
      config: _configured,
      tokens: StaticAuthTokenProvider('token'),
      httpClient: MockClient(
        (http.Request request) async => http.Response('', 500),
      ),
    );

    // Authenticated-but-no-profile is a harder failure to diagnose than being
    // signed out, so this must not pass silently.
    expect(client.establishSession(), throwsA(isA<Object>()));
  });
}
