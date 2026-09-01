import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/errors/app_exception.dart';
import '../../core/network/providers.dart';
import '../../core/network/pulse_api_client.dart';
import 'memory_models.dart';

/// What the Memory Center is showing.
enum MemoryPhase {
  loading,
  ready,

  /// Long-term memory is switched off.
  ///
  /// Its own phase, not an empty list. "You have no memories" and "memory is
  /// off" produce the same zero rows, and telling a user the first when the
  /// second is true misinforms them about their own data.
  disabled,

  failed,
}

class MemoryCenterState {
  const MemoryCenterState({
    this.items = const <MemoryItem>[],
    this.phase = MemoryPhase.loading,
    this.query = '',
    this.errorMessage,
  });

  final List<MemoryItem> items;
  final MemoryPhase phase;
  final String query;
  final String? errorMessage;

  bool get isSearching => query.trim().isNotEmpty;

  /// True only when memory is on, loaded, and genuinely empty.
  bool get isGenuinelyEmpty =>
      phase == MemoryPhase.ready && items.isEmpty && !isSearching;

  MemoryCenterState copyWith({
    List<MemoryItem>? items,
    MemoryPhase? phase,
    String? query,
    String? errorMessage,
    bool clearError = false,
  }) =>
      MemoryCenterState(
        items: items ?? this.items,
        phase: phase ?? this.phase,
        query: query ?? this.query,
        errorMessage: clearError ? null : errorMessage ?? this.errorMessage,
      );
}

/// Loads and mutates the user's memories.
///
/// Every call goes through [PulseApiClient]. The client holds no memory of its
/// own and does no filtering the server did not do — search ranking in
/// particular is the server's, and re-sorting here would quietly override it.
class MemoryCenterController extends StateNotifier<MemoryCenterState> {
  MemoryCenterController(this._client) : super(const MemoryCenterState());

  final PulseApiClient _client;

  Future<void> load() async {
    state = state.copyWith(phase: MemoryPhase.loading, clearError: true);
    await _run(() async {
      final List<MemoryItem> items = await _client.listMemories();
      state = state.copyWith(items: items, phase: MemoryPhase.ready, query: '');
    });
  }

  Future<void> search(String query) async {
    final String trimmed = query.trim();
    if (trimmed.isEmpty) {
      await load();
      return;
    }

    state = state.copyWith(
      phase: MemoryPhase.loading,
      query: trimmed,
      clearError: true,
    );
    await _run(() async {
      final List<MemoryItem> items = await _client.searchMemories(trimmed);
      state = state.copyWith(items: items, phase: MemoryPhase.ready);
    });
  }

  Future<void> edit(
    String memoryId, {
    String? title,
    String? summary,
    int? importance,
  }) async {
    await _run(() async {
      final MemoryItem updated = await _client.editMemory(
        memoryId,
        title: title,
        summary: summary,
        importance: importance,
      );
      state = state.copyWith(
        items: <MemoryItem>[
          for (final MemoryItem item in state.items)
            if (item.id == memoryId) updated else item,
        ],
      );
    });
  }

  /// Deletes one memory.
  ///
  /// Removed from the list on success only. Removing it optimistically would
  /// show the memory as gone when it may still be there — and deletion is
  /// exactly the operation where a user must be able to trust the screen.
  Future<void> delete(String memoryId) async {
    await _run(() async {
      await _client.deleteMemory(memoryId);
      state = state.copyWith(
        items: state.items
            .where((MemoryItem item) => item.id != memoryId)
            .toList(),
      );
    });
  }

  Future<int> deleteAll() async {
    int deleted = 0;
    await _run(() async {
      deleted = await _client.deleteAllMemories();
      state = state.copyWith(items: const <MemoryItem>[]);
    });
    return deleted;
  }

  void clearError() {
    if (state.phase == MemoryPhase.failed) {
      state = state.copyWith(phase: MemoryPhase.ready, clearError: true);
    } else {
      state = state.copyWith(clearError: true);
    }
  }

  Future<void> _run(Future<void> Function() action) async {
    try {
      await action();
    } on PermissionRequiredException {
      // Not a failure and not emptiness: a switched-off feature.
      state = state.copyWith(
        phase: MemoryPhase.disabled,
        items: const <MemoryItem>[],
        clearError: true,
      );
    } on AppException catch (error) {
      state = state.copyWith(
        phase: MemoryPhase.failed,
        errorMessage: error.message,
      );
    } catch (_) {
      state = state.copyWith(
        phase: MemoryPhase.failed,
        errorMessage: 'Something went wrong. Try again?',
      );
    }
  }
}

final StateNotifierProvider<MemoryCenterController, MemoryCenterState>
    memoryCenterControllerProvider =
    StateNotifierProvider<MemoryCenterController, MemoryCenterState>(
  (Ref ref) => MemoryCenterController(ref.watch(pulseApiClientProvider)),
);

/// Explainability for one memory, fetched on demand.
final FutureProviderFamily<MemoryExplanation, String> memoryExplanationProvider =
    FutureProvider.family<MemoryExplanation, String>(
  (Ref ref, String memoryId) =>
      ref.watch(pulseApiClientProvider).explainMemory(memoryId),
);

/// Edit history for one memory.
final FutureProviderFamily<List<MemoryRevision>, String>
    memoryRevisionsProvider =
    FutureProvider.family<List<MemoryRevision>, String>(
  (Ref ref, String memoryId) =>
      ref.watch(pulseApiClientProvider).memoryRevisions(memoryId),
);
