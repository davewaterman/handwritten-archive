# Handwritten Archive

When my father, Stephen, died in 2026, he left a box of handwritten pages: journals, lists, letters, drafts, notes on the backs of other things. There were more than 2,600 of them, loose, in handwriting that is hard to read.

I wanted us to be able to read him. This is the code that turned the box into a private website where his family can browse every page beside its scan, search his words, and ask questions answered only from what he wrote, with each quote linked to the page it came from.

The code is public, but the corpus of writing isn't in this repo to protect the privacy of the family. The screenshots show a small invented archive that comes with the code: Walter Ashby, who repaired boats and never existed.

![The sample archive's homepage: an introduction to Walter and what he wrote about](docs/images/home.png)

## Built for one family

This was built for a small audience: one family, reading one person. The goal was to get his writing online and searchable, simply and soon, not to build a production-grade public app. Where a choice came down to simple or robust, I took simple:

| Instead of | It has | Fine here because |
| --- | --- | --- |
| Accounts and passwords | A signed invite link for each relative | There are only a few people to invite, and a lost link is quick to replace |
| A database server and a vector database | One SQLite file, rebuilt and uploaded whole | Only the pipeline writes to it, and there are a few thousand pages |
| An admin site for corrections | Text files and a handful of commands | One person looks after it |
| A job queue | Commands that pick up where they stopped | Each bundle only has to be transcribed once |
| Several servers and monitoring | One small service | If it's down for an hour, nobody is harmed |

The care went where the family would notice it: faithful transcription, the scan beside every page, answers that cite their source, and keeping private pages private.

## Try it

You need [uv](https://docs.astral.sh/uv/). No API key or other data is needed.

```
git clone https://github.com/davewaterman/handwritten-archive
cd handwritten-archive
uv run archive sample
```

It prints a link that opens the site on your own machine. Set `ANTHROPIC_API_KEY` to turn on the guide, which also downloads a small embedding model. `uv run pytest` runs the tests.

### Use it for someone in your family

Nothing in the code is tied to my father. An archive is a data folder (`ARCHIVE_DATA`) and a folder of scans (`ARCHIVE_FILES`), and `person.yaml` in the data folder says whose writings they are. `sample/` shows the layout, and the [manual](docs/MANUAL.md) covers the rest, from scanning to putting the site online.

One thing to change by hand: the site and the prompts say "he" and "his".

## How it works

```mermaid
flowchart TD
    box["The box<br/>28 bundles of loose sheets"] -->|"sheet-fed scanner"| ingest["<b>Ingest</b><br/>number sheets, drop blank backs,<br/>flag bad scans"]
    ingest --> screen["<b>Screen</b> · Claude Haiku<br/>turn upright, set aside ads and bills"]
    screen --> transcribe["<b>Transcribe</b> · Claude Sonnet<br/>text, date, tags, uncertain words"]
    people["Family background notes<br/>checked by a person"] --> transcribe
    transcribe --> files[("One Markdown file per page<br/>private git repo")]
    files --> build["<b>Build</b><br/>keyword index, passages, embeddings"]
    build --> db[("SQLite<br/>one file")]
    db --> site["<b>Site</b> · FastAPI<br/>browse and search"]
    db --> guide["<b>Guide</b> · Claude Sonnet<br/>cited answers"]
```

### The pipeline

Each sheet gets a permanent ID from its place in the box: `B3-S17-P2` is bundle 3, sheet 17, back. A command assigns the IDs from the order of the scans, so nobody types one. It also checks every scan for blank, crooked or missing pages while the paper is still at hand.

A cheap model then looks at both sides of each sheet together. For Stephen's writings, many pages were ads or bills he happened to write on the back of, and those get one line of description instead of a full transcription. The rest go to a stronger model along with notes on the people and places he wrote about, which help it read the names.

The transcription marks what it isn't sure of: `[river?]` is a guess and `[illegible]` is a gap. Those marks stay in the text, and the scan is always beside it. The full rules are in [how it works](docs/how-it-works.md).

![A page of the sample archive: the scan on the left, its transcription on the right](docs/images/page.png)

### Search

![Searching the sample archive for "heron"](docs/images/search.png)

Search uses SQLite's built-in full-text index, with filters for bundle, topic and year. The year comes from the model's estimate, so a page marked "2010s" turns up for any year from 2010 to 2019.

### The guide

![The guide answering a question about the boat, with links to the pages it quotes](docs/images/ask.png)

For each question, the guide finds pages two ways, by meaning (embeddings) and by keyword, and merges the two rankings. The best pages go to Claude whole, with rules: answer only from these pages, quote him exactly, cite the page after every claim, and say so when the pages don't cover something. It speaks about him, never as him.

The pages it reads are listed under each answer, so anyone can check it against the paper.

## Decisions

- **Scan everything, sort later.** Nobody can judge a page at scanner speed, and a skipped sheet is lost for good.
- **Test the models on his handwriting.** I corrected five pages by hand and scored the models against them. Claude Sonnet got 4.1% of words wrong and Opus 6.3%, at less than half the price per page. While the accuracy was high, the scan stays beside the text in the UI so a reader can see the source of truth. Two local models were tested and rejected; they read about two-thirds as well on early samples, and didn't mark their guesses.
- **Plain files are the source of truth.** Every page is a Markdown file in git. The database is rebuilt from them, so a correction is an ordinary edit with a history.
- **One SQLite file, no vector database.** About 5,400 passages fit in memory and are compared with NumPy in one step.
- **One rule for what can be seen.** The pipeline and the site share the code that decides whether a page is shown or searchable. A withheld page never gets into the database, so the site has nothing to leak.
- **Invite links, not accounts.** Each relative gets a signed link that can be revoked on its own. There are no passwords to forget. This helps keep the app simple.
- **Server-rendered pages.** The site is FastAPI and Jinja with a little JavaScript, and reads well on a phone.

## What it cost

| | |
| --- | --- |
| Pages | 2,661, from 28 bundles |
| Claude API, trials and reruns included | about $51 |
| of which transcription | about $45 |
| of which screening | about $2 |
| Scanner | $400, to be resold |
| Hosting | one small Railway service |

## In the repo

| | |
| --- | --- |
| `pipeline/` | ingest, scan check, screening, transcription, overview, vetting, index build |
| `web/` | the site, search, the guide, invite links |
| `sample/` | the invented archive |
| `tests/` | the tests, which need no data, scans or API key |
| `docs/` | [how it works](docs/how-it-works.md), [operating manual](docs/MANUAL.md), [scanning checklist](docs/scanning-checklist.md), [design](docs/design.md), [decision record](docs/adr/0001-python-for-pipeline-and-site.md) |
| `GLOSSARY.md` | what the words mean here |

## License

The code is under the [MIT License](LICENSE). My father's writings aren't part of this repo and aren't covered by it.
