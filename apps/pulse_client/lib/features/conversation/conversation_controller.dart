import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:uuid/uuid.dart';

import '../../core/errors/app_exception.dart';
import '../../core/network/providers.dart';
import '../../core/network/pulse_api_client.dart';
import '../../platform/android/device_action_flow.dart';
import '../../platform/android/device_actions.dart';
import '../car/car_cabin.dart';
import '../interpreter/interpreter_launch.dart';
import '../permissions/permission_models.dart';
import 'conversation_state.dart';

/// Drives one conversation.
///
/// **The client has one way to reach anything: the Pulse API.** There is no
/// tool registry here, no model call, no provider credential. A UI action turns
/// into an HTTP request and nothing else, so the Tool Gateway's registry,
/// validation, permission and confirmation gates cannot be routed around from
/// the client — there is no second path to route around them *to*.
class ConversationController extends StateNotifier<ConversationState> {
  ConversationController(
    this._client, {
    DeviceActions? deviceActions,
    bool Function(String action, Map<String, String> arguments)? onCarControl,
  })  : _deviceActions = deviceActions,
        _onCarControl = onCarControl,
        super(const ConversationState());

  final PulseApiClient _client;

  /// Performs what the Brain asks of the phone (M12.2). Null where the
  /// platform has nothing to offer; the request is then reported, not hidden.
  final DeviceActions? _deviceActions;

  /// Applies a car's cabin control (car mode); null when there is no cabin to
  /// show, in which case the request is dropped.
  final bool Function(String action, Map<String, String> arguments)?
      _onCarControl;

  /// Random (v4) identities for new user turns. Never derived from the text:
  /// two messages that read the same are still two turns.
  static const Uuid _uuid = Uuid();

  /// Send a message and stream the reply.
  ///
  /// A **new** user turn: it gets exactly one identity here, once, and keeps
  /// it through whatever happens to the request. Re-running the same turn
  /// goes through [retryLastTurn], never through a second `send`.
  Future<void> send(String text) async {
    final String message = text.trim();
    if (message.isEmpty || !state.canSend) {
      return;
    }

    final ConversationTurn userTurn = ConversationTurn(
      role: TurnRole.user,
      text: message,
      turnId: _uuid.v4(),
    );
    state = state.copyWith(
      turns: <ConversationTurn>[...state.turns, userTurn],
      phase: ConversationPhase.sending,
      clearError: true,
      clearPermission: true,
    );

    await _stream(userTurn);
  }

  /// Re-send the last user turn after a failure, under its original identity.
  ///
  /// The smallest explicit retry there is: no scheduler, no backoff, no new
  /// user turn. The turn already on screen is sent again with the `turn_id`
  /// it was given the first time, so the server can recognise it — and never
  /// answer or save it twice. Does nothing unless the last message failed.
  Future<void> retryLastTurn() async {
    if (state.phase != ConversationPhase.failed) {
      return;
    }
    final ConversationTurn? userTurn = _lastUserTurnAwaitingReply();
    if (userTurn == null || userTurn.turnId == null) {
      return;
    }

    state = state.copyWith(
      turns: _withoutPendingReply(),
      phase: ConversationPhase.sending,
      clearError: true,
      clearPermission: true,
    );

    await _stream(userTurn);
  }

