import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import 'assist_launch.dart';

/// Takes the person to the voice route when the assistant opened Pulse.
///
/// Sits inside the app's `builder`, under the auth gate, so it is alive for
/// every route and only acts once there is a signed-in session (an assistant
/// launch without one meets the login box first, like any other launch). It
/// pushes [route] with [arguments] -- the voice screen reads the argument and
/// starts listening on its own -- and never pushes it twice while it is open.
class AssistEntry extends ConsumerStatefulWidget {
  const AssistEntry({
    required this.navigatorKey,
    required this.route,
    required this.child,
    this.arguments,
    super.key,
  });

  final GlobalKey<NavigatorState> navigatorKey;
  final String route;
  final Object? arguments;
  final Widget child;

  @override
  ConsumerState<AssistEntry> createState() => _AssistEntryState();
}

class _AssistEntryState extends ConsumerState<AssistEntry> {
  StreamSubscription<void>? _requests;
  bool _voiceOpen = false;

  @override
  void initState() {
    super.initState();
    final AssistLaunch launch = ref.read(assistLaunchProvider);
    _requests = launch.requests.listen((_) => _open());
    unawaited(_consume(launch));
  }

  Future<void> _consume(AssistLaunch launch) async {
    if (await launch.consume() && mounted) {
      _open();
    }
  }

  void _open() {
    if (_voiceOpen) {
      return;
    }
    final NavigatorState? navigator = widget.navigatorKey.currentState;
    if (navigator == null) {
      // The navigator is not built yet (first frame); try again after it is.
      WidgetsBinding.instance.addPostFrameCallback((_) => _open());
      return;
    }
    _voiceOpen = true;
    unawaited(
      navigator
          .pushNamed(widget.route, arguments: widget.arguments)
          .whenComplete(() => _voiceOpen = false),
    );
  }

  @override
  void dispose() {
    unawaited(_requests?.cancel());
    super.dispose();
  }

  @override
  Widget build(BuildContext context) => widget.child;
}
