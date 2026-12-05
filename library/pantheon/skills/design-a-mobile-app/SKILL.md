---
name: design-a-mobile-app
description: Design a phone or tablet app screen or flow that feels native: thumb reach, platform conventions, safe areas, touch targets, offline and permission states, and one task per screen.
version: 1.0.0
category: frontend
tags: [frontend, design, mobile, ios, android, app, flutter, react-native, swiftui, compose, touch, tablet, ui, ux]
requires_toolsets: []
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Asked to design, redesign or review a mobile or tablet app screen, flow or component, native or cross-platform (SwiftUI, Jetpack Compose, Flutter, React Native, a PWA).

## Procedure

1. Name the platform and its conventions first: iOS Human Interface Guidelines or Android Material 3. Follow the platform's navigation (tab bar or navigation bar at the bottom, back gesture, system sheets) unless the product already has its own; never mix the two on one platform.
2. One task per screen. Write the screen's job in one sentence and its primary action; put that action in the thumb zone (lower third), full width or as the platform's primary button.
3. Respect the device: safe areas and the notch, the home indicator, the keyboard pushing content up, dynamic type up to the largest sizes, light and dark, landscape and tablet widths where the app runs there.
4. Touch: targets at least 44 by 44 pt (iOS) or 48 by 48 dp (Android), 8 apart; no hover-only controls; gestures always have a visible alternative.
5. Design every state: first launch and empty, loading (skeletons for content, a spinner only for short waits), offline and slow network, error with a way forward, permission asked in context with what it is for and what happens on no, long text and right-to-left.
6. Keep forms short: the right keyboard per field, autofill and one-time-code hints, validation on leaving a field, the next field reached from the keyboard.
7. Motion follows the platform: pushes and sheets as the system draws them, 200 to 350 ms, and none when reduce motion is on. Haptics only for success, warning and a selection change.
8. Hand over tokens (type, spacing on a 4 or 8 grid, colour roles, radius, elevation), each screen at a phone width and a tablet width, and its states.

## Pitfalls

- A web page squeezed onto a phone: hover menus, tiny links, a desktop table.
- Asking for every permission at launch.
- Custom navigation that fights the back gesture.
- Text that clips at the largest dynamic type size.

## Verification

- Each screen works one-handed, survives the largest text size and dark mode, and has its empty, loading, offline and error states drawn.
