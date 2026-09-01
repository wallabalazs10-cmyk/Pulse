import 'dart:async';
import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:pulse_client/features/conversation/conversation_controller.dart';
import 'package:pulse_client/features/conversation/conversation_state.dart';
import 'package:pulse_client/features/orb/orb_state.dart';

const AppConfig _config = AppConfig(
  environment: AppEnvironment.development,
  apiBaseUrl: 'http://127.0.0.1:8000',
);

String _sse(List<String> frames) => frames.join();

String _frame(String event, Map<String, Object?> data) =>
    'event: $event\ndata: ${jsonEncode(data)}\n\n';

PulseApiClient _client(String body, {int status = 200}) {
  final MockClient mock = MockClient.streaming(
    (http.BaseRequest request, http.ByteStream _) async {
      if (request.url.path.endsWith('/v1/conversations')) {
        return http.StreamedResponse(
          Stream<List<int>>.value(utf8.encode('{"id":"conv-1"}')),
          201,
        );
      }
      return http.StreamedResponse(
        Stream<List<int>>.value(utf8.encode(body)),
        status,
      );
    },
  );
  return PulseApiClient(config: _config, httpClient: mock);
}

void main() {
  test('a complete stream produces a settled reply and returns to idle',
      () async {
    final ConversationController controller = ConversationController(
      _client(_sse(<String>[
        _frame('response_started', <String, Object?>{}),
        _frame('text_delta', <String, Object?>{'text': 'he'}),
        _frame('text_delta', <String, Object?>{'text': 'llo'}),
        _frame('response_completed', <String, Object?>{}),
      ])),
    );

    await controller.send('hi');

    expect(controller.state.turns.last.text, 'hello');
    expect(controller.state.turns.last.pending, isFalse);
    expect(controller.state.orbState, OrbState.idle);
    expect(controller.state.errorMessage, isNull);
  });

  test('a stream that stops early is reported, not shown as finished',
      () async {
    // The server refuses to persist a partial reply; the client must not
    // present one as complete either.
    final ConversationController controller = ConversationController(
      _client(_sse(<String>[
        _frame('text_delta', <String, Object?>{'text': 'half a sen'}),
      ])),
    );

    await controller.send('hi');

    expect(controller.state.orbState, OrbState.error);
    expect(controller.state.errorMessage, isNotNull);
    expect(
      controller.state.turns.where((ConversationTurn t) => t.pending),
      isEmpty,
    );
  });

  test('an error event surfaces a safe message and drops the partial reply',
      () async {
    final ConversationController controller = ConversationController(
      _client(_sse(<String>[
        _frame('text_delta', <String, Object?>{'text': 'partial'}),
        _frame('error', <String, Object?>{
          'code': 'PROVIDER_UNAVAILABLE',
          'message': 'I could not reach my model.',
        }),
      ])),
    );

    await controller.send('hi');

    expect(controller.state.orbState, OrbState.error);
    expect(controller.state.errorMessage, 'I could not reach my model.');
    expect(controller.state.turns.length, 1); // only the user's turn remains
  });

  test('a permission refusal shows the permission state, not an error',
      () async {
    final ConversationController controller = ConversationController(
      _client(_sse(<String>[
        _frame('error', <String, Object?>{
          'code': 'PERMISSION_REQUIRED',
          'message': 'I need permission for LONG_TERM_MEMORY.',
        }),
      ])),
    );

    await controller.send('what did I say?');

    expect(controller.state.orbState, OrbState.permission);
    expect(controller.state.permissionMessage, isNotNull);
    expect(controller.state.errorMessage, isNull);
  });

  test('unknown event types are ignored rather than breaking the stream',
      () async {
    final ConversationController controller = ConversationController(
      _client(_sse(<String>[
        _frame('something_new', <String, Object?>{'x': 1}),
        _frame('text_delta', <String, Object?>{'text': 'ok'}),
        _frame('response_completed', <String, Object?>{}),
      ])),
    );

    await controller.send('hi');

    expect(controller.state.turns.last.text, 'ok');
    expect(controller.state.orbState, OrbState.idle);
  });

  test('a transport failure never leaks a raw exception', () async {
    final ConversationController controller =
        ConversationController(_client('', status: 500));

    await controller.send('hi');

    expect(controller.state.orbState, OrbState.error);
    final String message = controller.state.errorMessage!;
    expect(message.contains('Exception'), isFalse);
    expect(message.contains('127.0.0.1'), isFalse);
  });

  test('an empty message sends nothing', () async {
    final ConversationController controller =
        ConversationController(_client(''));

    await controller.send('   ');

    expect(controller.state.turns, isEmpty);
    expect(controller.state.orbState, OrbState.idle);
  });

  test('dismissing an error returns the screen to a usable state', () async {
    final ConversationController controller =
        ConversationController(_client('', status: 500));
    await controller.send('hi');

    controller.clearError();

    expect(controller.state.orbState, OrbState.idle);
    expect(controller.state.canSend, isTrue);
  });
}
