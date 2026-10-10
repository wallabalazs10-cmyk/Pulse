import 'package:flutter/foundation.dart';

import '../voice/voice_state.dart';

/// One finished translation.
@immutable
class InterpretedLine {
  const InterpretedLine({
    required this.original,
    required this.translation,
    required this.targetLanguage,
    required this.isOwner,
    this.sourceLanguage,
  });

  /// What was said, as the transcriber settled on it.
  final String original;

  /// What it was translated into.
  final String translation;

  /// The language that was detected, when the server could tell.
  final String? sourceLanguage;

  final String targetLanguage;

  /// Whether the phone's owner said it, as opposed to the other person.
  final bool isOwner;
}

/// What the interpreter screen shows.
///
/// Held in memory only. Nothing here is written anywhere: a conversation
/// between two people is not something Pulse keeps unless the person asks
/// (M13.2).
@immutable
class InterpreterState {
  const InterpreterState({
    required this.selfLanguage,
    this.phase = VoicePhase.idle,
    this.partnerLanguage,
    this.readAloud = true,
    this.partialTranscript = '',
    this.heard = '',
    this.liveTranslation = '',
    this.lines = const <InterpretedLine>[],
    this.errorMessage,
  });

  final VoicePhase phase;

  /// The phone owner's language.
  final String selfLanguage;

  /// The other person's language; `null` until chosen or detected.
  final String? partnerLanguage;

  /// Whether translations are spoken as well as shown.
  final bool readAloud;

  /// Live feedback while someone speaks. Revisable, and shown as such.
  final String partialTranscript;

  /// The current utterance as the server settled on it.
  final String heard;

  /// The translation as it streams in, before it is final.
  final String liveTranslation;

  final List<InterpretedLine> lines;

  /// User-safe. Never a provider message, a URL or a stack trace.
  final String? errorMessage;

  /// Whether a session is live in any form.
  bool get isActive => switch (phase) {
        VoicePhase.connecting => true,
        VoicePhase.listening => true,
        VoicePhase.processing => true,
        VoicePhase.speaking => true,
        VoicePhase.interrupted => true,
        VoicePhase.idle => false,
        VoicePhase.permissionDenied => false,
        VoicePhase.error => false,
      };

  /// Whether the microphone should be open right now: the same half-duplex
  /// rule as the voice screen, because the server is the same.
  bool get shouldCapture => phase == VoicePhase.listening;

  InterpreterState copyWith({
    VoicePhase? phase,
    String? selfLanguage,
    String? partnerLanguage,
    bool? readAloud,
    String? partialTranscript,
    String? heard,
    String? liveTranslation,
    List<InterpretedLine>? lines,
    String? errorMessage,
    bool clearPartner = false,
    bool clearError = false,
  }) =>
      InterpreterState(
        phase: phase ?? this.phase,
        selfLanguage: selfLanguage ?? this.selfLanguage,
        partnerLanguage:
            clearPartner ? null : partnerLanguage ?? this.partnerLanguage,
        readAloud: readAloud ?? this.readAloud,
        partialTranscript: partialTranscript ?? this.partialTranscript,
        heard: heard ?? this.heard,
        liveTranslation: liveTranslation ?? this.liveTranslation,
        lines: lines ?? this.lines,
        errorMessage: clearError ? null : errorMessage ?? this.errorMessage,
      );
}
