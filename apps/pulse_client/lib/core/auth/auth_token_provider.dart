/// Supplies the bearer token for outbound requests.
///
/// **Integration gap found in TASK 27.** Every server route requires
/// `Authorization: Bearer <token>` (dependencies.py), and the client sent only
/// `content-type` — so every authenticated call would have returned 401. Each
/// task was correct in isolation; nobody owned the seam between them.
///
/// This is the seam, kept deliberately small. Pulse uses Supabase Auth, so
/// acquiring and refreshing the token is the Supabase SDK's job (TASK 29
/// wiring); the API client only needs to *ask* for the current one. Building a
/// token store here would duplicate what the SDK already does and create a
/// second place for a session to go stale.
abstract interface class AuthTokenProvider {
  /// The current access token, or null when signed out.
  ///
  /// Asynchronous because a real implementation may refresh an expired token
  /// before returning it — and a synchronous getter would force that refresh to
  /// happen somewhere less appropriate.
  Future<String?> accessToken();
}

/// Used before sign-in is wired.
///
/// Returns null rather than throwing: an unauthenticated client should receive
/// the server's 401 and handle it, not crash before the request is made. The
/// server stays authoritative either way.
final class NoAuthTokenProvider implements AuthTokenProvider {
  const NoAuthTokenProvider();

  @override
  Future<String?> accessToken() async => null;
}

/// Holds a token supplied from outside. Used by tests and by the sign-in flow.
final class StaticAuthTokenProvider implements AuthTokenProvider {
  StaticAuthTokenProvider([this._token]);

  String? _token;

  set token(String? value) => _token = value;

  @override
  Future<String?> accessToken() async => _token;
}
