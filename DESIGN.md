# Design

## Idea

Surveyors fix a point by sighting it from several known positions. Noevra does this with claims: sources are stations, passages are sightlines, and a claim holds where they meet. The interface is a **nautical chart**, printed for day and for night.

- **Land** is fixed ground: the top bar and dialog headers.
- **Water** is what is being surveyed: the page, the maps, the depth control. Deeper water is darker.
- **Magenta** is the overprint: what the person can do and where they are, and nothing else.

The bold element is the **evidence map**. New components should be something a chart already has, and must carry information. If a chart part would only decorate, leave it out.

## Colour

Tokens live at the top of `src/static/app.css`.

| Token | Role | Day | Night |
| --- | --- | --- | --- |
| `--sea` | Page | `#e3eff4` | `#0a1922` |
| `--sheet` | Paper: reports, forms, dialogs | `#fbfdfd` | `#112733` |
| `--shoal`, `--mid`, `--deep` | Water, shallow to deep | `#d3e6ee` to `#8fc0d3` | `#173543` to `#275c70` |
| `--land` | Navigation and dialog headers | `#f2dfa4` | `#2a2617` |
| `--ink` | Text, frames, the chosen segment | `#14262f` | `#e9f1f2` |
| `--pen` | Links, focus, position | `#a80f57` | `#f78fbd` |
| `--pen-fill` | Filled actions, white text | `#a80f57` | `#c02f79` |
| `--supported` | Claim supported | `#0a6656` | `#62cfb8` |
| `--contested` | Claim contested, errors | `#ad3f0b` | `#f59b62` |
| `--unverified` | Claim unverified | `#566b74` | `#a3bac2` |
| `--stale` | Claim out of date | `#64548a` | `#bfade6` |

Status colours belong to claims, and each status also has its own shape. Text keeps a contrast of at least 4.5:1 on every surface it is used on.

## Type

- **Source Sans 3** is for controls and explanations.
- **Source Serif 4** is for titles, questions and everything read as research.
- **Serif italic figures** are for counts and reference numbers, like soundings on a chart.
- Fonts are bundled. The PDF uses Manrope and Newsreader, because its library needs `.ttf` files.
- Reading size has three steps, set in Settings.

## Components

- **Neatline.** The graduated border under the top bar, under dialog headers and around framed maps. Nowhere else.
- **Evidence map** (`evidence-map.js`). A filled triangle is a station a claim used, with its reference number; a hollow one was read but not used. Water deepens toward the centre, where a claim is seen from every side. Lines appear only for passages that support or weaken.
- **Small map** (`thumb`). The same drawing for a library row, from the `map` field of the job list. A stopped run is an empty dashed triangle.
- **Lane and reading marks** (`laneMark`, `readMark`). A triangle with one corner marked, and a three-step gauge: excerpt, abstract, full text.
- **Depth.** Three radio buttons over a sea floor. A lead line drops to the chosen depth, and the contours behind the first page number the searches that depth allows.
- **Buttons.** One pointed magenta button for the way forward on a page. Ink for finishing a dialog, outline for the alternative, icon and word for tools.
- **Segments.** A `<select data-segments>` with a few fixed options becomes a row of radio buttons. Longer lists open as a menu. The native select always holds the value.
- **Position fix.** A circle around a point marks the current place in navigation, settings and contents.
- **Scale bar.** Run progress: filled for done, hatched for now, open for later.
- **Track.** What the agents did, as waypoints on a line.
- **Claim strip.** One mark per claim under the report title. Each opens its claim.
- **Citation.** A small flag that points back at its sentence.
- **Passage.** Hangs from its claim on a line that ends in a station: solid for, dashed against, dotted when it does not settle the claim.
- **Caution area.** A dashed magenta outline for reservations, failures and open questions.

## Layout

One column to ask, two to read. The report is one sheet with index tabs: contents on the left, text, then the map or inspector on the right. Below 1080 pixels the contents fold away and the inspector opens as a sheet, below 860 columns stack, below 640 controls fill the width. Touch targets are at least 40 pixels high, apart from links inside text and the marks in the claim strip, which also exist as cards.

Corners are 2 pixels. Shadows are kept for paper lying above the water: the question form, the report sheet, menus and dialogs.

## Words

Plain verbs and sentence case. A button names what happens, and the message afterwards uses the same word. An error says what went wrong and what to do.

## Avoid

All-caps labels above headings, middle dots between facts, arrows on links, monospace labels, rows of identical cards, coloured rules down the side of a card, gradients for mood, invented scores, decorative motion. Motion answers an action and stops when the person asks for less of it.

## Behaviour to keep

- Fields keep their text when a request fails.
- Leaving a running investigation does not stop it. Returning resumes it.
- Tabs, menus and dialogs work by keyboard: arrows, Home, End and Escape. Focus returns to where it was.
- Changing defaults affects the next investigation, not one being prepared.
- Deleting asks first and names the question.
- Notes and pins stay in the browser.
