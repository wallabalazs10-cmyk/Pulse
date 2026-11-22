import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:pulse_client/core/audio/voice_audio.dart';
import 'package:pulse_client/core/auth/auth_token_provider.dart';
import 'package:pulse_client/features/interpreter/interpreter_controller.dart';
import 'package:pulse_client/features/interpreter/interpreter_state.dart';

/// Doubles for the interpreter tests (controller and screen).
///
/// No microphone, no speaker, no socket: each is replaced at the package
/// boundary the client already draws, so what is exercised is the
/// controller's own logic. Nothing built on these proves that audio was
/// captured, translated or heard.

class FakeMicrophone implements MicrophoneCapture {
  FakeMicrophone({this.granted = true});

  final bool granted;
  int startCalls = 0;
  int stopCalls = 0;
  StreamController<Uint8List>? _frames;

  @override
  Future<bool> ensurePermission() async => granted;

  @override
  Future<Stream<Uint8List>> start() async {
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
    await _frames?.close();
  }
}

class FakePlayer implements SpeechPlayer {
  final List<Uint8List> played = <Uint8List>[];
  /// What [lastReport] answers after a play.
  PlaybackReport? report;

  @override
  PlaybackReport? get lastReport => report;


  /// When set, [play] throws it instead of playing.
  Object? playFailure;

  @override
  Future<void> play(Uint8List pcm16) async {
    if (playFailure != null) {
      throw playFailure!;
    }
    played.add(pcm16);
  }

  @override
  Future<void> stop() async {}

  @override
  Future<void> dispose() async {}
}

class FakeSocket implements VoiceSocket {
  // Broadcast: a second session listens to the same fake again, which a
  // single-subscription stream refuses.
  final StreamController<Object> _inbound =
      StreamController<Object>.broadcast();
  final List<Uint8List> audioFrames = <Uint8List>[];
  final List<Map<String, Object?>> controls = <Map<String, Object?>>[];
  Object? connectFailure;
  int closeCalls = 0;

  /// Every address connected to, in order.
  final List<Uri> connectedUrls = <Uri>[];

  @override
  Future<void> connect({required Uri url, required String accessToken}) async {
    connectedUrls.add(url);
    if (connectFailure != null) {
      throw connectFailure!;
    }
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
Future<void> settle() => Future<void>.delayed(Duration.zero);

String eventFrame(
  String type, [
  Map<String, Object?> extra = const <String, Object?>{},
]) =>
    jsonEncode(<String, Object?>{'type': type, ...extra});

String stateFrame(String value) =>
    eventFrame('session_state', <String, Object?>{'state': value});

String interpretationFrame({
  String source = 'hu',
  String target = 'de',
  String original = 'Hol van az állomás?',
  String translation = 'Wo ist der Bahnhof?',
  String? partner = 'de',
}) =>
    eventFrame('interpretation', <String, Object?>{
      'source_language': source,
      'target_language': target,
      'original': original,
      'translation': translation,
      'partner_language': partner,
      'spoken': true,
    });

class InterpreterHarness {
  InterpreterHarness({
    bool granted = true,
    String selfLanguage = 'hu',
    String? partnerLanguage,
    bool readAloud = true,
    Duration saveTimeout = const Duration(seconds: 15),
  })  : microphone = FakeMicrophone(granted: granted),
        player = FakePlayer(),
        socket = FakeSocket() {
    controller = InterpreterController(
      microphone: microphone,
      player: player,
      socket: socket,
      tokens: StaticAuthTokenProvider('test-access-token'),
      url: Uri.parse('ws://127.0.0.1:8000/v1/voice/session'),
      selfLanguage: selfLanguage,
      partnerLanguage: partnerLanguage,
      readAloud: readAloud,
      saveTimeout: saveTimeout,
    );
  }

  final FakeMicrophone microphone;
  final FakePlayer player;
  final FakeSocket socket;
  late final InterpreterController controller;

  InterpreterState get state => controller.state;

  Future<void> begin() async {
    await controller.start();
    await settle();
  }

  Future<void> serverEmits(String type, Map<String, Object?> data) =>
      serverSends(eventFrame(type, data));

  Future<void> serverSends(Object frame) async {
    socket.receive(frame);
    // Three passes: the frame reaches the listener, the handler's own async
    // work starts, and then it finishes.
    await settle();
    await settle();
    await settle();
  }
}
