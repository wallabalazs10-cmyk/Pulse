import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/network/providers.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:pulse_client/features/conversation/conversation_screen.dart';

const AppConfig _config = AppConfig(
  environment: AppEnvironment.development,
  apiBaseUrl: 'http://127.0.0.1:8000',
);

String _frame(String event, Map<String, Object?> data) =>
    'event: $event\ndata: ${jsonEncode(data)}\n\n';

final String _completed = <String>[
  _frame('response_started', <String, Object?>{}),
  _frame('text_delta', <String, Object?>{'text': 'ok'}),
  _frame('response_completed', <String, Object?>{}),
].join();

/// Every turn request body the fake server saw, in order.
final List<Map<String, Object?>> _turnRequests = <Map<String, Object?>>[];

/// A fake server whose first turn request fails and whose second succeeds.
PulseApiClient _failThenSucceed() {
  int attempt = 0;
  final MockClient mock = MockClient.streaming(
    (http.BaseRequest request, http.ByteStream body) async {
      if (request.url.path.endsWith('/v1/conversations')) {
        return http.StreamedResponse(
          Stream<List<int>>.value(utf8.encode('{"id":"conv-1"}')),
          201,
        );
      }
      _turnRequests.add(
        jsonDecode(await body.bytesToString()) as Map<String, Object?>,
      );
      attempt += 1;
      final (String answer, int code) =
          attempt == 1 ? ('', 500) : (_completed, 200);
      return http.StreamedResponse(
        Stream<List<int>>.value(utf8.encode(answer)),
        code,
      );
    },
  );
  return PulseApiClient(config: _config, httpClient: mock);
}

Widget _app(PulseApiClient client) => ProviderScope(
      overrides: <Override>[
        pulseApiClientProvider.overrideWithValue(client),
      ],
      child: const MaterialApp(home: ConversationScreen()),
    );

/// The Orb animates continuously while idle, so [WidgetTester.pumpAndSettle]
/// would never return; a few explicit frames are enough for the fake server.
Future<void> _settle(WidgetTester tester) async {
  for (int i = 0; i < 5; i++) {
    await tester.pump(const Duration(milliseconds: 100));
  }
}

void main() {
  setUp(_turnRequests.clear);

  testWidgets('a failed turn offers Try again, which resends the same turn id',
      (WidgetTester tester) async {
    await tester.pumpWidget(_app(_failThenSucceed()));

    await tester.enterText(find.byType(TextField), 'hi');
    await tester.tap(find.widgetWithIcon(IconButton, Icons.arrow_upward));
    await _settle(tester);

    // The failure is visible, and so is the way out of it.
    expect(_turnRequests, hasLength(1));
    expect(find.byKey(const Key('banner-retry')), findsOneWidget);
    expect(find.text('Dismiss'), findsOneWidget);

    await tester.tap(find.byKey(const Key('banner-retry')));
    await _settle(tester);

    // Same turn, same id -- not a new message.
    expect(_turnRequests, hasLength(2));
    expect(_turnRequests[1]['turn_id'], _turnRequests[0]['turn_id']);
    expect(_turnRequests[1]['text'], 'hi');

    // The banner is gone and the reply is on screen.
    expect(find.byKey(const Key('banner-retry')), findsNothing);
    expect(find.text('ok'), findsOneWidget);
  });

  testWidgets('a dismissed error shows no retry control',
      (WidgetTester tester) async {
    await tester.pumpWidget(_app(_failThenSucceed()));

    await tester.enterText(find.byType(TextField), 'hi');
    await tester.tap(find.widgetWithIcon(IconButton, Icons.arrow_upward));
    await _settle(tester);
    expect(find.byKey(const Key('banner-retry')), findsOneWidget);

    await tester.tap(find.text('Dismiss'));
    await _settle(tester);

    expect(find.byKey(const Key('banner-retry')), findsNothing);
    expect(_turnRequests, hasLength(1));
  });
}
