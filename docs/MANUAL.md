# Operating manual

The commands you run, and when to run them. Run everything from the repo folder:

```
cd ~/Code/handwritten-archive
```

The drive with the scans needs to be mounted.

### Set up (once)

An archive is two folders outside this repo. Say where they are in `.env`, which is never committed:

```
ARCHIVE_DATA=~/path/to/data
ARCHIVE_FILES=/Volumes/<drive>/<folder>
SITE_URL=https://<the site's address>
ANTHROPIC_API_KEY=…
```

- `ARCHIVE_DATA` (default `data/` here) is everything written about the archive: the transcriptions, `person.yaml`, `context.md`, `bundles.yaml`, the overview and the Railway project (`publish.yaml`). Where this manual says `data/`, it means this folder. Keep it in a private git repo of its own and commit changes there.
- `ARCHIVE_FILES` (default `files/` here) is for big files: `inbox/`, `scans/` and the built `site/`.

Start by creating `person.yaml` in your data folder, which says whose writings these are:

```yaml
name: Walter            # as the site calls him
surname: Ashby
years: 1931–2009
full_name: Walter Ashby # optional, shown under the homepage photo
photo_alt: Walter at the workbench   # optional, describes the photo
```

The homepage photo, if you have one, goes in `site/photo.webp`.

---

## Scanning

### Print placeholder cards (once)

```
uv run archive card
```

Writes `placeholder-card.pdf`: a letter-size page that is mostly a solid black panel. Print a few on the home printer, single-sided. A card goes into the stack wherever a sheet is too fragile or thick to feed; `ingest` spots the black panel and keeps that sheet number open, so the PhotoScan photos of the sheet land in the right place in box order. Either side up works, and the cards can be reused.

### Cut a bundle

```
uv run archive ingest
```

Run this **after each bundle is fully scanned**, before you start the next one. Everything in `inbox/` becomes the next bundle (B1, B2…): sheets numbered, blank backs set aside, files moved to `scans/B<n>/`. Nothing is deleted.

- Everything in the inbox counts as **one bundle**, so don't let two bundles pile up there.
- Every photo in the inbox is the photo pile: there are no label photos.
- If it says sheets are still open, the photo pile hasn't been photographed yet. See below.

### Give a bundle a label

If the bundle came with a note on it, such as a Post-it reading "2006", open `data/bundles.yaml` after `ingest` and type what the note says into that bundle's `label`:

```yaml
B2:
  label: '2006'
  ...
  notes: Post-it on the bundle.
```

Keep the quotes, so a year is stored as text. `transcribe` sends the label with every page of the bundle, and the model can use it to date pages that carry no date of their own, giving the label as the basis in `date_estimate`. A date written on the page still wins. Set the label **before** transcribing the bundle; pages already transcribed only pick it up with `transcribe --force`. `notes` is for you and isn't sent. Commit `data/bundles.yaml` afterwards.

### Add photo-pile photos later

```
uv run archive ingest --photos B3
```

Use this when you photograph a bundle's photo pile with Google PhotoScan **after** it was cut. Put only those photos in the inbox (front, then back, for each sheet), then run this with the bundle's number. They fill the placeholder slots in order.

### Back up to the NAS

```
rsync -rt <ARCHIVE_FILES>/scans <folder on the NAS>/
```

Run this **at the end of every scanning session**. It copies new and changed scans to the NAS. It never deletes anything there.

---

## Transcribing

### Transcribe a bundle

```
uv run archive transcribe B3 --model claude
```

Run this after a bundle is cut (and labelled, if it has a label). It writes one file per page to `data/transcriptions/`. Claude Sonnet is the model, chosen over Opus in a trial on hand-corrected pages.

