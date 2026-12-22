# Design

## Idea

Surveyors fix a point by sighting it from several known positions. Noevra does this with claims: sources are stations, passages are sightlines, and a claim holds where they meet. The interface is a survey chart, printed for day and for night.

The one bold element is the **evidence map**: a triangle whose corners are the three search lanes. Everything around it stays quiet.

## Colour

Tokens live at the top of `src/static/app.css`.

| Role | Day chart | Night chart |
| --- | --- | --- |
| Sheet (page) | `#f0f5f4` | `#0f2129` |
| Panel | `#ffffff` | `#162c35` |
| Ink | `#17303b` | `#e3edec` |
| Pen (actions, position) | `#b5135f` | `#f272ab` |
| Supported | `#0b6b5d` | `#5cc9b4` |
| Contested | `#b8440e` | `#f2935c` |
| Unverified | `#647579` | `#9db3b7` |
| Out of date | `#6a5a8c` | `#b9a6e0` |

Magenta is the overprint colour on nautical charts. It marks what the person can do and where they are, and nothing else. Status colours are only for claims, and each status also has its own shape.

## Type

- **Source Sans 3** speaks for the interface.
- **Source Serif 4** speaks for sources and reports. If it is in serif, someone wrote it as research.
- Fonts are bundled. The PDF uses Manrope and Newsreader, because its library needs `.ttf` files.
- Reading size has three steps, set in Settings.

## Elements

- **Evidence map** (`evidence-map.js`). A filled station was used by a claim; a hollow one was read but not used. Lines appear only for passages that support or weaken. Pointing at a claim lights its sightlines; choosing one opens its card.
- **Scale bar.** Progress is drawn as a map scale: solid for done, hatched for now, open for later.
- **Passage.** Serif text with a coloured rule on the left that shows what it does to the claim.
- **Inspector.** Choosing a citation opens the passage beside the text. On small screens it rises as a sheet.

## Layout

One column to ask, two to read. The report has contents on the left and the map or inspector on the right. Below 1080 pixels the contents fold away, below 860 columns stack, below 560 controls fill the width. Touch targets are at least 40 pixels high, apart from links inside text.

## Words

Plain verbs and sentence case. A button names what happens, and the message afterwards uses the same word. An error says what went wrong and what to do.

## Avoid

All-caps labels above headings, middle dots between facts, arrows on links, monospace labels, rows of identical cards, gradients, invented scores, decorative motion. Motion answers an action and stops when the person asks for less of it.

## Behaviour to keep

- Fields keep their text when a request fails.
- Leaving a running investigation does not stop it. Returning resumes it.
- Tabs, menus and dialogs work by keyboard: arrows, Home, End and Escape. Focus returns to where it was.
- Changing defaults affects the next investigation, not one being prepared.
- Deleting asks first and names the question.
- Notes and pins stay in the browser.
