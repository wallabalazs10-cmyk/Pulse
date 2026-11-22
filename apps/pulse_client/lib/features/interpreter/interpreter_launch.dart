import 'package:flutter/foundation.dart' show immutable;

/// A request to open the interpreter, as the Brain made it (M13.3).
///
/// Carried from whichever controller received the `device_action` event to the
/// screen that opens the interpreter. Both languages are optional: the person
/// may name neither, one, or both, and the interpreter screen then keeps its
/// own default or detects the other person's language from what they say.
/// The codes are not trusted here -- the interpreter controller applies only
/// the ones it can interpret.
@immutable
class InterpreterLaunch {
  const InterpreterLaunch({
    this.selfLanguage,
    this.partnerLanguage,
    this.autoStart = true,
  });

  /// The language the phone's owner speaks, when they said so.
  final String? selfLanguage;

  /// The other person's language, when it was named.
  final String? partnerLanguage;

  /// Whether the interpreter begins listening as soon as it is open. True for
  /// a spoken or typed "start the interpreter": the person already asked.
  final bool autoStart;

  @override
  bool operator ==(Object other) =>
      other is InterpreterLaunch &&
      other.selfLanguage == selfLanguage &&
      other.partnerLanguage == partnerLanguage &&
      other.autoStart == autoStart;

  @override
  int get hashCode => Object.hash(selfLanguage, partnerLanguage, autoStart);
}
