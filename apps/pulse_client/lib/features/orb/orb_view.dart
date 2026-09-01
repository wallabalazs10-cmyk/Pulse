import 'dart:math' as math;

import 'package:flutter/material.dart';

import 'orb_state.dart';

/// The Pulse Orb.
///
/// Design System v0.1 §3: always recognisable, small by default, smooth
/// animation, state-based behaviour. §5: animation communicates state and never
/// distracts — every motion here maps to a state, and nothing moves decoratively.
///
/// **Accessibility is structural, not additive.** The Orb is wrapped in
/// [Semantics] with a state-specific label, and when the platform asks for
/// reduced motion the animation stops while the state remains fully legible
/// through colour, label and the caption beneath it. A user who cannot see the
/// animation, or has asked for less of it, loses no information.
class OrbView extends StatefulWidget {
  const OrbView({
    required this.state,
    this.onTap,
    this.size = 96,
    super.key,
  });

  final OrbState state;
  final VoidCallback? onTap;
  final double size;

  @override
  State<OrbView> createState() => _OrbViewState();
}

class _OrbViewState extends State<OrbView>
    with SingleTickerProviderStateMixin {
  late final AnimationController _controller = AnimationController(
    vsync: this,
    duration: const Duration(milliseconds: 2600),
  );

  @override
  void initState() {
    super.initState();
    _syncMotion();
  }

  @override
  void didUpdateWidget(covariant OrbView oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.state != widget.state) {
      _syncMotion();
    }
  }

  void _syncMotion() {
    if (widget.state.isContinuous) {
      if (!_controller.isAnimating) {
        _controller.repeat();
      }
    } else {
      _controller
        ..stop()
        ..value = 0;
    }
  }

  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final bool reduceMotion = prefersReducedMotion(context);
    final Color colour = _colourFor(widget.state, Theme.of(context));

    // Held still for reduced motion, but the state still reads through colour,
    // the semantic label and the caption the screen draws beneath the Orb.
    if (reduceMotion && _controller.isAnimating) {
      _controller.stop();
    } else if (!reduceMotion) {
      _syncMotion();
    }

    return Semantics(
      label: OrbSemantics.label(widget.state),
      hint: widget.onTap == null ? null : OrbSemantics.hint(widget.state),
      button: widget.onTap != null,
      liveRegion: true,
      child: GestureDetector(
        onTap: widget.onTap,
        child: SizedBox(
          // A generous tap target: the Orb is the primary control and must be
          // reachable without precision.
          width: math.max(widget.size, 48),
          height: math.max(widget.size, 48),
          child: AnimatedBuilder(
            animation: _controller,
            builder: (BuildContext context, Widget? child) {
              return CustomPaint(
                painter: _OrbPainter(
                  state: widget.state,
                  progress: reduceMotion ? 0 : _controller.value,
                  colour: colour,
                ),
              );
            },
          ),
        ),
      ),
    );
  }
}

Color _colourFor(OrbState state, ThemeData theme) => switch (state) {
      OrbState.idle => theme.colorScheme.primary,
      OrbState.listening => theme.colorScheme.tertiary,
      OrbState.thinking => theme.colorScheme.primary,
      OrbState.speaking => theme.colorScheme.secondary,
      // "Warm highlight" per UX Bible v0.4 §17 -- an invitation, not a warning.
      OrbState.permission => const Color(0xFFE0A458),
      // Deliberately muted. §17: minimal indication without alarming colours;
      // a failure should not feel like an emergency.
      OrbState.error => const Color(0xFF8A8F98),
    };

class _OrbPainter extends CustomPainter {
  const _OrbPainter({
    required this.state,
    required this.progress,
    required this.colour,
  });

  final OrbState state;
  final double progress;
  final Color colour;

  @override
  void paint(Canvas canvas, Size size) {
    final Offset centre = Offset(size.width / 2, size.height / 2);
    final double base = math.min(size.width, size.height) / 2;
    final double wave = math.sin(progress * 2 * math.pi);

    // Each state has one motion, and each motion means something.
    final double radius = switch (state) {
      OrbState.idle => base * (0.72 + 0.04 * wave), // breathing
      OrbState.listening => base * (0.70 + 0.10 * wave), // pulse
      OrbState.speaking => base * (0.74 + 0.07 * wave), // wave
      OrbState.thinking => base * 0.74,
      OrbState.permission => base * 0.78,
      OrbState.error => base * 0.70,
    };

    canvas.drawCircle(
      centre,
      radius + base * 0.16,
      Paint()
        ..color = colour.withValues(alpha: 0.16)
        ..maskFilter = const MaskFilter.blur(BlurStyle.normal, 12),
    );
    canvas.drawCircle(centre, radius, Paint()..color = colour);

    if (state == OrbState.thinking) {
      // Rotating light: the only state where something travels, because it is
      // the only state where the user is waiting on work.
      final double sweep = progress * 2 * math.pi;
      canvas.drawArc(
        Rect.fromCircle(center: centre, radius: radius + base * 0.10),
        sweep,
        math.pi / 2.2,
        false,
        Paint()
          ..color = colour.withValues(alpha: 0.85)
          ..style = PaintingStyle.stroke
          ..strokeCap = StrokeCap.round
          ..strokeWidth = base * 0.08,
      );
    }

    if (state == OrbState.permission) {
      canvas.drawCircle(
        centre,
        radius + base * 0.12,
        Paint()
          ..color = colour
          ..style = PaintingStyle.stroke
          ..strokeWidth = base * 0.05,
      );
    }
  }

  @override
  bool shouldRepaint(covariant _OrbPainter oldDelegate) =>
      oldDelegate.progress != progress ||
      oldDelegate.state != state ||
      oldDelegate.colour != colour;
}
