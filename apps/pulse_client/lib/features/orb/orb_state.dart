import 'package:flutter/widgets.dart';

/// The six Orb states from UX Bible v0.4 §17 and Design System v0.1 §3.
///
/// The Orb is the product's only always-present control, so its state is the
/// primary way a user knows what Pulse is doing. Every state must be
/// distinguishable **without** seeing the animation — see [OrbSemantics].
enum OrbState {
  /// Calm breathing. Pulse is present and doing nothing.
  idle,

  /// Subtle pulse. The microphone is open.
  listening,

  /// Rotating light. A response is being produced.
  thinking,

  /// Gentle wave. Pulse is talking.
  speaking,

  /// Warm highlight. Pulse needs permission before it can continue.
  permission,

  /// Minimal indication. Something failed.
  ///
  /// Deliberately its own state rather than a variant of idle: an error that
  /// looks like calm is an error the user never learns about.
  error,
}

/// Whether the Orb should animate continuously in this state.
///
/// `idle` breathes; `permission` and `error` hold still. A state that asks for
/// a decision should not also be moving — motion reads as "working", which is
/// the opposite of "waiting for you".
extension OrbMotion on OrbState {
  bool get isContinuous => switch (this) {
        OrbState.idle => true,
        OrbState.listening => true,
        OrbState.thinking => true,
        OrbState.speaking => true,
        OrbState.permission => false,
        OrbState.error => false,
      };

  /// Whether Pulse is currently busy and a new request should wait.
  bool get isBusy => switch (this) {
        OrbState.thinking => true,
        OrbState.speaking => true,
        OrbState.idle => false,
        OrbState.listening => false,
        OrbState.permission => false,
        OrbState.error => false,
      };
}

/// Screen-reader text for each state.
///
/// Accessibility is not an afterthought here: the Orb communicates entirely
/// through animation, so without these a screen-reader user has no idea whether
/// Pulse is listening, thinking or has failed. UX Bible v0.2 §10 requires voice,
/// text and touch to give an equivalent experience.
///
/// The strings are deliberately plain statements of fact rather than
/// personality. "Pulse is listening" is what a user needs; a flourish is not.
abstract final class OrbSemantics {
  static String label(OrbState state) => switch (state) {
        OrbState.idle => 'Pulse is ready',
        OrbState.listening => 'Pulse is listening',
        OrbState.thinking => 'Pulse is thinking',
        OrbState.speaking => 'Pulse is speaking',
        OrbState.permission => 'Pulse needs your permission to continue',
        OrbState.error => 'Something went wrong',
      };

  /// What tapping the Orb does in this state.
  static String hint(OrbState state) => switch (state) {
        OrbState.idle => 'Double tap to start talking',
        OrbState.listening => 'Double tap to stop listening',
        OrbState.thinking => 'Double tap to cancel',
        OrbState.speaking => 'Double tap to interrupt',
        OrbState.permission => 'Double tap to review the request',
        OrbState.error => 'Double tap to try again',
      };
}

/// Whether the platform asks for reduced motion.
///
/// Read from [MediaQuery] rather than a setting of our own, so a user who has
/// already told their operating system they get motion sick does not have to
/// tell Pulse separately.
bool prefersReducedMotion(BuildContext context) =>
    MediaQuery.maybeOf(context)?.disableAnimations ?? false;
