import 'dart:async';
import 'dart:typed_data';
import 'dart:ui' show PlatformDispatcher;

import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/errors/app_exception.dart';
import '../../core/files/document_picker.dart';
import '../../core/network/providers.dart';
import '../../core/network/pulse_api_client.dart';
import 'document_models.dart';
import 'image_downscale.dart';

/// What the remembered-documents list is showing.
enum DocumentsPhase {
  loading,
  ready,

  /// Long-term memory is switched off.
  ///
  /// Its own phase, not an empty list: "no documents" and "memory is off"
  /// both show zero rows. A file can still be asked about once.
  disabled,

  failed,
}

/// What Pulse is doing with a file right now.
enum DocumentsWork {
  idle,

  /// The file is on its way and being read. There is no honest percentage for
  /// this: the transport reports no progress, and a made-up bar would mislead.
  sending,

  /// The answer is arriving.
  answering,
}

class DocumentsState {
  const DocumentsState({
    this.items = const <DocumentItem>[],
    this.phase = DocumentsPhase.loading,
    this.work = DocumentsWork.idle,
    this.answer = '',
    this.answeredAbout,
    this.errorMessage,
  });

  final List<DocumentItem> items;
  final DocumentsPhase phase;
  final DocumentsWork work;

  /// The answer so far; grows as it streams in.
  final String answer;

  /// Which file the answer is about, by name.
  final String? answeredAbout;
  final String? errorMessage;

  bool get isBusy => work != DocumentsWork.idle;
  bool get hasAnswer => answer.isNotEmpty;

  DocumentsState copyWith({
    List<DocumentItem>? items,
    DocumentsPhase? phase,
    DocumentsWork? work,
    String? answer,
    String? answeredAbout,
    String? errorMessage,
    bool clearError = false,
    bool clearAnswer = false,
  }) =>
      DocumentsState(
        items: items ?? this.items,
        phase: phase ?? this.phase,
        work: work ?? this.work,
        answer: clearAnswer ? '' : answer ?? this.answer,
        // Clearing the answer starts a new one, which may name its file.
        answeredAbout: clearAnswer ? answeredAbout : answeredAbout ?? this.answeredAbout,
        errorMessage: clearError ? null : errorMessage ?? this.errorMessage,
      );
}

/// Picks files, sends them, and keeps the list of remembered documents.
///
/// A file is read once, here, and handed to [PulseApiClient]; nothing about it
/// is kept on the phone. Asking without remembering stores nothing anywhere.
class DocumentsController extends StateNotifier<DocumentsState> {
  DocumentsController(
    this._client,
    this._picker, {
    String Function()? languageCode,
    Duration? pollInterval = const Duration(seconds: 4),
  })  : _languageCode =
            languageCode ?? (() => PlatformDispatcher.instance.locale.languageCode),
        _pollInterval = pollInterval,
        super(const DocumentsState());

  final PulseApiClient _client;
  final DocumentPicker _picker;
  final String Function() _languageCode;
  final Duration? _pollInterval;

  static const int _maxPolls = 15;
  Timer? _poll;
  int _pollsLeft = _maxPolls;

  @override
  void dispose() {
    _poll?.cancel();
    super.dispose();
  }

  /// Loads the remembered documents.
  Future<void> load() async {
    _pollsLeft = _maxPolls;
    state = state.copyWith(phase: DocumentsPhase.loading, clearError: true);
    try {
      final List<DocumentItem> items = await _client.listDocuments();
      if (!mounted) {
        return;
      }
      state = state.copyWith(items: items, phase: DocumentsPhase.ready);
      _schedulePoll();
    } on PermissionRequiredException {
      if (mounted) {
        state = state.copyWith(
          phase: DocumentsPhase.disabled,
          items: const <DocumentItem>[],
        );
      }
    } on AppException catch (error) {
      if (mounted) {
        state = state.copyWith(
          phase: DocumentsPhase.failed,
          errorMessage: error.message,
        );
      }
    } catch (_) {
      if (mounted) {
        state = state.copyWith(
          phase: DocumentsPhase.failed,
          errorMessage: 'Something went wrong. Try again?',
        );
      }
    }
  }

  /// Opens the system file chooser. Null when the person backed out.
  Future<PickedDocument?> pickFile() async {
    try {
      return await _picker.pick();
    } catch (error) {
      _report(error);
      return null;
    }
  }

  /// Answers a question about [file] without keeping it.
  Future<void> askOnce(PickedDocument file, String question) async {
    final String asked = question.trim();
    if (state.isBusy || asked.isEmpty) {
      return;
    }
    state = state.copyWith(
      work: DocumentsWork.sending,
      answeredAbout: file.name,
      clearAnswer: true,
      clearError: true,
    );

    try {
      final Uint8List bytes = await _readChecked(file);
      await _stream(
        _client.askAboutFile(
          bytes: bytes,
          filename: file.name,
          question: asked,
        ),
      );
    } catch (error) {
      _report(error);
    } finally {
      if (mounted) {
        state = state.copyWith(work: DocumentsWork.idle);
      }
    }
  }

