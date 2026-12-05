---
name: build-a-design-system
description: Build or tidy a design system: tokens for colour, type, space, radius, elevation and motion, light and dark themes, components with every state, and the rules that keep products consistent.
version: 1.0.0
category: frontend
tags: [frontend, design, design-system, tokens, theme, components, css, tailwind, figma, brand, dark-mode, accessibility, ui]
requires_toolsets: []
status: published
confidence: 0.9
source: pantheon
---

## When to Use

Asked to create, extend, audit or clean up a design system, theme, token set, component library or style guide, or to make several screens or products look like one.

## Procedure

1. Inventory first: collect every colour, font size, spacing value, radius and shadow in use, and count each. Most systems need far fewer than they have.
2. Define primitive tokens (the raw palette, the type scale, the space scale) and semantic tokens on top (surface, surface-raised, text, text-muted, border, accent, accent-text, success, warning, danger, focus). Components use semantic tokens only, so a theme swaps primitives without touching components.
3. Colour: build each hue as a ramp of 10 to 12 steps in a perceptual space (OKLCH), pick text and surface pairs that clear 4.5 to 1 (3 to 1 for large text and icons), and define dark mode as its own mapping, not an inversion.
4. Type: one or two families, a modular scale of five to seven sizes, line heights per size, and roles (display, title, body, label, code). Spacing on a 4 px base. Radius and elevation as three or four named steps each.
5. Components: for each, its anatomy, sizes, variants, and every state (default, hover, focus-visible, pressed, selected, disabled, loading, error), with keyboard behaviour and ARIA roles written down.
6. Motion tokens: two or three durations and easings, and the reduced-motion rule.
7. Ship it as code the product reads (CSS custom properties, a Tailwind theme, or a tokens JSON compiled to each platform), with a page that shows every token and component in both themes.
8. Write the few rules that matter (one primary action per view, which colour means what, when to use which component) and how to propose a new token.

## Pitfalls

- Components that reach for raw hex values or pixel sizes.
- Dark mode made by inverting colours.
- A component library with only the default state.
- Tokens named for their look (blue-500 as "primary") where the role is meant.

## Verification

- Swapping the theme changes every screen with no component edits, every text pair passes contrast in both themes, and every component shows all its states.