  /// Stream the reply to [userTurn], which is already in [state].
  ///
  /// Shared by a first send and a retry, so the identity the server sees is
  /// always the turn's own and the two paths cannot drift.
  Future<void> _stream(ConversationTurn userTurn) async {
    final String message = userTurn.text;
    // Every user turn the controller creates carries an id; a turn without
    // one cannot be sent, because the server could not recognise a retry.
    final String turnId = userTurn.turnId!;

    try {
      final String conversationId =
          state.conversationId ?? await _client.createConversation();
      state = state.copyWith(conversationId: conversationId);

      final StringBuffer reply = StringBuffer();
      bool completed = false;
      DeviceActionRequest? requested;
      List<String> missingPermissions = const <String>[];

      await for (final ConversationEvent event in _client.streamTurn(
        conversationId: conversationId,
        text: message,
        turnId: turnId,
      )) {
        switch (event.type) {
          case ConversationEventType.textDelta:
            reply.write(event.text);
            state = state.copyWith(
              phase: ConversationPhase.streaming,
              turns: _withPendingReply(reply.toString()),
            );
          case ConversationEventType.permissionRequired:
            // Not an error: Pulse is asking, and the Orb says so.
            state = state.copyWith(
              phase: ConversationPhase.awaitingPermission,
              permissionMessage: event.text,
              turns: _withoutPendingReply(),
            );
            return;
          case ConversationEventType.error:
            throw AppException(event.text);
          case ConversationEventType.deviceAction:
            // Acted on once the reply has settled, so "Opening X." or the
            // question is on screen before the phone does anything.
            requested = event.action;
          case ConversationEventType.completed:
            completed = true;
            missingPermissions = event.missingPermissions;
        }
      }

      if (!completed) {
        // The stream ended without a completion event. The reply is partial,
        // and presenting it as finished would be the client telling the same
        // untruth the server refuses to tell.
        throw const AppException('My answer was cut short.');
      }

      state = state.copyWith(
        phase: ConversationPhase.ready,
        turns: _settledReply(reply.toString()),
        // The reply already explains; this is the banner that offers the way
        // to grant it. The person can keep typing: it clears on the next send.
        permissionMessage: missingPermissions.isEmpty
            ? null
            : 'Pulse needs your permission for '
                '${missingPermissions.map(capabilityDisplayName).join(', ')}.',
      );
      if (requested != null) {
        _onDeviceAction(requested);
      }
    } on AppException catch (error) {
      state = state.copyWith(
        phase: ConversationPhase.failed,
        errorMessage: error.message,
        turns: _withoutPendingReply(),
      );
    } catch (_) {
      // Never surface a raw exception: it can carry a URL, a header or an
      // internal path, none of which help the person reading it.
      state = state.copyWith(
        phase: ConversationPhase.failed,
        errorMessage: 'Something went wrong. Try again?',
        turns: _withoutPendingReply(),
      );
    }
  }

  void _onDeviceAction(DeviceActionRequest request) {
    if (request.requiresConfirmation) {
      // The Brain asked a question; the card holds it until the person
      // answers. Nothing reaches the phone before that.
      state = state.copyWith(pendingAction: PendingDeviceAction(request: request));
      return;
    }
    if (request.kind == DeviceActionKind.readCalendar) {
      // Allowed for good: no question, the phone reads and the answer follows.
      unawaited(_readCalendar(request));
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
      // The screen opens it: a controller has no way to navigate, and the
      // launch is state the screen reacts to once.
      state = state.copyWith(
        interpreterLaunch: InterpreterLaunch(
          selfLanguage: request.selfLanguage,
          partnerLanguage: request.partnerLanguage,
        ),
      );
    }
  }

  /// The screen has taken the interpreter launch; forget it.
  void clearInterpreterLaunch() {
    if (state.interpreterLaunch != null) {
      state = state.copyWith(clearInterpreterLaunch: true);
    }
  }

  /// The person confirmed the pending call or message (M12.3), possibly
  /// picking one of several contacts.
  Future<void> confirmPendingAction({ContactMatch? choice}) async {
    final PendingDeviceAction? pending = state.pendingAction;
    if (pending == null) {
      return;
    }
    final DeviceActionResult result =
        await DeviceActionFlow(_deviceActions).perform(pending.request, choice: choice);
    if (!mounted) {
      return;
    }
    if (result.matches.isNotEmpty) {
      state = state.copyWith(pendingAction: pending.withMatches(result.matches));
      return;
    }
    state = state.copyWith(clearPendingAction: true);
    if (result.note != null) {
      _say(result.note!);
    }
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
    if (!mounted) {
      return;
    }
    state = state.copyWith(clearPendingAction: true);
    if (result.note != null) {
      _say(result.note!);
    }
  }