  /// Sends [file] to be remembered. True when Pulse accepted it.
  Future<bool> remember(PickedDocument file) async {
    if (state.isBusy) {
      return false;
    }
    state = state.copyWith(work: DocumentsWork.sending, clearError: true);
    bool accepted = false;
    try {
      final Uint8List bytes = await _readChecked(file);
      await _client.rememberDocument(bytes: bytes, filename: file.name);
      accepted = true;
      final List<DocumentItem> items = await _client.listDocuments();
      if (mounted) {
        _pollsLeft = _maxPolls;
        state = state.copyWith(items: items, phase: DocumentsPhase.ready);
        _schedulePoll();
      }
    } catch (error) {
      _report(error);
    } finally {
      if (mounted) {
        state = state.copyWith(work: DocumentsWork.idle);
      }
    }
    return accepted;
  }

  /// Answers a question about a remembered document.
  Future<void> askAbout(DocumentItem item, String question) async {
    final String asked = question.trim();
    if (state.isBusy || asked.isEmpty) {
      return;
    }
    if (!item.searchable) {
      state = state.copyWith(
        errorMessage: 'Pulse is still reading that document. Try again in a '
            'moment.',
      );
      return;
    }
    state = state.copyWith(
      work: DocumentsWork.sending,
      answeredAbout: item.displayTitle,
      clearAnswer: true,
      clearError: true,
    );

    try {
      await _stream(_client.askAboutDocument(item.id, asked));
    } catch (error) {
      _report(error);
    } finally {
      if (mounted) {
        state = state.copyWith(work: DocumentsWork.idle);
      }
    }
  }

  /// Forgets a document.
  ///
  /// Removed from the list on success only, as in the Memory Center: deletion
  /// is where the screen has to be trusted.
  Future<void> delete(DocumentItem item) async {
    try {
      await _client.deleteDocument(item.id);
      if (mounted) {
        state = state.copyWith(
          items: state.items
              .where((DocumentItem other) => other.id != item.id)
              .toList(),
        );
      }
    } catch (error) {
      _report(error);
    }
  }

  void clearAnswer() => state = state.copyWith(clearAnswer: true);

  void clearError() => state = state.copyWith(clearError: true);

  // --- Internals ----------------------------------------------------------

  Future<void> _stream(Stream<String> pieces) async {
    await for (final String piece in pieces) {
      if (!mounted) {
        return;
      }
      state = state.copyWith(
        work: DocumentsWork.answering,
        answer: state.answer + piece,
      );
    }
  }

  /// The file's bytes, after the checks that need no network.
  Future<Uint8List> _readChecked(PickedDocument file) async {
    final String language = _languageCode();
    if (file.size <= 0) {
      throw DocumentRejectedException(
        localRefusal('EMPTY', language),
        reason: 'EMPTY',
      );
    }
    if (file.size > maxDocumentBytes) {
      throw DocumentRejectedException(
        localRefusal('TOO_LARGE', language),
        reason: 'TOO_LARGE',
      );
    }
    if (isImageName(file.name) && file.size > maxImageBytes) {
      // A phone photo is routinely over the limit: shrink it instead of
      // sending the person away. Refused only when it cannot be made to fit.
      final Uint8List? smaller = await downscaleImage(
        await file.readBytes(),
        maxBytes: maxImageBytes,
      );
      if (smaller == null) {
        throw DocumentRejectedException(
          localRefusal('IMAGE_TOO_LARGE', language),
          reason: 'IMAGE_TOO_LARGE',
        );
      }
      return smaller;
    }
    return file.readBytes();
  }

  void _report(Object error) {
    if (!mounted) {
      return;
    }
    if (error is PermissionRequiredException) {
      state = state.copyWith(
        phase: DocumentsPhase.disabled,
        items: const <DocumentItem>[],
        errorMessage: error.message,
      );
      return;
    }
    state = state.copyWith(
      errorMessage: error is AppException
          ? error.message
          : 'Something went wrong. Try again?',
    );
  }

  /// While a document is still being indexed, ask again every few seconds so
  /// "Indexing…" turns into "Ready to ask" without the person doing anything.
  void _schedulePoll() {
    _poll?.cancel();
    final Duration? interval = _pollInterval;
    if (interval == null ||
        _pollsLeft <= 0 ||
        state.items.every((DocumentItem item) => item.searchable)) {
      return;
    }
    _pollsLeft -= 1;
    _poll = Timer(interval, () => unawaited(_refresh()));
  }

  Future<void> _refresh() async {
    try {
      final List<DocumentItem> items = await _client.listDocuments();
      if (!mounted) {
        return;
      }
      state = state.copyWith(items: items, phase: DocumentsPhase.ready);
    } catch (_) {
      // A missed refresh is not worth an error banner; the next one may work.
    }
    if (mounted) {
      _schedulePoll();
    }
  }
}

final StateNotifierProvider<DocumentsController, DocumentsState>
    documentsControllerProvider =
    StateNotifierProvider<DocumentsController, DocumentsState>(
  (Ref ref) => DocumentsController(
    ref.watch(pulseApiClientProvider),
    ref.watch(documentPickerProvider),
  ),
);
