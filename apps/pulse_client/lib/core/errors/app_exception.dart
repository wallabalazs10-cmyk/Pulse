/// Base type for errors surfaced to the presentation layer.
///
/// User-facing copy must stay non-technical (UX Bible v0.3 §13). Machine-
/// readable codes arrive with the API error model in a later task.
class AppException implements Exception {
  const AppException(this.message);

  final String message;

  @override
  String toString() => 'AppException: $message';
}

/// The Pulse API could not be reached or returned an unusable response.
class ApiUnavailableException extends AppException {
  const ApiUnavailableException(super.message);
}

/// The server's beta stop switch is on: nothing is wrong with the phone or the
/// account, the test is paused for everyone.
///
/// An [ApiUnavailableException] so every place that already handles an
/// unreachable server handles this too, with a sentence that says what is
/// actually going on instead of "status 503".
class BetaPausedException extends ApiUnavailableException {
  const BetaPausedException()
      : super('Pulse is paused for now. Please try again later.');
}

/// The day's allowance is used up: nothing is wrong, it renews tomorrow.
///
/// An [ApiUnavailableException] for the same reason as [BetaPausedException]:
/// existing handlers show its [message], which says what is going on.
class DailyLimitException extends ApiUnavailableException {
  const DailyLimitException()
      : super("You have reached today's limit. Try again tomorrow.");
}

/// The server is asking the phone to slow down for a moment.
class RateLimitedException extends ApiUnavailableException {
  const RateLimitedException()
      : super('Too many requests. Try again in a moment.');
}

/// A capability the user has not granted, or has paused.
///
/// Distinct from every other failure because the correct UI is different:
/// "long-term memory is switched off" must never render as "you have no
/// memories". Both produce an empty list, and only this type tells them apart.
class PermissionRequiredException extends AppException {
  const PermissionRequiredException(super.message, {required this.capability});

  final String capability;
}

/// The server refused because the capability has no implementation.
///
/// Distinct from a transport failure: the correct UI is an explanation
/// ("Pulse can't do this yet"), not a retry prompt. Without this the user sees
/// "status 409", which tells them nothing.
class CapabilityUnavailableException extends AppException {
  const CapabilityUnavailableException(super.message);
}

/// The server read a file and refused it, with a sentence for the person.
///
/// [message] is already worded in the person's language by the server, so it is
/// shown as it is. [reason] is the machine-readable cause (`TOO_LARGE`,
/// `IMAGE_NO_TEXT`, ...), for code that needs to tell the causes apart.
class DocumentRejectedException extends AppException {
  const DocumentRejectedException(super.message, {required this.reason});

  final String reason;
}

/// Build-time configuration is missing or invalid.
///
/// Carries the offending variable *names* only. Client configuration holds no
/// secrets by design, but the same discipline as the backend applies: an error
/// never echoes a configured value.
class ConfigurationException extends AppException {
  const ConfigurationException(
    super.message, {
    this.variables = const <String>[],
  });

  final List<String> variables;

  @override
  String toString() {
    if (variables.isEmpty) {
      return 'ConfigurationException: $message';
    }
    final String names = variables.join(', ');
    return 'ConfigurationException: $message Variables: $names.';
  }
}
