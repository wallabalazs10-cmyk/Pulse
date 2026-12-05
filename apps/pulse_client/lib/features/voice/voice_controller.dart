import 'dart:async';
import 'dart:convert';
import 'dart:io'
    show HttpException, OSError, SocketException, WebSocketException;
import 'dart:typed_data';

import 'package:flutter/foundation.dart' show debugPrint;
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/audio/audioplayers_speech_player.dart';
import '../../core/audio/record_microphone.dart';
import '../../core/audio/voice_audio.dart';
import '../../core/audio/web_socket_voice_socket.dart';
import '../../core/auth/auth_token_provider.dart';
import '../../core/network/car_mode.dart';
import '../../core/network/providers.dart';
import '../../platform/android/device_action_flow.dart';
import '../../platform/android/device_actions.dart';
import '../car/car_cabin.dart';
import '../interpreter/interpreter_launch.dart';
import 'voice_state.dart';

/// Drives one voice session.
///
/// **It owns the turn-taking, not the conversation.** The server decides what
/// was said, what it means, what to answer and what to store; this reacts to
/// the events that decision produces. Nothing here parses intent, holds
/// history, or talks to a provider — the client has one way to reach anything,
/// and it is the Pulse API.
///
/// **Half-duplex, because the server is.** The backend refuses audio while it
/// is answering, and that guard exists to keep the microphone indicator
/// honest. So capture stops on `transcript_final` and resumes when the session
/// returns to `LISTENING` — after local playback has finished, so Pulse does
/// not record its own voice.
///
/// Every package this touches sits behind an interface from
/// `core/audio/voice_audio.dart`, so the whole of this file is testable with
/// no microphone, no speaker and no socket.
class VoiceController extends StateNotifier<VoiceState> {
  VoiceController({
    required MicrophoneCapture microphone,
    required SpeechPlayer player,
    required VoiceSocket socket,
    required AuthTokenProvider tokens,
    required Uri url,
    String? conversationId,
    DeviceActions? deviceActions,
    bool Function(String action, Map<String, String> arguments)? onCarControl,
  })  : _microphone = microphone,
        _player = player,
        _socket = socket,
        _tokens = tokens,
        _url = url,
        _deviceActions = deviceActions,
        _onCarControl = onCarControl,
        super(VoiceState(conversationId: conversationId));

  final MicrophoneCapture _microphone;
  final SpeechPlayer _player;
  final VoiceSocket _socket;
  final AuthTokenProvider _tokens;
  final Uri _url;

  /// Performs what the Brain asks of the phone (M12.2); null where the
  /// platform has nothing to offer.
  final DeviceActions? _deviceActions;

  /// Applies a car's cabin control (car mode); null when there is no cabin to
  /// show, in which case the request is dropped.
  final bool Function(String action, Map<String, String> arguments)?
      _onCarControl;

  StreamSubscription<Object>? _frames;
  StreamSubscription<Uint8List>? _audio;
  final BytesBuilder _reply = BytesBuilder();
  bool _disposed = false;

  /// A calendar read the server asked for that needs no question: held until
  /// the reply that announced it has finished playing, then run. Sending the
  /// phone's findings earlier would have the answer's audio arrive while the
  /// first reply is still being played.
  DeviceActionRequest? _queuedCalendar;

  /// Completes when the reply being played has finished playing.
  Completer<void>? _playbackDone;

  /// Open a session: permission, then socket, then microphone.
  ///
  /// The order is the point. Permission is settled before anything connects,
  /// so a refusal never leaves a socket open to a session the user did not
  /// agree to — and the microphone is never touched at all.
  Future<void> start() async {
    if (state.isActive || _disposed) {
      return;
    }

    state = state.copyWith(
      phase: VoicePhase.connecting,
      clearError: true,
      partialTranscript: '',
      finalTranscript: '',
      replyText: '',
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
        errorMessage: 'Sign in again to use voice.',
      );
      return;
    }

