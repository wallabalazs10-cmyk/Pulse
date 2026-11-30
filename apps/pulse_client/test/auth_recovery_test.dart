import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/auth/auth_controller.dart';
import 'package:pulse_client/core/auth/auth_redirect.dart';
import 'package:pulse_client/core/auth/auth_token_provider.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:pulse_client/features/auth/set_password_screen.dart';
import 'package:pulse_client/features/auth/sign_in_screen.dart';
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

/// A controller whose Supabase client and Pulse API are both fake. Every
/// request the sign-in service receives lands in [authCalls].
AuthController _make({
  List<http.Request>? authCalls,
  http.Response Function(http.Request request)? authReply,
  Future<http.Response> Function(http.Request request)? apiReply,
}) {
  final PulseApiClient client = PulseApiClient(
    config: _config,
    tokens: StaticAuthTokenProvider('token'),
    httpClient: MockClient(
      apiReply ??
          (http.Request request) async =>
              http.Response(jsonEncode(<String, Object?>{'user_id': 'user-1'}), 200),
    ),
  );
  final sb.GoTrueClient auth = sb.GoTrueClient(
    url: 'http://127.0.0.1:1/auth/v1',
    // The PKCE flow the app uses needs persistent storage for its verifier;
    // the request itself is what is under test here.
    flowType: sb.AuthFlowType.implicit,
    httpClient: MockClient((http.Request request) async {
      authCalls?.add(request);
      return (authReply ?? (_) => http.Response('{}', 200))(request);
    }),
  );
  return AuthController(auth, client);
}

/// A real [AuthController] whose phase a test can set directly.
class _FakeAuth extends AuthController {
  _FakeAuth()
      : super(
          sb.GoTrueClient(
            url: 'http://127.0.0.1:1/auth/v1',
            flowType: sb.AuthFlowType.implicit,
          ),
          PulseApiClient(config: _config),
        );

  void become(AuthState next) => state = next;
}

/// The fake services answer on microtasks, but a few short real-time turns,
/// each followed by a pump, let every call finish before the next step.
Future<void> _settle(WidgetTester tester) async {
  for (int i = 0; i < 4; i++) {
    await tester.runAsync<void>(
      () => Future<void>.delayed(const Duration(milliseconds: 20)),
    );
    await tester.pump(const Duration(milliseconds: 50));
  }
}

Widget _app(AuthController controller, Widget home) => ProviderScope(
      overrides: <Override>[
        authControllerProvider.overrideWith((ref) => controller),
      ],
      child: MaterialApp(home: home),
    );

