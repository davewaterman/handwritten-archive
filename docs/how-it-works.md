# How the archive works

The rules behind the code: where things live, how pages are named, and how handwriting becomes text. The vocabulary is in [GLOSSARY.md](../GLOSSARY.md).

## Data layout

The code holds no writings. It reads them from a data folder (`ARCHIVE_DATA`, default `data/`) and the scans from a files folder (`ARCHIVE_FILES`, default `files/`).

```
Data folder (a private git repo)
  person.yaml                       whose writings these are: name, years
  bundles.yaml                      bundle ID → label, title, notes
  context.md                        people, places and habits, to help the model read
  overview.md                       the homepage's introduction
  public-overview.md                the public version's, written from public pages only
  public-context.md                 background for the public guide, likewise
  public-overview/approved.yaml     which wording of those two the curator approved
  initials.yaml                     the private people named, and every way each is written
  names-found/B3.json               names and contact details found on each page
  publish.yaml                      which Railway project to publish to, and who made the site
  public-rules.md                   what strangers may see, in the curator's words
  public-decisions.yaml             the curator's own verdicts on single pages
  vetting/B3.json                   each page's verdict, with reasons and quotes
  transcriptions/B3/B3-S17-P1.md    one file per page: YAML frontmatter and text

Files folder (on a drive, backed up)
  inbox/                            scans and photos, before ingest
  scans/B3/B3-S17-P1.jpg            sheet 17, front
  scans/B3/B3-S17-P2.jpg            sheet 17, back
  site/                             the built index and web-size images
  site/public/                      the same for the public version, approved pages only
  redacted/                         each page's public text, rebuilt from the above
```

`sample/` in this repo is a data folder in the same layout, with invented writings.

## Page IDs

`B<bundle>-S<sheet>-P<1|2>`, e.g. `B3-S17-P1`. A sheet is one piece of paper and a page is one side of it: `P1` is the front, `P2` the back. Bundles and sheets are numbered from 1 in the order they sat in the box. A blank back is dropped, so its `P2` doesn't exist, and no other ID changes.

### Who assigns IDs

The `ingest` command, never a person. The scanner saves every batch into `inbox/`. When a bundle is finished, `ingest`:

1. gives it the next bundle number;
2. orders the scans by capture time and numbers the sheets from duplex pairs (front, back, front, back…);
3. reserves a sheet number wherever a placeholder card was scanned. Photos of sheets too fragile to feed fill those slots in order, whether they arrive with the bundle or later;
4. drops clearly blank backs (anything doubtful stays), moves everything into `scans/B<n>/` under its final name, and adds the bundle to `bundles.yaml`.

IDs are permanent. A rescan replaces the image and keeps the ID, and the old image is kept aside.

## Scan check

`ingest` ends with a scan check, and `archive check B3` runs it again. It flags:

- **blank**: a front with nothing on it;
- **skewed**: a page tilted 1.5° or more, measured from the paper's edge. Where no edge shows, the lines of writing must be tilted 5° or more, because his handwriting drifts uphill on straight scans;
- **missing**: a sheet with no front, a photo still to come, an image that won't open, or a side much shorter than its other side (cut off by a jam).

Some pages carry their own page numbers. When neighbouring numbers skip, repeat or run backwards, `transcribe` warns of a missed sheet or a stack fed upside down. It never renumbers anything.

## Transcription file

```markdown
---
id: B3-S17-P1
bundle: B3
page_number: null        # the page's own number, if it has one
date_estimate: "2006 (from tab)"
author: subject          # subject | other | mixed
kind: writing            # writing | printed | diagram | drawing | scratch
incidental: false        # true = described in one line, not transcribed
tags: [family, garden]
uncertain_words: 3
reviewed: false          # true once corrected by hand; never overwritten
---
The tomatoes came in [early?] this year…
```

## Transcription conventions

His line breaks, wording, grammar and punctuation stay as written. The exceptions are small and deliberate:

- Plain misspellings of ordinary words are corrected ("benifits" → "benefits"): readers come for the meaning, and misspellings hide pages from search.
- A weekday run into am/pm ("Satpm") is written "Sat PM".
- Names he misspelled are corrected from a "Name spellings" list in `context.md`.

Everything else is marked, not changed:

| Mark | Meaning |
| --- | --- |
| `[word?]` | a guess |
| `[illegible]` | couldn't be read |
| `~~word~~` | crossed out, when the line still reads correctly without it |
| `[margin: …]` | a note in the margin |
| `[other: who] … [/other]` | someone else's words on a mixed page |
| `[diagram: a → b → c]` | writing laid out with arrows or boxes |
| `[drawing: …]` | a picture, described |
| `[incidental: …]` | a page he didn't write, described in one line |
| `[scratch: …]` | unlabelled sums or doodles |

### Incidental pages

Many sheets are scrap: an ad or a listing he wrote on the back of. A printed side is incidental only when he wrote on the other side. A printed sheet with nothing of his on it was kept for its print, so the print is transcribed. Routine paperwork (a bill, a receipt, junk mail) is always incidental. Incidental pages can be read on the site, as context for the other side, but they're left out of search and the guide. They aren't on the public site unless the curator decides otherwise.

### Context

Every transcription call carries `context.md`, a short guide to the people, places and habits that recur in his pages, so the model recognises names in hard handwriting. `archive context --suggest` drafts additions from the transcriptions so far. Nothing is added until a person has checked it, because a wrong name there would be read into unclear handwriting.
