# Sample archive

A small invented archive, so the site can be run and tested without anyone's private papers. Walter Ashby never existed, and no page here is taken from a real one.

```
uv run archive sample
```

It has the same layout as a real data folder (`ARCHIVE_DATA`): `person.yaml`, `bundles.yaml`, `context.md`, `overview.md` and a transcription for each page. `public-decisions.yaml`, `initials.yaml` and `publish.yaml` shape its public version: one page held back, four names replaced, and a footer. The scans aren't stored: `pipeline/sample.py` draws them from the transcriptions each time, so every picture matches its words.

`person.yaml` says whose writings these are. In the frontmatter, `author: subject` means that person, here Walter.

The handwriting font is Reenie Beanie by James Grieshaber, under the SIL Open Font License (`fonts/OFL.txt`).
