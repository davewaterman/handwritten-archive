# CLAUDE.md

The code for a family archive of handwritten writings: a pipeline (`pipeline/`) and a site (`web/`).

## Private data

This repo is public. The writings are in a separate private repo, reached through `ARCHIVE_DATA` in `.env`.

- Never put real writings, scans, family names or private facts in code, prompts, tests, docs or commit messages. Use the invented people in `sample/` and `tests/`.
- Prompt background comes from the data folder at run time, never from the code.

## Commands

- `uv run pytest`: the tests. They need no data, scans or API key.
- `uv run archive sample`: the site on the invented archive. Use it to check any change to `web/`.
- `docs/MANUAL.md`: every other command, and deploying.

## Before you change things

- Read `GLOSSARY.md` and use its terms. `docs/how-it-works.md` has the page ID and transcription rules, and `docs/adr/` the recorded decisions.
- Before changing any template or style under `web/`, read `docs/design.md` (tokens, components, rules).
- Search and the guide read only `indexed_pages`, `page_search` and `passages`. Never give them another way to reach a page.
