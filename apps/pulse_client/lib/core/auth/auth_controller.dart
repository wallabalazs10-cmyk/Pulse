import 'dart:async';

import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:supabase_flutter/supabase_flutter.dart';

import '../network/providers.dart';
import '../network/pulse_api_client.dart';
import 'auth_redirect.dart';

/// Where the user is in the sign-in flow.
enum AuthPhase {
  unknown,
  signedOut,
  signingIn,
  signedIn,

  /// The person followed the password-reset link: signed in by the link, but
  /// here to choose a new password, so the app waits behind that screen.
  recovering,
  failed,
}

class AuthState {
  const AuthState({
    this.phase = AuthPhase.unknown,
    this.errorMessage,
    this.userId,
  });

  final AuthPhase phase;

  /// Safe to show. Never a provider exception or a token fragment.
  final String? errorMessage;

  final String? userId;

  bool get isSignedIn => phase == AuthPhase.signedIn;
  bool get isBusy => phase == AuthPhase.signingIn;

  AuthState copyWith({
    AuthPhase? phase,
    String? errorMessage,
    String? userId,
    bool clearError = false,
  }) =>
      AuthState(
        phase: phase ?? this.phase,
        errorMessage: clearError ? null : errorMessage ?? this.errorMessage,
        userId: userId ?? this.userId,
      );
}

/// Sign-in, session establishment and sign-out.
///
/// Two steps, and both are required:
///
/// 1. **Supabase authenticates** and issues the token the server verifies.
/// 2. **`POST /v1/auth/session` registers the device** and ensures the profile
///    row exists. Skipping it leaves a user who can authenticate but has no
///    profile, so every RLS-scoped write fails on a foreign key — authenticated
///    and unusable, which is a harder failure to diagnose than being signed out.
class AuthController extends StateNotifier<AuthState> {
  AuthController(this._auth, this._client) : super(const AuthState()) {
    _restore();
    // The confirmation link signs the person in from outside this controller
    // (Supabase exchanges the link's code for a session), so the controller
    // listens instead of waiting to be asked.
    _events = _auth.onAuthStateChange.listen(
      (data) => unawaited(handleAuthEvent(data.event, data.session)),
    );
  }

  final GoTrueClient _auth;
  final PulseApiClient _client;
  StreamSubscription<Object?>? _events;

  @override
  void dispose() {
    unawaited(_events?.cancel());
    super.dispose();
  }

  /// Reacts to a session that appeared without [signIn] or [signUp] asking for
  /// it, i.e. the person tapped the confirmation link in their e-mail.
  ///
  /// Ignored while a sign-in of our own is running (it finishes its own steps)
  /// and once the person is already signed in, so a token refresh or a repeat
  /// event never registers the device twice.
  Future<void> handleAuthEvent(AuthChangeEvent event, Session? session) async {
    if (event == AuthChangeEvent.passwordRecovery && session != null) {
      // Wins over whatever the link's own sign-in event started: the person is
      // here to choose a password, not to land in the app.
      state = AuthState(phase: AuthPhase.recovering, userId: session.user.id);
      return;
    }
    if (event != AuthChangeEvent.signedIn || session == null) {
      return;
    }
    if (state.phase == AuthPhase.signingIn ||
        state.phase == AuthPhase.signedIn ||
        state.phase == AuthPhase.recovering) {
      return;
    }
    state = state.copyWith(phase: AuthPhase.signingIn, clearError: true);
    await _establishSession(session.user.id);
  }

  void _restore() {
    final Session? session = _auth.currentSession;
    state = session == null
        ? const AuthState(phase: AuthPhase.signedOut)
        : AuthState(phase: AuthPhase.signedIn, userId: session.user.id);
  }

  Future<void> signIn({required String email, required String password}) async {
    state = state.copyWith(phase: AuthPhase.signingIn, clearError: true);
    try {
      final AuthResponse response = await _auth.signInWithPassword(
        email: email.trim(),
        password: password,
      );
      if (response.session == null) {
        state = state.copyWith(
          phase: AuthPhase.failed,
          errorMessage: 'That did not sign you in. Check your details.',
        );
        return;
      }
      await _establishSession(response.session!.user.id);
    } on AuthException catch (error) {
      // The provider's own message is safe to show for credential errors and
      // is more useful than a generic one.
      state = state.copyWith(
        phase: AuthPhase.failed,
        errorMessage: error.message,
      );
    } catch (_) {
      state = state.copyWith(
        phase: AuthPhase.failed,
        errorMessage: 'Could not sign in right now.',
      );
    }
  }

