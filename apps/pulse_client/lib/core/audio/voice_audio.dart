import 'dart:typed_data';

/// The audio contract the server states, in one place.
///
/// The backend announces `pcm_16000` / 16 kHz / mono on `audio_started`, and
/// its recogniser accepts the same shape inbound — so the client captures and
/// plays one format rather than converting between two. These constants are
/// what the adapters below are configured from; nothing picks a package
/// default and hopes it matches.
abstract final class VoiceAudioFormat {
  /// Signed 16-bit little-endian PCM, which is what `PCM_S16LE` means on the
  /// wire and what both providers exchange.
  static const int sampleRateHz = 16000;
  static const int channels = 1;
  static const int bitsPerSample = 16;

  /// The server refuses a larger frame than this, in either direction.
  static const int maxFrameBytes = 64 * 1024;
}

/// Captures microphone audio in the server's format.
///
/// An interface rather than the package itself, for two reasons: the voice
/// controller can be tested without a microphone, and the package that
/// actually records is replaceable without touching a line of logic.
abstract interface class MicrophoneCapture {
  /// Ask for microphone permission, returning whether it was granted.
  ///
  /// Separate from [start] on purpose. The controller must be able to find out
  /// the answer *before* anything opens a stream, so a refusal never reaches
  /// the point of having a microphone open to close again.
  Future<bool> ensurePermission();

  /// Begin capture, yielding raw PCM frames.
  ///
  /// Only ever called after [ensurePermission] has returned true.
  Future<Stream<Uint8List>> start();

  /// Stop capture. Safe to call when not recording.
  Future<void> stop();

  Future<void> dispose();
}

/// What happened when one reply was played, in numbers and state names only.
///
/// A diagnostic: it exists so that "the voice cut off" can be told apart from
/// "the voice never played" and "the phone played it quietly" without a cable
/// and a log. It never holds audio or text.
class PlaybackReport {
  const PlaybackReport({
    required this.pcmBytes,
    required this.expected,
    required this.elapsed,
    required this.reached,
    required this.completed,
    required this.states,
  });

  /// How much audio was handed to the player.
  final int pcmBytes;

  /// How long that audio lasts, from its size and format.
  final Duration expected;

  /// How long the player took from start to finish (or to giving up).
  final Duration elapsed;

  /// The furthest position the player reported.
  final Duration reached;

  /// Whether the player said it had finished.
  final bool completed;

  /// The player's states in order, each with the milliseconds since the start.
  final List<String> states;

  /// Finished sooner than the audio lasts, or never finished.
  bool get looksCutShort =>
      !completed || elapsed.inMilliseconds < expected.inMilliseconds * 0.8;

  String _seconds(Duration value) =>
      (value.inMilliseconds / 1000).toStringAsFixed(1);

  String get summary => 'Playback: $pcmBytes bytes, '
      'expected ${_seconds(expected)} s, took ${_seconds(elapsed)} s, '
      'position ${_seconds(reached)} s, '
      '${completed ? 'completed' : 'not completed'}'
      '${looksCutShort ? ' (CUT SHORT)' : ''}, '
      'states ${states.join(' > ')}';
}

/// Plays a synthesised reply.
abstract interface class SpeechPlayer {
  /// The report of the most recent [play], or null before the first one.
  PlaybackReport? get lastReport;

  /// Play one complete reply, returning when it has finished.
  ///
  /// Takes the whole utterance because that is what the server sends: it
  /// synthesises a finished answer and streams the bytes of it. Awaiting
  /// completion is what lets the controller hold the microphone closed until
  /// Pulse has stopped talking, rather than recording its own voice.
  Future<void> play(Uint8List pcm16);

  /// Stop immediately, for an interruption or a disconnect.
  Future<void> stop();

  Future<void> dispose();
}

/// The voice WebSocket, as the controller needs it.
abstract interface class VoiceSocket {
  /// Connect, authenticating with the caller's own access token.
  Future<void> connect({required Uri url, required String accessToken});

  /// Inbound frames: a [String] for a JSON event, [Uint8List] for audio.
  ///
  /// Deliberately untyped beyond that. Deciding what a frame *means* is the
  /// controller's job, and a transport that parsed events would be a second
  /// place where the protocol is defined.
  Stream<Object> get frames;

  void sendAudio(Uint8List frame);

  void sendControl(Map<String, Object?> message);

  Future<void> close();
}

/// Wrap raw PCM in a WAV container.
///
/// The server sends headerless PCM, and every general-purpose player expects a
/// container. This adds the 44 bytes that say what the samples are; it does
/// not transcode, resample or otherwise touch the audio. Without it a player
/// would either refuse the bytes or interpret them as some other format, which
/// is how raw PCM ends up sounding like static.
Uint8List wavFromPcm16(
  Uint8List pcm, {
  int sampleRateHz = VoiceAudioFormat.sampleRateHz,
  int channels = VoiceAudioFormat.channels,
}) {
  const int headerBytes = 44;
  const int bitsPerSample = VoiceAudioFormat.bitsPerSample;
  final int byteRate = sampleRateHz * channels * bitsPerSample ~/ 8;
  final int blockAlign = channels * bitsPerSample ~/ 8;

  final Uint8List out = Uint8List(headerBytes + pcm.length);
  final ByteData view = ByteData.view(out.buffer);

  void ascii(int offset, String tag) {
    for (int i = 0; i < tag.length; i++) {
      out[offset + i] = tag.codeUnitAt(i);
    }
  }

  ascii(0, 'RIFF');
  view.setUint32(4, 36 + pcm.length, Endian.little);
  ascii(8, 'WAVE');
  ascii(12, 'fmt ');
  view.setUint32(16, 16, Endian.little); // PCM subchunk size
  view.setUint16(20, 1, Endian.little); // 1 = uncompressed PCM
  view.setUint16(22, channels, Endian.little);
  view.setUint32(24, sampleRateHz, Endian.little);
  view.setUint32(28, byteRate, Endian.little);
  view.setUint16(32, blockAlign, Endian.little);
  view.setUint16(34, bitsPerSample, Endian.little);
  ascii(36, 'data');
  view.setUint32(40, pcm.length, Endian.little);
  out.setRange(headerBytes, headerBytes + pcm.length, pcm);
  return out;
}

/// [url] with `car_mode=1` added when car mode is [enabled], else unchanged.
///
/// The phone says so once, when the voice session connects; the server reads
/// every spoken turn of that session as one to a car's cabin controls.
Uri carModeUrl(Uri url, {required bool enabled}) => enabled
    ? url.replace(
        queryParameters: <String, String>{
          ...url.queryParameters,
          'car_mode': '1',
        },
      )
    : url;

/// The voice socket's URL, derived from the API base URL.
///
/// One configured host, not two: a separate `voiceBaseUrl` would be a second
/// thing to get wrong in every environment file, and the voice endpoint is
/// served by the same application as every other route.
Uri voiceSocketUrl(String apiBaseUrl) {
  final Uri base = Uri.parse(apiBaseUrl);
  return base.replace(
    scheme: base.scheme == 'https' ? 'wss' : 'ws',
    path: '/v1/voice/session',
  );
}
