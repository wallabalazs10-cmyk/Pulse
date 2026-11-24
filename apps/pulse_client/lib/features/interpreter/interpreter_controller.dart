import 'dart:async';
import 'dart:convert';
import 'dart:io'
    show HttpException, OSError, SocketException, WebSocketException;
import 'dart:typed_data';
import 'dart:ui' show PlatformDispatcher;

import 'package:flutter/foundation.dart' show debugPrint;
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/audio/audioplayers_speech_player.dart';
import '../../core/audio/record_microphone.dart';
import '../../core/audio/voice_audio.dart';
import '../../core/audio/web_socket_voice_socket.dart';
import '../../core/auth/auth_token_provider.dart';
import '../../core/network/providers.dart';
import '../voice/voice_state.dart';
import 'interpreter_languages.dart';
import 'interpreter_launch.dart';
import 'interpreter_state.dart';

/// Drives one interpreter session (M13).
///
/// The same voice socket as the voice screen, switched into interpreter mode
/// by its first `config` frame. **The server does the interpreting**: it
/// detects who is speaking from the language, translates, and says so with an
/// `interpretation` event. This reacts to those events; it holds no
/// translation logic of its own.
///
/// **Continuous, because the turn loop already is.** After each translation
/// the server returns to `LISTENING`, and the client reopens the microphone
/// once playback has finished -- so two people can simply take turns. Nobody
/// presses anything between sentences.
///
/// **A failed translation costs one sentence, not the session.** The server
/// keeps listening after an `error` event, so this does too. Only a failure
/// of the connection itself, or of the transcriber, ends the session.
class InterpreterController extends StateNotifier<InterpreterState> {
  InterpreterController({
    required MicrophoneCapture microphone,
    required SpeechPlayer player,
    required VoiceSocket socket,
    required AuthTokenProvider tokens,
    required Uri url,
    required String selfLanguage,
    String? partnerLanguage,
    bool readAloud = true,
    Duration saveTimeout = const Duration(seconds: 15),
  })  : _microphone = microphone,
        _player = player,
        _socket = socket,
        _tokens = tokens,
        _url = url,
        _saveTimeout = saveTimeout,
        super(
          InterpreterState(
            selfLanguage: selfLanguage,
            partnerLanguage: partnerLanguage,
            readAloud: readAloud,
          ),
        );

  /// How many translations stay on screen. Older ones scroll away for good:
  /// the list is a working view, not a record.
  static const int maxLines = 100;

  /// Error codes that mean the session itself was refused, as opposed to one
  /// sentence failing. The server closes the socket after these.
  static const Set<String> _fatalCodes = <String>{
    'UNAUTHENTICATED',
    'PERMISSION_DENIED',
    'UNAVAILABLE',
  };

  final MicrophoneCapture _microphone;
  final SpeechPlayer _player;
  final VoiceSocket _socket;
  final AuthTokenProvider _tokens;
  final Uri _url;
  final Duration _saveTimeout;

  StreamSubscription<Object>? _frames;
  StreamSubscription<Uint8List>? _audio;
  final BytesBuilder _reply = BytesBuilder();
  bool _disposed = false;

  /// The server said the last translation is spoken, so audio should follow.
  bool _expectsAudio = false;

  /// Waiting for the server to say whether a save worked.
  Completer<bool>? _saveWaiter;
  Timer? _saveTimer;

