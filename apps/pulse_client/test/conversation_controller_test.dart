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

/// The JSON bodies of every turn request the fake server received, in order.
///
/// Recorded so a test can see what identity the API was given, not only what
/// the controller kept.
final List<Map<String, Object?>> _turnRequests = <Map<String, Object?>>[];

const String _uuidV4 =
    r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$';

/// A fake server. [body] and [status] answer every turn request; [responses]
/// answers them one at a time instead (the last one repeats), for a first
/// attempt that fails and a retry that does not.
PulseApiClient _client(
  String body, {
  int status = 200,
  List<(String, int)>? responses,
}) {
  int attempt = 0;
  final MockClient mock = MockClient.streaming(
    (http.BaseRequest request, http.ByteStream bodyStream) async {
      if (request.url.path.endsWith('/v1/conversations')) {
        return http.StreamedResponse(
          Stream<List<int>>.value(utf8.encode('{"id":"conv-1"}')),
          201,
        );
      }
      _turnRequests.add(
        jsonDecode(await bodyStream.bytesToString()) as Map<String, Object?>,
      );
      final (String answer, int code) = responses == null
          ? (body, status)
          : responses[attempt.clamp(0, responses.length - 1)];
      attempt += 1;
      return http.StreamedResponse(
        Stream<List<int>>.value(utf8.encode(answer)),
        code,
      );
    },
  );
  return PulseApiClient(config: _config, httpClient: mock);
}

String _completed(String text) => _sse(<String>[
      _frame('response_started', <String, Object?>{}),
      _frame('text_delta', <String, Object?>{'text': text}),
      _frame('response_completed', <String, Object?>{}),
    ]);

ConversationTurn _userTurn(ConversationController controller, int index) =>
    controller.state.turns
        .where((ConversationTurn t) => t.role == TurnRole.user)
        .elementAt(index);

