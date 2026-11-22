import 'dart:async';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pulse_client/core/audio/voice_audio.dart';
import 'package:pulse_client/core/auth/auth_token_provider.dart';
import 'package:pulse_client/features/voice/voice_controller.dart';
import 'package:pulse_client/features/voice/voice_screen.dart';

/// The voice screen's "Type instead" way out.
///
/// The voice controller is built with do-nothing audio and socket fakes: this
/// file is about the screen's navigation, not about turn-taking (that is
/// `voice_controller_test.dart`). Nothing here proves that a microphone or a
/// speaker works.

class _Microphone implements MicrophoneCapture {
  int disposeCalls = 0;

  @override
  Future<bool> ensurePermission() async => true;

  @override
  Future<Stream<Uint8List>> start() async => const Stream<Uint8List>.empty();

  @override
  Future<void> stop() async {}

  @override
  Future<void> dispose() async => disposeCalls += 1;
}

class _Player implements SpeechPlayer {
  @override
  PlaybackReport? get lastReport => null;

  @override
  Future<void> play(Uint8List pcm16) async {}

  @override
  Future<void> stop() async {}

  @override
  Future<void> dispose() async {}
}

class _Socket implements VoiceSocket {
  int closeCalls = 0;

  @override
  Future<void> connect({required Uri url, required String accessToken}) async {}

  @override
  Stream<Object> get frames => const Stream<Object>.empty();

  @override
  void sendAudio(Uint8List frame) {}

  @override
  void sendControl(Map<String, Object?> message) {}

  @override
  Future<void> close() async => closeCalls += 1;
}

const String _homeText = 'Conversation screen';

/// A stand-in for the conversation screen as the first route, with the voice
/// screen pushed on top of it -- the shape the assistant entry produces.
Widget _app(_Microphone microphone, _Socket socket) => ProviderScope(
      overrides: <Override>[
        voiceControllerProvider.overrideWith(
          (Ref ref) => VoiceController(
            microphone: microphone,
            player: _Player(),
            socket: socket,
            tokens: StaticAuthTokenProvider('test-access-token'),
            url: Uri.parse('ws://127.0.0.1:8000/v1/voice/session'),
          ),
        ),
      ],
      child: MaterialApp(
        home: Builder(
          builder: (BuildContext context) => Scaffold(
            body: Center(
              child: TextButton(
                onPressed: () => Navigator.of(context).push(
                  MaterialPageRoute<void>(
                    builder: (BuildContext context) => const VoiceScreen(),
                  ),
                ),
                child: const Text(_homeText),
              ),
            ),
          ),
        ),
      ),
    );

Future<void> _openVoice(WidgetTester tester) async {
  await tester.tap(find.text(_homeText));
  await tester.pumpAndSettle();
}

void main() {
  testWidgets('"Type instead" is offered in the app bar and under the controls',
      (WidgetTester tester) async {
    await tester.pumpWidget(_app(_Microphone(), _Socket()));
    await _openVoice(tester);

    expect(find.byKey(const Key('voice-type-instead-action')), findsOneWidget);
    expect(find.byKey(const Key('voice-type-instead')), findsOneWidget);
    expect(find.text('Type instead'), findsOneWidget);
  });

  for (final String key in <String>[
    'voice-type-instead-action',
    'voice-type-instead',
  ]) {
    testWidgets('$key leaves the voice screen and releases the session',
        (WidgetTester tester) async {
      final _Microphone microphone = _Microphone();
      final _Socket socket = _Socket();
      await tester.pumpWidget(_app(microphone, socket));
      await _openVoice(tester);
      expect(find.byType(VoiceScreen), findsOneWidget);

      await tester.tap(find.byKey(Key(key)));
      await tester.pumpAndSettle();

      expect(find.byType(VoiceScreen), findsNothing);
      expect(find.text(_homeText), findsOneWidget);
      // autoDispose closed the controller: microphone and socket are released.
      expect(microphone.disposeCalls, 1);
      expect(socket.closeCalls, 1);
    });
  }
}