    try {
      await _socket.connect(url: _url, accessToken: token);
    } catch (error) {
      // The user-facing message stays generic on purpose: the raw error can
      // carry the URL, and a URL can carry a credential when a transport falls
      // back to a query parameter. The developer console gets a redacted cause
      // -- error type and OS code only, never the token -- so a failed
      // handshake is diagnosable from `flutter run` without attaching a
      // debugger.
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

    final String? conversationId = state.conversationId;
    if (conversationId != null && conversationId.isNotEmpty) {
      // Only when the app already has one. The server creates and owns the
      // conversation otherwise; the client does not invent an id for it.
      _socket.sendControl(<String, Object?>{
        'type': 'config',
        'conversation_id': conversationId,
      });
    }

    state = state.copyWith(phase: VoicePhase.listening);
    await _openMicrophone();
  }

  /// Stop speaking and end the turn.
  ///
  /// The server's `interrupt` closes the session, so this ends the local one
  /// too rather than pretending a half-ended session is still usable.
  Future<void> interrupt() async {
    if (!state.isActive) {
      return;
    }
    state = state.copyWith(phase: VoicePhase.interrupted);
    await _stopCapture();
    await _quietly(_player.stop);
    _socket.sendControl(<String, Object?>{'type': 'interrupt'});
    await stop();
  }

  /// Close the session cleanly.
  Future<void> stop() async {
    await _stopCapture();
    await _quietly(_player.stop);
    _socket.sendControl(<String, Object?>{'type': 'close'});
    await _quietly(_socket.close);
    await _frames?.cancel();
    _frames = null;
    _reply.clear();
    _queuedCalendar = null;
    if (!_disposed && state.phase != VoicePhase.error) {
      state = state.copyWith(phase: VoicePhase.idle);
    }
  }

  /// The person asked for the interpreter (M13.3).
  ///
  /// This session is closed first, so the microphone, the player and the
  /// socket are free before the interpreter opens its own; two sessions never
  /// hold the microphone at once. The screen then opens the interpreter from
  /// [VoiceState.interpreterLaunch].
  Future<void> _handOverToInterpreter(DeviceActionRequest request) async {
    await stop();
    if (_disposed) {
      return;
    }
    state = state.copyWith(
      interpreterLaunch: InterpreterLaunch(
        selfLanguage: request.selfLanguage,
        partnerLanguage: request.partnerLanguage,
      ),
    );
  }

  /// The screen has taken the interpreter launch; forget it.
  void clearInterpreterLaunch() {
    if (state.interpreterLaunch != null) {
      state = state.copyWith(clearInterpreterLaunch: true);
    }
  }