  /// Open a session: permission, then socket, then microphone.
  ///
  /// The order is the voice screen's, for the same reason: a refusal must
  /// never leave a socket open to a session the person did not agree to.
  Future<void> start() async {
    if (state.isActive || _disposed) {
      return;
    }

    state = state.copyWith(
      phase: VoicePhase.connecting,
      clearError: true,
      partialTranscript: '',
      heard: '',
      liveTranslation: '',
      lines: const <InterpretedLine>[],
      unsavedCount: 0,
      saving: false,
      clearNotice: true,
    );

    bool granted = false;
    try {
      granted = await _microphone.ensurePermission();
    } catch (_) {
      granted = false;
    }
    if (!granted) {
      state = state.copyWith(
        phase: VoicePhase.permissionDenied,
        errorMessage: 'Pulse needs the microphone to listen.',
      );
      return;
    }

    final String? token = await _tokens.accessToken();
    if (token == null || token.isEmpty) {
      state = state.copyWith(
        phase: VoicePhase.error,
        errorMessage: 'Sign in again to use the interpreter.',
      );
      return;
    }

    try {
      await _socket.connect(url: _connectUrl(), accessToken: token);
    } catch (error) {
      // Generic on purpose: the raw error can carry the URL.
      _logConnectFailure(error);
      state = state.copyWith(
        phase: VoicePhase.error,
        errorMessage: 'I could not connect to Pulse.',
      );
      return;
    }

    _frames = _socket.frames.listen(
      _onFrame,
      onError: (Object _) => _fail('The voice connection dropped.'),
      onDone: _onSocketClosed,
    );

    _socket.sendControl(<String, Object?>{
      'type': 'config',
      'mode': 'interpreter',
      'self_language': state.selfLanguage,
      'partner_language': state.partnerLanguage,
      'speak': state.readAloud,
    });

    state = state.copyWith(phase: VoicePhase.listening);
    await _openMicrophone();
  }

  /// The address to connect to, naming the two languages when both are known.
  ///
  /// The recogniser is told what to expect when it connects, and the `config`
  /// frame below only arrives after that. Without a partner there is nothing
  /// to name: a hint towards one language would push every sentence to it,
  /// including the other person's.
  Uri _connectUrl() {
    final String? partner = state.partnerLanguage;
    if (partner == null || partner.isEmpty || partner == state.selfLanguage) {
      return _url;
    }
    return _url.replace(
      queryParameters: <String, String>{
        ..._url.queryParameters,
        'self_language': state.selfLanguage,
        'partner_language': partner,
      },
    );
  }

  /// Close the session cleanly. What is on screen stays until the next start.
  Future<void> stop() async {
    _finishSave(false);
    await _stopCapture();
    await _quietly(_player.stop);
    _socket.sendControl(<String, Object?>{'type': 'close'});
    await _quietly(_socket.close);
    await _frames?.cancel();
    _frames = null;
    _reply.clear();
    if (!_disposed && state.phase != VoicePhase.error) {
      state = state.copyWith(
        phase: VoicePhase.idle,
        partialTranscript: '',
        liveTranslation: '',
      );
    }
  }

  /// Dismiss an error without ending a usable session.
  void clearError() {
    if (state.phase == VoicePhase.error ||
        state.phase == VoicePhase.permissionDenied) {
      state = state.copyWith(phase: VoicePhase.idle, clearError: true);
    } else if (state.errorMessage != null) {
      state = state.copyWith(clearError: true);
    }
  }

  /// Ask the server to keep the conversation so far.
  ///
  /// The server holds the words, not this screen, so this only works while the
  /// session is open -- which is why leaving asks first. Resolves `true` when
  /// the conversation is safely kept (or there was nothing new to keep) and
  /// `false` when it was not, with the reason on screen.
  Future<bool> save() async {
    if (_disposed || !state.isActive) {
      return false;
    }
    final Completer<bool>? pending = _saveWaiter;
    if (pending != null) {
      return pending.future;
    }
    if (state.unsavedCount == 0) {
      return true;
    }

    final Completer<bool> waiter = Completer<bool>();
    _saveWaiter = waiter;
    _saveTimer = Timer(
      _saveTimeout,
      () => _finishSave(
        false,
        error: 'Saving is taking too long. Try again.',
      ),
    );
    state = state.copyWith(saving: true, clearError: true, clearNotice: true);
    _socket.sendControl(<String, Object?>{'type': 'save'});
    return waiter.future;
  }

  void _finishSave(bool saved, {String? notice, String? error}) {
    _saveTimer?.cancel();
    _saveTimer = null;
    final Completer<bool>? waiter = _saveWaiter;
    _saveWaiter = null;
    if (waiter != null && !waiter.isCompleted) {
      waiter.complete(saved);
    }
    if (_disposed) {
      return;
    }
    state = state.copyWith(saving: false, notice: notice, errorMessage: error);
  }