- It needs `ANTHROPIC_API_KEY` in `.env`.
- Each sheet first gets a cheap screening call (Claude Haiku) that turns its sides upright and sets aside blank sides and incidental printed matter. The rest go to Sonnet.
- It prints the cost at the end and logs it in `data/usage.tsv`. Sonnet came to about $0.016 a page in the trials, so a 200-page bundle is a few dollars.
- If it stops partway, run the same command again: pages already transcribed are skipped.
- It takes one bundle at a time. With several waiting, run it once for each, or in one go:

  ```
  for b in B3 B4 B5; do uv run archive transcribe $b --model claude; done
  ```

  The bundles are independent, so the order doesn't matter, and any bundle already done is skipped page by page.
- It ends with a page-number check, warning where neighbouring pages' printed numbers skip, repeat, or run backwards.

### Bundle titles

Each `transcribe` run ends by naming the bundle from its pages, in `title` in `data/bundles.yaml`:

```yaml
B5:
  label: null
  title: 2011 · Garden plans, family, letters, music
  title_auto: 2011 · Garden plans, family, letters, music
```

The years come from the pages' date estimates, with separate stretches listed apart (`2006, 2024–2025`). The words after them come from one quick, cheap model call. Incidental and withheld pages are left out. The Drive copy names each bundle's folder by its title, or by its label if it has no title.

`title` is separate from `label`. The label is only what was written on the bundle itself, and it is sent with every page as dating evidence. Leave it empty when the bundle carried no note.

To change a title, edit `title` and commit `data/bundles.yaml`. An edited title is never replaced. Delete it to have one made again. To make or refresh titles yourself, for example after updating `data/context.md`:

```
uv run archive title B5
uv run archive title --all
```

### Redo pages

```
uv run archive transcribe B3 --model claude --page B3-S17-P1 --force
```

`--page` limits the run to one page; repeat it for more. `--force` redoes pages already transcribed, for example after adding a label or after a rescan. A page marked `reviewed: true` is never overwritten. Leave out `--page` to redo the whole bundle.

### Withhold a page

Open its transcription, `data/transcriptions/B3/B3-S17-P2.md`, and add `withheld: true` to the frontmatter. It leaves the Drive copy the next time you update it. `transcribe --force` never redoes a withheld page.

`transcribe` ends by listing any page that came back **mostly illegible**. That is usually a blank back where faint writing from the front shows through, mirror-reversed, and was read as writing. Look at the scan. If that's what it is, withhold the page.

---

## The public site

### Vet the pages

Decides which pages strangers may see. First write what may be public and what may not, in your own words, in `data/public-rules.md`: the topics, the people to protect, what to do with other people's work. Then try it on a few:

```
uv run archive vet --sample 60
```

It prints how many came out public, held back and unsure, and what the rest would cost. Read some results in `data/vetting/`, adjust the rules, and try again. When they look right, run it on everything:

```
uv run archive vet
```

Claude checks every page against each rule. If it has a doubt, the page is **unsure** and waits for you. Each result gives the reason, the question for you to decide, and the questionable words. Withheld pages are never sent. Nor are incidental pages: they are held back, since there is nothing of his on them. To publish one anyway, add it by hand to `data/public-decisions.yaml`.

It saves as it goes, so you can stop it and run it again. A rerun only reads pages that are new or have changed. Changing the rules makes every result out of date, so the next run reads them all. If you have already applied a change by hand, holding back the pages it is about, run `archive vet --keep` instead: each unchanged page keeps the verdict it had, and nothing is sent to Claude. A page that has changed since still needs `archive vet`. A page with no up-to-date result is private. It costs about half a cent a page. Use `--page B3-S17-P1` for one page (repeat it for more), or name bundles.

### Decide the unsure pages

