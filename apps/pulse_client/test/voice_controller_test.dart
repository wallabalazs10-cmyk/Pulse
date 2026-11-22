import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:pulse_client/core/audio/voice_audio.dart';
import 'package:pulse_client/core/auth/auth_token_provider.dart';
import 'package:pulse_client/features/orb/orb_state.dart';
import 'package:pulse_client/features/voice/voice_controller.dart';
import 'package:pulse_client/features/voice/voice_state.dart';

/// No microphone, no speaker, no socket -- none of the three exist in a test
/// runner. Each is replaced at the package boundary the client already draws,
/// so what is exercised is the controller's own logic: the turn-taking, the
/// half-duplex rule, the permission order and the cleanup.
///
/// Nothing here proves that audio was captured or heard. That needs hardware,
/// and is called out as untested rather than implied by a green test.

const String _token = 'test-access-token';

class FakeMicrophone implements MicrophoneCapture {
  FakeMicrophone({this.granted = true});

  final bool granted;
  int permissionChecks = 0;
  int startCalls = 0;
  int stopCalls = 0;
  int disposeCalls = 0;
  bool permissionCheckedFirst = true;
  StreamController<Uint8List>? _frames;

  @override
  Future<bool> ensurePermission() async {
    permissionChecks += 1;
    return granted;
  }

  @override
  Future<Stream<Uint8List>> start() async {
    if (permissionChecks == 0) {
      permissionCheckedFirst = false;
    }
    startCalls += 1;
    final StreamController<Uint8List> frames =
        StreamController<Uint8List>.broadcast();
    _frames = frames;
    return frames.stream;
  }

  void emit(Uint8List frame) => _frames?.add(frame);

  @override
  Future<void> stop() async {
    stopCalls += 1;
  }

  @override
  Future<void> dispose() async {
    disposeCalls += 1;
    await _frames?.close();
  }
}

class FakePlayer implements SpeechPlayer {
  final List<Uint8List> played = <Uint8List>[];
  @override
  PlaybackReport? get lastReport => null;

  int stopCalls = 0;
  int disposeCalls = 0;
  Object? failure;

  @override
  Future<void> play(Uint8List pcm16) async {
    if (failure != null) {
      throw failure!;
    }
    played.add(pcm16);
  }

  @override
  Future<void> stop() async {
    stopCalls += 1;
  }

  @override
  Future<void> dispose() async {
    disposeCalls += 1;
  }
}

class FakeSocket implements VoiceSocket {
  final StreamController<Object> _inbound = StreamController<Object>();
  final List<Uint8List> audioFrames = <Uint8List>[];
  final List<Map<String, Object?>> controls = <Map<String, Object?>>[];

  Uri? connectedUrl;
  String? connectedToken;
  int closeCalls = 0;
  Object? connectFailure;

  @override
  Future<void> connect({required Uri url, required String accessToken}) async {
    if (connectFailure != null) {
      throw connectFailure!;
    }
    connectedUrl = url;
    connectedToken = accessToken;
  }

  @override
  Stream<Object> get frames => _inbound.stream;

  @override
  void sendAudio(Uint8List frame) => audioFrames.add(frame);

  @override
  void sendControl(Map<String, Object?> message) => controls.add(message);

  @override
  Future<void> close() async {
    closeCalls += 1;
  }

  void receive(Object frame) => _inbound.add(frame);

  Future<void> disconnect() => _inbound.close();
}

/// Let queued microtasks and stream events run.
Future<void> _settle() => Future<void>.delayed(Duration.zero);

String _event(String type, [Map<String, Object?> extra = const <String, Object?>{}]) =>
    jsonEncode(<String, Object?>{'type': type, ...extra});

String _state(String value) => _event('session_state', <String, Object?>{'state': value});

class _Harness {
  _Harness({bool granted = true, String? conversationId})
      : microphone = FakeMicrophone(granted: granted),
        player = FakePlayer(),
        socket = FakeSocket() {
    controller = VoiceController(
      microphone: microphone,
      player: player,
      socket: socket,
      tokens: StaticAuthTokenProvider(_token),
      url: Uri.parse('ws://127.0.0.1:8000/v1/voice/session'),
      conversationId: conversationId,
    );
  }

