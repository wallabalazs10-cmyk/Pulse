import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/errors/app_exception.dart';
import '../../core/network/providers.dart';
import '../../core/network/pulse_api_client.dart';
import '../memory/memory_controller.dart';
import 'permission_models.dart';

enum PermissionPhase { loading, ready, failed }

class PermissionCenterState {
  const PermissionCenterState({
    this.items = const <PermissionItem>[],
    this.phase = PermissionPhase.loading,
    this.errorMessage,
    this.notice,
  });

  final List<PermissionItem> items;
  final PermissionPhase phase;

  /// A problem. Shown as something that went wrong.
  final String? errorMessage;

  /// An explanation. Shown as information, not as a fault — a capability that
  /// does nothing yet is not an error the user caused.
  final String? notice;

  /// Whether anything is currently granted, so "pause everything" is offered
  /// only when there is something to pause.
  bool get hasActivePermissions =>
      items.any((PermissionItem item) => item.isActive);

  bool get hasPausedPermissions => items
      .any((PermissionItem item) => item.state == PermissionState.paused);

  PermissionCenterState copyWith({
    List<PermissionItem>? items,
    PermissionPhase? phase,
    String? errorMessage,
    String? notice,
    bool clearMessages = false,
  }) =>
      PermissionCenterState(
        items: items ?? this.items,
        phase: phase ?? this.phase,
        errorMessage: clearMessages ? null : errorMessage ?? this.errorMessage,
        notice: clearMessages ? null : notice ?? this.notice,
      );
}

/// Reads and changes what Pulse is allowed to do.
///
/// **The acceptance criterion is a cross-feature one**: revoking a permission
/// must immediately block the related capability. The server enforces that on
/// every request, but a client holding stale screens would still *look* as
/// though the capability worked. So a change to long-term memory reloads the
/// Memory Center, which then receives the server's 403 and shows itself as
/// switched off.
class PermissionCenterController extends StateNotifier<PermissionCenterState> {
  PermissionCenterController(this._client, this._ref)
      : super(const PermissionCenterState());

  final PulseApiClient _client;
  final Ref _ref;

  static const String longTermMemory = 'LONG_TERM_MEMORY';

  Future<void> load() async {
    state = state.copyWith(phase: PermissionPhase.loading, clearMessages: true);
    await _run(() async {
      final List<PermissionItem> items = await _client.listPermissions();
      state = state.copyWith(items: items, phase: PermissionPhase.ready);
    });
  }

  /// Grants, revokes or pauses one capability.
  Future<void> set(String capability, PermissionState next) async {
    await _run(() async {
      final PermissionItem updated =
          await _client.setPermission(capability, next);
      state = state.copyWith(
        items: <PermissionItem>[
          for (final PermissionItem item in state.items)
            if (item.capability == capability) updated else item,
        ],
        clearMessages: true,
      );
      await _propagate(capability);
    });
  }

  Future<void> revoke(String capability) =>
      set(capability, PermissionState.denied);

  /// Emergency stop.
  Future<void> pauseAll() async {
    await _run(() async {
      final int affected = await _client.pauseAllPermissions();
      await load();
      state = state.copyWith(
        notice: affected == 0
            ? 'Nothing was switched on.'
            : 'Paused $affected permission(s). Pulse will not use them until '
                'you resume.',
      );
      await _propagate(longTermMemory);
    });
  }

  /// Lifts a pause.
  ///
  /// The server restores paused permissions to *session* rather than to what
  /// they were before, because it does not record the previous state. The
  /// notice says so — a user who set something to "always" and finds it back
  /// to "this session" deserves to know why rather than assume a bug.
  Future<void> resumeAll() async {
    await _run(() async {
      final int affected = await _client.resumeAllPermissions();
      await load();
      state = state.copyWith(
        notice: affected == 0
            ? 'Nothing was paused.'
            : 'Resumed $affected permission(s) for this session. Set any back '
                'to "always" if you want them to persist.',
      );
      await _propagate(longTermMemory);
    });
  }

  void clearMessages() => state = state.copyWith(clearMessages: true);

  /// Refreshes features that depend on a capability.
  ///
  /// Without this the Permission Center would be correct and every other
  /// screen stale, which is indistinguishable from the revocation not working.
  Future<void> _propagate(String capability) async {
    if (capability == longTermMemory) {
      await _ref.read(memoryCenterControllerProvider.notifier).load();
    }
  }

  Future<void> _run(Future<void> Function() action) async {
    try {
      await action();
    } on CapabilityUnavailableException catch (error) {
      // Information, not a fault. The toggle simply does not move.
      state = state.copyWith(notice: error.message);
    } on AppException catch (error) {
      state = state.copyWith(
        phase: state.items.isEmpty ? PermissionPhase.failed : state.phase,
        errorMessage: error.message,
      );
    } catch (_) {
      state = state.copyWith(
        phase: state.items.isEmpty ? PermissionPhase.failed : state.phase,
        errorMessage: 'Something went wrong. Try again?',
      );
    }
  }
}

final StateNotifierProvider<PermissionCenterController, PermissionCenterState>
    permissionCenterControllerProvider = StateNotifierProvider<
        PermissionCenterController, PermissionCenterState>(
  (Ref ref) => PermissionCenterController(ref.watch(pulseApiClientProvider), ref),
);