  void _onSaved(Map<String, Object?> event) {
    final Object? saved = event['saved'];
    final int remaining = state.unsavedCount - (saved is int ? saved : 0);
    state = state.copyWith(unsavedCount: remaining < 0 ? 0 : remaining);
    _finishSave(true, notice: 'Saved to your conversations.');
  }

  // ------------------------------------------------------------------
  // Settings
  // ------------------------------------------------------------------

  /// Turn reading translations aloud on or off, mid-session too.
  void setReadAloud(bool value) {
    if (value == state.readAloud) {
      return;
    }
    state = state.copyWith(readAloud: value);
    if (state.isActive) {
      _socket.sendControl(<String, Object?>{'type': 'config', 'speak': value});
    }
  }

  /// Choose the other person's language, or `null` to detect it from the first
  /// thing they say.
  void setPartnerLanguage(String? code) {
    if (code == state.partnerLanguage || code == state.selfLanguage) {
      return;
    }
    state = code == null
        ? state.copyWith(clearPartner: true)
        : state.copyWith(partnerLanguage: code);
    if (state.isActive) {
      _socket.sendControl(
        <String, Object?>{'type': 'config', 'partner_language': code},
      );
    }
  }

  /// Take the languages a spoken or typed "start the interpreter" named
  /// (M13.3). Only the ones the interpreter can speak are applied, the
  /// owner's first so that a partner equal to it is refused rather than
  /// silently turning the direction around; anything else keeps its default.
  void useLanguagesOf(InterpreterLaunch launch) {
    final String? own = launch.selfLanguage;
    if (isInterpreterLanguage(own)) {
      setSelfLanguage(own!);
    }
    final String? other = launch.partnerLanguage;
    if (isInterpreterLanguage(other)) {
      setPartnerLanguage(other);
    }
  }

  /// Choose the phone owner's language. Only between sessions: it decides
  /// which way every sentence is translated, and changing it under a running
  /// conversation would silently turn the directions around.
  void setSelfLanguage(String code) {
    if (state.isActive || code == state.selfLanguage) {
      return;
    }
    state = state.partnerLanguage == code
        ? state.copyWith(selfLanguage: code, clearPartner: true)
        : state.copyWith(selfLanguage: code);
  }

  // ------------------------------------------------------------------
  // Inbound frames
  // ------------------------------------------------------------------
  void _onFrame(Object frame) {
    if (frame is Uint8List) {
      _reply.add(frame);
      return;
    }
    if (frame is! String) {
      return;
    }

    final Map<String, Object?>? event = _decode(frame);
    if (event == null) {
      return;
    }

    switch (event['type']) {
      case 'session_state':
        _onSessionState(event['state']);
      case 'transcript_partial':
        state = state.copyWith(partialTranscript: _text(event['text']));
      case 'transcript_final':
        // The authoritative text of this sentence, and the moment the
        // microphone must close: the next thing to be heard is the translation.
        state = state.copyWith(
          heard: _text(event['text']),
          partialTranscript: '',
        );
        unawaited(_stopCapture());
      case 'text_delta':
        state = state.copyWith(
          liveTranslation: state.liveTranslation + _text(event['text']),
        );
      case 'interpretation':
        _onInterpretation(event);
      case 'mode_changed':
        _onModeChanged(event);
      case 'interpretation_saved':
        _onSaved(event);
      case 'voice_error':
        _onVoiceError(event);
      case 'error':
        _onError(event);
      case 'session_closed':
        unawaited(stop());
      default:
        // response_started, audio_started, response_completed,
        // speech_started, language_detected: no state of their own to carry.
        break;
    }
  }

