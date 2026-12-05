import 'package:flutter_riverpod/flutter_riverpod.dart';

/// Whether Pulse is being used as a car's voice assistant (a demo).
///
/// Off at every start, on purpose: it is a mode the person turns on in
/// Settings, not something that survives a restart. While it is on, every turn
/// tells the server so, and the server then reads cabin commands ("22 degrees",
/// "heat my seat") as such.
class CarModeController extends StateNotifier<bool> {
  CarModeController() : super(false);

  void setEnabled({required bool enabled}) => state = enabled;
}

final StateNotifierProvider<CarModeController, bool> carModeProvider =
    StateNotifierProvider<CarModeController, bool>(
  (Ref ref) => CarModeController(),
);