  /// The person declined the pending call or message -- or said no to Pulse
  /// looking at the calendar, which the server is told so it can answer.
  void cancelPendingAction() {
    final PendingDeviceAction? pending = state.pendingAction;
    if (pending == null) {
      return;
    }
    state = state.copyWith(clearPendingAction: true);
    if (pending.request.kind == DeviceActionKind.readCalendar) {
      unawaited(_answerFromCalendar(pending.request, 'denied'));
      return;
    }
    _say('Cancelled.');
  }

  /// The person said yes to Pulse looking at their calendar.
  ///
  /// With [always] the choice is also saved as the CALENDAR permission, so the
  /// next question is answered without asking. Saving can fail without
  /// spoiling this answer: the calendar is read this once either way, and the
  /// person is told the setting did not stick.
  Future<void> allowPendingCalendar({required bool always}) async {
    final PendingDeviceAction? pending = state.pendingAction;
    if (pending == null || pending.request.kind != DeviceActionKind.readCalendar) {
      return;
    }
    state = state.copyWith(clearPendingAction: true);
    if (always) {
      try {
        await _client.setPermission('CALENDAR', PermissionState.always);
      } catch (_) {
        if (mounted) {
          _say('I could not save "Always allow", so I will ask again next time.');
        }
      }
    }
    if (!mounted) {
      return;
    }
    await _readCalendar(pending.request);
  }

  /// Reads the calendar on the phone for the window the server asked about and
  /// hands what it found to the server for the answer.
  Future<void> _readCalendar(DeviceActionRequest request) async {
    final DateTime? first = request.fromDate;
    final DateTime? last = request.toDate;
    if (first == null || last == null) {
      return;
    }
    state = state.copyWith(phase: ConversationPhase.sending, clearError: true);
    final DeviceActions? actions = _deviceActions;
    final CalendarLookup lookup = actions == null
        ? const CalendarLookup(CalendarLookupStatus.unavailable)
        : await actions.readCalendar(first, last);
    if (!mounted) {
      return;
    }
    await _answerFromCalendar(
      request,
      switch (lookup.status) {
        CalendarLookupStatus.ok => 'ok',
        CalendarLookupStatus.permissionRequired => 'permission_required',
        CalendarLookupStatus.unavailable => 'unavailable',
      },
      lookup.entries,
    );
  }

  /// The second request of a calendar question: send what the phone found (or
  /// that it found nothing) and stream the answer.
  ///
  /// The answer is shown here and nowhere else -- the server stores neither
  /// the entries nor this reply -- and a failure is a line of its own, not a
  /// failed turn: the query is spent, so there is no turn to retry.
  Future<void> _answerFromCalendar(
    DeviceActionRequest request,
    String status, [
    List<CalendarEntry> entries = const <CalendarEntry>[],
  ]) async {
    final String? conversationId = state.conversationId;
    final String? queryId = request.queryId;
    if (conversationId == null || queryId == null) {
      state = state.copyWith(phase: ConversationPhase.ready);
      return;
    }
    state = state.copyWith(phase: ConversationPhase.sending, clearError: true);
    try {
      final StringBuffer reply = StringBuffer();
      bool completed = false;
      await for (final ConversationEvent event in _client.streamDeviceResult(
        conversationId: conversationId,
        queryId: queryId,
        status: status,
        entries: entries,
      )) {
        if (!mounted) {
          return;
        }
        switch (event.type) {
          case ConversationEventType.textDelta:
            reply.write(event.text);
            state = state.copyWith(
              phase: ConversationPhase.streaming,
              turns: _withPendingReply(reply.toString()),
            );
          case ConversationEventType.error:
            throw AppException(event.text);
          case ConversationEventType.completed:
            completed = true;
          case ConversationEventType.permissionRequired:
          case ConversationEventType.deviceAction:
            break;
        }
      }
      if (!completed) {
        throw const AppException('My answer was cut short.');
      }
      state = state.copyWith(
        phase: ConversationPhase.ready,
        turns: _settledReply(reply.toString()),
      );
    } on AppException catch (error) {
      if (mounted) {
        state = state.copyWith(
          phase: ConversationPhase.ready,
          turns: _withoutPendingReply(),
        );
        _say(error.message);
      }
    } catch (_) {
      if (mounted) {
        state = state.copyWith(
          phase: ConversationPhase.ready,
          turns: _withoutPendingReply(),
        );
        _say('Something went wrong reading your calendar. Try again?');
      }
    }
  }

