import 'dart:typed_data';

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/errors/app_exception.dart';
import '../../core/files/export_saver.dart';
import '../../core/network/providers.dart';
import '../../core/network/pulse_api_client.dart';

/// What the settings screen is busy with.
enum SettingsAction {
  exporting,
  deletingConversations,
  deletingMemories,
  deletingAccount,
}

class SettingsState {
  const SettingsState({this.running, this.errorMessage});

  final SettingsAction? running;
  final String? errorMessage;

  bool get isBusy => running != null;
}

/// The person's own data: a copy of it, and a way to make Pulse let go.
///
/// Every call goes through [PulseApiClient]; nothing is cached here, and a
/// deletion is reported only after the server confirmed it. A screen that said
/// "deleted" for something still stored would be worse than no button.
class SettingsController extends StateNotifier<SettingsState> {
  SettingsController(
    this._client,
    this._saver, {
    DateTime Function()? now,
  })  : _now = now ?? DateTime.now,
        super(const SettingsState());

  final PulseApiClient _client;
  final ExportSaver _saver;
  final DateTime Function() _now;

  /// Downloads a copy of everything Pulse holds and offers it for saving.
  ///
  /// Returns the sentence to show, or null when the person backed out of the
  /// save dialog or the call failed (then [SettingsState.errorMessage] says
  /// why).
  Future<String?> exportData() => _run(SettingsAction.exporting, () async {
        final Uint8List bytes = await _client.exportData();
        final bool saved =
            await _saver.save(fileName: _exportFileName(), bytes: bytes);
        return saved ? 'Your data was saved.' : null;
      });

  /// Deletes every conversation.
  Future<String?> deleteConversations() =>
      _run(SettingsAction.deletingConversations, () async {
        final int deleted = await _client.deleteConversations();
        return deleted == 1
            ? 'Deleted 1 conversation.'
            : 'Deleted $deleted conversations.';
      });

  /// Deletes every memory.
  Future<String?> deleteMemories() =>
      _run(SettingsAction.deletingMemories, () async {
        final int deleted = await _client.deleteAllMemories();
        return deleted == 1
            ? 'Deleted 1 memory.'
            : 'Deleted $deleted memories.';
      });

  /// Deletes the account and everything it owns.
  ///
  /// Returns the sentence to show once the server confirmed it, or null on
  /// failure (then [SettingsState.errorMessage] says why). The account is never
  /// reported deleted before the server said so.
  Future<String?> deleteAccount() =>
      _run(SettingsAction.deletingAccount, () async {
        await _client.deleteAccount();
        return 'Your account was deleted.';
      });

  void clearError() {
    if (state.errorMessage != null) {
      state = const SettingsState();
    }
  }

  String _exportFileName() {
    final DateTime day = _now();
    String two(int value) => value.toString().padLeft(2, '0');
    return 'pulse-export-${day.year}-${two(day.month)}-${two(day.day)}.json';
  }

  Future<String?> _run(
    SettingsAction action,
    Future<String?> Function() body,
  ) async {
    if (state.isBusy) {
      return null;
    }
    state = SettingsState(running: action);
    try {
      final String? message = await body();
      state = const SettingsState();
      return message;
    } on AppException catch (error) {
      state = SettingsState(errorMessage: error.message);
      return null;
    } catch (_) {
      state = const SettingsState(
        errorMessage: "That didn't work. Please try again.",
      );
      return null;
    }
  }
}

final AutoDisposeStateNotifierProvider<SettingsController, SettingsState>
    settingsControllerProvider =
    StateNotifierProvider.autoDispose<SettingsController, SettingsState>(
  (Ref ref) => SettingsController(
    ref.watch(pulseApiClientProvider),
    ref.watch(exportSaverProvider),
  ),
);