void main() {
  group('asking for a reset link', () {
    test('goes to the recover endpoint with the address and the app link',
        () async {
      final List<http.Request> calls = <http.Request>[];
      final AuthController controller = _make(authCalls: calls);

      final String? problem =
          await controller.requestPasswordReset('  anna@example.com ');

      expect(problem, isNull);
      expect(calls.single.url.path, endsWith('/recover'));
      expect(
        (jsonDecode(calls.single.body) as Map<String, dynamic>)['email'],
        'anna@example.com',
      );
      expect(calls.single.url.queryParameters['redirect_to'], authRedirectUrl);
    });

    test('a blank address is not sent', () async {
      final List<http.Request> calls = <http.Request>[];
      final AuthController controller = _make(authCalls: calls);

      expect(await controller.requestPasswordReset('   '), isNotNull);
      expect(calls, isEmpty);
    });

    test('a refusal from the service is reported, not swallowed', () async {
      final AuthController controller = _make(
        authReply: (_) => http.Response(
          jsonEncode(<String, Object?>{
            'code': 429,
            'error_code': 'over_email_send_rate_limit',
            'msg': 'Email rate limit exceeded',
          }),
          429,
          headers: <String, String>{'content-type': 'application/json'},
        ),
      );

      expect(await controller.requestPasswordReset('anna@example.com'), isNotNull);
    });
  });

  group('following the link', () {
    test('the recovery event puts the person on the new-password step',
        () async {
      final AuthController controller = _make();

      await controller.handleAuthEvent(
        sb.AuthChangeEvent.passwordRecovery,
        _session(),
      );

      expect(controller.state.phase, AuthPhase.recovering);
      expect(controller.state.userId, 'user-1');
    });

    test('the link\'s own sign-in event does not carry them into the app',
        () async {
      final AuthController controller = _make();
      await controller.handleAuthEvent(
        sb.AuthChangeEvent.passwordRecovery,
        _session(),
      );

      await controller.handleAuthEvent(sb.AuthChangeEvent.signedIn, _session());

      expect(controller.state.phase, AuthPhase.recovering);
    });

    test('a registration that finishes late does not clobber the step',
        () async {
      final Completer<void> gate = Completer<void>();
      final AuthController controller = _make(
        apiReply: (http.Request request) async {
          await gate.future;
          return http.Response(jsonEncode(<String, Object?>{'user_id': 'user-1'}), 200);
        },
      );

      final Future<void> pending =
          controller.handleAuthEvent(sb.AuthChangeEvent.signedIn, _session());
      await Future<void>.delayed(Duration.zero);
      expect(controller.state.phase, AuthPhase.signingIn);

      await controller.handleAuthEvent(
        sb.AuthChangeEvent.passwordRecovery,
        _session(),
      );
      gate.complete();
      await pending;

      expect(controller.state.phase, AuthPhase.recovering);
    });
  });

  group('choosing the new password', () {
    test('does nothing outside the recovery step', () async {
      final List<http.Request> calls = <http.Request>[];
      final AuthController controller = _make(authCalls: calls);

      await controller.setNewPassword('new-secret');

      expect(controller.state.phase, AuthPhase.signedOut);
      expect(calls, isEmpty);
    });

    test('without a session it says so and stays on the step', () async {
      final AuthController controller = _make();
      await controller.handleAuthEvent(
        sb.AuthChangeEvent.passwordRecovery,
        _session(),
      );

      await controller.setNewPassword('new-secret');

      expect(controller.state.phase, AuthPhase.recovering);
      expect(controller.state.errorMessage, isNotNull);
    });
  });

  group('the screens', () {
    testWidgets('"Forgot password?" asks for the address and sends the link',
        (WidgetTester tester) async {
      final List<http.Request> calls = <http.Request>[];
      final AuthController controller =
          (await tester.runAsync(() async => _make(authCalls: calls)))!;
      await tester.pumpWidget(_app(controller, const SignInScreen()));

      await tester.tap(find.byKey(const Key('forgot-password')));
      await tester.pump();
      // The password field is gone: only the address is asked for.
      expect(find.text('Password'), findsNothing);

      await tester.enterText(find.byType(TextField), 'anna@example.com');
      await tester.tap(find.byKey(const Key('primary-action')));
      await _settle(tester);

      expect(calls.single.url.path, endsWith('/recover'));
      expect(find.textContaining('reset link is on its way'), findsOneWidget);
    });

    testWidgets('the gate shows the new-password step while recovering',
        (WidgetTester tester) async {
      final _FakeAuth auth = (await tester.runAsync(() async => _FakeAuth()))!;
      await tester.pumpWidget(
        _app(auth, const AuthGate(child: Text('the app'))),
      );

      auth.become(const AuthState(phase: AuthPhase.recovering, userId: 'u1'));
      await tester.pump();

      expect(find.byType(SetNewPasswordScreen), findsOneWidget);
      expect(find.text('the app'), findsNothing);
    });

    testWidgets('two different passwords are refused before anything is sent',
        (WidgetTester tester) async {
      final List<http.Request> calls = <http.Request>[];
      final AuthController controller =
          (await tester.runAsync(() async => _make(authCalls: calls)))!;
      await tester.runAsync(
        () => controller.handleAuthEvent(
          sb.AuthChangeEvent.passwordRecovery,
          _session(),
        ),
      );
      await tester.pumpWidget(_app(controller, const SetNewPasswordScreen()));

      await tester.enterText(find.byKey(const Key('new-password')), 'one-thing');
      await tester.enterText(find.byKey(const Key('confirm-password')), 'another');
      await tester.tap(find.byKey(const Key('save-password')));
      await tester.pump();

      expect(find.text("The two passwords don't match."), findsOneWidget);
      expect(calls, isEmpty);
    });
  });
}
