import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:supabase_flutter/supabase_flutter.dart';

import '../network/providers.dart';
import '../network/pulse_api_client.dart';

/// Where the user is in the sign-in flow.
enum AuthPhase { unknown, signedOut, signingIn, signedIn, failed }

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
  }

  final GoTrueClient _auth;
  final PulseApiClient _client;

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
      );
      if (response.session == null) {
        // Email confirmation is pending. Not a failure, but not signed in.
        state = state.copyWith(
          phase: AuthPhase.signedOut,
          errorMessage: 'Check your email to confirm your account.',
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

  /// Registers the device and ensures the profile exists.
  Future<void> _establishSession(String userId) async {
    try {
      await _client.establishSession();
      state = state.copyWith(phase: AuthPhase.signedIn, userId: userId);
    } catch (_) {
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