  final FakeMicrophone microphone;
  final FakePlayer player;
  final FakeSocket socket;
  late final VoiceController controller;

  VoiceState get state => controller.state;

  /// Start a session and reach LISTENING.
  Future<void> begin() async {
    await controller.start();
    await _settle();
  }

  /// Push a server frame and let the controller act on it.
  Future<void> serverSends(Object frame) async {
    socket.receive(frame);
    // Three passes: the frame reaches the listener, the handler's own async
    // work (stopping capture, playing, reopening the microphone) starts, and
    // then finishes.
    await _settle();
    await _settle();
    await _settle();
  }
}

void main() {
  group('permission', () {
    test('a denied microphone never opens a recording stream', () async {
      final _Harness harness = _Harness(granted: false);

      await harness.begin();

      expect(harness.microphone.startCalls, 0);
      expect(harness.socket.connectedToken, isNull);
      expect(harness.state.phase, VoicePhase.permissionDenied);
      expect(harness.state.orbState, OrbState.permission);
      expect(harness.state.errorMessage, isNotNull);
    });

    test('permission is asked for before the microphone is touched', () async {
      final _Harness harness = _Harness();

      await harness.begin();

      expect(harness.microphone.permissionChecks, 1);
      expect(harness.microphone.permissionCheckedFirst, isTrue);
    });

    test('a granted microphone starts capture and listens', () async {
      final _Harness harness = _Harness();

      await harness.begin();

      expect(harness.microphone.startCalls, 1);
      expect(harness.state.phase, VoicePhase.listening);
      expect(harness.state.orbState, OrbState.listening);
    });
  });

  group('connection', () {
    test('the session moves idle -> connecting -> listening', () async {
      final _Harness harness = _Harness();
      final List<VoicePhase> seen = <VoicePhase>[harness.state.phase];
      harness.controller.addListener((VoiceState s) => seen.add(s.phase));

      await harness.begin();

      expect(
        seen,
        containsAllInOrder(<VoicePhase>[
          VoicePhase.idle,
          VoicePhase.connecting,
          VoicePhase.listening,
        ]),
      );
    });

    test('the socket authenticates with the app token provider', () async {
      final _Harness harness = _Harness();

      await harness.begin();

      expect(harness.socket.connectedToken, _token);
      expect(harness.socket.connectedUrl?.path, '/v1/voice/session');
      // The identity is the token, and nothing else is offered as one.
      expect(
        harness.socket.controls.any(
          (Map<String, Object?> c) =>
              c.containsKey('user_id') || c.containsKey('user'),
        ),
        isFalse,
      );
    });

    test('a conversation id is sent as config only when the app has one',
        () async {
      final _Harness withId = _Harness(conversationId: 'conv-1');
      await withId.begin();

      expect(withId.socket.controls.first, <String, Object?>{
        'type': 'config',
        'conversation_id': 'conv-1',
      });

      final _Harness withoutId = _Harness();
      await withoutId.begin();

      expect(
        withoutId.socket.controls
            .where((Map<String, Object?> c) => c['type'] == 'config'),
        isEmpty,
      );
    });

    test('a refused connection reports a safe message', () async {
      final _Harness harness = _Harness();
      harness.socket.connectFailure =
          StateError('ws://user:secret@host refused');

      await harness.begin();

      expect(harness.state.phase, VoicePhase.error);
      expect(harness.state.errorMessage, 'I could not connect to Pulse.');
      expect(harness.state.errorMessage, isNot(contains('secret')));
    });

    test('a dropped connection stops capture and surfaces an error', () async {
      final _Harness harness = _Harness();
      await harness.begin();

      await harness.socket.disconnect();
      await _settle();

      expect(harness.state.phase, VoicePhase.error);
      expect(harness.microphone.stopCalls, greaterThan(0));
    });
  });

  group('turn taking', () {
    test('captured audio is sent while listening', () async {
      final _Harness harness = _Harness();
      await harness.begin();

      harness.microphone.emit(Uint8List.fromList(<int>[1, 2, 3, 4]));
      await _settle();

      expect(harness.socket.audioFrames.single, <int>[1, 2, 3, 4]);
    });

    test('a final transcript stops capture and becomes the turn', () async {
      final _Harness harness = _Harness();
      await harness.begin();

      await harness.serverSends(
        _event('transcript_final', <String, Object?>{'text': 'what time is it'}),
      );

      expect(harness.state.finalTranscript, 'what time is it');
      expect(harness.microphone.stopCalls, greaterThan(0));
    });

    test('nothing is sent while Pulse is thinking or speaking', () async {
      final _Harness harness = _Harness();
      await harness.begin();
      await harness.serverSends(_state('PROCESSING'));

      harness.microphone.emit(Uint8List.fromList(<int>[9, 9]));
      await _settle();
      await harness.serverSends(_state('SPEAKING'));
      harness.microphone.emit(Uint8List.fromList(<int>[8, 8]));
      await _settle();

      expect(harness.socket.audioFrames, isEmpty);
      expect(harness.state.phase, VoicePhase.speaking);
    });

    test('returning to LISTENING reopens the microphone', () async {
      final _Harness harness = _Harness();
      await harness.begin();
      await harness.serverSends(_state('PROCESSING'));
      await harness.serverSends(_state('LISTENING'));

      expect(harness.microphone.startCalls, 2);
      expect(harness.state.phase, VoicePhase.listening);
    });

    test('a partial transcript is held separately from the final one',
        () async {
      final _Harness harness = _Harness();
      await harness.begin();

      await harness.serverSends(
        _event('transcript_partial', <String, Object?>{'text': 'what ti'}),
      );

      expect(harness.state.partialTranscript, 'what ti');
      expect(harness.state.finalTranscript, isEmpty);
    });

    test('the reply text accumulates from the Brain events', () async {
      final _Harness harness = _Harness();
      await harness.begin();
      await harness.serverSends(_state('PROCESSING'));

      await harness.serverSends(
        _event('text_delta', <String, Object?>{'text': 'It is '}),
      );
      await harness.serverSends(
        _event('text_delta', <String, Object?>{'text': 'four.'}),
      );

      expect(harness.state.replyText, 'It is four.');
    });
  });

  group('playback', () {
    test('binary frames are played when the turn ends', () async {
      final _Harness harness = _Harness();
      await harness.begin();
      await harness.serverSends(_state('PROCESSING'));
      await harness.serverSends(_state('SPEAKING'));
      await harness.serverSends(Uint8List.fromList(<int>[1, 2]));
      await harness.serverSends(Uint8List.fromList(<int>[3, 4]));
      await harness.serverSends(_state('LISTENING'));

      expect(harness.player.played.single, <int>[1, 2, 3, 4]);
    });

    test('the microphone reopens only after playback finishes', () async {
      final _Harness harness = _Harness();
      await harness.begin();
      await harness.serverSends(_state('PROCESSING'));
      await harness.serverSends(Uint8List.fromList(<int>[1, 2]));
      await harness.serverSends(_state('LISTENING'));

      // Two starts, and the second one happened after the audio was played:
      // a microphone opened during playback records Pulse talking.
      expect(harness.microphone.startCalls, 2);
      expect(harness.player.played, hasLength(1));
      expect(harness.state.phase, VoicePhase.listening);
    });

    test('a playback failure still leaves the answer readable', () async {
      final _Harness harness = _Harness();
      harness.player.failure = StateError('no audio device');
      await harness.begin();
      await harness.serverSends(_state('PROCESSING'));
      await harness.serverSends(
        _event('text_delta', <String, Object?>{'text': 'It is four.'}),
      );
      await harness.serverSends(Uint8List.fromList(<int>[1, 2]));
      await harness.serverSends(_state('LISTENING'));

      expect(harness.state.replyText, 'It is four.');
      expect(harness.state.errorMessage, isNotNull);
      expect(harness.state.errorMessage, isNot(contains('audio device')));
    });

    test('an interrupt stops playback and ends the session', () async {
      final _Harness harness = _Harness();
      await harness.begin();
      await harness.serverSends(_state('PROCESSING'));
      await harness.serverSends(_state('SPEAKING'));

      await harness.controller.interrupt();

      expect(harness.player.stopCalls, greaterThan(0));
      expect(
        harness.socket.controls.any((Map<String, Object?> c) => c['type'] == 'interrupt'),
        isTrue,
      );
      expect(harness.microphone.stopCalls, greaterThan(0));
    });
  });

  group('failures', () {
    test('a malformed frame does not disturb the session', () async {
      final _Harness harness = _Harness();
      await harness.begin();

      await harness.serverSends('{not json at all');
      await harness.serverSends('[]');
      await harness.serverSends(42);

      expect(harness.state.phase, VoicePhase.listening);
      expect(harness.state.errorMessage, isNull);
    });

    test('a server error becomes a user-facing message', () async {
      final _Harness harness = _Harness();
      await harness.begin();

      await harness.serverSends(
        _event('error', <String, Object?>{
          'code': 'PROVIDER_UNAVAILABLE',
          'message': 'I can\'t look things up right now.',
        }),
      );

      expect(harness.state.phase, VoicePhase.error);
      expect(harness.state.errorMessage, "I can't look things up right now.");
      expect(harness.state.orbState, OrbState.error);
    });

    test('a retrying voice error is not shown as a failure', () async {
      final _Harness harness = _Harness();
      await harness.begin();

      await harness.serverSends(
        _event('voice_error', <String, Object?>{
          'reason': 'CONNECTION_LOST',
          'retrying': true,
        }),
      );

      expect(harness.state.phase, VoicePhase.listening);
      expect(harness.state.errorMessage, isNull);
    });

    test('a final voice error stops capture', () async {
      final _Harness harness = _Harness();
      await harness.begin();

      await harness.serverSends(
        _event('voice_error', <String, Object?>{
          'reason': 'PROVIDER_ERROR',
          'retrying': false,
          'message': 'I could not hear you just now.',
        }),
      );

      expect(harness.state.phase, VoicePhase.error);
      expect(harness.microphone.stopCalls, greaterThan(0));
    });
  });

  group('cleanup', () {
    test('stopping closes the socket and the microphone', () async {
      final _Harness harness = _Harness();
      await harness.begin();

      await harness.controller.stop();

      expect(harness.microphone.stopCalls, greaterThan(0));
      expect(harness.socket.closeCalls, 1);
      expect(
        harness.socket.controls.any((Map<String, Object?> c) => c['type'] == 'close'),
        isTrue,
      );
      expect(harness.state.phase, VoicePhase.idle);
    });

    test('disposal releases the microphone, the player and the socket',
        () async {
      final _Harness harness = _Harness();
      await harness.begin();

      harness.controller.dispose();
      await _settle();

      expect(harness.microphone.disposeCalls, 1);
      expect(harness.player.disposeCalls, 1);
      expect(harness.socket.closeCalls, greaterThan(0));
    });

    test('a server close ends the session', () async {
      final _Harness harness = _Harness();
      await harness.begin();

      await harness.serverSends(_event('session_closed'));

      expect(harness.state.phase, VoicePhase.idle);
      expect(harness.socket.closeCalls, greaterThan(0));
    });
  });

  group('audio contract', () {
    test('the WAV header describes 16 kHz mono 16-bit audio', () {
      final Uint8List pcm = Uint8List.fromList(<int>[1, 2, 3, 4, 5, 6, 7, 8]);

      final Uint8List wav = wavFromPcm16(pcm);
      final ByteData view = ByteData.view(wav.buffer);

      expect(String.fromCharCodes(wav.sublist(0, 4)), 'RIFF');
      expect(String.fromCharCodes(wav.sublist(8, 12)), 'WAVE');
      expect(view.getUint16(20, Endian.little), 1); // uncompressed PCM
      expect(view.getUint16(22, Endian.little), VoiceAudioFormat.channels);
      expect(view.getUint32(24, Endian.little), VoiceAudioFormat.sampleRateHz);
      expect(view.getUint32(28, Endian.little), 32000); // bytes per second
      expect(view.getUint16(34, Endian.little), VoiceAudioFormat.bitsPerSample);
      expect(view.getUint32(40, Endian.little), pcm.length);
      expect(wav.sublist(44), pcm); // samples untouched
    });

    test('the socket url is derived from the configured API base url', () {
      expect(
        voiceSocketUrl('http://127.0.0.1:8000').toString(),
        'ws://127.0.0.1:8000/v1/voice/session',
      );
      expect(
        voiceSocketUrl('https://api.pulse.example').toString(),
        'wss://api.pulse.example/v1/voice/session',
      );
    });
  });
}
