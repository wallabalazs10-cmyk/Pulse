import 'package:flutter/foundation.dart';

/// The largest file the server reads. Mirrors the backend limit; the server
/// stays the authority, this only spares an upload that is certain to fail.
const int maxDocumentBytes = 10 * 1024 * 1024;

/// The largest picture the server reads.
const int maxImageBytes = 3 * 1024 * 1024;

const List<String> _imageExtensions = <String>[
  '.png',
  '.jpg',
  '.jpeg',
  '.gif',
  '.webp',
];

/// Whether [fileName] names a picture, by its extension.
bool isImageName(String fileName) {
  final String lower = fileName.toLowerCase();
  return _imageExtensions.any(lower.endsWith);
}

/// The refusal for a file the client will not send, in the phone's language.
///
/// The server words the same refusals in the person's language; these mirror
/// its sentences so the two paths read alike. Hungarian and English only,
/// English for anything else.
String localRefusal(String reason, String languageCode) {
  final bool hungarian = languageCode.toLowerCase().startsWith('hu');
  switch (reason) {
    case 'EMPTY':
      return hungarian ? 'Ez a fájl üres.' : 'That file is empty.';
    case 'IMAGE_TOO_LARGE':
      return hungarian
          ? 'Ez a kép nagyobb 3 MB-nál. Küldj egy kisebbet.'
          : 'That picture is larger than 3 MB. Send a smaller one.';
    default:
      return hungarian
          ? 'Ez a fájl nagyobb 10 MB-nál.'
          : 'That file is larger than 10 MB.';
  }
}

/// A document Pulse remembers, as the client sees it.
///
/// Mirrors the server's `DocumentResponse`. Only a summary: the text of the
/// document never travels to the phone.
@immutable
class DocumentItem {
  const DocumentItem({
    required this.id,
    required this.title,
    required this.chunks,
    required this.indexedChunks,
    required this.searchable,
    required this.createdAt,
  });

  final String id;
  final String title;
  final int chunks;
  final int indexedChunks;

  /// Whether Pulse can answer questions about it yet. A document is read in
  /// pieces and the pieces are indexed just after it is remembered.
  final bool searchable;
  final DateTime? createdAt;

  String get displayTitle => title.trim().isEmpty ? '(untitled)' : title.trim();

  /// What the list says about it, in words.
  String get statusLabel =>
      searchable ? 'Ready to ask' : 'Indexing ($indexedChunks of $chunks)…';

  static DocumentItem fromJson(Map<String, dynamic> json) => DocumentItem(
        id: json['document_id'] as String,
        title: json['title'] as String? ?? '',
        chunks: (json['chunks'] as num?)?.toInt() ?? 0,
        indexedChunks: (json['indexed_chunks'] as num?)?.toInt() ?? 0,
        searchable: json['searchable'] as bool? ?? false,
        createdAt: DateTime.tryParse(json['created_at'] as String? ?? ''),
      );
}
