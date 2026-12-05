---
name: design-a-game-interface
description: Design a game's interface (HUD, menus, inventory, settings, onboarding) that stays readable in play, works with controller, keyboard and touch, and keeps the player in the game.
version: 1.0.0
category: frontend
tags: [frontend, design, game, hud, menu, ui, ux, controller, gamepad, unity, godot, unreal, web-game, accessibility]
requires_toolsets: []
status: published
confidence: 0.85
source: pantheon
---

## When to Use

Asked to design, redesign or review a game's HUD, menus, inventory, shop, settings, pause screen, tutorial or any screen a player sees, in any engine or on the web.

## Procedure

1. Sort what the player must know by when: during play (health, ammo, objective, threats), between moments (inventory, map), and outside play (settings, saves). Only the first goes on the HUD, at the screen's edges, away from where the action happens.
2. Readable at a glance in motion: big shapes and icons over text, high contrast with an outline or backing against any scene, scaling with a UI-size setting, and safe margins for TVs.
3. Feedback for every action within 100 ms: a sound, a flash, a number, a rumble. Damage direction, cooldowns and resources show their state without reading.
4. Input: every menu works fully with a controller (focus that never gets lost, the platform's confirm and back buttons), keyboard and mouse, and touch where shipped. Show the right button glyphs for the device in use, and allow remapping.
5. Menus: one decision per screen, the current choice obvious, back always one button away, and nothing more than three levels deep. Pause stops the game in single player.
6. Teach by doing: one mechanic at a time, in play, with a prompt that disappears once used; no walls of text.
7. Accessibility from the start: subtitles with speaker names and sizes, colour-blind safe palettes and modes, no information by colour alone, hold-to-press alternatives, adjustable difficulty and game speed where fitting, and reduced screen shake and flashes.
8. Hand over each screen at 16:9 and its other target ratios, the HUD's states (normal, low health, combat, cut-scene), and the controller focus map.

## Pitfalls

- A HUD covering the centre of the action.
- Menus that only work with a mouse.
- Small text at TV distance.
- Tutorials that stop play to explain everything at once.

## Verification

- A player can read the HUD mid-action from couch distance, reach every menu with a controller alone, and play with colours, sound or fast motion turned off.
