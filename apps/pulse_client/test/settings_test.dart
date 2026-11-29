import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/auth/auth_controller.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/files/export_saver.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:pulse_client/features/auth/sign_in_screen.dart';
import 'package:pulse_client/features/conversation/conversation_controller.dart';
import 'package:pulse_client/features/settings/settings_controller.dart';
import 'package:pulse_client/features/settings/settings_screen.dart';
import 'package:supabase_flutter/supabase_flutter.dart' as sb;

const AppConfig _config = AppConfig(
  environment: AppEnvironment.development,
  apiBaseUrl: 'http://127.0.0.1:8000',
);

class _Harness {
  _Harness(this.routes);

  final Map<String, (int, List<int>)> routes;
  final List<String> calls = <String>[];

  PulseApiClient client() => PulseApiClient(
        config: _config,
        deviceLanguage: () => 'en',
        httpClient: MockClient((http.Request request) async {
          final String key = '${request.method} ${request.url.path}';
          calls.add(key);
          final (int, List<int>) reply = routes[key] ?? (404, utf8.encode('{}'));
          return http.Response.bytes(reply.$2, reply.$1);
        }),
      );
}

(int, List<int>) _json(Object? body, {int status = 200}) =>
    (status, utf8.encode(jsonEncode(body)));

class _Saver implements ExportSaver {
  _Saver({this.saves = true});

  final bool saves;
  String? fileName;
  Uint8List? bytes;

  @override
  Future<bool> save({
    required String fileName,
    required Uint8List bytes,
  }) async {
    this.fileName = fileName;
    this.bytes = bytes;
    return saves;
  }
}

SettingsController _controller(_Harness harness, _Saver saver) =>
    SettingsController(
      harness.client(),
      saver,
      now: () => DateTime(2026, 11, 29, 12, 57),
    );

Widget _app(_Harness harness, _Saver saver) => ProviderScope(
      overrides: <Override>[
        settingsControllerProvider.overrideWith(
          (ref) => _controller(harness, saver),
        ),
      ],
      child: const MaterialApp(home: SettingsScreen()),
    );

/// The fake server answers on microtasks, but a few short real-time turns,
/// each followed by a pump, let every call finish before the next step.
Future<void> _settle(WidgetTester tester) async {
  for (int i = 0; i < 4; i++) {
    await tester.runAsync<void>(
      () => Future<void>.delayed(const Duration(milliseconds: 20)),
    );
    await tester.pump(const Duration(milliseconds: 300));
  }
}

/// A real [AuthController] on an offline Supabase client whose phase a test
/// can set directly, to play out a sign-in and a sign-out.
class _FakeAuth extends AuthController {
  _FakeAuth()
      : super(
          sb.GoTrueClient(url: 'http://127.0.0.1:1'),
          PulseApiClient(config: _config),
        );

  void become(AuthState next) => state = next;
}

