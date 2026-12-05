---
name: design-motion-and-interaction
description: Design the feel of an interface: feedback, transitions, micro-interactions, drag and gestures, and loading, so it feels fast and alive without getting in the way.
version: 1.0.0
category: frontend
tags: [frontend, design, motion, animation, interaction, micro-interactions, transitions, gestures, feedback, loading, css, ui, ux]
requires_toolsets: []
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Asked to make an interface feel smoother, faster, more polished or more alive, or to design transitions, animations, hover and press states, drag and drop, gestures or loading.

## Procedure

1. Name what each motion is for: showing where something came from or went, confirming an action, drawing the eye to a change, or showing that work is under way. A motion with none of these goes.
2. Respond at once: a pressed state within 100 ms of the press, optimistic updates where the result is near certain (with an undo if it fails), and progress shown for anything over a second.
3. Timing: 100 to 150 ms for small things (a button, a toggle), 200 to 300 ms for panels and pages, ease-out for things arriving, ease-in for things leaving, and springs for things the hand moves. Nothing longer than 400 ms in a flow someone repeats.
4. Keep spatial sense: an element grows from what opened it and returns there, lists move items instead of redrawing them, and a page transition follows the direction of travel.
5. Direct manipulation: drag shows the item lifted, where it will land and what moves out of the way; gestures follow the finger, can be cancelled midway, and settle with velocity.
6. Loading: skeletons that match the final layout for content, progress with a number or steps for long work, and nothing that jumps when it arrives (reserve the space).
7. Animate only transform and opacity for smoothness, and respect reduced motion: replace movement with fades or instant changes, never remove the information.
8. Hand over each motion as trigger, property, from and to, duration, easing, and its reduced-motion version.

## Pitfalls

- Animations that delay the person: slow page transitions in a frequent flow.
- Layout shifts when content or images load.
- Motion that ignores reduced-motion settings.
- Bouncy effects on serious tools.

## Verification

- Every action shows a response within 100 ms, nothing shifts after it appears, and the interface works and stays clear with reduced motion on.
