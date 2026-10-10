import 'dart:typed_data';

import 'package:file_picker/file_picker.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../errors/app_exception.dart';

/// A file the person chose, not yet read.
///
/// Carries the size up front so an oversized file is refused before a single
/// byte of it is loaded into memory.
class PickedDocument {
  const PickedDocument({
    required this.name,
    required this.size,
    required this.readBytes,
  });

  final String name;
  final int size;

  /// Reads the whole file. Called only after the size has been checked.
  final Future<Uint8List> Function() readBytes;
}

/// Lets the person choose a file.
///
/// An interface so the document controller depends on no plugin, as the audio
/// code does: tests substitute a fake, and the package can change without
/// touching the controller.
abstract interface class DocumentPicker {
  /// The chosen file, or null when the person backed out.
  Future<PickedDocument?> pick();
}

/// The system file chooser, through the `file_picker` plugin.
class FilePickerDocumentPicker implements DocumentPicker {
  const FilePickerDocumentPicker();

  /// What the server can read: PDF, Word, and pictures.
  static const List<String> extensions = <String>[
    'pdf',
    'docx',
    'png',
    'jpg',
    'jpeg',
    'gif',
    'webp',
  ];

  @override
  Future<PickedDocument?> pick() async {
    final FilePickerResult? result = await FilePicker.platform.pickFiles(
      type: FileType.custom,
      allowedExtensions: extensions,
      // A stream, not bytes: the size is known before anything is read.
      withReadStream: true,
    );
    if (result == null || result.files.isEmpty) {
      return null;
    }

    final PlatformFile file = result.files.single;
    final Stream<List<int>>? stream = file.readStream;
    if (stream == null) {
      throw const AppException("Pulse couldn't open that file.");
    }

    return PickedDocument(
      name: file.name,
      size: file.size,
      readBytes: () async {
        final BytesBuilder builder = BytesBuilder(copy: false);
        await for (final List<int> chunk in stream) {
          builder.add(chunk);
        }
        return builder.takeBytes();
      },
    );
  }
}

/// The picker the app uses. Overridden in tests.
final Provider<DocumentPicker> documentPickerProvider =
    Provider<DocumentPicker>((Ref ref) => const FilePickerDocumentPicker());
