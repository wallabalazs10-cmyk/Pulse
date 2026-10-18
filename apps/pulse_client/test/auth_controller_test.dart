import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/auth/auth_controller.dart';
import 'package:pulse_client/core/auth/auth_redirect.dart';
import 'package:pulse_client/core/auth/auth_token_provider.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:supabase_flutter/supabase_flutter.dart' as sb;

const AppConfig _config = AppConfig(
  environment: AppEnvironment.development,
  apiBaseUrl: 'http://127.0.0.1:8000',
  supabaseUrl: 'https://project.supabase.co',
  supabaseAnonKey: 'anon-key',
);

sb.Session _session() => sb.Session(
      accessToken: 'token',
      tokenType: 'bearer',
      user: const sb.User(
        id: 'user-1',
        appMetadata: <String, dynamic>{},
        userMetadata: <String, dynamic>{},
        aud: 'authenticated',
        createdAt: '2026-10-18T00:00:00Z',
      ),
    );

/// A controller on an offline Supabase client and a fake Pulse API that
/// answers the session registration. [registrations] counts how often the
/// device was registered.
({AuthController controller, List<String> registrations}) _controller() {
  final List<String> registrations = <String>[];
  final PulseApiClient client = PulseApiClient(
    config: _config,
    tokens: StaticAuthTokenProvider('token'),
    httpClient: MockClient((http.Request request) async {
      registrations.add(request.url.path);
      return http.Response(jsonEncode(<String, Object?>{'user_id': 'user-1'}), 200);
    }),
  );
  final sb.GoTrueClient auth = sb.GoTrueClient(url: 'http://127.0.0.1:1');
  return (controller: AuthController(auth, client), registrations: registrations);
}

void main() {
  test('the confirmation link returns to the app through its own scheme', () {
    expect(Uri.parse(authRedirectUrl).scheme, 'pulseapp');
    expect(Uri.parse(authRedirectUrl).host, 'auth-callback');
  });

  test('a session that arrives from the confirmation link signs the person in',
      () async {
    final t = _controller();

    await t.controller.handleAuthEvent(sb.AuthChangeEvent.signedIn, _session());

    expect(t.controller.state.phase, AuthPhase.signedIn);
    expect(t.controller.state.userId, 'user-1');
    expect(t.registrations, <String>['/v1/auth/session']);
  });

  test('other auth events are ignored', () async {
    final t = _controller();

    await t.controller.handleAuthEvent(sb.AuthChangeEvent.tokenRefreshed, _session());
    await t.controller.handleAuthEvent(sb.AuthChangeEvent.signedOut, null);
    await t.controller.handleAuthEvent(sb.AuthChangeEvent.signedIn, null);

    expect(t.controller.state.phase, AuthPhase.signedOut);
    expect(t.registrations, isEmpty);
  });

  test('a person who is already signed in is not registered twice', () async {
    final t = _controller();

    await t.controller.handleAuthEvent(sb.AuthChangeEvent.signedIn, _session());
    await t.controller.handleAuthEvent(sb.AuthChangeEvent.signedIn, _session());

    expect(t.registrations, hasLength(1));
  });
}
