import 'package:flutter/foundation.dart';

/// The four permission states the server stores.
enum PermissionState { denied, session, always, paused }

/// One capability and what the user has decided about it.
///
/// Mirrors the server's `PermissionResponse`. Every field here exists because
/// the Permission Center has to answer a question with it — `purpose` answers
/// "what does this let Pulse do?", `available` answers "does this do anything
/// yet?", and `state` answers "what did I choose?".
@immutable
class PermissionItem {
  const PermissionItem({
    required this.capability,
    required this.state,
    required this.purpose,
    required this.available,
    this.grantedAt,
  });

  final String capability;
  final PermissionState state;

  /// What Pulse does with this, in the user's terms.
  ///
  /// Comes from the server rather than being written here. Product
  /// Specification v0.1 §6 requires each permission to explain itself, and one
  /// wording in one place is the only way that stays true.
  final String purpose;

  /// Whether the capability has an implementation in this version.
  ///
  /// `false` for the Vision capabilities. Shown rather than hidden: a
  /// Permission Center that quietly omits things is less honest than one that
  /// says plainly that a toggle does nothing yet.
  final bool available;

  final DateTime? grantedAt;

  /// Whether Pulse may currently use this.
  ///
  /// Mirrors the server's rule exactly: only SESSION and ALWAYS permit, and an
  /// unavailable capability never does regardless of stored state.
  bool get isActive =>
      available &&
      (state == PermissionState.session || state == PermissionState.always);

  /// Human label for the current state.
  String get stateLabel {
    if (!available) {
      return 'Not available yet';
    }
    return switch (state) {
      PermissionState.denied => 'Off',
      PermissionState.session => 'On for this session',
      PermissionState.always => 'On',
      PermissionState.paused => 'Paused',
    };
  }

  /// Title-cased capability name for display.
  String get displayName => capabilityDisplayName(capability);

  static PermissionState _state(String? raw) => switch (raw) {
        'SESSION' => PermissionState.session,
        'ALWAYS' => PermissionState.always,
        'PAUSED' => PermissionState.paused,
        _ => PermissionState.denied,
      };

  static String stateToWire(PermissionState state) => switch (state) {
        PermissionState.denied => 'DENIED',
        PermissionState.session => 'SESSION',
        PermissionState.always => 'ALWAYS',
        PermissionState.paused => 'PAUSED',
      };

  static PermissionItem fromJson(Map<String, dynamic> json) => PermissionItem(
        capability: json['capability'] as String,
        state: _state(json['state'] as String?),
        purpose: json['purpose'] as String? ?? '',
        available: json['available'] as bool? ?? true,
        grantedAt: json['granted_at'] == null
            ? null
            : DateTime.parse(json['granted_at'] as String),
      );
}

/// A capability's wire name, title-cased for a person: `LONG_TERM_MEMORY`
/// reads "Long Term Memory".
String capabilityDisplayName(String capability) => capability
    .split('_')
    .map(
      (String word) =>
          word.isEmpty ? word : word[0] + word.substring(1).toLowerCase(),
    )
    .join(' ');