  void _onInterpretation(Map<String, Object?> event) {
    _expectsAudio = event['spoken'] == true;
    final Object? source = event['source_language'];
    final Object? partner = event['partner_language'];
    final InterpretedLine line = InterpretedLine(
      original: _text(event['original']),
      translation: _text(event['translation']),
      sourceLanguage: source is String ? source : null,
      targetLanguage: _text(event['target_language']),
      isOwner: source == state.selfLanguage,
    );

    final List<InterpretedLine> lines = <InterpretedLine>[
      ...state.lines,
      line,
    ];
    final List<InterpretedLine> kept = lines.length > maxLines
        ? lines.sublist(lines.length - maxLines)
        : lines;

    state = state.copyWith(
      lines: kept,
      unsavedCount: state.unsavedCount + 1,
      clearNotice: true,
      heard: '',
      liveTranslation: '',
      // The server names the partner the moment the first foreign sentence
      // arrives; showing it is how the person learns what was detected.
      partnerLanguage: partner is String ? partner : null,
    );
  }

  /// The server's confirmation of the settings it is actually using.
  void _onModeChanged(Map<String, Object?> event) {
    if (event['mode'] != 'interpreter') {
      return;
    }
    final Object? partner = event['partner_language'];
    final Object? speak = event['speak'];
    state = partner is String
        ? state.copyWith(
            partnerLanguage: partner,
            readAloud: speak is bool ? speak : null,
          )
        : state.copyWith(
            clearPartner: true,
            readAloud: speak is bool ? speak : null,
          );
  }

  void _onSessionState(Object? value) {
    switch (value) {
      case 'PROCESSING':
        state = state.copyWith(
          phase: VoicePhase.processing,
          liveTranslation: '',
        );
        unawaited(_stopCapture());
      case 'SPEAKING':
        state = state.copyWith(phase: VoicePhase.speaking);
      case 'LISTENING':
        unawaited(_speakThenListen());
      case 'IDLE':
        state = state.copyWith(phase: VoicePhase.idle);
      default:
        break;
    }
  }

  void _onVoiceError(Map<String, Object?> event) {
    if (event['retrying'] == true) {
      return;
    }
    switch (event['reason']) {
      case 'NOTHING_TO_SAVE':
        state = state.copyWith(unsavedCount: 0);
        _finishSave(true, notice: 'Nothing new to save.');
        return;
      case 'SAVE_FAILED':
        _finishSave(
          false,
          error: 'I could not save the conversation. Try again.',
        );
        return;
      case 'NOT_INTERPRETING':
        _finishSave(false, error: 'Saving only works while interpreting.');
        return;
    }
    if (event['reason'] == 'INVALID_CONFIG') {
      // The server kept the settings it had. The session is fine.
      state = state.copyWith(
        errorMessage: 'Pulse could not use those language settings.',
      );
      return;
    }
    _fail(_text(event['message'], fallback: 'I could not hear you.'));
  }

  void _onError(Map<String, Object?> event) {
    final String message =
        _text(event['message'], fallback: 'Something went wrong.');
    if (_fatalCodes.contains(event['code'])) {
      _fail(message);
      return;
    }
    // One sentence failed. The server is about to say LISTENING again, so the
    // session carries on; the person just needs to know that sentence is gone.
    state = state.copyWith(errorMessage: message, liveTranslation: '');
  }

  /// Play whatever arrived, then reopen the microphone.
  Future<void> _speakThenListen() async {
    final Uint8List audio = _reply.takeBytes();
    final bool expectedAudio = _expectsAudio;
    _expectsAudio = false;
    if (audio.isEmpty && expectedAudio) {
      // The translation was meant to be read aloud and nothing came with it.
      // For the log only: the person sees the text, and a line about audio
      // bytes on screen means nothing to them.
      debugPrint('interpreter: the translation is spoken but no audio arrived');
    }
    if (audio.isNotEmpty) {
      state = state.copyWith(phase: VoicePhase.speaking);
      try {
        await _player.play(audio);
        final PlaybackReport? report = _player.lastReport;
        if (report != null && report.looksCutShort) {
          // Numbers and state names only, never audio or text: enough in the
          // log to tell a cut-off reply from one that never played.
          debugPrint('interpreter: ${report.summary}');
        }
      } catch (error) {
        // The kind of failure only, never its message: enough to tell a
        // missing codec from a player that was already released.
        debugPrint('interpreter: playback failed (${error.runtimeType})');
        state = state.copyWith(
          errorMessage:
              'I translated, but I could not play it aloud (${error.runtimeType}).',
        );
      }
    }
    if (_disposed || !state.isActive) {
      return;
    }
    state = state.copyWith(phase: VoicePhase.listening);
    await _openMicrophone();
  }

