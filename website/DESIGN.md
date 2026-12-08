# Design of the documentation site

Read this before changing `src/css/custom.css` or anything in `src/components/`. It is what
keeps the site from drifting back to the Docusaurus defaults.

## Where the look comes from

No reference site was named. The model is a printed military map sheet and the plugin's own
output: the page is the map's land colour, rules are its water colour, the accents are
APP-6's affiliation fills, and the lettering is a condensed grotesque like the marginalia of
a 1:50 000 sheet. The screenshots and the playback loop carry the page; decoration does not.

## Colour

Two colours plus greys, all as CSS variables on `:root` in `src/css/custom.css`.

| Token | Light | Dark | From |
|---|---|---|---|
| `--so-paper` | `#f2f3f0` | `#0c1113` | Land in the OpenFreeMap Positron base map the screenshots show |
| `--so-surface` | `#ffffff` | `#141b1f` | Code blocks, the lightbox |
| `--so-wash` | `#e6e9e7` | `#1b2428` | Inline code, table heads, admonitions: a lightness shift, no border |
| `--so-rule` | `#c2c8ca` | `#2c383e` | Water in the same base map: every line and frame |
| `--so-ink` | `#10181c` | `#e6ecee` | Text |
| `--so-ink-2` | `#46535a` | `#9fadb3` | Captions, table heads; never below 14 px |
| `--so-friend` | `#80e0ff` | `#80e0ff` | APP-6 friend fill, the logo's colour: fills and marks, with ink on top |
| `--so-friend-ink` | `#00627f` | `#80e0ff` | Links and anything cyan that is text |
| `--so-hostile` | `#ff8080` | `#ff8080` | APP-6 hostile fill: the "not yet" marks in status lists, nothing else |

Cyan is a fill in a few places (the logo, the active sidebar row, the primary button, the
marker under a figure). It is not applied to every heading, rule and icon.

## Type

- **Archivo Variable** (`@fontsource-variable/archivo`, self-hosted, weight 100–900, width
  62–125 %). One family, used at two widths: headings condensed and heavy, text at normal
  width. A condensed grotesque is what map margins and APP-6 unit labels are set in.
- **IBM Plex Mono** (`@fontsource/ibm-plex-mono`, 400 and 500) for code, date-time groups,
  grid references, SIDCs and figure captions: the things a staff officer would type.
- No font is loaded from a third party at run time.

| Use | Size | Weight | Width |
|---|---|---|---|
| Landing headline | `clamp(2.75rem, 6.2vw, 5.5rem)`, line height 0.94 | 800 | 68 % |
| `h1` on a page | 2.75rem | 800 | 75 % |
| `h2` | 1.75rem | 750 | 82 % |
| `h3` | 1.2rem | 650 | 100 % |
| Text | 17 px, line height 1.6 | 400 | 100 % |
| Captions, mono | 13–14 px | 400 | |

## Space and shape

- Spacing on an 8 px scale (4 as the half step): 4, 8, 16, 24, 32, 48, 64, 96.
- Radius 2 px on buttons, inputs and code; 0 on images, frames and tables. Map sheets have
  square corners.
- Content is separated by space first, then by the wash, then by a 1 px rule. No shadows.
- Text column at most 46rem; the landing page at most 78rem.

## Pieces

- `<Shot src alt />` (`src/components/Shot`): a screenshot in a 1 px frame with its caption
  in mono below; a click opens it full size. `narrow` keeps a panel or dialog crop at its
  own width; `<Shots>` puts two or three of those side by side.
- The landing pieces (`src/components/Landing`): `Hero` with the playback loop in a map-sheet
  frame (corner ticks, a marginal caption), `Tour` rows of text beside a real screenshot,
  alternating sides. No row of big numbers: a measurement is a sentence in the text. The
  loop does not start by itself when the reader prefers reduced motion.
- Both `website/docs/index.md` and the frozen release's `index.md` are built from these
  pieces; each says only what is true for its version.

## Avoid

- Centred hero over three icon cards; cards with a coloured left border; all-caps eyebrow
  labels; a version pill above the headline; gradient text; glow; drop shadows.
- Indigo or violet anything; a cream page with a serif headline and sage accents.
- Emoji or stock icon sets as decoration; hover-scale and scroll-in animations.
- Body text smaller than 16 px or in a pale grey.
- Copy that would fit any product: every heading names something the plugin does.
- Screenshots that are not of the plugin as it is. Retake them with the windowless QGIS
  (`dev/remote/run-local.sh`), 1920 × 1080 at 96 DPI, QGIS's default theme, into
  `static/img/editor/`; `static/img/screens/` belongs to the 0.2.0 docs.
