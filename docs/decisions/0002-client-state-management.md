# ADR 0002 — Client State Management: Riverpod

- **Status:** Accepted
- **Date:** 2026-08-17
- **Applies from:** TASK 01

## Context

Repository Blueprint §5.2 requires predictable, immutable state with explicit
events, and states that UI widgets must not own business logic. It deliberately
leaves the framework to be chosen at repository initialisation.

## Decision

Use **`flutter_riverpod`** (2.x) as the client state management framework.

## Rationale

- Providers are declared outside the widget tree, so business logic cannot drift
  into widgets — the exact property the blueprint asks for.
- `AsyncValue` models loading / data / error as one immutable value, which maps
  directly onto the streaming states Pulse needs later: `Idle`, `Listening`,
  `Processing`, `Speaking`, `Interrupted`, `Error`.
- Provider overrides make widget tests hermetic with no network and no fakes
  wired through constructors — used already in `test/health_check_screen_test.dart`.
- No code generation is required, so the build stays simple.

## Alternatives considered

- **`setState` / `StatefulWidget`** — would put the health fetch inside a widget
  on day one, violating the layering rule immediately.
- **BLoC** — capable and explicit, but heavier ceremony per feature than this
  codebase needs at its current size.
- **`provider`** — simpler, but weaker async modelling and no compile-safe
  overrides for tests.

## Consequences

- Feature state is exposed as providers under `lib/core/**` and
  `lib/features/**`; widgets consume via `ConsumerWidget` and never perform I/O.
- `ProviderScope` is installed once in `lib/app/bootstrap.dart`.
- Voice session state (TASK 09/10) and Orb state (TASK 20) build on
  `AsyncValue`/`Notifier` rather than introducing a second state mechanism.
