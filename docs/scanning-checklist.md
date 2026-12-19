# Scanning checklist

How to scan a bundle from the box with the ScanSnap iX2500.

## The one rule: scan everything

Nothing is filtered at capture. Every sheet in the bundle goes through, including ads, Craigslist printouts, sheet music, bills, scratch math, and pages that look blank. A skipped sheet is lost for good, and the back of an ad may be where he wrote. Sorting happens at transcription, where incidental and scratch pages are labelled and left out of search.

## Once: set up

- **Scan profile** in ScanSnap Home:
  - Color, 300 dpi ("Best"), JPEG with low compression, one file per side.
  - Page size **Automatic detection**. This crops each side to its sheet and straightens it. Bundles mix sheet sizes (half-letter sheets and letter sheets can share a stack), and automatic detection handles them in the same batch.
  - Duplex (both sides).
  - Feed mode **Continuous scan** (under Feed, Option). After each batch, load the next one and press the **Scan button on the scanner** to keep going, with nothing to click at the computer between batches. Finish once at the end of the bundle.
  - Multifeed detection **Check overlapping (Ultrasonic)**, left on even though folded sheets and clippings set it off. Without it, two sheets stuck together go through as one, and the hidden sheet is lost without warning.
  - Blank-page removal **off** (`ingest` drops blank backs itself, keeping anything doubtful).
  - Auto-rotate **off** (transcription straightens sideways and upside-down pages itself).
  - Save to `inbox/` in the files folder (`ARCHIVE_FILES`).
- **Placeholder cards:** run `archive card` and print a few copies of `placeholder-card.pdf` on the home printer, single-sided. They're reused for every bundle.
- **Google PhotoScan**, only for sheets the feeder can't take (the photo pile). Its photos carry their capture time, which `ingest` uses to order them, so copy the original files into the inbox (not screenshots or edited copies).

## For each bundle

Start with an empty inbox. One bundle at a time.

1. **Take the next bundle** from the box: the sheets held by one clip, staple, or rubber band. Don't change its order, and keep track of where it came from. There is no label to photograph; the first sheet is just the first sheet. If a note on the bundle says something about it, like a Post-it with a year, write down what it says: it goes in the bundle's label after `ingest`.
2. **Prepare the stack.** Remove clips and staples, unfold folded sheets, flatten curled sheets, square the stack. A sheet left folded in half reads as two overlapping sheets and stops the scan.
3. **Pull out anything the feeder can't take** (torn, tiny, too fragile, or cardstock too thick; try one sheet of cardstock first). Tiny includes newspaper clippings, like apartment ads a few inches wide: they set off the overlap warning. Put a placeholder card in its place, and set the sheet on the bundle's photo pile, in order. The card can go either way up.
4. **Feed the stack** face down (the first sheet's front facing away from you), top edge down into the feeder, in batches of up to 50 sheets. Feed batches in box order, without reordering. After the first batch of a session, check that the first file is the bundle's first sheet. If the scan stops on an overlap (multifeed) or jam warning, see [When the scan stops](#when-the-scan-stops). ScanSnap Home names each batch's first file by its start time alone (`2026-12-06-10-00-00.jpg`) and the rest `_001`, `_002`…: that's normal, and `ingest` uses those names for the order.
5. **Photograph the photo pile** with PhotoScan, if there is one: each sheet front then back, in order, even when the back is blank.
6. **Import the photos into the inbox**, so `ingest` takes them as part of this bundle. Copy the original files from the phone straight into the inbox, for example with the Mac's Image Capture app (choose the inbox as the import folder) or AirDrop. Copy only this bundle's photo-pile photos, and don't edit or screenshot them: `ingest` orders them by their capture time.
7. **Run `archive ingest`.** It names everything as the next bundle (`B<n>`) and ends with the scan check.
   - Photo pile not photographed yet? It lists the open sheets. Photograph them later, import those photos alone into the inbox, and run `archive ingest --photos B<n>`.
   - It refuses and moves nothing if the counts don't add up (an odd number of scans, more photo-pile sheets than placeholder cards). Fix the inbox and run it again.
8. **Rescan anything the check flags.** It lists blank, skewed, and missing pages, then prints a command like `archive rescan B3-S17 B3-S20`. Feed just those sheets, in that order (front and back, even if the back is blank), then run the command. The pages keep their IDs, and the old scans are kept in `replaced/`. Run `archive check B<n>` any time to see the list again.
9. **Return the bundle.** Remove the placeholder cards, put the clips back, and return it to its spot in the box.

## When the scan stops

An overlap (multifeed) warning usually means a folded sheet or a small clipping got through. The scanner stops right after the sheet that caused it.

1. **Keep what scanned.** Save the sheets scanned so far, but discard the sheet that set off the warning. Its scan is bad and it gets scanned again.
2. **Fix that sheet.** Unfold it, or take the clipping out and put it on the photo pile with a placeholder card in its place.
3. **Take the unscanned sheets out of the feeder.** Put the fixed sheet (or its placeholder card) back as that stack's first sheet, where it feeds next, and load the stack again.
4. **A sheet of a different size** (a half-letter sheet in a letter stack, say) goes through on its own: feed it as a batch by itself, with the paper guides set to its width, before you put the rest back in. Feeding it right away keeps it in its place in the bundle. Saving it for later would put it out of order.

Files save in time order, so as long as each sheet is fed before the ones after it, `ingest` puts the bundle back together in the right order. `archive check` flags a sheet whose scan went wrong anyway.

## After each session

- Back up the scans.
- Type any bundle notes (a Post-it's year, say) into the bundle's `label` in `data/bundles.yaml` (see the [manual](MANUAL.md#give-a-bundle-a-label)), then commit it in the data repo.
- Transcribe the new bundles: `archive transcribe B<n> --model claude`.