Do [List the people](#list-the-people) first, since this page shows the public text. Then:

```
uv run archive decide
```

Open the address it prints. It shows every unsure page, then 20 pages picked at random from the ones called public, one at a time: the scan, the public text with the questionable words highlighted, Claude's reason, and the question for you. Press **P** for public, **H** to hold back, **S** to skip, **B** to go back.

Each decision is saved at once in `data/public-decisions.yaml` and comes before Claude's verdict, so you can stop and start again where you left off. An unsure page you skip stays private; a sample page you skip still counts as public. A decision to publish lasts until the page changes; one to hold back lasts for good.

If the sample turns up a page that shouldn't be public, tighten the rules, run `archive vet` and then `archive decide` again: you get a new sample. The decision page only runs on your machine and is left out of the site's image.

If it says a scan can't be opened and your scans are on an external drive, macOS may be blocking the terminal. Start the command from a terminal on the Mac itself and allow access if asked. Over SSH, first turn on "Allow full disk access for remote users" in System Settings, General, Sharing, Remote Login, then reconnect.

You can also hold a page back by hand. It settles that page only and isn't treated as a rule:

```yaml
B3-S17-P1: {verdict: held back, why: "could hurt someone"}
```

### List the people

```
uv run archive initials
```

Two models read every page for names and contact details (about $10 and fifteen minutes for 2,700 pages), then drafts `data/initials.yaml`. Give it bundle names, like `B3`, to read only those and stop before drafting. The list looks like this, with the people on the most pages first:

```yaml
people:
- name: Edith Ashby
  also: [Edith, Edie]
- name: Otto
public:
- Johnny Cash
```

- `also` is every way the person is written, including their initials if the pages use them. If two entries are the same person, merge them by moving the names into one `also`.
- `only_on` lists the pages where a name counts as theirs, for a name that is also a word or a place ("Will", "Rosa") or is shared with someone else. On any other page it is left alone. An empty list, `T: []`, means the bare name never counts: use it for someone only written "Dr. T".
- Names under `public` are left as they are. Move one into `people` to have it replaced.

Run it again after correcting or adding pages. It reads only those, and adds new names without changing anything you edited. To read every page again, after a change to the prompt, delete `data/names-found/` first; that costs the full amount.

### Make the public text

```
uv run archive redact
```

Rebuilds `redacted/` in your files folder from the transcriptions and the list: each page's public text, and the bundles' public titles. It takes seconds and uses no model.

A private person becomes `[person A]`, `[person B]` and so on, in the order they appear on the page. The letters start again on every page, so nobody can be followed from one page to the next. A tag that names someone is dropped. So is a bundle title that does: the command lists those bundles, and you can give each a `public_title` in `bundles.yaml`.

Each page's frontmatter says whether anything was replaced (`redacted`) and whether its scan may be shown (`show_scan`). A scan is left off if its page was redacted, or if the page is only described and not transcribed, since its scan may name people the text doesn't.

A page that has changed since it was read for names, has a name missing from the list, or names someone whose `only_on` leaves that page out, gets no public text. The command lists those pages.

---

## The Drive copy

The family's shared folder: a web copy and the transcription of every page, in a folder per bundle, and `<name> - All Writings.pdf` with all the text in one searchable document.

### Set up (once)

1. Install Google Drive for desktop and sign in with the account the family folder belongs to.
2. In Drive, make a folder for the copy, such as `Walter's Writings`. Its local path looks like `~/Library/CloudStorage/GoogleDrive-<account>/My Drive/Walter's Writings`.
3. Put that path in `.env`:

   ```
   ARCHIVE_DRIVE_DIR="~/Library/CloudStorage/GoogleDrive-<account>/My Drive/Walter's Writings"
   ```

### Update it

After transcribing a bundle (or withholding a page, or editing a label):

```
uv run archive drive
```

It only rewrites what changed, renames a bundle's folder when its label changes, and removes pages that were withheld. Drive for desktop uploads the changes. Anything else you or the family put in the folder is left alone. It stops with an error if the folder would go over 10 GB.

To try it out on a sample bundle without touching the real folder, name the bundle and a scratch folder; the copy then holds just that bundle:

```
uv run archive drive X1 --to ~/Desktop/drive-test
```

---

## The site

### Update the site

```
uv run archive site --publish
```

Run this after transcribing, withholding, or correcting a page. It rebuilds the index and web copies in `site/`, then uploads what changed to Railway. A withheld page leaves the site as soon as the new index is up, and its image is then deleted from Railway. Railway lets only a person delete files, so run this yourself in a terminal after withholding a page. Leave off `--publish` to rebuild without uploading.

The index holds search too, so a corrected page is searchable once it's published. Search finds only indexed pages: not incidental, scratch, or withheld ones. A page's year filter comes from the years in its `date_estimate`: `2010s` covers 2010–2019, and `after 2007` runs on from 2007.

After a code change that alters the index, publish the new index first and deploy the code second.

The build also cuts each indexed page into passages and embeds them for the guide. The embeddings are kept in `site-embeddings.sqlite` beside `site/`, so only new or changed text is embedded again. The first build took about five minutes; later ones take seconds.

### Update the public version

```
uv run archive public --publish
```

Run this too after anything above changes what strangers may see: a new verdict, a decision, a corrected page, or the list of names. It builds `site/public/` from the transcriptions: only pages whose verdict is public now, with their public text, and a scan only where nothing was replaced. It has its own index and images, so nothing of the family's version is in it. A date is shown without its reasons in brackets, since those can describe other pages.

It then checks what it built: every page approved, and no private name, email address or phone number anywhere, titles, tags and search included. If it finds anything it lists it and publishes nothing. Leave off `--publish` to build and check only.

The footer says who made the site, from `publish.yaml`:

```yaml
made_by: {name: Wren Quill, url: "https://github.com/wren"}
```

Until launch, the public version is closed to strangers. Family with an invite see **Preview the public site** in the header of every page: it shows them the public version exactly as strangers will, under a bar that says it's a preview, asks them to tell you about anything they want taken down, and leads back to the full site. After launch the link reads **Public version** and the bar only leads back. To show the public version to someone without an invite, send a preview link:

```
railway run uv run python -m web.invites --preview "Aunt Jo"
```

An invite link opens the full version as before. In one browser, the last link opened counts, so open your invite link again to go back. `--revoke` ends both kinds for a person. The public version has its own guide, set up under "The public guide" below.

To open the public version to everyone, set `PUBLIC_SITE` to `open` on the Railway service. Search engines may then list the homepage and nothing else. Remove it to close the site again.

### Try the site locally

From the repo folder:

```
export INVITE_SECRET=local-test SITE_DATA=<ARCHIVE_FILES>/site
uv run uvicorn web.app:app --reload
```

The site only opens with an invite link, so in a second terminal make one for this local copy and open it:

```
INVITE_SECRET=local-test SITE_URL=http://127.0.0.1:8000 uv run python -m web.invites "Jo"
```

`SITE_DATA` serves what `uv run archive site` last built, so rebuild (without `--publish`) to see new pages. The Ask page needs `ANTHROPIC_API_KEY` set too.

### Try the site with invented pages

```
uv run archive sample
```

Starts the site on this Mac with the small invented archive in `sample/`, and prints a link to open it, and another for its public version. It needs no data, scans or API key. With `ANTHROPIC_API_KEY` set, the Ask page works too.

### The homepage overview

The homepage's introduction, its topic cards and its family names come from `data/overview.md`, written by:

```
uv run archive overview
```

It works in steps and stops between them:

1. It reads each bundle and notes its themes and people, with the pages behind each, in `data/overview/map/`. A bundle is read again only when its pages change. Reading all 28 took about $3.50 and half an hour.
2. The first time, it groups those themes into 6–8 topic sections, biggest first, in `data/overview/topics.yaml`, and stops. Rename, merge (join their `themes` lists), reorder or drop sections there, then set `approved: true`.
3. Run it again to write `data/overview.md`. Every factual sentence ends with the page IDs behind it, like `[B3-S2-P1]`, so you can check it. The site doesn't show them. It lists any sentence without IDs and any ID that isn't a real page.

Edit `data/overview.md` by hand as you like. Each `##` section you've edited is kept when it runs again; delete a section to have it written again. To start the topics over, starting from your own names if you give them:

```
uv run archive overview --propose "Music" "Faith" "Family"
```

#### The public version's overview

Strangers get an overview of their own, written from the public pages only:

```
uv run archive public
uv run archive overview --public
```

It reads the index the first command built, so it never sees a held-back page, a private name or the family's notes. It starts from the family's topic names and doesn't stop between steps. It writes `data/public-overview.md` (the introduction, topics and sample questions) and `data/public-context.md` (background for the public guide). A full run costs about $2.60 and takes three minutes.

The page IDs are only a rough guide: it writes from its notes on each bundle, not from the pages, so check the facts against the pages. Edit both files by hand as you like, then approve and publish them:

```
uv run archive overview --public --approve
uv run archive public --publish
```

Until you approve a text, the public version goes without it. If it changes afterwards, it needs approving again. Approved texts are checked like everything else: no private name, contact detail or label such as "person A", and no page cited that isn't public. If a page they cite is held back later, nothing is published until you rewrite that sentence and approve it.

The sample questions link to the public guide, and show only while it is set up (see below).

### The guide

The Ask page answers questions from the indexed pages, using Claude Sonnet. It needs `ANTHROPIC_API_KEY` set on the Railway service. Without it, the page says the guide isn't ready. Each person can ask 40 questions an hour. Nothing they ask is stored; the service log records only token counts. The family background notes in `data/context.md` go into the guide's instructions with each build, so it recognises names.

### Deploy a code change

Run the tests, then deploy from the repo folder:

```
uv run pytest
railway up --service site --ci
```

The first time, link the folder to the Railway project with `railway link`. Only the code is uploaded: the writings reach the site through `archive site --publish`.

### The public guide

The public version's Ask page reads only the public index (`site/public/`) and the background in it, never the family's. It answers with its own rules: other people appear only as labels like `[person A]`, it never says or guesses who one stands for, and it says nothing about another person's job, home, age, health or family. A question asking who a label is gets a fixed reply, without calling Claude.

- **Its own key.** Set `PUBLIC_ANTHROPIC_API_KEY` on the Railway service, from a separate key in the Anthropic console. If it is missing, or the same as `ANTHROPIC_API_KEY`, the public guide stays off, and the Ask links and sample questions don't show.
- **$1 a day.** Across all visitors, counted in UTC days from each answer's real token cost, and kept in `public-guide-spend.sqlite` on the volume, so a restart doesn't reset it. Each question first holds a worst case of $0.10, so questions asked together can't pass the cap. Once it is reached, visitors see a friendly message and the day's pages are still searchable. Change the cap with `PUBLIC_GUIDE_DAILY_CAP` (dollars).
- **5 questions an hour** for each visitor, told apart by the address the host's proxy reports.
- Nothing visitors ask is stored; the log has only token counts.

### Who uses the site

The site counts what each relative does, by day, in `visits.sqlite` on the volume, and keeps it for good: signing in, the homepage, bundles, pages, searches and questions to the guide. It also keeps the words of each relative's searches and questions. Someone with an invite counts under their name, also while looking at the public version. Everyone else counts together as `(public)`, and their words are never kept.

```
railway run uv run python -m web.visits                    # each relative, all time
railway run uv run python -m web.visits --days 7           # only the last 7 days
railway run uv run python -m web.visits --asked            # what they searched and asked
railway run uv run python -m web.visits --asked "Aunt Jo"  # one relative's
```

The report shows, for each person, when they were last seen, how many days they came, and their sign-ins, homepage visits, bundles, pages, searches and questions. Days are UTC. Turning to a later page of the same search doesn't count it again.
