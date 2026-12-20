# Glossary

The words this project uses for a family archive of one person's handwriting: a box of loose paper turned into faithful text that the family can read, search and ask about.

## Language

### The people

**Subject**:
The person whose writings the archive holds, named in `data/person.yaml`. In a transcription's frontmatter, `author: subject` means the words are theirs. The code and prompts say "he", because the archive was built for one man.
_Avoid_: Author (that's per page), writer, owner

**Curator**:
The family member who puts the archive together: scans, corrects, checks names, withholds pages, and sends invite links.
_Avoid_: Admin, user, maintainer

### The physical archive

**Writings**:
Everything the subject wrote that is in the box.
_Avoid_: Papers, notes, documents, journals

**Box**:
The single container holding all the writings, whose existing arrangement is the authoritative order of the archive.
_Avoid_: Collection, archive (for the physical object)

**Box order**:
The sequence in which bundles, and sheets within a bundle, sit in the box. It is never changed, and all numbering follows it.
_Avoid_: Original order, filing order

**Bundle**:
One clipped stack or envelope of sheets as found in the box, kept together because its contents belong together. The unit of transcription and browsing.
_Avoid_: Batch (that's a scanner feed), folder, group, set

**Label**:
An optional short description of a bundle, typed by hand into `data/bundles.yaml`. Bundles are loose sheets held by a clip, staple, or rubber band, with no tab or envelope, so nothing is photographed for it.
_Avoid_: Tab, title, envelope text

**Sheet**:
One physical piece of paper, numbered by its position in its bundle. Most have a front and a back.
_Avoid_: Page (for the physical paper), leaf

**Page**:
One side of a sheet: page 1 is the front, page 2 the back. The unit that gets transcribed and cited. A blank back is not a page.
_Avoid_: Page side, side, image

**Page ID**:
The permanent name of a page: bundle, sheet, and page, e.g. `B3-S17-P2` (bundle 3, sheet 17, back). Assigned automatically, never typed.
_Avoid_: Filename, page number

### Capture

**Batch**:
One feed of sheets through the scanner, limited by its capacity. Purely an input mechanic: a bundle may take several batches, and batches leave no trace in the archive.
_Avoid_: Bundle, scan session

**Ingest**:
Turning a finished bundle's raw scans and photos into named masters, assigning its bundle, sheet, and page IDs.
_Avoid_: Import, rename

**Placeholder card**:
A printed card fed in place of a photo-pile sheet so that sheet keeps its number in box order.
_Avoid_: Separator, slip sheet

**Master**:
The full-resolution scan or photo of a page, kept as the authoritative image.
_Avoid_: Original, raw scan

**Web copy**:
A reduced-size version of a master for sharing with family.
_Avoid_: Thumbnail, preview

**Photo pile**:
The sheets from a bundle that are too torn, tiny, fragile, or thick for the scanner and are photographed with Google PhotoScan instead. Placeholder cards hold their place in box order.
_Avoid_: Rejects, manual pile, phone pile

**Rescan**:
A page whose master was flagged by the scan check as blank, skewed, or missing and has to be captured again. The new capture replaces the master under the same page ID; the old one is kept aside.

**Scan check**:
The automatic look at a bundle's masters after scanning that flags rescans. Run by `ingest` and by `archive check`.
_Avoid_: QA, validation

**Sample**:
A rough phone capture of a page used only for development before real scanning. Never a master. Sample bundles are numbered `X1`, `X2`, … so they can't be mistaken for real ones.
_Avoid_: Test scan, demo page

### Transcription

**Transcription**:
The faithful text of one page, as the subject wrote it, together with its metadata.
_Avoid_: OCR output, text file, translation

**Transcription conventions**:
The rules for representing handwriting in text: his wording and line breaks kept exactly, plain misspellings corrected, crossings-out, margin notes, and unclear text marked, nothing else corrected. Diagrams, drawings, incidental pages, and scratch get a bracketed description (`[diagram: …]`, `[drawing: …]`, `[incidental: …]`, `[scratch: …]`).

**Page kind**:
What is on a page: `writing` (handwritten prose or notes), `printed` (typed or computer-printed), `diagram` (writing laid out with arrows or boxes), `drawing` (a picture or full-page graphic), or `scratch` (unlabeled arithmetic, doodles, anything with no meaning to recover). Labeled by the transcription model.
_Avoid_: Type, category (tags are for topics)

**Incidental page**:
A page the subject didn't write, such as an ad, a Craigslist listing, or printed sheet music, that is in the box only because he wrote on the other side of the sheet. Kept and shown as context for that other side, but described in one line instead of transcribed, and never indexed. Routine paperwork (a bill, statement, receipt, form, junk mail) is incidental whatever is on the back, even with a date jotted on it. Any other printed sheet with nothing of his on either side is not incidental: he kept it for its print.
_Avoid_: Junk, irrelevant page, discard

**Screening**:
A cheap first look at both sides of a sheet together, before transcription: which way up each side goes, and whether each side is blank, incidental, or worth transcribing.
_Avoid_: Triage, pre-pass, classification

**Author**:
Whose words are on a page: the subject's, someone else's (other), or a mix, as in a printed email thread with his replies. On a mixed page, other people's passages are marked with who wrote them.
_Avoid_: Writer, source, owner

**Uncertain word**:
A word the transcriber could not read confidently, marked as either a guess (`[word?]`) or unreadable (`[illegible]`).
_Avoid_: Flagged word, error, typo

**Review**:
Someone correcting a page's transcription against its master, usually while reading it. Optional: there is no backlog to clear. Each transcription has a `reviewed` flag, set true once a page has been corrected; a reviewed page is never overwritten by a re-run.
_Avoid_: Proofreading, correction, approval

**Date estimate**:
A best guess at when a page was written, with its basis (e.g. "2006 (from tab)").
_Avoid_: Date (implies certainty)

**Tag**:
A topic label attached to a page to help family find related writings.
_Avoid_: Category, keyword

**Indexed page**:
A page that is neither incidental, scratch, nor withheld. Only indexed pages appear in search results and can be drawn on by the guide. Every page that isn't withheld can be read on the site.
_Avoid_: Searchable page, kept page, visible page

**Withheld page**:
A page the curator has removed after the fact, such as one showing a bank account number. It leaves the site, search, the guide, and the Drive copy, image and text both; its master is kept. The one exception to nothing being hidden.
_Avoid_: Hidden, private, sensitive page, redacted

### The public site

**Public rules**:
The curator's own words on what may be shown to strangers and what may not, in `data/public-rules.md`.
_Avoid_: Policy, guidelines

**Vetting**:
Deciding whether a page may go on the public site. Claude reads it against the public rules and gives a verdict, a reason, what the curator should decide, and the questionable passages. Not screening, which happens before transcription and only looks for blank and incidental sides.
_Avoid_: Screening, moderation, review

**Verdict**:
The outcome of vetting: `public`, `held back`, or `unsure`. A doubtful page is unsure and waits for the curator. An incidental page is held back without being read. The curator's own decision on a page comes first. A page with no verdict, or one changed since, is private.
_Avoid_: Rating, status

**Decision**:
The curator's own verdict on one page, `public` or `held back`, made on the decision page (`archive decide`) or by hand. Kept in `data/public-decisions.yaml`. It settles that page only and isn't a rule.
_Avoid_: Review (that's correcting a transcription), approval

**Public text**:
A page's transcription with each private person's name as a label and contact details removed. Made from the transcription by rule, never edited.
_Avoid_: Redacted copy, sanitised text

**Label**:
What stands for a private person in a page's public text: "[person A]", lettered in the order people appear. Letters start again on each page, so a label never links one page to another.
_Avoid_: Initials, pseudonym, alias

**Initials list**:
The private people named in the writings and every way each is written, their initials included. Kept with the private data in `data/initials.yaml`.
_Avoid_: Name map, alias file

**Public figure**:
Someone known to the public at large, who keeps their name on the public site.
_Avoid_: Celebrity

**Redacted page**:
A page whose public text differs from its transcription. Its scan is never shown on the public site.
_Avoid_: Withheld page (that one is removed altogether)

### Sharing

**Family**:
The invited relatives who are the only audience for the writings.
_Avoid_: Users, public, readers

**Invite link**:
A personal link that signs one relative in to the site. Each one is issued and revoked individually.
_Avoid_: Account, password, login

**Public version**:
What a stranger sees at the site's address: only pages whose verdict is public, as their public text, from an index and images of its own. The family's is the full version.
_Avoid_: Public site (as a separate site), redacted site

**Preview link**:
A signed link that opens the public version before it's open to everyone. Not an invite link, and can't be used as one.
_Avoid_: Public invite, guest link

**Site**:
The private website where family read, search, and ask about the writings. Each page is shown as its web copy beside its transcription.
_Avoid_: App, portal

**Drive copy**:
The family's permanent shared folder of web copies, transcriptions, and the combined PDF. Also the fallback if the site isn't ready.
_Avoid_: Backup, export

**Guide**:
The AI on the site that answers questions about the subject from indexed pages only, quoting him and citing page IDs. It speaks about him, never as him.
_Avoid_: Chatbot, persona bot, assistant, avatar

**Citation**:
A page ID the guide gives to show where a quote or claim comes from.
_Avoid_: Source, reference
