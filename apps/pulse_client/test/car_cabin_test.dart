import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pulse_client/core/audio/voice_audio.dart';
import 'package:pulse_client/core/config/app_config.dart';
import 'package:pulse_client/core/config/app_environment.dart';
import 'package:pulse_client/core/network/pulse_api_client.dart';
import 'package:pulse_client/features/car/car_cabin.dart';
import 'package:pulse_client/platform/android/device_actions.dart';

/// Car mode: the cabin commands the Brain sends, their simulated effect, and
/// the one flag the phone sends to ask for them.
void main() {
  group('decoding a cabin control', () {
    test('keeps the action and only the arguments a cabin control has', () {
      final DeviceActionRequest? request = DeviceActionRequest.fromPayload(
        <String, dynamic>{
          'action': 'car_seat_heat',
          'seat': 'driver',
          'state': 'on',
          'contact': 'ignored',
        },
      );

      expect(request, isNotNull);
      expect(request!.kind, DeviceActionKind.carControl);
      expect(request.carAction, 'car_seat_heat');
      expect(request.carArguments, <String, String>{
        'seat': 'driver',
        'state': 'on',
      });
      expect(request.requiresConfirmation, isFalse);
    });

    test('a car action the build does not know is not decoded', () {
      expect(
        DeviceActionRequest.fromPayload(
          <String, dynamic>{'action': 'car_open_boot'},
        ),
        isNull,
      );
    });
  });

  group('the simulated cabin', () {
    CarCabinController controller() => CarCabinController();

    test('sets an exact temperature', () {
      final CarCabinController cabin = controller();

      expect(
        cabin.apply('car_climate_set', <String, String>{'temperature': '22'}),
        isTrue,
      );
      expect(cabin.state.temperature, 22);
    });

    test('refuses a temperature out of range, and NaN', () {
      final CarCabinController cabin = controller();

      for (final String bad in <String>['35', '5', 'nan', 'warm', '']) {
        expect(
          cabin.apply('car_climate_set', <String, String>{'temperature': bad}),
          isFalse,
          reason: bad,
        );
      }
      expect(cabin.state.temperature, 21);
    });

    test('moves the temperature a step, held inside the range', () {
      final CarCabinController cabin = controller();

      cabin.apply('car_climate_adjust', <String, String>{'delta': '+1'});
      expect(cabin.state.temperature, 22);
      cabin.apply('car_climate_adjust', <String, String>{'delta': '-2'});
      expect(cabin.state.temperature, 20);
      for (int i = 0; i < 4; i++) {
        cabin.apply('car_climate_adjust', <String, String>{'delta': '+5'});
      }
      expect(cabin.state.temperature, CarCabin.maxTemperature);
    });

    test('refuses a step of zero, of six, or that is not a number', () {
      final CarCabinController cabin = controller();

      for (final String bad in <String>['0', '+6', '-9', '--1', '', 'more']) {
        expect(
          cabin.apply('car_fan_adjust', <String, String>{'delta': bad}),
          isFalse,
          reason: bad,
        );
      }
      expect(cabin.state.fan, 3);
    });

    test('fan and volume stay inside their own range', () {
      final CarCabinController cabin = controller();

      cabin.apply('car_fan_adjust', <String, String>{'delta': '-5'});
      expect(cabin.state.fan, CarCabin.minFan);
      cabin.apply('car_volume_adjust', <String, String>{'delta': '+5'});
      cabin.apply('car_volume_adjust', <String, String>{'delta': '+5'});
      expect(cabin.state.volume, CarCabin.maxVolume);
    });

    test('heats and cools the right seat', () {
      final CarCabinController cabin = controller();

      cabin.apply(
        'car_seat_heat',
        <String, String>{'seat': 'passenger', 'state': 'on'},
      );
      expect(cabin.state.passengerSeatHeat, isTrue);
      expect(cabin.state.driverSeatHeat, isFalse);
      expect(
        cabin.apply(
          'car_seat_heat',
          <String, String>{'seat': 'back', 'state': 'on'},
        ),
        isFalse,
      );
    });

    test('opens and closes the windows, one or all', () {
      final CarCabinController cabin = controller();

      cabin.apply(
        'car_window',
        <String, String>{'window': 'all', 'state': 'open'},
      );
      expect(cabin.state.driverWindowOpen, isTrue);
      expect(cabin.state.passengerWindowOpen, isTrue);
      expect(cabin.state.rearWindowsOpen, isTrue);
      cabin.apply(
        'car_window',
        <String, String>{'window': 'driver', 'state': 'closed'},
      );
      expect(cabin.state.driverWindowOpen, isFalse);
      expect(cabin.state.passengerWindowOpen, isTrue);
      expect(
        cabin.apply(
          'car_window',
          <String, String>{'window': 'boot', 'state': 'open'},
        ),
        isFalse,
      );
    });

    test('defrosts the named glass and switches the air conditioning', () {
      final CarCabinController cabin = controller();

      cabin.apply('car_defrost', <String, String>{'target': 'rear'});
      expect(cabin.state.rearDefrost, isTrue);
      expect(cabin.state.windshieldDefrost, isFalse);
      cabin.apply('car_ac_power', <String, String>{'state': 'off'});
      expect(cabin.state.acOn, isFalse);
      expect(
        cabin.apply('car_ac_power', <String, String>{'state': 'maybe'}),
        isFalse,
      );
    });

    test('an unknown action changes nothing', () {
      final CarCabinController cabin = controller();

      expect(cabin.apply('car_open_boot', <String, String>{}), isFalse);
      expect(cabin.state.temperature, 21);
    });
  });

  group('asking for car mode', () {
    test('the voice socket URL carries car_mode only when it is on', () {
      final Uri base = Uri.parse('wss://api.example.test/v1/voice/session');

      expect(carModeUrl(base, enabled: false), base);
      expect(
        carModeUrl(base, enabled: true).queryParameters['car_mode'],
        '1',
      );
    });

    Future<Map<String, Object?>> sentBody({required bool carMode}) async {
      late final Map<String, Object?> body;
      final PulseApiClient client = PulseApiClient(
        config: const AppConfig(
          environment: AppEnvironment.development,
          apiBaseUrl: 'https://api.example.test',
        ),
        carMode: () => carMode,
        httpClient: MockClient.streaming(
          (http.BaseRequest request, http.ByteStream bodyStream) async {
            body = jsonDecode(await bodyStream.bytesToString())
                as Map<String, Object?>;
            return http.StreamedResponse(
              Stream<List<int>>.value(
                utf8.encode('event: response_completed\ndata: {}\n\n'),
              ),
              200,
            );
          },
        ),
      );
      await client
          .streamTurn(conversationId: 'conv-1', text: 'hi', turnId: 't-1')
          .toList();
      return body;
    }

    test('a turn asks for car mode only while it is on', () async {
      expect((await sentBody(carMode: false)).containsKey('car_mode'), isFalse);
      expect((await sentBody(carMode: true))['car_mode'], isTrue);
    });
  });
}
