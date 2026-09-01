import 'package:flutter/foundation.dart';

/// A stored memory, as the client sees it.
///
/// Mirrors the server's `MemoryResponse`. The embedding vector is absent by
/// design — the server never sends it, and 1536 floats would mean nothing to a
/// user.
@immutable
class MemoryItem {
  const MemoryItem({
    required this.id,
    required this.category,
    required this.title,
    required this.summary,
    required this.sourceType,
    required this.tags,
    required this.importance,
    required this.createdAt,
    required this.updatedAt,
    required this.revision,
    required this.isIndexed,
  });

  final String id;
  final String category;
  final String? title;
  final String? summary;
  final String sourceType;
  final List<String> tags;
  final int importance;
  final DateTime createdAt;
  final DateTime updatedAt;
  final int revision;

  /// Whether an embedding exists for this memory.
  ///
  /// Named after what it actually reports. It says a vector has been stored —
  /// **not** that a search index is available or that a query would find this
  /// memory. [searchabilityLabel] words it that way deliberately.
  final bool isIndexed;

  /// What the user is told about semantic search.
  ///
  /// Avoids claiming more than the flag knows. "Not yet searchable by meaning"
  /// is true of a memory with no embedding; "not indexed" would imply
  /// knowledge about the index that the client does not have.
  String get searchabilityLabel =>
      isIndexed ? 'Searchable by meaning' : 'Not yet searchable by meaning';

  /// Whether the user asked for this, or Pulse proposed it.
  bool get wasProposedByPulse => sourceType != 'EXPLICIT';

  String get displayTitle => (title == null || title!.trim().isEmpty)
      ? '(untitled memory)'
      : title!.trim();

  static MemoryItem fromJson(Map<String, dynamic> json) => MemoryItem(
        id: json['id'] as String,
        category: json['category'] as String? ?? 'OTHER',
        title: json['title'] as String?,
        summary: json['summary'] as String?,
        sourceType: json['source_type'] as String? ?? 'EXPLICIT',
        tags: <String>[
          ...?(json['tags'] as List<dynamic>?)?.map((Object? t) => '$t'),
        ],
        importance: json['importance'] as int? ?? 50,
        createdAt: DateTime.parse(json['created_at'] as String),
        updatedAt: DateTime.parse(json['updated_at'] as String),
        revision: json['revision'] as int? ?? 1,
        isIndexed: json['is_indexed'] as bool? ?? false,
      );
}

/// Why Pulse holds a memory (Smart Memory v0.3 §16).
@immutable
class MemoryExplanation {
  const MemoryExplanation({
    required this.sourceType,
    required this.reason,
    required this.revisionCount,
    required this.confirmationState,
    required this.isIndexed,
    this.lastChangedAt,
    this.lastChangedBy,
  });

  final String sourceType;
  final String reason;
  final int revisionCount;
  final String confirmationState;
  final bool isIndexed;
  final DateTime? lastChangedAt;
  final String? lastChangedBy;

  static MemoryExplanation fromJson(Map<String, dynamic> json) =>
      MemoryExplanation(
        sourceType: json['source_type'] as String? ?? 'EXPLICIT',
        reason: json['reason'] as String? ?? '',
        revisionCount: json['revision_count'] as int? ?? 0,
        confirmationState: json['confirmation_state'] as String? ?? 'UNCONFIRMED',
        isIndexed: json['is_indexed'] as bool? ?? false,
        lastChangedAt: json['last_changed_at'] == null
            ? null
            : DateTime.parse(json['last_changed_at'] as String),
        lastChangedBy: json['last_changed_by'] as String?,
      );
}

/// One recorded edit.
@immutable
class MemoryRevision {
  const MemoryRevision({
    required this.revision,
    required this.changedAt,
    required this.changedBy,
    required this.title,
  });

  final int revision;
  final DateTime changedAt;
  final String changedBy;
  final String? title;

  static MemoryRevision fromJson(Map<String, dynamic> json) {
    final Object? payload = json['payload'];
    return MemoryRevision(
      revision: json['revision'] as int? ?? 0,
      changedAt: DateTime.parse(json['changed_at'] as String),
      changedBy: json['changed_by'] as String? ?? 'USER',
      title: payload is Map<String, dynamic> ? payload['title'] as String? : null,
    );
  }
}
