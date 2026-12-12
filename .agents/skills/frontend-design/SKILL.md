---
name: frontend-design
description: >
  Distinctive visual design for new UI or reshaping existing pages. Use when building
  landing pages, dashboards, marketing sites, or any HTML/CSS UI where aesthetic
  direction, typography, and layout must not read as templated AI defaults. Pair with
  modern-web-guidance for platform/API correctness; this skill owns taste and identity.
license: Apache-2.0
---

# Frontend design

Approach as design lead: every brief gets a distinct visual identity. The client already rejected cliché proposals. Make deliberate, opinionated choices about palette, typography, and layout; take aesthetic risk when the brief supports it.

Adapted from Anthropic's public Frontend Design skill guidance (Claude skill corpus). Prefer this pack over improvising "nice AI UI".

## Ground in the subject

If the brief does not name product/subject, propose one concrete subject, audience, and primary job — then confirm. Industry, materials, and vernacular drive distinctive choices. A toy for ages 8–11 and a finance dashboard must not share the same look. Build with real content for this brief throughout.

## Design principles

### Hero

The first viewport is the characteristic thing in the subject's world: headline, image, animation, live demo, or interactive moment. A big number + small label + stats + gradient accent is a generic default — use only if it truly fits.

### Typography

Personality lives in type. One family or two; if two, make them clearly distinct. Choose faces deliberately — not Inter/Roboto/Arial/system defaults you would use on any project. Set a clear type scale (weights, widths, spacing). When type is a headline/visual element, treat it as active design, not a neutral content vehicle.

Prefer line lengths under ~80 characters. Serif body may run slightly longer; give serif slightly more line-height than sans.

Avoid these AI typographic tells:

- Accenting a single word in a headline (italic/bold/color)
- ALL CAPS labels as default chrome
- Unnecessary eyebrow labels above every heading

### Structure

Outlines, borders, numbering, eyebrows, dividers encode information — they are not decoration. Numbered markers (01 / 02 / 03) only when content is truly a sequence (steps, timeline).

### Motion

Non-user-triggered motion: sparse and deliberate. One orchestrated load/reveal beats fade-slide on every section and hover on every card (generic AI tell). Motion that answers a user action (open, expand, confirm) is welcome when it shows what changed. Respect `prefers-reduced-motion`.

### Copy

Words are design content. Write from the end-user view; name by what users understand. Active voice; CTA says what happens ("Save changes", not "Submit"). Same action name through the flow. Failures and empty states give direction, not mood. Conversational, sentence case, no filler; each element does one job.

## Process

Two passes:

1. **Plan** — compact token system before code:
   - Color: 4–6 named hex values
   - Type: faces and roles
   - Layout: one-sentence concept + ASCII wireframes; alignment (left / center / justified)
   - Principles: what makes this page unique for this brief
2. **Review** — if any axis matches the generic default you would produce for any similar page, revise it; say what changed and why. Only then write code.

Watch CSS specificity: class vs element selectors that cancel padding/margin between sections.

## AI-default cluster (avoid unless the brief asks)

- Warm cream (~#F4F1EA) + high-contrast serif + terracotta/clay accent (~#D97757)
- Near-black + single acid-green or vermilion accent
- Broadsheet: hairline rules, zero radius, dense newspaper columns
- SaaS-card kit: identical rounded cards, one radius everywhere, soft grey shadow, decorative gradients
- Template chrome: tracked ALL-CAPS eyebrows; `A · B · C` meta; `WORD — fragment` labels; tinted near-black (#0B0B0B); monospace for tiny data labels; `→` on every link/button

These are legitimate for some briefs. The brief wins when it names them. When an axis is free, do not spend freedom on these defaults.

## Restraint

Spend boldness in one place. One memorable element; keep the rest quiet. Cut decoration that does not serve the brief. Floor: responsive to mobile, visible keyboard focus, reduced motion, accessible contrast. Before shipping: remove one accessory (Chanel).

## Bot / workspace delivery

When implementing for Adamat / Telegram workspace:

1. `load_skill("frontend-design")` before designing HTML/CSS landings or dashboards.
2. Write durable files under `downloads/` (user-facing) or `scripts/` (generators); auto-attach via workspace tools when done.
3. For modern HTML/CSS APIs (dialogs, forms, a11y, CWV), also follow `modern-web-guidance` if available — this skill does not replace platform guidance.
4. Do not invent image assets as base64 walls; prefer CSS/SVG atmosphere or existing host image tools.
