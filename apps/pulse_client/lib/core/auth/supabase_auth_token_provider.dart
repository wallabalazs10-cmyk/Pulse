import 'package:supabase_flutter/supabase_flutter.dart';

import 'auth_token_provider.dart';

/// Supplies the live Supabase access token.
///
/// This is the piece the post-MVP audit found missing: the header plumbing
/// existed from TASK 27, but `NoAuthTokenProvider` was still wired, so no token
/// was ever produced and every authenticated call would have returned 401.
///
/// **The SDK owns the token; this only asks for it.** Supabase already stores
/// the session and refreshes it, so holding a copy here would create a second
/// place for it to go stale — and a stale copy is worse than none, because it
/// fails intermittently rather than immediately.
final class SupabaseAuthTokenProvider implements AuthTokenProvider {
  const SupabaseAuthTokenProvider(this._client);

  final SupabaseClient _client;

  @override
  Future<String?> accessToken() async {
    final Session? session = _client.auth.currentSession;
    if (session == null) {
      return null;
    }

    // Refresh proactively when the token is close to expiring. Waiting for a
    // 401 and retrying would surface as a random failure mid-conversation,
    // which is the worst way for a user to learn their session lapsed.
    if (session.isExpired) {
      try {
        final AuthResponse refreshed = await _client.auth.refreshSession();
        return refreshed.session?.accessToken;
      } on AuthException {
        // Refresh failed: the session is genuinely over. Returning null lets
        // the server answer 401 and the app route to sign-in, rather than
        // throwing from inside an unrelated request.
        return null;
      }
    }

    return session.accessToken;
  }
}
