import 'dart:typed_data';

import 'package:audioplayers/audioplayers.dart';

import 'voice_audio.dart';

/// Playback of a synthesised reply, backed by `audioplayers`.
///
/// The server sends headerless PCM, so the bytes are wrapped in a WAV
/// container and handed to the player in memory -- no temporary file, and no
/// transcoding: the samples that arrive are the samples that play.
///
/// [play] returns when the audio has finished, which is what lets the
/// controller keep the microphone closed until Pulse has stopped talking. The
/// wait is bounded by the audio's own duration plus a margin, because a
/// completion event that never arrives would otherwise strand the session in
/// `speaking` forever.
class AudioPlayersSpeechPlayer implements SpeechPlayer {
  AudioPlayersSpeechPlayer({AudioPlayer? player})
      : _player = player ?? AudioPlayer();

  final AudioPlayer _player;

  @override
  Future<void> play(Uint8List pcm16) async {
    if (pcm16.isEmpty) {
      return;
    }
    await _player.play(BytesSource(wavFromPcm16(pcm16)));
    await _player.onPlayerComplete.first.timeout(
      _expectedDuration(pcm16.length) + const Duration(seconds: 2),
      onTimeout: () {},
    );
  }

  @override
  Future<void> stop() => _player.stop();

  @override
  Future<void> dispose() => _player.dispose();

  /// How long the samples themselves last.
  ///
  /// 16-bit mono at 16 kHz is 32 000 bytes per second, so the arithmetic is
  /// exact rather than a guess.
  Duration _expectedDuration(int bytes) {
    const int bytesPerSecond = VoiceAudioFormat.sampleRateHz *
        VoiceAudioFormat.channels *
        VoiceAudioFormat.bitsPerSample ~/
        8;
    return Duration(milliseconds: (bytes * 1000 / bytesPerSecond).ceil());
  }
}
