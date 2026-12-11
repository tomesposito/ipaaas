# Errand brand standards v1.0

## Engineered precision

## Positioning & voice

### Purpose
Make integration work easier to delegate without surrendering control of its execution.

### Audience
Platform engineers, technical operators, integration developers and security-conscious teams evaluating self-hosted automation.

### Primary message
Intelligent setup. Predictable execution.

### Signature line
Your agent builds the integration. Boring code runs it.

### Product description
Errand is an open-source integration platform that turns plain-language requests into tested, approved jobs that run as compiled code on your infrastructure.

### Voice
Direct, calm, technically precise. Prefer concrete verbs: describe, test, approve, pin, run. Avoid hype, anthropomorphic promises and claims of unlimited autonomy.

### Claims discipline
Apache-2.0; no hosted or paid layer in v1. Reference workloads passed on fixtures; live vendor interoperability remains untested. Never imply certification or production validation. Source: github.com/tomesposito/ipaaas, README.

## Logo system

### Construction
Two forward chevrons represent intent becoming action; the terminal cursor represents deterministic code. The lowercase wordmark keeps the identity approachable.

### Clear space & sizing
Reserve clear space of at least one chevron stroke width (20 units) around the mark. Minimum horizontal logo width: 120 CSS px; standalone symbol: 24 px; use the simplified app tile for 16 px favicons.

### Usage
Use primary on white or canvas; reverse on midnight; monochrome for single-color contexts. Do not stretch, rotate, add gradients, shadows or rearrange the chevrons. The outlined wordmark uses Inter Display Bold as a close match to the concept.

## Color system
- Cobalt: #344BD4 — Primary actions and brand
- Midnight: #18223B — Headlines, dark backgrounds
- Canvas: #EEF0F5 — Light backgrounds
- Steel: #A6B3D5 — Decorative accents
- White: #FFFFFF — Cards and inverse text
- Muted: #526078 — Secondary text
- Border: #D5DBE8 — Dividers
- Success: #087A55 — Completed / passed
- Warning: #925500 — Approval / attention
- Danger: #B42336 — Failed / rejected

### Accessibility
Use white on cobalt, midnight on canvas, muted on white. Steel is decorative, not body text. In dark mode use #F4F6FC text on #18223B and #A9B6FF for links and focus. Pair status colors with labels and icons; verify WCAG AA in implementation.

## Typography & layout

### Display / Manrope
700–800; hero 64/68 desktop, 40/44 mobile; section headings 36/42; page titles 28/34. Use tight but readable tracking (-0.03em on large headlines).

### Interface / Inter
400–600; body 16/24, UI 14/20, labels 12/16. Use semibold for controls and medium for navigation.

### Technical / IBM Plex Mono
400–500; 13/20 for logs, hashes, code, timestamps and run counts. Enable tabular numbers for metrics.

### Grid & spacing
4px base; 8, 12, 16, 24, 32, 48, 64, 96px spacing. Marketing max width 1200px, 12 columns, 24px gutters. App cards 16–24px padding. Radius 8px controls, 12px cards, 16px large panels.

### Fonts
All three are available under SIL OFL 1.1. Obtain from Google Fonts or upstream repositories; self-host with license notices. No font binaries included.

## Product design

### Navigation
Keep Chat, Jobs and Keys as the three tenant destinations. Use a quiet sidebar, active cobalt tint, and an instance health indicator.

### Chat & approvals
Show plan, grants, sample input/output, reconciled counts and exact manifest before pinning. Primary action: Approve & pin. Secondary: Review code. Keep reject and change-plan actions accessible.

### Jobs & Keys
Use dense but readable tables, explicit status, version/digest, schedule, last run and receipts. Keys show destination, scope and rotation/revocation controls; never expose secrets.

### Interaction
Buttons 40px minimum height, visible 2px focus ring with 2px offset, keyboard navigation, reduced motion. Use 16–20px outline icons with consistent 1.75–2px strokes. Never communicate approval or failure by color alone.

### Dark mode
Midnight base, #222E48 cards, #43516E borders, #F4F6FC text. Keep cobalt buttons with white labels; use pale cobalt for links.

## Marketing & distribution

### Website hierarchy
Hero: Intelligent setup. Predictable execution. Primary CTA: Install Errand. Secondary: View on GitHub. Follow with Ask / Review / Pin / Run, architecture, evidence, and operator guide.

### Imagery
Use actual UI, code, receipts and architecture diagrams. Cobalt chevrons may appear as restrained graphic motifs. Avoid robots, sparkles, stock photography and generic node clouds.

### Distribution
Use the square cobalt tile for GitHub and favicons; the 1200 × 630 social card for link previews. Use SVG logos for web and PNG for raster-only surfaces.

## Implementation & governance

### Asset package
logos/ contains outlined SVG and transparent PNG lockups and symbols; icons/ contains app tiles and ICO; social/ contains avatar and share card; tokens/ contains CSS and JSON.

### Release checklist
Verify contrast, small-size legibility, keyboard focus, dark mode and responsive layouts. Check all marketing claims against current evidence. Keep logo masters unchanged and version design tokens with the application.

### Open decisions
The visual direction is approved; exact vector geometry, Inter Display wordmark, supplemental status colors and sizing rules are proposed implementation decisions. Trademark clearance has not been performed. The existing app has not been modified or audited for compliance.