void main() {
  setUp(_turnRequests.clear);

  test('a complete stream produces a settled reply and returns to idle',
      () async {
    final ConversationController controller = ConversationController(
      _client(
        _sse(<String>[
          _frame('response_started', <String, Object?>{}),
          _frame('text_delta', <String, Object?>{'text': 'he'}),
          _frame('text_delta', <String, Object?>{'text': 'llo'}),
          _frame('response_completed', <String, Object?>{}),
        ]),
      ),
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
      _client(
        _sse(<String>[
          _frame('text_delta', <String, Object?>{'text': 'half a sen'}),
        ]),
      ),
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
      _client(
        _sse(<String>[
          _frame('text_delta', <String, Object?>{'text': 'partial'}),
          _frame('error', <String, Object?>{
            'code': 'PROVIDER_UNAVAILABLE',
            'message': 'I could not reach my model.',
          }),
        ]),
      ),
    );

    await controller.send('hi');

    expect(controller.state.orbState, OrbState.error);
    expect(controller.state.errorMessage, 'I could not reach my model.');
    expect(controller.state.turns.length, 1); // only the user's turn remains
  });

  test('a permission refusal shows the permission state, not an error',
      () async {
    final ConversationController controller = ConversationController(
      _client(
        _sse(<String>[
          _frame('error', <String, Object?>{
            'code': 'PERMISSION_REQUIRED',
            'message': 'I need permission for LONG_TERM_MEMORY.',
          }),
        ]),
      ),
    );

    await controller.send('what did I say?');

    expect(controller.state.orbState, OrbState.permission);
    expect(controller.state.permissionMessage, isNotNull);
    expect(controller.state.errorMessage, isNull);
  });

  test('a reply that names missing permissions offers the way to grant them',
      () async {
    final ConversationController controller = ConversationController(
      _client(
        _sse(<String>[
          _frame('text_delta', <String, Object?>{'text': 'I need permission.'}),
          _frame('response_completed', <String, Object?>{
            'missing_permissions': <String>['CONTACTS', 'LONG_TERM_MEMORY'],
          }),
        ]),
      ),
    );

    await controller.send('call Anna');

    // The reply stays on screen and the person can keep typing.
    expect(controller.state.turns.last.text, 'I need permission.');
    expect(controller.state.orbState, OrbState.idle);
    expect(controller.state.canSend, isTrue);
    expect(
      controller.state.permissionMessage,
      'Pulse needs your permission for Contacts, Long Term Memory.',
    );
  });

  test('an ordinary completion shows no permission banner', () async {
    final ConversationController controller = ConversationController(
      _client(
        _sse(<String>[
          _frame('text_delta', <String, Object?>{'text': 'ok'}),
          _frame('response_completed', <String, Object?>{}),
        ]),
      ),
    );

    await controller.send('hi');

    expect(controller.state.permissionMessage, isNull);
  });

  test('unknown event types are ignored rather than breaking the stream',
      () async {
    final ConversationController controller = ConversationController(
      _client(
        _sse(<String>[
          _frame('something_new', <String, Object?>{'x': 1}),
          _frame('text_delta', <String, Object?>{'text': 'ok'}),
          _frame('response_completed', <String, Object?>{}),
        ]),
      ),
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

  // -------------------------------------------------------------------------
  // Turn identity (M8.2)
  // -------------------------------------------------------------------------
  test('a new user turn receives one UUID, kept in state and sent to the API',
      () async {
    final ConversationController controller =
        ConversationController(_client(_completed('ok')));

    await controller.send('hi');

    final ConversationTurn userTurn = _userTurn(controller, 0);
    expect(userTurn.turnId, isNotNull);
    expect(userTurn.turnId, matches(_uuidV4));
    expect(_turnRequests, hasLength(1));
    expect(_turnRequests.single['turn_id'], userTurn.turnId);
    expect(_turnRequests.single['text'], 'hi');
    // The reply the server identifies itself carries no client identity.
    expect(controller.state.turns.last.role, TurnRole.assistant);
    expect(controller.state.turns.last.turnId, isNull);
  });

  test('two different user turns receive different UUIDs', () async {
    final ConversationController controller =
        ConversationController(_client(_completed('ok')));

    await controller.send('same words');
    await controller.send('same words');

    final String first = _userTurn(controller, 0).turnId!;
    final String second = _userTurn(controller, 1).turnId!;
    expect(first, matches(_uuidV4));
    expect(second, matches(_uuidV4));
    expect(first, isNot(second));
    expect(
      _turnRequests.map((Map<String, Object?> r) => r['turn_id']).toList(),
      <String>[first, second],
    );
  });

  test('a failed stream keeps the user turn and does not change its UUID',
      () async {
    final ConversationController controller =
        ConversationController(_client('', status: 500));

    await controller.send('hi');

    expect(controller.state.orbState, OrbState.error);
    expect(controller.state.turns, hasLength(1));
    final ConversationTurn userTurn = _userTurn(controller, 0);
    expect(userTurn.turnId, matches(_uuidV4));
    expect(_turnRequests.single['turn_id'], userTurn.turnId);
  });

  test('retrying the last turn reuses its UUID and adds no second user turn',
      () async {
    final ConversationController controller = ConversationController(
      _client(
        '',
        responses: <(String, int)>[('', 500), (_completed('ok'), 200)],
      ),
    );
    await controller.send('hi');
    final String original = _userTurn(controller, 0).turnId!;
    expect(controller.state.orbState, OrbState.error);

    await controller.retryLastTurn();

    expect(_turnRequests, hasLength(2));
    expect(_turnRequests[0]['turn_id'], original);
    // The same turn was sent again, not a new one.
    expect(_turnRequests[1]['turn_id'], original);
    expect(_turnRequests[1]['text'], 'hi');
    expect(
      controller.state.turns.where(
        (ConversationTurn t) => t.role == TurnRole.user,
      ),
      hasLength(1),
    );
    expect(_userTurn(controller, 0).turnId, original);
    expect(controller.state.turns.last.text, 'ok');
    expect(controller.state.orbState, OrbState.idle);
    expect(controller.state.errorMessage, isNull);
  });

  test('retry does nothing unless the last message failed', () async {
    final ConversationController controller =
        ConversationController(_client(_completed('ok')));
    await controller.send('hi');

    await controller.retryLastTurn();

    expect(_turnRequests, hasLength(1)); // nothing was re-sent
    expect(controller.state.orbState, OrbState.idle);
  });

  test('a new message after a failure is a new turn with a new UUID',
      () async {
    final ConversationController controller = ConversationController(
      _client(
        '',
        responses: <(String, int)>[('', 500), (_completed('ok'), 200)],
      ),
    );
    await controller.send('first');
    final String failed = _userTurn(controller, 0).turnId!;

    await controller.send('second');

    expect(_userTurn(controller, 1).turnId, isNot(failed));
    expect(_turnRequests[1]['turn_id'], _userTurn(controller, 1).turnId);
    expect(_turnRequests[1]['text'], 'second');
  });
}