  Future<void> signUp({required String email, required String password}) async {
    state = state.copyWith(phase: AuthPhase.signingIn, clearError: true);
    try {
      final AuthResponse response = await _auth.signUp(
        email: email.trim(),
        password: password,
        emailRedirectTo: authRedirectUrl,
      );
      if (response.session == null) {
        // Email confirmation is pending. Not a failure, but not signed in.
        state = state.copyWith(
          phase: AuthPhase.signedOut,
          errorMessage: 'Check your email and tap the confirmation link. '
              'It brings you back here.',
        );
        return;
      }
      await _establishSession(response.session!.user.id);
    } on AuthException catch (error) {
      state = state.copyWith(
        phase: AuthPhase.failed,
        errorMessage: error.message,
      );
    }
  }

  /// Asks the sign-in service to e-mail a password-reset link.
  ///
  /// Returns null when the request went through, or a sentence to show. The
  /// service answers the same whether or not the address has an account, so
  /// this never tells anyone who is registered.
  Future<String?> requestPasswordReset(String email) async {
    final String address = email.trim();
    if (address.isEmpty) {
      return 'Enter your email address.';
    }
    try {
      await _auth.resetPasswordForEmail(address, redirectTo: authRedirectUrl);
      return null;
    } on AuthException catch (error) {
      return error.message;
    } catch (_) {
      return 'Could not send the email right now.';
    }
  }

  /// Sets the new password and signs the person in. Only meaningful in the
  /// [AuthPhase.recovering] phase; anywhere else it does nothing.
  Future<void> setNewPassword(String password) async {
    if (state.phase != AuthPhase.recovering) {
      return;
    }
    state = state.copyWith(clearError: true);
    try {
      await _auth.updateUser(UserAttributes(password: password));
      final String userId = state.userId ?? _auth.currentUser?.id ?? '';
      await _establishSession(userId, afterRecovery: true);
    } on AuthException catch (error) {
      state = state.copyWith(errorMessage: error.message);
    } catch (_) {
      state = state.copyWith(
        errorMessage: 'Could not change the password right now.',
      );
    }
  }

  /// Registers the device and ensures the profile exists.
  ///
  /// While the person is choosing a new password the phase stays
  /// [AuthPhase.recovering]: a slow registration that finishes late must not
  /// carry them into the app past the screen they came for. [afterRecovery] is
  /// how the password change itself ends that phase.
  Future<void> _establishSession(
    String userId, {
    bool afterRecovery = false,
  }) async {
    try {
      await _client.establishSession();
      if (state.phase == AuthPhase.recovering && !afterRecovery) {
        return;
      }
      state = state.copyWith(
        phase: AuthPhase.signedIn,
        userId: userId,
        clearError: true,
      );
    } catch (_) {
      if (state.phase == AuthPhase.recovering && !afterRecovery) {
        // Keep the session: the person is mid-way through changing a password.
        return;
      }
      // Authenticated but not usable. Signed out deliberately rather than left
      // in a half-state that would fail confusingly on the first real request.
      await _auth.signOut();
      state = state.copyWith(
        phase: AuthPhase.failed,
        errorMessage: 'Signed in, but could not reach Pulse. Try again.',
      );
    }
  }

  /// Ends the session.
  ///
  /// Local state is cleared **even if the provider call fails**: a user who
  /// pressed sign out must not still appear signed in because the network was
  /// down.
  Future<void> signOut() async {
    try {
      await _auth.signOut();
    } finally {
      state = const AuthState(phase: AuthPhase.signedOut);
    }
  }
}

final StateNotifierProvider<AuthController, AuthState> authControllerProvider =
    StateNotifierProvider<AuthController, AuthState>(
  (Ref ref) => AuthController(
    Supabase.instance.client.auth,
    ref.watch(pulseApiClientProvider),
  ),
);
