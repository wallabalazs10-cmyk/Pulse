import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

/// A simulated car cabin: what a vehicle would be doing after the commands
/// Pulse has understood.
///
/// Nothing here touches a real car. It exists so a demo can show, on one
/// screen, that "Fázom" or "Mach die Heckscheibe auf" became the right control.
@immutable
class CarCabin {
  const CarCabin({
    this.temperature = 21,
    this.fan = 3,
    this.volume = 5,
    this.driverSeatHeat = false,
    this.passengerSeatHeat = false,
    this.windshieldDefrost = false,
    this.rearDefrost = false,
    this.acOn = true,
    this.driverWindowOpen = false,
    this.passengerWindowOpen = false,
    this.rearWindowsOpen = false,
  });

  static const double minTemperature = 15;
  static const double maxTemperature = 32;
  static const int minFan = 1;
  static const int maxFan = 7;
  static const int minVolume = 0;
  static const int maxVolume = 10;

  /// The most steps one command may move something; the server holds the
  /// same limit.
  static const int maxDelta = 5;

  final double temperature;
  final int fan;
  final int volume;
  final bool driverSeatHeat;
  final bool passengerSeatHeat;
  final bool windshieldDefrost;
  final bool rearDefrost;
  final bool acOn;
  final bool driverWindowOpen;
  final bool passengerWindowOpen;
  final bool rearWindowsOpen;

  CarCabin copyWith({
    double? temperature,
    int? fan,
    int? volume,
    bool? driverSeatHeat,
    bool? passengerSeatHeat,
    bool? windshieldDefrost,
    bool? rearDefrost,
    bool? acOn,
    bool? driverWindowOpen,
    bool? passengerWindowOpen,
    bool? rearWindowsOpen,
  }) =>
      CarCabin(
        temperature: temperature ?? this.temperature,
        fan: fan ?? this.fan,
        volume: volume ?? this.volume,
        driverSeatHeat: driverSeatHeat ?? this.driverSeatHeat,
        passengerSeatHeat: passengerSeatHeat ?? this.passengerSeatHeat,
        windshieldDefrost: windshieldDefrost ?? this.windshieldDefrost,
        rearDefrost: rearDefrost ?? this.rearDefrost,
        acOn: acOn ?? this.acOn,
        driverWindowOpen: driverWindowOpen ?? this.driverWindowOpen,
        passengerWindowOpen: passengerWindowOpen ?? this.passengerWindowOpen,
        rearWindowsOpen: rearWindowsOpen ?? this.rearWindowsOpen,
      );
}

/// Applies the cabin commands the Brain sends to a [CarCabin].
///
/// The server has already checked every value; each one is checked again here,
/// because this is where it would take effect. A command that does not fit is
/// refused whole and nothing changes.
class CarCabinController extends StateNotifier<CarCabin> {
  CarCabinController() : super(const CarCabin());

  /// Whether [action] with [arguments] was applied.
  bool apply(String action, Map<String, String> arguments) {
    final CarCabin? next = _next(state, action, arguments);
    if (next == null) {
      return false;
    }
    state = next;
    return true;
  }

  /// Back to the starting cabin, for a fresh demo.
  void reset() => state = const CarCabin();

  static CarCabin? _next(
    CarCabin cabin,
    String action,
    Map<String, String> arguments,
  ) {
    switch (action) {
      case 'car_climate_set':
        final double? value = double.tryParse(arguments['temperature'] ?? '');
        // Written so that NaN is refused too: every comparison with it is false.
        if (value == null ||
            !(value >= CarCabin.minTemperature &&
                value <= CarCabin.maxTemperature)) {
          return null;
        }
        return cabin.copyWith(temperature: value);
      case 'car_climate_adjust':
        final int? step = _delta(arguments['delta']);
        return step == null
            ? null
            : cabin.copyWith(
                temperature: (cabin.temperature + step)
                    .clamp(CarCabin.minTemperature, CarCabin.maxTemperature)
                    .toDouble(),
              );
      case 'car_fan_adjust':
        final int? step = _delta(arguments['delta']);
        return step == null
            ? null
            : cabin.copyWith(
                fan: (cabin.fan + step)
                    .clamp(CarCabin.minFan, CarCabin.maxFan)
                    .toInt(),
              );
      case 'car_volume_adjust':
        final int? step = _delta(arguments['delta']);
        return step == null
            ? null
            : cabin.copyWith(
                volume: (cabin.volume + step)
                    .clamp(CarCabin.minVolume, CarCabin.maxVolume)
                    .toInt(),
              );
      case 'car_seat_heat':
        final bool? on = _onOff(arguments['state']);
        final String? seat = arguments['seat'];
        if (on == null) {
          return null;
        }
        if (seat == 'driver') {
          return cabin.copyWith(driverSeatHeat: on);
        }
        if (seat == 'passenger') {
          return cabin.copyWith(passengerSeatHeat: on);
        }
        return null;
      case 'car_defrost':
        final String? target = arguments['target'];
        if (target == 'windshield') {
          return cabin.copyWith(windshieldDefrost: true);
        }
        if (target == 'rear') {
          return cabin.copyWith(rearDefrost: true);
        }
        return null;
      case 'car_window':
        final String? which = arguments['window'];
        final String? how = arguments['state'];
        if (how != 'open' && how != 'closed') {
          return null;
        }
        final bool open = how == 'open';
        switch (which) {
          case 'driver':
            return cabin.copyWith(driverWindowOpen: open);
          case 'passenger':
            return cabin.copyWith(passengerWindowOpen: open);
          case 'rear':
            return cabin.copyWith(rearWindowsOpen: open);
          case 'all':
            return cabin.copyWith(
              driverWindowOpen: open,
              passengerWindowOpen: open,
              rearWindowsOpen: open,
            );
          default:
            return null;
        }
      case 'car_ac_power':
        final bool? on = _onOff(arguments['state']);
        return on == null ? null : cabin.copyWith(acOn: on);
      default:
        return null;
    }
  }

