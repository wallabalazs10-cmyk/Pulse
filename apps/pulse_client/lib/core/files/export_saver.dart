import 'dart:typed_data';

import 'package:file_picker/file_picker.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

/// Lets the person keep a file the app produced.
///
/// An interface so the settings controller depends on no plugin, as the
/// document picker does: tests substitute a fake, and the package can change
/// without touching the controller.
abstract interface class ExportSaver {
  /// Saves [bytes] where the person chooses. True when it was saved, false
  /// when they backed out.
  Future<bool> save({required String fileName, required Uint8List bytes});
}

/// The system "save as" dialog, through the `file_picker` plugin.
class FilePickerExportSaver implements ExportSaver {
  const FilePickerExportSaver();

  @override
  Future<bool> save({
    required String fileName,
    required Uint8List bytes,
  }) async {
    final String? path = await FilePicker.platform.saveFile(
      dialogTitle: 'Save your Pulse data',
      fileName: fileName,
      bytes: bytes,
      type: FileType.custom,
      allowedExtensions: const <String>['json'],
    );
    return path != null;
  }
}

/// The saver the app uses. Overridden in tests.
final Provider<ExportSaver> exportSaverProvider =
    Provider<ExportSaver>((Ref ref) => const FilePickerExportSaver());
