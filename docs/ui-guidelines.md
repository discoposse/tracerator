# UI shell and tokens

Tracerator pages share one header, one typeface, and one accent. Copy `site/css/tokens.css`, `site/css/shell.css`, and the header in `site/templates/base.html` when Inferencerator or Discoverator should match this app. Keep product names and menus local to each app. Do not copy logos or wordmarks from another product.

## Shell

`app.py` renders every HTML route with `render_page(template, active)`. The template extends `site/templates/base.html`.

The header is a Carbon UI Shell bar:

- Fixed, full width, 3rem tall, white, with a 1px bottom border.
- Product name on the left.
- One menu: Traces, Workflows, Runs, Compare, Study, Docs.
- The current item uses `aria-current="page"` and a 3px accent bar.
- Page actions (for example Delete and Download on a run) go in `{% block header_actions %}`.
- Below 720px the same links move into a menu opened by the header button. It is the same menu, not a second one.

Page content sits in `{% block body %}` inside `#main`. Use `.workspace-shell` or `.traces-shell`. Both share the same max width and padding.

Add a page by creating `site/templates/<name>.html`, extending `base.html`, and returning `render_page` from a route. Pass `active` as the menu id (`traces`, `workflows`, `runs`, `compare`, `study`). A new top-level destination also needs an entry in the `nav` list in `base.html`.

## Tokens

`site/css/tokens.css` is the only place colors are defined. Load it before other stylesheets. `shell.css` is loaded last so shared controls win.

| Token | Value | Use |
|-------|--------|-----|
| `--accent` | `#1f6fd1` | The only accent: links, current menu item, primary buttons, chart series 1 |
| `--accent-hover` | `#1f5faf` | Hover for that accent |
| `--ink` | `#201e1e` | Primary text |
| `--text-secondary` | `#374967` | Supporting text |
| `--bg` | `#f4f6f9` | Page background |
| `--layer` | `#ffffff` | Boxes, header, fields |
| `--border` | `#d5dee8` | Box borders |
| `--error` | `#da1e28` | Form and request errors only |

`--series-1` through `--series-5` are the chart palette. They stay inside the blue and neutral range.

Carbon names (`--cds-background`, `--cds-text-primary`, `--cds-border-interactive`, and the rest) alias these tokens. Do not introduce a second hex for the same role.

## Controls

- Type is IBM Plex Sans. Monospace is only for `pre`, `code`, and `kbd`.
- Corners are square (`--radius: 0`). Do not use pill shapes.
- Primary action: `.btn`. Secondary action: `.btn-ghost` or `.btn.ghost`.
- Fields use the shared input, select, and textarea rules in `shell.css`.
- Empty: `.empty-state`. Loading: `.loading-state`. Error: `.error-banner`.
- Section titles use `.section-label` at 14px, weight 600, in the ink color. Do not add a small label above a heading.
- Boxes are white with a 1px border. Walkthrough nodes (`.flow .nd`) and replay-map nodes use that box. Wires are dashed and use the accent.

## Do not

- Add a header, nav, or menu to a page template. The shell is the menu.
- Add orange, green, purple, or a second blue as an accent.
- Add gradients, pill shapes, or eyebrow labels.
- Put a monospace font on labels. File names in prose can stay in the sans face; code samples stay in `code`.