  void _onSocketClosed() {
    if (_disposed || !state.isActive) {
      return;
    }
    _finishSave(false);
    unawaited(_stopCapture());
    state = state.copyWith(
      phase: VoicePhase.error,
      errorMessage: 'The voice connection closed.',
    );
  }

  // ------------------------------------------------------------------
  // Microphone
  // ------------------------------------------------------------------
  Future<void> _openMicrophone() async {
    if (_audio != null || _disposed) {
      return;
    }
    try {
      final Stream<Uint8List> frames = await _microphone.start();
      _audio = frames.listen(
        _onCapturedFrame,
        onError: (Object _) => _fail('The microphone stopped working.'),
        cancelOnError: true,
      );
    } catch (_) {
      _fail('I could not open the microphone.');
    }
  }

  void _onCapturedFrame(Uint8List frame) {
    if (!state.shouldCapture || frame.isEmpty) {
      return;
    }
    _socket.sendAudio(frame);
  }

  Future<void> _stopCapture() async {
    final StreamSubscription<Uint8List>? audio = _audio;
    _audio = null;
    await audio?.cancel();
    await _quietly(_microphone.stop);
  }

  // ------------------------------------------------------------------
  // Plumbing
  // ------------------------------------------------------------------

  /// Log why a connect failed, redacted: host and port, error type and OS
  /// code, never the path, the query or the token.
  void _logConnectFailure(Object error) {
    final String target = '${_url.host}:${_url.port}';
    if (error is SocketException) {
      final OSError? os = error.osError;
      debugPrint(
        'interpreter: connect to $target failed -- SocketException '
        'os=${os?.errorCode} ${os?.message}',
      );
    } else if (error is WebSocketException) {
      debugPrint(
        'interpreter: connect to $target failed -- WebSocketException: '
        '${error.message}',
      );
    } else if (error is HttpException) {
      debugPrint(
        'interpreter: connect to $target failed -- HttpException: '
        '${error.message}',
      );
    } else {
      debugPrint(
        'interpreter: connect to $target failed -- ${error.runtimeType}',
      );
    }
  }

  void _fail(String message) {
    if (_disposed) {
      return;
    }
    _finishSave(false);
    unawaited(_stopCapture());
    state = state.copyWith(phase: VoicePhase.error, errorMessage: message);
  }

  Map<String, Object?>? _decode(String frame) {
    try {
      final Object? decoded = jsonDecode(frame);
      return decoded is Map<String, Object?> ? decoded : null;
    } on FormatException {
      return null;
    }
  }

  String _text(Object? value, {String fallback = ''}) =>
      value is String ? value : fallback;

  /// Run a teardown step that must not be able to fail the teardown.
  Future<void> _quietly(Future<void> Function() action) async {
    try {
      await action();
    } catch (_) {
      // Intentionally swallowed: cleanup runs on paths already going wrong.
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _finishSave(false);
    unawaited(_frames?.cancel());
    unawaited(_audio?.cancel());
    unawaited(_microphone.dispose());
    unawaited(_player.dispose());
    unawaited(_socket.close());
    super.dispose();
  }
}

/// The live interpreter controller.
///
/// `autoDispose`, like the voice controller: leaving the screen must release
/// the microphone, the player and the socket.
final AutoDisposeStateNotifierProvider<InterpreterController, InterpreterState>
    interpreterControllerProvider = StateNotifierProvider.autoDispose<
        InterpreterController, InterpreterState>(
  (Ref ref) => InterpreterController(
    microphone: RecordMicrophoneCapture(),
    player: AudioPlayersSpeechPlayer(),
    socket: WebSocketVoiceSocket(),
    tokens: ref.watch(authTokenProvider),
    url: voiceSocketUrl(ref.watch(appConfigProvider).apiBaseUrl),
    selfLanguage: defaultSelfLanguage(
      PlatformDispatcher.instance.locale.languageCode,
    ),
  ),
);