void main() {
  group('the API client', () {
    test('the export arrives byte for byte, accents included', () async {
      final List<int> file = utf8.encode('{"title":"árvíztűrő tükörfúrógép"}');
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'GET /v1/privacy/export': (200, file),
      });

      final Uint8List bytes = await harness.client().exportData();

      expect(bytes, file);
      expect(harness.calls, <String>['GET /v1/privacy/export']);
    });

    test('deleting the account asks the server and expects no content', () async {
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'DELETE /v1/privacy/account': (204, <int>[]),
      });

      await harness.client().deleteAccount();

      expect(harness.calls, <String>['DELETE /v1/privacy/account']);
    });

    test('deleting conversations reports how many went', () async {
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'DELETE /v1/privacy/conversations':
            _json(<String, Object?>{'deleted': 3}),
      });

      expect(await harness.client().deleteConversations(), 3);
      expect(harness.calls, <String>['DELETE /v1/privacy/conversations']);
    });
  });

  group('the controller', () {
    test('an export is saved under a dated name', () async {
      final List<int> file = utf8.encode('{"export_version":1}');
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'GET /v1/privacy/export': (200, file),
      });
      final _Saver saver = _Saver();
      final SettingsController controller = _controller(harness, saver);

      final String? message = await controller.exportData();

      expect(message, 'Your data was saved.');
      expect(saver.fileName, 'pulse-export-2026-11-29.json');
      expect(saver.bytes, file);
      expect(controller.state.isBusy, isFalse);
      expect(controller.state.errorMessage, isNull);
    });

    test('backing out of the save dialog is neither a success nor an error',
        () async {
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'GET /v1/privacy/export': (200, utf8.encode('{}')),
      });
      final SettingsController controller =
          _controller(harness, _Saver(saves: false));

      expect(await controller.exportData(), isNull);
      expect(controller.state.errorMessage, isNull);
    });

    test('a failed export says so and saves nothing', () async {
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'GET /v1/privacy/export': (500, utf8.encode('{}')),
      });
      final _Saver saver = _Saver();
      final SettingsController controller = _controller(harness, saver);

      expect(await controller.exportData(), isNull);
      expect(controller.state.errorMessage, isNotNull);
      expect(saver.bytes, isNull);
    });

    test('a deletion is reported only after the server confirmed it', () async {
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'DELETE /v1/privacy/conversations':
            _json(<String, Object?>{'deleted': 1}),
        'DELETE /v1/memories': _json(<String, Object?>{'deleted': 5}),
      });
      final SettingsController controller = _controller(harness, _Saver());

      expect(await controller.deleteConversations(), 'Deleted 1 conversation.');
      expect(await controller.deleteMemories(), 'Deleted 5 memories.');
    });

    test('a failed account deletion is an error, never "deleted"', () async {
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'DELETE /v1/privacy/account': (503, utf8.encode('{}')),
      });
      final SettingsController controller = _controller(harness, _Saver());

      expect(await controller.deleteAccount(), isNull);
      expect(controller.state.errorMessage, isNotNull);
    });

    test('a confirmed account deletion says so', () async {
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'DELETE /v1/privacy/account': (204, <int>[]),
      });
      final SettingsController controller = _controller(harness, _Saver());

      expect(await controller.deleteAccount(), 'Your account was deleted.');
      expect(controller.state.errorMessage, isNull);
    });

    test('a failed deletion is an error, never "deleted"', () async {
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'DELETE /v1/privacy/conversations': (503, utf8.encode('{}')),
      });
      final SettingsController controller = _controller(harness, _Saver());

      expect(await controller.deleteConversations(), isNull);
      expect(controller.state.errorMessage, isNotNull);
    });
  });

  group('the screen', () {
    testWidgets('keeping the conversations deletes nothing', (
      WidgetTester tester,
    ) async {
      final _Harness harness = _Harness(<String, (int, List<int>)>{});
      await tester.pumpWidget(_app(harness, _Saver()));

      await tester.tap(find.byKey(const Key('settings-delete-conversations')));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('Delete all conversations?'), findsOneWidget);

      await tester.tap(find.text('Keep them'));
      await _settle(tester);

      expect(harness.calls, isEmpty);
    });

    testWidgets('confirming deletes the conversations and says how many', (
      WidgetTester tester,
    ) async {
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'DELETE /v1/privacy/conversations':
            _json(<String, Object?>{'deleted': 2}),
      });
      await tester.pumpWidget(_app(harness, _Saver()));

      await tester.tap(find.byKey(const Key('settings-delete-conversations')));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));
      await tester.tap(find.text('Delete conversations'));
      await _settle(tester);

      expect(harness.calls, <String>['DELETE /v1/privacy/conversations']);
      expect(find.text('Deleted 2 conversations.'), findsOneWidget);
    });

    testWidgets('exporting asks the server and offers the file', (
      WidgetTester tester,
    ) async {
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'GET /v1/privacy/export': (200, utf8.encode('{"export_version":1}')),
      });
      final _Saver saver = _Saver();
      await tester.pumpWidget(_app(harness, saver));

      await tester.tap(find.byKey(const Key('settings-export')));
      await _settle(tester);

      expect(harness.calls, <String>['GET /v1/privacy/export']);
      expect(saver.fileName, 'pulse-export-2026-11-29.json');
      expect(find.text('Your data was saved.'), findsOneWidget);
    });

    testWidgets('the account is deleted only after two confirmations', (
      WidgetTester tester,
    ) async {
      final _Harness harness = _Harness(<String, (int, List<int>)>{
        'DELETE /v1/privacy/account': (204, <int>[]),
      });
      await tester.pumpWidget(_app(harness, _Saver()));
      await tester.ensureVisible(find.byKey(const Key('settings-delete-account')));

      await tester.tap(find.byKey(const Key('settings-delete-account')));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('Delete your account?'), findsOneWidget);
      await tester.tap(find.text('Continue'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));

      // Nothing has gone to the server yet: there is a second question.
      expect(harness.calls, isEmpty);
      expect(find.text('Delete everything, for good?'), findsOneWidget);
      await tester.tap(find.text('Cancel'));
      await _settle(tester);

      expect(harness.calls, isEmpty);
    });

    testWidgets('signing out asks first', (WidgetTester tester) async {
      await tester.pumpWidget(_app(_Harness(<String, (int, List<int>)>{}), _Saver()));

      await tester.tap(find.byKey(const Key('settings-sign-out')));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));

      expect(find.text('Sign out?'), findsOneWidget);
      await tester.tap(find.text('Stay signed in'));
      await tester.pump();
      await tester.pump(const Duration(milliseconds: 300));
      expect(find.text('Sign out?'), findsNothing);
    });
  });

  testWidgets(
    "signing out drops the last person's conversation",
    (WidgetTester tester) async {
      int built = 0;
      // Built outside the test's fake clock: the Supabase client starts a
      // refresh timer when it is created, and a fake-clock timer still
      // pending at the end of a test is a failure.
      final _FakeAuth auth = (await tester.runAsync(() async => _FakeAuth()))!;
      final ProviderContainer container = ProviderContainer(
        overrides: <Override>[
          authControllerProvider.overrideWith((ref) => auth),
          conversationControllerProvider.overrideWith((ref) {
            built++;
            return ConversationController(PulseApiClient(config: _config));
          }),
        ],
      );
      addTearDown(container.dispose);

      await tester.pumpWidget(
        UncontrolledProviderScope(
          container: container,
          child: MaterialApp(
            home: AuthGate(
              child: Consumer(
                builder: (BuildContext context, WidgetRef ref, Widget? _) {
                  ref.watch(conversationControllerProvider);
                  return const Text('chat');
                },
              ),
            ),
          ),
        ),
      );

      auth.become(const AuthState(phase: AuthPhase.signedIn, userId: 'u1'));
      await tester.pump();
      expect(find.text('chat'), findsOneWidget);
      expect(built, 1);

      auth.become(const AuthState(phase: AuthPhase.signedOut));
      await tester.pump();
      expect(find.text('chat'), findsNothing);

      // The next person to sign in gets a conversation built from nothing.
      container.read(conversationControllerProvider);
      expect(built, 2);
    },
  );
}
