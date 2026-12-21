# Design

How the site looks, so every change stays consistent. The tokens are in `web/static/tokens.css`, site-wide layout and type in `web/static/site.css`; components come from [Basecoat](https://basecoatui.com), vendored in `web/static/basecoat/`. Read this before changing any template or style.

## Feel

A family archive, not an app. Warm paper, dark ink, one rust accent. Quiet and readable first; the photo of the subject is the only bold thing on the homepage.

## Rules

1. **Tokens only.** Use the colours, sizes, spacing and radii in `tokens.css`. Don't add a hex value, font or spacing step in a template; add it to `tokens.css` and this file first, if it's truly needed.
2. **Rust means "you can act here".** Links, primary buttons and the selected tab or chip. Never for decoration, headings or icons.
3. **Two typefaces, two jobs.** Serif (`--serif`) for headings, the subject's words and our prose. Sans (`--sans`) for navigation, buttons, chips, counts and form fields.
4. **Three surfaces, three meanings.**
   - *Card* (`--surface`, `--line` border): one thing to open or read, such as a topic or a page.
   - *Panel* (`--panel`, `--r-lg`): a group of related controls, such as family chips.
   - *Folder* (`--panel`, `--panel-edge`, a tab on top): a bundle, and only a bundle.
5. **Plain words.** "Bundle 3, sheet 17, back", never `B3-S17-P2` in visible text. Codes stay in URLs.
6. **Prose stays under `--measure`.** Long lines of serif text are hard to read.
7. **Basecoat first.** Use its `btn`, `badge`, `card`, `input`, `tabs` markup and `data-variant`s before writing new CSS. New CSS is for layout and for the folder.
8. **No template chrome.** No all-caps labels, no labels above every heading, no arrows on links, no entrance animations, no shadows except the folder hover. Motion only in answer to a click.
9. **Works for everyone.** Usable on a phone at 390px wide; visible keyboard focus (Basecoat's ring); the page works without JavaScript except the year filter and tabs, which degrade to showing everything.

## Components

| Use | Markup |
| --- | --- |
| Primary action | `<a class="btn">` (rust) |
| Secondary action | `<button class="btn" data-variant="secondary">` |
| Suggested question | `<a class="btn" data-variant="outline" data-size="sm" href="/ask?q=…">` |
| Person chip | `<a class="badge" data-variant="outline">` on a panel |
| Topic index | Basecoat `tabs`, vertical on desktop, row on a phone that scrolls off the screen's edge, cutting a tab mid-word to show there are more |
| Bundle | `.folder` with `data-tab="<years>"`, the years from its title ("Undated" if none) |
| Year filter | `.years`: the year strip (`--text-xs` labels), then Undated and All years buttons; `hidden` until `home.js` runs |
| No scan to show | `<p class="meta no-scan">` under the page's heading, then `.spread.no-scan`: one column of text |
| Footer (public version only) | `footer.foot`: one `.meta` line saying who made the site |
| Facts line | `dl.facts`: serif numbers over sans labels, computed from the index |
| Preview bar (public version, before launch or seen by family) | `div.notice` under the header: one `<p>` on the panel colour, then an outline `btn` back to the full site for family |