  /// A signed step count ("+1", "-2"), or null when it is missing, zero or
  /// beyond [CarCabin.maxDelta].
  static int? _delta(String? text) {
    final int? value = int.tryParse((text ?? '').trim());
    if (value == null || value == 0 || value.abs() > CarCabin.maxDelta) {
      return null;
    }
    return value;
  }

  static bool? _onOff(String? text) => switch (text) {
        'on' => true,
        'off' => false,
        _ => null,
      };
}

final StateNotifierProvider<CarCabinController, CarCabin> carCabinProvider =
    StateNotifierProvider<CarCabinController, CarCabin>(
  (Ref ref) => CarCabinController(),
);

/// The simulated cabin, as a card: shown only while car mode is on.
class CarPanel extends ConsumerWidget {
  const CarPanel({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final CarCabin cabin = ref.watch(carCabinProvider);
    final ThemeData theme = Theme.of(context);
    final String degrees = cabin.temperature % 1 == 0
        ? cabin.temperature.toStringAsFixed(0)
        : cabin.temperature.toStringAsFixed(1);

    Widget item(IconData icon, String label, {bool active = true}) => Chip(
          avatar: Icon(
            icon,
            size: 18,
            color: active ? null : theme.disabledColor,
          ),
          label: Text(label),
          visualDensity: VisualDensity.compact,
        );

    return Card(
      key: const Key('car-panel'),
      margin: const EdgeInsets.fromLTRB(16, 8, 16, 8),
      child: Padding(
        padding: const EdgeInsets.all(12),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                const Icon(Icons.directions_car_outlined),
                const SizedBox(width: 8),
                Text('Car (simulated)', style: theme.textTheme.titleSmall),
              ],
            ),
            const SizedBox(height: 8),
            Wrap(
              spacing: 8,
              runSpacing: 4,
              children: <Widget>[
                item(Icons.thermostat, '$degrees °C'),
                item(Icons.air, 'Fan ${cabin.fan}'),
                item(Icons.volume_up, 'Volume ${cabin.volume}'),
                item(
                  Icons.ac_unit,
                  cabin.acOn ? 'A/C on' : 'A/C off',
                  active: cabin.acOn,
                ),
                item(
                  Icons.event_seat,
                  cabin.driverSeatHeat ? 'Driver seat heat on' : 'Driver seat',
                  active: cabin.driverSeatHeat,
                ),
                item(
                  Icons.event_seat_outlined,
                  cabin.passengerSeatHeat
                      ? 'Passenger seat heat on'
                      : 'Passenger seat',
                  active: cabin.passengerSeatHeat,
                ),
                item(
                  Icons.blur_linear,
                  cabin.windshieldDefrost ? 'Windshield defrost' : 'Windshield',
                  active: cabin.windshieldDefrost,
                ),
                item(
                  Icons.blur_on,
                  cabin.rearDefrost ? 'Rear defrost' : 'Rear glass',
                  active: cabin.rearDefrost,
                ),
                item(
                  Icons.crop_square,
                  cabin.driverWindowOpen
                      ? 'Driver window open'
                      : 'Driver window',
                  active: cabin.driverWindowOpen,
                ),
                item(
                  Icons.crop_square,
                  cabin.passengerWindowOpen
                      ? 'Passenger window open'
                      : 'Passenger window',
                  active: cabin.passengerWindowOpen,
                ),
                item(
                  Icons.crop_square,
                  cabin.rearWindowsOpen ? 'Rear windows open' : 'Rear windows',
                  active: cabin.rearWindowsOpen,
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
