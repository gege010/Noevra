# Design

## Idea

A quiet page for serious reading. The interface stays neutral and spacious so the question, the report and its evidence are the only things that speak. It should feel like a precise instrument: clean, calm and finished.

The one bold element is the **evidence map**. Every claim is a point, and the surer it is, the higher it stands. Sources lie underneath, and lines join them to the claims they bear on. Nothing else on the page competes with it.

The mark carries the brand: the letter N, whose last stroke holds up a point. The point is a claim, as on the map, and the letter is what holds it up. It is the logo, the browser icon and the lock screen. While agents work, the point lifts off and comes back to rest. The point is the accent colour; on the blue tile everything is white.

The interface follows Apple's Human Interface Guidelines where they apply to a web page: controls float above content, one prominent action per area, grouped lists for settings, menus for what is not needed at first, sheets and a tab bar on phones.

The owner rejected an earlier nautical chart theme as too decorated. Do not bring back themed frames, textures or illustrated controls.

## Colour

Tokens live at the top of `src/static/app.css`.

| Token | Role | Light | Dark |
| --- | --- | --- | --- |
| `--page` | Background | `#ffffff` | `#0c0c0e` |
| `--surface` | Panels that group something | `#f5f5f7` | `#18181b` |
| `--raised` | Fields, menus, dialogs | `#ffffff` | `#212125` |
| `--tint` | Segmented controls, quiet buttons, hover | `#e8e8ed` | `#2c2c31` |
| `--ink`, `--muted` | Text | `#1d1d1f`, `#62626a` | `#f5f5f7`, `#a4a4ac` |
| `--glass`, `--glass-edge` | Floating navigation and tools | white at 72% | grey at 66% |
| `--accent` | Links, focus, selection on the map | `#0060c0` | `#6cb2ff` |
| `--accent-fill` | The main action, white text | `#0068d1` | `#0a6cdb` |
| `--supported` | Claim supported | `#0a7a5c` | `#4fcfa3` |
| `--contested` | Claim contested, errors | `#b84a00` | `#ff9f5a` |
| `--unverified` | Claim unverified | `#6e6e76` | `#a4a4ac` |
| `--stale` | Claim out of date | `#7354b0` | `#bda4f2` |

Blue means "you can act on this". Status colours belong to claims, and each status also has its own shape. Text keeps a contrast of at least 4.5:1 on every surface it is used on.

## Type

- **Manrope** is for the interface and headings, set tight at large sizes.
- **Source Serif 4** is for research: a report's question, its text and its passages.
- Fonts are bundled. The PDF uses Manrope and Newsreader, because its library needs `.ttf` files.
- Reading size has three steps, set in Settings.

## Components

- **Glass.** Navigation and tools sit in floating capsules that blur what passes beneath them. The bar behind them has no edge; the page fades out under it. Glass is only for these controls, never for content. It turns solid when the device asks for less transparency.
- **Question field.** The first page is one centred field with one row of controls: add, depth, model and start. The add menu holds documents and instructions, which appear in the field once they are used. The latest report and its map follow below; a first visit shows three example questions and an example map instead.
- **Evidence map** (`evidence-map.js`). Four levels of certainty, and a fifth for claims that were not rated. Before a run rates its claims, and in older reports, the levels count independent sources instead. A larger point has more independent sources. Columns are the sub-questions where there is room, otherwise the points stand in one group. A numbered source with a dark number was used; a faint one was read only. Pointing at a claim, a source or a question lights what belongs to it; lines are solid for support and dashed where a source weakens. The map is one Tab stop, and arrow keys move to the nearest mark.
- **Small map** (`thumb`). A bar for each level, as long as its share of the claims, with contested ones in their colour. It comes from the `map` field of the job list. A stopped run has dashed, empty bars.
- **Lane mark** (`laneMark`). Three points in a row, one for each direction of the search, with one marked.
- **Segmented control.** Depth, report views and short settings share it. A `<select data-segments>` with a few fixed options becomes one; the native select always holds the value. Longer lists open as a menu.
  The selection is one surface that slides to the new choice.
- **Quick search** (`#palette`). Reports and actions from one field, opened by Ctrl or Cmd K. `/` goes to the field of the page.
- **Buttons.** One blue pill for the main action, a grey pill for the alternative, icon and word for tools, blue text for the rest.
- **Progress.** Five bars: filled for done, moving for now, pale for later, with the time since the question was asked.
- **Claim counts.** Under the report title, one tinted label per status that occurs. Each opens the evidence filtered to it.
- **Grouped list.** Settings and connections: label on the left, control on the right, one white panel per subject on the grey dialog. Changes apply at once, so Settings has a close button and no confirmation.
- **Citation.** A small round number that opens its passage. Pointing at it or focusing it previews the passage in place.
- **Change list.** On the method page, a removed sentence is struck through; a corrected one shows its new wording below.
- **Passage.** Hangs from its claim on a line that ends in a source point: solid for, dashed against, dotted when it does not settle the claim.

## Layout

One column to ask, two to read. Space and alignment separate things first, a hairline second, a panel only when a group needs to stand apart. While reading, the report views and tools take the place of the top bar, so there is one bar and not two. The report has contents on the left, text, then the map or inspector on the right. Below 1080 pixels the contents fold away and the inspector opens as a sheet, below 860 columns stack, below 640 controls fill the width, Ask, Library and search move to a floating bar at the bottom, and settings rise as a sheet. Touch targets are at least 40 pixels high, apart from links inside text and segments in the depth control.

Buttons, search and segments are pills. Fields have 12 pixel corners, menus 16, panels and dialogs 24 to 36. Shadows are only for things that float: navigation, the question field, menus, dialogs, messages.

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
- A click outside a dialog closes it, except the lock.
- An edited plan survives a reload. A key is never saved with it.
- Notes and pins stay in the browser.
