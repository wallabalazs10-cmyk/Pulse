import 'dart:typed_data';

import 'package:record/record.dart';

import 'voice_audio.dart';

/// Microphone capture, backed by `record`.
///
/// One of the three files in the client that name a package. It is kept this
/// small deliberately: everything that decides *when* to record lives in the
/// voice controller, which can then be tested without a microphone.
///
/// `startStream` is used rather than `start`, because the server wants frames
/// as they are spoken, not a file when the user stops. The configuration is
/// the server's contract read from [VoiceAudioFormat] rather than the
/// package's defaults -- a convenient default in the wrong format is exactly
/// the mismatch that makes a transcriber return nothing and look broken.
class RecordMicrophoneCapture implements MicrophoneCapture {
  RecordMicrophoneCapture({AudioRecorder? recorder})
      : _recorder = recorder ?? AudioRecorder();

  final AudioRecorder _recorder;

  /// Asks the platform for the microphone, prompting the user if needed.
  ///
  /// `record` owns this because it owns the plugin registration; adding a
  /// second permission package to ask the same question would give two
  /// answers to reconcile.
  @override
  Future<bool> ensurePermission() => _recorder.hasPermission();

  @override
  Future<Stream<Uint8List>> start() => _recorder.startStream(
        const RecordConfig(
          encoder: AudioEncoder.pcm16bits,
          sampleRate: VoiceAudioFormat.sampleRateHz,
          numChannels: VoiceAudioFormat.channels,
        ),
      );

  @override
  Future<void> stop() async {
    if (await _recorder.isRecording()) {
      await _recorder.stop();
    }
  }

  @override
  Future<void> dispose() => _recorder.dispose();
}