  /// Open the app the Brain asked for (M12.2), and say so when it cannot be.
  ///
  /// The reply already says "Opening X."; only the failure needs a line of
  /// its own, appended as a settled assistant turn once the phone has
  /// answered, so the person is never left with a promise that went nowhere.
  Future<void> _openApp(String name) async {
    final String? opened = await _deviceActions?.openApp(name);
    if (opened != null || !mounted) {
      return;
    }
    _say(
      _deviceActions == null
          ? "I can't open apps on this device."
          : 'I could not find an app called "$name" on this phone.',
    );
  }

  /// Sets a timer or an alarm in the phone's clock app. The reply already said
  /// what was being set; only a failure adds a line of its own.
  Future<void> _runClock(DeviceActionRequest request) async {
    final DeviceActions? actions = _deviceActions;
    final bool done = actions != null && await actions.runClock(request);
    if (done || !mounted) {
      return;
    }
    _say(
      actions == null
          ? "I can't use the clock on this device."
          : 'I could not set that in the phone\'s clock app.',
    );
  }

  /// Opens the calendar on the new entry; the person saves it there. Only a
  /// failure is reported, since the spoken reply already said what was opened.
  Future<void> _runEvent(DeviceActionRequest request) async {
    final DeviceActions? actions = _deviceActions;
    final bool done = actions != null && await actions.createEvent(request);
    if (done || !mounted) {
      return;
    }
    _say(
      actions == null
          ? "I can't use the calendar on this device."
          : 'I could not open the calendar.',
    );
  }

  /// A settled line from Pulse about something the phone did or could not do.
  void _say(String text) {
    state = state.copyWith(
      turns: <ConversationTurn>[
        ...state.turns,
        ConversationTurn(role: TurnRole.assistant, text: text),
      ],
    );
  }

  /// Dismiss an error and return to a usable state.
  void clearError() {
    if (state.phase == ConversationPhase.failed) {
      state = state.copyWith(phase: ConversationPhase.ready, clearError: true);
    }
  }

  List<ConversationTurn> _withPendingReply(String text) {
    final List<ConversationTurn> turns = _withoutPendingReply();
    return <ConversationTurn>[
      ...turns,
      ConversationTurn(role: TurnRole.assistant, text: text, pending: true),
    ];
  }

  /// The last user turn, when nothing settled has been said in reply to it.
  ConversationTurn? _lastUserTurnAwaitingReply() {
    final List<ConversationTurn> settled = _withoutPendingReply();
    if (settled.isEmpty || settled.last.role != TurnRole.user) {
      return null;
    }
    return settled.last;
  }

  List<ConversationTurn> _settledReply(String text) {
    final List<ConversationTurn> turns = _withoutPendingReply();
    if (text.trim().isEmpty) {
      return turns;
    }
    return <ConversationTurn>[
      ...turns,
      ConversationTurn(role: TurnRole.assistant, text: text),
    ];
  }

  /// Drop an in-flight reply.
  ///
  /// A partial answer is discarded rather than left on screen looking whole —
  /// the same rule the server applies when it refuses to persist one.
  List<ConversationTurn> _withoutPendingReply() =>
      state.turns.where((ConversationTurn turn) => !turn.pending).toList();
}

final StateNotifierProvider<ConversationController, ConversationState>
    conversationControllerProvider =
    StateNotifierProvider<ConversationController, ConversationState>(
  (Ref ref) => ConversationController(
    ref.watch(pulseApiClientProvider),
    deviceActions: ref.watch(deviceActionsProvider),
    onCarControl: (String action, Map<String, String> arguments) =>
        ref.read(carCabinProvider.notifier).apply(action, arguments),
  ),
);