  /// Dismiss an error without ending a usable session.
  void clearError() {
    if (state.phase == VoicePhase.error ||
        state.phase == VoicePhase.permissionDenied) {
      state = state.copyWith(phase: VoicePhase.idle, clearError: true);
    }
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
      // Neither text nor bytes. Nothing to do with it, and nothing worth
      // failing a session over.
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
        // The authoritative user input for this turn, and the moment the
        // microphone must close: everything after it belongs to Pulse.
        state = state.copyWith(
          finalTranscript: _text(event['text']),
          partialTranscript: '',
        );
        unawaited(_stopCapture());
      case 'text_delta':
        state = state.copyWith(
          replyText: state.replyText + _text(event['text']),
        );
      case 'device_action':
        final DeviceActionRequest? request =
            DeviceActionRequest.fromPayload(event);
        if (request == null) {
          break;
        }
        if (request.kind == DeviceActionKind.readCalendar) {
          if (request.requiresConfirmation) {
            // Asked first: held on the screen until the person answers.
            state = state.copyWith(
              pendingAction: PendingDeviceAction(request: request),
            );
          } else {
            _queuedCalendar = request;
          }
          break;
        }
        if (request.requiresConfirmation) {
          // A question from the Brain: held on the screen until answered.
          state = state.copyWith(
            pendingAction: PendingDeviceAction(request: request),
          );
        } else if (request.kind == DeviceActionKind.openApp) {
          unawaited(_openApp(request.app ?? ''));
        } else if (request.kind == DeviceActionKind.setTimer ||
            request.kind == DeviceActionKind.setAlarm) {
          unawaited(_runClock(request));
        } else if (request.kind == DeviceActionKind.createEvent) {
          unawaited(_runEvent(request));
        } else if (request.kind == DeviceActionKind.carControl) {
          _onCarControl?.call(request.carAction ?? '', request.carArguments);
        } else if (request.kind == DeviceActionKind.startInterpreter) {
          unawaited(_handOverToInterpreter(request));
        }
      case 'voice_error':
        _onVoiceError(event);
      case 'error':
        _fail(_text(event['message'], fallback: 'Something went wrong.'));
      case 'session_closed':
        unawaited(stop());
      default:
        // response_started, audio_started, response_completed,
        // speech_started, language_detected: no state of their own to carry.
        break;
    }
  }

  void _onSessionState(Object? value) {
    switch (value) {
      case 'PROCESSING':
        state = state.copyWith(phase: VoicePhase.processing, replyText: '');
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
      // The session is recovering on its own. Saying so would be alarming and
      // premature; the next state event is the real answer.
      return;
    }
    _fail(_text(event['message'], fallback: 'I could not hear you.'));
  }

  /// Play whatever arrived, then reopen the microphone.
  ///
  /// The server is ready for the next utterance the moment it says
  /// `LISTENING`. The client is not: it is still playing the answer, and a
  /// microphone opened now would record Pulse talking.
  Future<void> _speakThenListen() async {
    final Uint8List audio = _reply.takeBytes();
    final Completer<void> played = Completer<void>();
    _playbackDone = played;
    try {
      if (audio.isNotEmpty) {
        state = state.copyWith(phase: VoicePhase.speaking);
        try {
          await _player.play(audio);
        } catch (error) {
          // The answer is already on screen as text, so a mute reply is a
          // degraded turn rather than a failed one. The kind of failure is
          // named, never its message.
          state = state.copyWith(
            errorMessage:
                'I answered, but I could not play it aloud (${error.runtimeType}).',
          );
        }
      }
    } finally {
      if (!played.isCompleted) {
        played.complete();
      }
    }
    if (_disposed || !state.isActive) {
      return;
    }
    final DeviceActionRequest? calendar = _queuedCalendar;
    _queuedCalendar = null;
    if (calendar != null) {
      // The reply that announced the calendar question has been heard; now the
      // phone reads the calendar and the server answers on this same socket.
      unawaited(_readCalendar(calendar));
    }
    state = state.copyWith(phase: VoicePhase.listening);
    await _openMicrophone();
  }

  void _onSocketClosed() {
    if (_disposed || !state.isActive) {
      return;
    }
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
    // Checked per frame rather than assumed: capture stops asynchronously, so
    // a frame can still be in flight after the server has moved on, and
    // sending it would be refused as audio arriving outside LISTENING.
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

  /// Log why a socket connect failed, redacted, to the developer console only.
  ///
  /// Host and port name the target without the path or query, so no token can
  /// appear here even if a future transport puts one in the URL. The error's
  /// type and OS code are what separate "nothing is listening" (connection
  /// refused or timed out -- the host or the emulator network) from "the server
  /// refused the upgrade" (an auth or permission close) from "cleartext
  /// blocked" (an HttpException) -- three causes that are otherwise one
  /// identical sentence to the user.
  void _logConnectFailure(Object error) {
    final String target = '${_url.host}:${_url.port}';
    if (error is SocketException) {
      final OSError? os = error.osError;
      debugPrint(
        'voice: connect to $target failed -- SocketException '
        'os=${os?.errorCode} ${os?.message}',
      );
    } else if (error is WebSocketException) {
      debugPrint(
        'voice: connect to $target failed -- WebSocketException: '
        '${error.message}',
      );
    } else if (error is HttpException) {
      debugPrint(
        'voice: connect to $target failed -- HttpException: ${error.message}',
      );
    } else {
      debugPrint('voice: connect to $target failed -- ${error.runtimeType}');
    }
  }

  /// The person confirmed the pending call or message (M12.3).
  Future<void> confirmPendingAction({ContactMatch? choice}) async {
    final PendingDeviceAction? pending = state.pendingAction;
    if (pending == null) {
      return;
    }
    final DeviceActionResult result =
        await DeviceActionFlow(_deviceActions).perform(pending.request, choice: choice);
    if (_disposed) {
      return;
    }
    if (result.matches.isNotEmpty) {
      state = state.copyWith(pendingAction: pending.withMatches(result.matches));
      return;
    }
    state = state.copyWith(
      clearPendingAction: true,
      errorMessage: result.done ? null : result.note,
    );
  }

  /// The person said where the pending reminder goes: the calendar, a timer
  /// or an alarm. The phone is asked only now, never before.
  Future<void> placePendingReminder(ReminderDestination destination) async {
    final PendingDeviceAction? pending = state.pendingAction;
    if (pending == null || pending.request.kind != DeviceActionKind.createReminder) {
      return;
    }
    final DeviceActionResult result = await DeviceActionFlow(
      _deviceActions,
    ).placeReminder(pending.request, destination);
    if (_disposed) {
      return;
    }
    state = state.copyWith(
      clearPendingAction: true,
      errorMessage: result.done ? null : result.note,
    );
  }

  /// The person declined the pending call, message or calendar read.
  void cancelPendingAction() {
    final PendingDeviceAction? pending = state.pendingAction;
    if (pending == null) {
      return;
    }
    state = state.copyWith(clearPendingAction: true);
    if (pending.request.kind == DeviceActionKind.readCalendar) {
      // The server is waiting for this question's answer: tell it no, so it
      // says so aloud instead of leaving the person with silence.
      unawaited(_sendCalendarResult(pending.request, 'denied'));
    }
  }

  /// The person allowed the pending calendar read, once. "Always allow" is
  /// offered in the text chat, which can save it; the voice session cannot.
  Future<void> allowPendingCalendar() async {
    final PendingDeviceAction? pending = state.pendingAction;
    if (pending == null || pending.request.kind != DeviceActionKind.readCalendar) {
      return;
    }
    state = state.copyWith(clearPendingAction: true);
    await _readCalendar(pending.request);
  }

  /// Reads the calendar on the phone for the window the server asked about and
  /// sends what it found back over the voice socket.
  Future<void> _readCalendar(DeviceActionRequest request) async {
    final DateTime? first = request.fromDate;
    final DateTime? last = request.toDate;
    if (first == null || last == null) {
      return;
    }
    final DeviceActions? actions = _deviceActions;
    final CalendarLookup lookup = actions == null
        ? const CalendarLookup(CalendarLookupStatus.unavailable)
        : await actions.readCalendar(first, last);
    if (_disposed) {
      return;
    }
    await _sendCalendarResult(
      request,
      switch (lookup.status) {
        CalendarLookupStatus.ok => 'ok',
        CalendarLookupStatus.permissionRequired => 'permission_required',
        CalendarLookupStatus.unavailable => 'unavailable',
      },
      lookup.entries,
    );
  }

  /// The second request of a calendar question, as a control frame: what the
  /// phone found, or that it found nothing. The server answers it as a turn --
  /// text and audio -- and stores neither the entries nor the answer.
  Future<void> _sendCalendarResult(
    DeviceActionRequest request,
    String status, [
    List<CalendarEntry> entries = const <CalendarEntry>[],
  ]) async {
    final String? queryId = request.queryId;
    if (queryId == null) {
      return;
    }
    // Never while the previous reply is still playing: the answer's audio
    // would arrive on top of it.
    await _playbackDone?.future;
    if (_disposed || !state.isActive) {
      return;
    }
    _socket.sendControl(<String, Object?>{
      'type': 'device_result',
      'query_id': queryId,
      'status': status,
      'entries': <Map<String, Object?>>[
        for (final CalendarEntry entry in entries) entry.toJson(),
      ],
    });
  }

  /// Open the app the Brain asked for (M12.2). The spoken reply already says
  /// "Opening X."; only a failure gets a line, and not as an error phase --
  /// the voice session itself is fine.
  Future<void> _openApp(String name) async {
    final String? opened = await _deviceActions?.openApp(name);
    if (opened != null || _disposed) {
      return;
    }
    state = state.copyWith(
      errorMessage: _deviceActions == null
          ? "I can't open apps on this device."
          : 'I could not find an app called "$name" on this phone.',
    );
  }

  /// Sets a timer or an alarm in the phone's clock app; only a failure is
  /// reported, since the spoken reply already said what was being set.
  Future<void> _runClock(DeviceActionRequest request) async {
    final DeviceActions? actions = _deviceActions;
    final bool done = actions != null && await actions.runClock(request);
    if (done || _disposed) {
      return;
    }
    state = state.copyWith(
      errorMessage: actions == null
          ? "I can't use the clock on this device."
          : 'I could not set that in the phone\'s clock app.',
    );
  }

  /// Opens the calendar on the new entry; only a failure is reported, since
  /// the spoken reply already said what was being opened.
  Future<void> _runEvent(DeviceActionRequest request) async {
    final DeviceActions? actions = _deviceActions;
    final bool done = actions != null && await actions.createEvent(request);
    if (done || _disposed) {
      return;
    }
    state = state.copyWith(
      errorMessage: actions == null
          ? "I can't use the calendar on this device."
          : 'I could not open the calendar.',
    );
  }

  void _fail(String message) {
    if (_disposed) {
      return;
    }
    unawaited(_stopCapture());
    state = state.copyWith(phase: VoicePhase.error, errorMessage: message);
  }

  Map<String, Object?>? _decode(String frame) {
    try {
      final Object? decoded = jsonDecode(frame);
      return decoded is Map<String, Object?> ? decoded : null;
    } on FormatException {
      // A frame we cannot read is a frame we ignore. A malformed event is not
      // a reason to end a working session.
      return null;
    }
  }

  String _text(Object? value, {String fallback = ''}) =>
      value is String ? value : fallback;

  /// Run a teardown step that must not be able to fail the teardown.
  ///
  /// Cleanup runs on paths that are already going wrong -- a disconnect, a
  /// disposal, an error -- and a package throwing there would leave the rest
  /// of the resources open and raise an unhandled async error on the way out.
  Future<void> _quietly(Future<void> Function() action) async {
    try {
      await action();
    } catch (_) {
      // Intentionally swallowed: see above.
    }
  }

  @override
  void dispose() {
    _disposed = true;
    unawaited(_frames?.cancel());
    unawaited(_audio?.cancel());
    unawaited(_microphone.dispose());
    unawaited(_player.dispose());
    unawaited(_socket.close());
    super.dispose();
  }
}

/// The live voice controller.
///
/// `autoDispose` so leaving the screen releases the microphone, the player and
/// the socket. A voice session that outlives the screen that opened it is a
/// microphone nobody can see.
final AutoDisposeStateNotifierProvider<VoiceController, VoiceState>
    voiceControllerProvider =
    StateNotifierProvider.autoDispose<VoiceController, VoiceState>(
  (Ref ref) => VoiceController(
    microphone: RecordMicrophoneCapture(),
    player: AudioPlayersSpeechPlayer(),
    socket: WebSocketVoiceSocket(),
    tokens: ref.watch(authTokenProvider),
    url: carModeUrl(
      voiceSocketUrl(ref.watch(appConfigProvider).apiBaseUrl),
      enabled: ref.read(carModeProvider),
    ),
    deviceActions: ref.watch(deviceActionsProvider),
    onCarControl: (String action, Map<String, String> arguments) =>
        ref.read(carCabinProvider.notifier).apply(action, arguments),
  ),
);
