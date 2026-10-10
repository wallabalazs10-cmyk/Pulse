import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:pulse_client/features/interpreter/interpreter_controller.dart';
import 'package:pulse_client/features/interpreter/interpreter_languages.dart';
import 'package:pulse_client/features/interpreter/interpreter_state.dart';
import 'package:pulse_client/features/voice/voice_state.dart';

import 'interpreter_test_support.dart';

/// The interpreter controller, against fakes for the microphone, the speaker
/// and the socket. Nothing here proves that audio was captured, translated or
/// heard; that needs hardware and the live server.

void main() {
  group('start', () {
    test('sends the interpreter settings once connected', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');

      await harness.begin();

      expect(harness.socket.controls.first, <String, Object?>{
        'type': 'config',
        'mode': 'interpreter',
        'self_language': 'hu',
        'partner_language': 'de',
        'speak': true,
      });
      expect(harness.state.phase, VoicePhase.listening);
      expect(harness.microphone.startCalls, 1);
    });

    test('an unknown partner is sent as null, to be detected', () async {
      final InterpreterHarness harness = InterpreterHarness();

      await harness.begin();

      expect(harness.socket.controls.first['partner_language'], isNull);
    });

    test('read-aloud off is sent as speak: false', () async {
      final InterpreterHarness harness = InterpreterHarness(readAloud: false);

      await harness.begin();

      expect(harness.socket.controls.first['speak'], isFalse);
    });

    test('a denied microphone connects nothing', () async {
      final InterpreterHarness harness = InterpreterHarness(granted: false);

      await harness.begin();

      expect(harness.state.phase, VoicePhase.permissionDenied);
      expect(harness.socket.controls, isEmpty);
      expect(harness.microphone.startCalls, 0);
    });

    test('a refused connection reports a safe message', () async {
      final InterpreterHarness harness = InterpreterHarness();
      harness.socket.connectFailure = StateError('ws://host refused');

      await harness.begin();

      expect(harness.state.phase, VoicePhase.error);
      expect(harness.state.errorMessage, 'I could not connect to Pulse.');
    });
  });

  group('translations', () {
    test('an interpretation becomes a line on the right side', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();

      await harness.serverSends(interpretationFrame());

      expect(harness.state.lines, hasLength(1));
      final InterpretedLine line = harness.state.lines.single;
      expect(line.original, 'Hol van az állomás?');
      expect(line.translation, 'Wo ist der Bahnhof?');
      expect(line.sourceLanguage, 'hu');
      expect(line.targetLanguage, 'de');
      expect(line.isOwner, isTrue);
    });

    test("the other person's sentence is not the owner's", () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();

      await harness.serverSends(
        interpretationFrame(
          source: 'de',
          target: 'hu',
          original: 'Am Ende der Straße.',
          translation: 'Az utca végén.',
        ),
      );

      expect(harness.state.lines.single.isOwner, isFalse);
    });

    test('the partner the server detected is shown', () async {
      final InterpreterHarness harness = InterpreterHarness();
      await harness.begin();
      expect(harness.state.partnerLanguage, isNull);

      await harness.serverSends(
        interpretationFrame(source: 'fr', target: 'hu', partner: 'fr'),
      );

      expect(harness.state.partnerLanguage, 'fr');
    });

    test('the translation streams in before it is final', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();

      await harness.serverEmits('text_delta', <String, Object?>{
        'text': 'Wo ist ',
      });
      await harness.serverEmits('text_delta', <String, Object?>{
        'text': 'der Bahnhof?',
      });

      expect(harness.state.liveTranslation, 'Wo ist der Bahnhof?');

      await harness.serverSends(interpretationFrame());

      expect(harness.state.liveTranslation, isEmpty);
      expect(harness.state.lines, hasLength(1));
    });

    test('the final transcript closes the microphone and is shown', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();

      await harness.serverEmits('transcript_final', <String, Object?>{
        'text': 'Hol van az állomás?',
      });

      expect(harness.state.heard, 'Hol van az állomás?');
      expect(harness.microphone.stopCalls, greaterThan(0));
    });

    test('only the newest hundred lines are kept', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();

      for (int i = 0; i < InterpreterController.maxLines + 5; i++) {
        await harness.serverSends(interpretationFrame(original: 'sentence $i'));
      }

      expect(harness.state.lines, hasLength(InterpreterController.maxLines));
      expect(harness.state.lines.last.original, 'sentence 104');
      expect(harness.state.lines.first.original, 'sentence 5');
    });
  });

  group('turn loop', () {
    test('audio is played, then the microphone reopens', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();
      expect(harness.microphone.startCalls, 1);

      await harness.serverSends(stateFrame('PROCESSING'));
      expect(harness.state.phase, VoicePhase.processing);

      harness.socket.receive(Uint8List.fromList(<int>[1, 2, 3, 4]));
      await harness.serverSends(stateFrame('SPEAKING'));
      await harness.serverSends(stateFrame('LISTENING'));

      expect(harness.player.played, hasLength(1));
      expect(harness.state.phase, VoicePhase.listening);
      expect(harness.microphone.startCalls, 2);
    });

    test('with read-aloud off nothing is played and listening resumes',
        () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de', readAloud: false);
      await harness.begin();

      await harness.serverSends(stateFrame('PROCESSING'));
      await harness.serverSends(stateFrame('LISTENING'));

      expect(harness.player.played, isEmpty);
      expect(harness.state.phase, VoicePhase.listening);
    });

    test('captured audio is sent only while listening', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();

      harness.microphone.emit(Uint8List.fromList(<int>[1, 2]));
      await settle();
      expect(harness.socket.audioFrames, hasLength(1));

      await harness.serverSends(stateFrame('PROCESSING'));
      harness.microphone.emit(Uint8List.fromList(<int>[3, 4]));
      await settle();
      expect(harness.socket.audioFrames, hasLength(1));
    });
  });

  group('settings', () {
    test('read-aloud can be switched mid-session', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();

      harness.controller.setReadAloud(false);

      expect(harness.state.readAloud, isFalse);
      expect(harness.socket.controls.last, <String, Object?>{
        'type': 'config',
        'speak': false,
      });
    });

    test('read-aloud chosen before the session sends nothing yet', () {
      final InterpreterHarness harness = InterpreterHarness();

      harness.controller.setReadAloud(false);

      expect(harness.state.readAloud, isFalse);
      expect(harness.socket.controls, isEmpty);
    });

    test('the partner language can be changed mid-session', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();

      harness.controller.setPartnerLanguage('fr');

      expect(harness.state.partnerLanguage, 'fr');
      expect(harness.socket.controls.last, <String, Object?>{
        'type': 'config',
        'partner_language': 'fr',
      });
    });

    test('the partner can be set back to automatic', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();

      harness.controller.setPartnerLanguage(null);

      expect(harness.state.partnerLanguage, isNull);
      expect(harness.socket.controls.last, <String, Object?>{
        'type': 'config',
        'partner_language': null,
      });
    });

    test('the partner cannot be the same language as the owner', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();
      final int sent = harness.socket.controls.length;

      harness.controller.setPartnerLanguage('hu');

      expect(harness.state.partnerLanguage, 'de');
      expect(harness.socket.controls, hasLength(sent));
    });

    test('the owner language changes only between sessions', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');

      harness.controller.setSelfLanguage('en');
      expect(harness.state.selfLanguage, 'en');

      await harness.begin();
      harness.controller.setSelfLanguage('fr');
      expect(harness.state.selfLanguage, 'en');
    });

    test('choosing the partner language as your own clears the partner', () {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');

      harness.controller.setSelfLanguage('de');

      expect(harness.state.selfLanguage, 'de');
      expect(harness.state.partnerLanguage, isNull);
    });

    test("the server's confirmation updates what is shown", () async {
      final InterpreterHarness harness = InterpreterHarness();
      await harness.begin();

      await harness.serverSends(
        eventFrame('mode_changed', <String, Object?>{
          'mode': 'interpreter',
          'self_language': 'hu',
          'partner_language': 'it',
          'speak': false,
        }),
      );

      expect(harness.state.partnerLanguage, 'it');
      expect(harness.state.readAloud, isFalse);
    });
  });

  group('failures', () {
    test('a failed sentence leaves the session running', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();

      await harness.serverEmits('error', <String, Object?>{
        'code': 'PROVIDER_UNAVAILABLE',
        'message': 'The model is unavailable.',
      });

      expect(harness.state.phase, VoicePhase.listening);
      expect(harness.state.errorMessage, 'The model is unavailable.');
      expect(harness.state.isActive, isTrue);
    });

    test('a refused session ends it', () async {
      final InterpreterHarness harness = InterpreterHarness();
      await harness.begin();

      await harness.serverEmits('error', <String, Object?>{
        'code': 'PERMISSION_DENIED',
        'message': 'Pulse needs microphone permission.',
      });

      expect(harness.state.phase, VoicePhase.error);
      expect(harness.state.errorMessage, 'Pulse needs microphone permission.');
    });

    test('refused settings are reported without ending the session', () async {
      final InterpreterHarness harness = InterpreterHarness();
      await harness.begin();

      await harness.serverEmits('voice_error', <String, Object?>{
        'reason': 'INVALID_CONFIG',
        'retrying': false,
      });

      expect(harness.state.phase, VoicePhase.listening);
      expect(harness.state.errorMessage, isNotNull);
    });

    test('a transcriber that gave up ends the session', () async {
      final InterpreterHarness harness = InterpreterHarness();
      await harness.begin();

      await harness.serverEmits('voice_error', <String, Object?>{
        'reason': 'PROVIDER_ERROR',
        'retrying': false,
        'message': 'I could not hear you.',
      });

      expect(harness.state.phase, VoicePhase.error);
    });

    test('a transcriber that is retrying is not an error yet', () async {
      final InterpreterHarness harness = InterpreterHarness();
      await harness.begin();

      await harness.serverEmits('voice_error', <String, Object?>{
        'reason': 'CONNECTION_LOST',
        'retrying': true,
      });

      expect(harness.state.phase, VoicePhase.listening);
      expect(harness.state.errorMessage, isNull);
    });

    test('a dropped connection surfaces an error', () async {
      final InterpreterHarness harness = InterpreterHarness();
      await harness.begin();

      await harness.socket.disconnect();
      await settle();

      expect(harness.state.phase, VoicePhase.error);
    });
  });

  group('stop', () {
    test('closes the session and keeps what was said on screen', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();
      await harness.serverSends(interpretationFrame());

      await harness.controller.stop();

      expect(harness.state.phase, VoicePhase.idle);
      expect(harness.state.lines, hasLength(1));
      expect(harness.socket.controls.last, <String, Object?>{'type': 'close'});
      expect(harness.socket.closeCalls, 1);
    });

    test('the next session starts with a clean slate', () async {
      final InterpreterHarness harness = InterpreterHarness(partnerLanguage: 'de');
      await harness.begin();
      await harness.serverSends(interpretationFrame());
      await harness.controller.stop();

      await harness.begin();

      expect(harness.state.lines, isEmpty);
    });
  });

  group('languages', () {
    test('the same fifteen as the server', () {
      expect(interpreterLanguages, hasLength(15));
      expect(
        interpreterLanguages.map((InterpreterLanguage l) => l.code),
        containsAll(<String>['en', 'hu', 'de', 'fr', 'uk', 'ru']),
      );
    });

    test("names are the language's own", () {
      expect(interpreterLanguageName('hu'), 'Magyar');
      expect(interpreterLanguageName('de'), 'Deutsch');
      expect(interpreterLanguageName(null), isEmpty);
      expect(interpreterLanguageName('xx'), 'xx');
    });

    test('the default is the phone language, or English', () {
      expect(defaultSelfLanguage('hu'), 'hu');
      expect(defaultSelfLanguage('HU'), 'hu');
      expect(defaultSelfLanguage('ja'), 'en');
    });
  });
}
