import 'package:flutter/material.dart';

/// Minimal theme placeholder.
///
/// The Instrument-grade design system (colour, type scale, motion, Orb states)
/// arrives with TASK 20. Task 01 only needs the app to render consistently.
abstract final class AppTheme {
  static ThemeData get dark => ThemeData(
        useMaterial3: true,
        brightness: Brightness.dark,
        colorScheme: ColorScheme.fromSeed(
          seedColor: const Color(0xFF5B7CFA),
          brightness: Brightness.dark,
        ),
      );
}
