"""Command line: `archive ingest`, `check`, `rescan`, `transcribe`, `score` and friends."""

from __future__ import annotations

import argparse
import dataclasses
import sys
from collections import Counter
from pathlib import Path

from dotenv import find_dotenv, load_dotenv

from pipeline.config import Paths
from pipeline.ingest import IngestError, ingest, rescan
from pipeline.context import load as load_context
from pipeline.context import spellings
from pipeline import bundles as bundles_file
from pipeline import person
from pipeline.scancheck import check_masters
from pipeline.scancheck import report as scan_report
from pipeline.sequence import check_bundle
from pipeline.transcribe import TranscriptionError, transcribe_bundle

MODELS = ("claude",)  # local models were tried and ruled out


def cmd_ingest(args: argparse.Namespace, paths: Paths) -> int:
    try:
        report = ingest(paths, photos_for=args.photos)
    except IngestError as e:
        print(f"ingest: {e}", file=sys.stderr)
        return 1
    for b in report.adopted:
        print(f"Recorded existing bundle {b} as it is.")
    if report.created:
        print(f"Ingested {report.created}: {report.sheets} sheets, {report.pages} pages.")
    elif report.bundle:
        print(f"Added photo-pile photos to {report.bundle}: now {report.pages} pages.")
    if report.placeholders:
        print(f"Placeholder cards reserved sheets {sheet_list(report.placeholders)}.")
    if report.filled:
        print(f"Filled from the photo pile: sheets {sheet_list(report.filled)}.")
    if report.still_open:
        print(
            f"Still waiting for photos: sheets {sheet_list(report.still_open)}. "
            f"Photograph them (front, then back) and run `archive ingest --photos {report.bundle}`."
        )
    if report.blank_backs:
        print(
            f"Dropped {len(report.blank_backs)} blank backs (kept in dropped/): "
            + ", ".join(report.blank_backs)
        )
    for p in report.left_in_inbox:
        print(f"Left in inbox (not an image ingest handles): {p.name}", file=sys.stderr)
    if not report.adopted and not report.bundle:
        print("Nothing to ingest.")
    if report.bundle:
        print()
        scan_check(paths, report.bundle)
    return 0


def scan_check(paths: Paths, bundle: str) -> bool:
    """Print the scan check for a bundle; True if anything was flagged."""
    entry = bundles_file.load(paths.bundles_file).get(bundle) or {}
    flags = check_masters(
        paths.scans / bundle, entry.get("sheets") or 0, entry.get("placeholders") or []
    )
    print(scan_report(bundle, flags))
    return bool(flags)


def sheet_list(sheets: list[int]) -> str:
    return ", ".join(f"S{s}" for s in sheets)


def cmd_card(args: argparse.Namespace, paths: Paths) -> int:
    from pipeline.blank import placeholder_card

    placeholder_card().save(args.out, resolution=300)
    print(f"Wrote {args.out}. Print it single-sided on plain paper; reuse it for every bundle.")
    return 0


def cmd_transcribe(args: argparse.Namespace, paths: Paths) -> int:
    if args.out:
        paths = dataclasses.replace(paths, transcriptions_dir=Path(args.out).resolve())
    if args.model == "claude":
        from pipeline.claude import DEFAULT_MODEL, DEFAULT_SCREEN_MODEL, Claude

        context = load_context(paths.context_file)
        if context is None:
            print(f"No {paths.context_file.name} yet: transcribing without context.")
        model = Claude(
            model=args.claude_model or DEFAULT_MODEL,
            screen_model=args.screen_model or DEFAULT_SCREEN_MODEL,
            context=context,
            person=person.load(paths.person_file),
        )
    else:  # pragma: no cover - argparse restricts choices
        raise SystemExit(f"unknown model {args.model}")
    try:
        report = transcribe_bundle(
            paths, args.bundle, model, only=args.page, force=args.force,
            spellings=spellings(context),
        )
    except TranscriptionError as e:
        print(f"transcribe: {e}", file=sys.stderr)
        return 1
    print(
        f"{len(report.written)} written, {len(report.skipped)} skipped (already transcribed), "
        f"{len(report.failed)} failed, {len(report.rotated)} straightened, "
        f"{len(report.incidental)} incidental, {len(report.blank)} blank."
    )
    if report.written or report.failed:
        print(f"Cost: ${report.cost:.4f} (logged in data/usage.tsv).")
    if report.unpriced_calls:
        print(f"{report.unpriced_calls} calls used a model with no price set in pipeline/usage.py.")
    print_sequence(report.sequence_warnings)
    if report.illegible:
        print("Mostly illegible (often show-through on a blank back: look at the scan, "
              "and withhold the page if so):")
        for pid in report.illegible:
            print(f"  {pid}")
    if report.written and args.model == "claude" and not args.out:
        print_title(paths, args.bundle)
    return 1 if report.failed else 0


def print_title(paths: Paths, bundle: str) -> bool:
    """Make the bundle's title and say what happened; False if it failed."""
    from pipeline.title import TitleError, update

    try:
        title, cost = update(paths.bundles_file, paths.transcriptions, bundle, paths.usage_file,
                             person.load(paths.person_file))
    except TitleError as e:
        print(f"{bundle}: no title: {e}", file=sys.stderr)
        return False
    if title is None:
        print(f"{bundle}: title kept as you edited it.")
    else:
        print(f"{bundle}: titled \"{title}\"" + (f" (${cost:.4f})." if cost is not None else "."))
    return True


def cmd_title(args: argparse.Namespace, paths: Paths) -> int:
    from pipeline import bundles as bundles_file

    if args.all:
        registry = bundles_file.load(paths.bundles_file)
        chosen = [b for b, d in registry.items()
                  if not (d or {}).get("sample") and (paths.transcriptions / b).is_dir()]
    else:
        chosen = args.bundles
    if not chosen:
        print("title: name a bundle (e.g. B3) or use --all", file=sys.stderr)
        return 1
    ok = [print_title(paths, b) for b in chosen]
    return 0 if all(ok) else 1


def print_sequence(warnings: list[str]) -> None:
    if warnings:
        print("Page numbers out of sequence (check box order; nothing was changed):")
        for w in warnings:
            print(f"  {w}")


def cmd_context(args: argparse.Namespace, paths: Paths) -> int:
    from pipeline.context import suggest

    if args.names:
        return cmd_names(paths)

    existing = load_context(paths.context_file)
    try:
        text, call = suggest(paths.transcriptions, existing, paths.usage_file,
                             person.load(paths.person_file))
    except (ValueError, RuntimeError) as e:
        print(f"context: {e}", file=sys.stderr)
        return 1
    paths.context_suggested_file.write_text(text)
    print(f"Wrote {paths.context_suggested_file} (${call.cost or 0:.4f}).")
    print(f"Check it, correct it, and copy what's right into {paths.context_file}.")
    return 0


def cmd_overview(args: argparse.Namespace, paths: Paths) -> int:
    from pipeline.overview import OverviewError, run

    if args.approve and not args.public:
        print("overview: --approve goes with --public", file=sys.stderr)
        return 1
    if args.public:
        from pipeline import public_overview

        try:
            if args.approve:
                print(f"Approved as they are now: {', '.join(public_overview.approve(paths))}. "
                      "Run `archive public --publish` to put them on the site.")
                return 0
            return public_overview.run(paths, person.load(paths.person_file))
        except OverviewError as e:
            print(f"overview: {e}", file=sys.stderr)
            return 1

    context = load_context(paths.context_file) or ""
    try:
        return run(paths.transcriptions, paths.data, context, paths.usage_file,
                   person.load(paths.person_file),
                   propose_again=args.propose is not None, start=args.propose or None)
    except OverviewError as e:
        print(f"overview: {e}", file=sys.stderr)
        return 1


def cmd_initials(args: argparse.Namespace, paths: Paths) -> int:
    import anthropic

    from pipeline import initials

    context = load_context(paths.context_file) or ""
    who = person.load(paths.person_file)
    client = anthropic.Anthropic()
    try:
        initials.find(paths.transcriptions, paths.names_found, context, who, paths.usage_file,
                      client, only=args.bundles or None)
        if args.bundles:
            print("Run it without bundle names to read the rest and draft the list.")
            return 0
        people = initials.People.load(paths.initials_file)
        added, public, cost = initials.draft(
            initials.load_found(paths.names_found), people, paths.transcriptions, context, who,
            paths.usage_file, client)
        if added or public or cost:
            initials.save(people, paths.initials_file)
    except initials.InitialsError as e:
        print(f"initials: {e}", file=sys.stderr)
        return 1
    print(f"Added {added} people and {public} names of public figures (${cost:.2f}).")
    print(f"{paths.initials_file} lists {len(people.people)} people.")
    print("Correct it if needed, then run `archive redact`.")
    return 0


def cmd_redact(args: argparse.Namespace, paths: Paths) -> int:
    from pipeline.initials import InitialsError
    from pipeline.redact import build

    try:
        report = build(paths)
    except InitialsError as e:
        print(f"redact: {e}", file=sys.stderr)
        return 1
    print(f"Public text in {paths.redacted}: {report.pages} pages, {report.redacted} of them "
          f"redacted. {report.scans_off} scans are left off.")
    if report.untitled:
        print(f"No public title, since it names someone: {', '.join(report.untitled)}. "
              "Give each a `public_title` in bundles.yaml.")
    if report.not_ready:
        print(f"No public text for {len(report.not_ready)} pages (run `archive initials`):")
        for pid, why in report.not_ready.items():
            print(f"  {pid}: {why}")
    return 1 if report.not_ready else 0


def cmd_names(paths: Paths) -> int:
    from pipeline import names

    source = paths.context_file if paths.context_file.exists() else paths.context_suggested_file
    if not source.exists():
        print("No context file yet: run `archive context --suggest` first.", file=sys.stderr)
        return 1
    print(f"Names in {source.name}, checked against the transcriptions:")
    print(names.report(names.tally(names.names_in(source.read_text()), paths.transcriptions)))
    return 0


def cmd_check(args: argparse.Namespace, paths: Paths) -> int:
    if args.bundle not in bundles_file.load(paths.bundles_file):
        print(f"check: there is no bundle {args.bundle} in {paths.bundles_file.name}.",
              file=sys.stderr)
        return 1
    flagged = scan_check(paths, args.bundle)
    warnings = check_bundle(paths.transcriptions, args.bundle)
    print_sequence(warnings)
    if not warnings and (paths.transcriptions / args.bundle).exists():
        print(f"{args.bundle}: printed page numbers agree with box order.")
    return 1 if flagged or warnings else 0


def cmd_rescan(args: argparse.Namespace, paths: Paths) -> int:
    try:
        report = rescan(paths, args.sheets)
    except IngestError as e:
        print(f"rescan: {e}", file=sys.stderr)
        return 1
    if report.replaced:
        print(f"Replaced {', '.join(report.replaced)} (old masters kept in replaced/).")
    if report.added:
        print(f"New back{'s' if len(report.added) > 1 else ''}, not blank this time: "
              + ", ".join(report.added))
    if report.removed:
        print(f"Blank this time, dropped (old masters kept in replaced/): "
              + ", ".join(report.removed))
    for p in report.left_in_inbox:
        print(f"Left in inbox (not an image ingest handles): {p.name}", file=sys.stderr)
    if report.transcribed:
        print("These pages were transcribed from the old scan; redo them with "
              "(reviewed pages are never overwritten):")
        for bundle in sorted({p.split("-")[0] for p in report.transcribed}):
            pages = " ".join(f"--page {p}" for p in report.transcribed if p.startswith(f"{bundle}-"))
            print(f"  archive transcribe {bundle} --model claude --force {pages}")
    for bundle in sorted({s.split("-")[0] for s in args.sheets}):
        print()
        scan_check(paths, bundle)
    return 0


def cmd_score(args: argparse.Namespace, paths: Paths) -> int:
    from pipeline.score import Score, page_costs, score_dirs

    refs = paths.references
    cand_root = Path(args.candidates).resolve() if args.candidates else paths.transcriptions
    pages = score_dirs(refs, cand_root)
    if not pages:
        print(f"No pages in {refs} that {cand_root} also has.", file=sys.stderr)
        return 1
    costs = page_costs(paths.usage_file, args.model) if args.model else {}
    scored = {p.stem for p in cand_root.rglob("*.md")}
    costs = {page: c for page, c in costs.items() if page in scored}
    head = f"{'page':<12} {'words':>5} {'wrong':>5} {'unmarked':>8} {'overmarked':>10} " \
           f"{'false ~~':>8} {'missed ~~':>9}"
    print(head)
    total = Score()
    for p in pages:
        s = p.score
        total += s
        print(f"{p.page:<12} {s.words:>5} {s.wrong:>5} {s.unmarked:>8} {s.overmarked:>10} "
              f"{s.false_strikes:>8} {s.missed_strikes:>9}")
    s = total
    print(f"{'total':<12} {s.words:>5} {s.wrong:>5} {s.unmarked:>8} {s.overmarked:>10} "
          f"{s.false_strikes:>8} {s.missed_strikes:>9}")
    print(f"Wrong: {s.wrong / s.words:.1%} of words. Unmarked: {s.unmarked / s.words:.1%}.")
    if costs:
        print(f"Cost: ${sum(costs.values()) / len(costs):.4f} a page over {len(costs)} pages "
              f"transcribed by {args.model}.")
    return 0


def cmd_drive(args: argparse.Namespace, paths: Paths) -> int:
    import os

    from pipeline.drive import SIZE_LIMIT, DriveError, build

    to = args.to or os.environ.get("ARCHIVE_DRIVE_DIR")
    if not to:
        print("drive: say where the Drive copy goes with --to DIR or ARCHIVE_DRIVE_DIR in .env",
              file=sys.stderr)
        return 1
    out = Path(to).expanduser()
    try:
        report = build(paths, out, args.bundles or None)
    except DriveError as e:
        print(f"drive: {e}", file=sys.stderr)
        return 1
    n = len(report.bundles)
    print(f"Drive copy in {out}: {n} bundle{'s' if n != 1 else ''}, {report.pages} pages.")
    for old, new in report.renamed:
        print(f"Renamed folder {old} to {new}.")
    print(f"Wrote {len(report.images_written)} web copies and {len(report.texts_written)} "
          f"transcriptions; the rest were already up to date.")
    if report.removed:
        if len(report.removed) <= 10:
            print("Removed files no longer wanted: " + ", ".join(report.removed))
        else:
            per = Counter(Path(f).parent.name for f in report.removed)
            print(f"Removed {len(report.removed)} files no longer wanted: "
                  + ", ".join(f"{n} from {d}" for d, n in per.items()))
    print(f"{report.pdf_name}: " + ("rewritten." if report.pdf_written else "unchanged."))
    if report.withheld:
        print(f"Left out {len(report.withheld)} withheld pages: " + ", ".join(report.withheld))
    if report.untranscribed:
        print(f"Left out {len(report.untranscribed)} pages with no transcription (screened blank, "
              "or not transcribed yet): " + ", ".join(report.untranscribed))
    if report.no_master:
        print("Transcribed but no master found, so text only: " + ", ".join(report.no_master),
              file=sys.stderr)
    size = f"{report.total_bytes / 1e9:.2f} GB" if report.total_bytes >= 1e8 else \
        f"{report.total_bytes / 1e6:.0f} MB"
    print(f"Total size {size}.")
    if report.too_big:
        print(f"drive: over the {SIZE_LIMIT // 1024**3} GB limit for the Drive copy.", file=sys.stderr)
        return 1
    return 0


def cmd_site(args: argparse.Namespace, paths: Paths) -> int:
    from pipeline.site import SiteError, build

    try:
        report = build(paths, paths.site)
    except SiteError as e:
        print(f"site: {e}", file=sys.stderr)
        return 1
    print(f"Site data in {paths.site}: {report.bundles} bundles, {report.pages} pages to read, "
          f"{report.indexed} of them indexed.")
    print(f"Made {len(report.images_written)} web copies, removed {len(report.images_removed)}. "
          f"Total size {report.total_bytes / 1e6:.0f} MB.")
    print(f"The guide has {report.passages} passages; {report.embedded} newly embedded.")
    if report.withheld:
        print(f"Withheld: {', '.join(report.withheld)}.")
    if report.no_master:
        print("No master found, so text only: " + ", ".join(report.no_master), file=sys.stderr)
    if args.publish:
        from pipeline.publish import PublishError, publish

        try:
            sent, removed = publish(paths.site)
        except PublishError as e:
            print(f"site: {e}", file=sys.stderr)
            return 1
        print(f"Published: {sent} files uploaded, {removed} removed.")
    return 0


def cmd_public(args: argparse.Namespace, paths: Paths) -> int:
    from pipeline.initials import InitialsError
    from pipeline.public import build, check
    from pipeline.site import SiteError
    from pipeline.vetting import VettingError

    try:
        report = build(paths, paths.public_site)
        wrong = check(paths, paths.public_site)
    except (SiteError, InitialsError, VettingError) as e:
        print(f"public: {e}", file=sys.stderr)
        return 1
    print(f"Public data in {paths.public_site}: {report.bundles} bundles, {report.pages} pages, "
          f"{report.redacted} of them redacted. {report.scans} "
          "have a scan.")
    if report.waiting:
        print(f"Left out until you approve it (`archive overview --public --approve`): "
              f"{', '.join(report.waiting)}.")
    if report.untitled:
        print(f"No title, since it names someone: {', '.join(report.untitled)}. "
              "Give each a `public_title` in bundles.yaml.")
    if report.unvetted:
        print(f"{report.unvetted} pages have no up-to-date result, so they are private. "
              "Run `archive vet`.")
    if report.not_ready:
        print(f"Approved but left out, with no public text yet (run `archive initials`): "
              f"{', '.join(report.not_ready)}.")
    if report.no_master:
        print("No master found, so text only: " + ", ".join(report.no_master), file=sys.stderr)
    if wrong:
        print(f"public: {len(wrong)} problems, so this can't be published:", file=sys.stderr)
        for line in wrong:
            print(f"  {line}", file=sys.stderr)
        return 1
    print("Checked: only approved pages, no known private name, email address or phone number.")
    if args.publish:
        from pipeline.publish import PublishError, publish

        try:
            sent, removed = publish(paths.public_site, "/public")
        except PublishError as e:
            print(f"public: {e}", file=sys.stderr)
            return 1
        print(f"Published: {sent} files uploaded, {removed} removed.")
    return 0


def cmd_vet(args: argparse.Namespace, paths: Paths) -> int:
    from pipeline.vetting import VettingError, keep, run

    chosen = args.bundles or [
        b for b, d in bundles_file.load(paths.bundles_file).items() if not (d or {}).get("sample")]
    if args.keep:
        try:
            n = keep(paths, chosen, person.load(paths.person_file))
        except VettingError as e:
            print(f"vet: {e}", file=sys.stderr)
            return 1
        print(f"Kept {n} verdicts under the new rules, without reading the pages again. "
              "Run `archive vet` for any page still without one.")
        return 0

    def progress(done: int, total: int) -> None:
        if done % 50 == 0 or done == total:
            print(f"{done} of {total} pages", flush=True)

    try:
        report = run(paths, chosen, person.load(paths.person_file), only=args.page,
                     sample=args.sample, progress=progress)
    except VettingError as e:
        print(f"vet: {e}", file=sys.stderr)
        return 1
    n = len(report.vetted)
    if n:
        counts = Counter(report.vetted.values())
        print(f"Vetted {n}: {counts['public']} public, {counts['held back']} held back, "
              f"{counts['unsure']} unsure. Cost ${report.cost:.2f}.")
    for pid, why in report.failed.items():
        print(f"{pid} failed, so it stays private: {why}", file=sys.stderr)
    if not report.remaining:
        print("Every page has an up-to-date result.")
    else:
        print(f"{report.remaining} pages have no up-to-date result, so they are private."
              + (f" Vetting them would cost about ${report.cost / n * report.remaining:.2f}."
                 if n else ""))
    return 1 if report.failed else 0


def cmd_decide(args: argparse.Namespace, paths: Paths) -> int:
    import uvicorn

    from pipeline.initials import InitialsError
    from pipeline.vetting import VettingError
    from web.decide import create_app

    real = [b for b, d in bundles_file.load(paths.bundles_file).items() if not (d or {}).get("sample")]
    try:
        app = create_app(paths, real, person.load(paths.person_file))
    except (VettingError, InitialsError) as e:
        print(f"decide: {e}", file=sys.stderr)
        return 1
    print(f"Open http://127.0.0.1:{args.port}/\n"
          f"Each decision is saved at once in {paths.decisions_file}. Press Ctrl-C to stop.",
          flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def cmd_sample(args: argparse.Namespace, paths: Paths) -> int:
    import os
    import secrets
    import tempfile

    import uvicorn

    from pipeline.sample import StandInEmbedder, build_sample
    from web.app import create_app
    from web.invites import make_preview, make_token

    with tempfile.TemporaryDirectory(prefix="archive-sample-") as work:
        # The guide is the only thing that needs real embeddings, and it needs a key.
        if os.environ.get("ANTHROPIC_API_KEY"):
            from pipeline.site import _fastembed

            site, report = build_sample(Path(work), _fastembed())
            embedder = None  # the site loads the real model itself
        else:
            site, report = build_sample(Path(work))
            embedder = StandInEmbedder()
        secret = secrets.token_hex(16)
        app = create_app(secret, embedder, site, secure_cookie=False)
        print(f"An invented archive: {report.bundles} bundles, {report.pages} pages.\n"
              f"Open http://127.0.0.1:{args.port}/i/{make_token('Visitor', secret)}\n"
              f"or the public version at http://127.0.0.1:{args.port}/preview/{make_preview('Visitor', secret)}\n"
              "Press Ctrl-C to stop.", flush=True)
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


def main(argv: list[str] | None = None) -> int:
    load_dotenv(find_dotenv(usecwd=True))
    parser = argparse.ArgumentParser(prog="archive")
    sub = parser.add_subparsers(dest="command", required=True)

    i = sub.add_parser("ingest", help="Name the inbox's captures as the next bundle")
    i.add_argument(
        "--photos", metavar="BUNDLE",
        help="The inbox holds only photo-pile photos for this bundle, e.g. B3",
    )

    k = sub.add_parser("card", help="Write the printable placeholder card")
    k.add_argument("out", nargs="?", default="placeholder-card.pdf",
                   help="Output file (.pdf or .png; default placeholder-card.pdf)")

    t = sub.add_parser("transcribe", help="Transcribe a bundle's pages")
    t.add_argument("bundle", help="Bundle ID, e.g. B3 or X1")
    t.add_argument("--model", choices=MODELS, required=True)
    t.add_argument("--claude-model", help="Claude model ID (default: claude-sonnet-5-5)")
    t.add_argument("--screen-model", help="Claude model ID for screening (default: claude-haiku-5-5)")
    t.add_argument("--page", action="append", help="Only this page ID (repeatable)")
    t.add_argument(
        "--force", action="store_true",
        help="Redo pages already transcribed (reviewed pages are never overwritten)",
    )
    t.add_argument(
        "--out", metavar="DIR",
        help="Write transcriptions under DIR instead of data/transcriptions, "
             "e.g. to try another model or prompt without touching the real ones",
    )

    s = sub.add_parser("score", help="Score transcriptions against data/references")
    s.add_argument("candidates", nargs="?",
                   help="Directory of transcriptions to score (default: data/transcriptions)")
    s.add_argument("--model", help="Also report cost a page for this model ID, from data/usage.tsv")

    c = sub.add_parser(
        "check",
        help="Flag blank, skewed and missing pages, and printed page numbers out of order",
    )
    c.add_argument("bundle", help="Bundle ID, e.g. B3 or X1")

    r = sub.add_parser("rescan", help="Replace sheets' masters with the inbox, keeping their IDs")
    r.add_argument("sheets", nargs="+", metavar="SHEET",
                   help="Sheets in the order they were rescanned, e.g. B3-S17 B3-S20")

    x = sub.add_parser("context", help="Draft updates to data/context.md from the transcriptions")
    mode = x.add_mutually_exclusive_group(required=True)
    mode.add_argument("--suggest", action="store_true",
                      help="Write a suggested context file to check")
    mode.add_argument("--names", action="store_true",
                      help="Show how many pages back up each name in the context file")

    d = sub.add_parser(
        "drive", help="Update the family's Drive copy: web copies, transcriptions, combined PDF")
    d.add_argument("bundles", nargs="*", metavar="BUNDLE",
                   help="Only these bundles, e.g. X1 to try it out (default: every real bundle). "
                        "The copy then holds just these.")
    d.add_argument("--to", metavar="DIR",
                   help="The folder Google Drive for desktop syncs "
                        "(default: ARCHIVE_DRIVE_DIR from .env)")

    w = sub.add_parser("site", help="Build the site's index and web copies")
    w.add_argument("--publish", action="store_true", help="Then upload what changed to the live site")

    v = sub.add_parser("vet", help="Decide which pages may go on the public site")
    v.add_argument("bundles", nargs="*", metavar="BUNDLE",
                   help="Only these bundles (default: every real bundle)")
    some = v.add_mutually_exclusive_group()
    some.add_argument("--page", action="append", help="Only this page ID (repeatable)")
    some.add_argument("--sample", type=int, metavar="N",
                      help="Only N pages picked at random, to see results and the cost of the rest")
    some.add_argument("--keep", action="store_true",
                      help="Keep the verdicts made under earlier rules, without asking Claude again")

    y = sub.add_parser("decide", help="Decide the unsure pages, and check a sample of the public ones")
    y.add_argument("--port", type=int, default=8001)

    e = sub.add_parser("sample", help="Run the site on this machine with an invented archive")
    e.add_argument("--port", type=int, default=8000)

    n = sub.add_parser("title", help="Name bundles from their transcriptions (data/bundles.yaml)")
    n.add_argument("bundles", nargs="*", metavar="BUNDLE", help="Bundle IDs, e.g. B3")
    n.add_argument("--all", action="store_true", help="Every real bundle with transcriptions")

    o = sub.add_parser("overview", help="Write the homepage overview (data/overview.md)")
    o.add_argument("--propose", nargs="*", metavar="TOPIC",
                   help="Propose the topic sections again, starting from these names if given")
    o.add_argument("--public", action="store_true",
                   help="Write the public version's overview and guide background, from public pages only")
    o.add_argument("--approve", action="store_true", help="With --public: approve both texts as they are now")

    q = sub.add_parser("initials", help="List the people named, so their names can be replaced in public")
    q.add_argument("bundles", nargs="*", metavar="BUNDLE",
                   help="Only read these bundles for names, to try it out")

    sub.add_parser("redact", help="Make every page's public text, without names or contact details")

    u = sub.add_parser("public", help="Build and check the public version's data")
    u.add_argument("--publish", action="store_true", help="Then upload what changed to the site")

    args = parser.parse_args(argv)
    paths = Paths.from_env()
    try:
        return run(args, paths)
    except person.PersonError as e:
        print(f"{args.command}: {e}", file=sys.stderr)
        return 1


def run(args: argparse.Namespace, paths: Paths) -> int:
    if args.command == "ingest":
        return cmd_ingest(args, paths)
    if args.command == "sample":
        return cmd_sample(args, paths)
    if args.command == "card":
        return cmd_card(args, paths)
    if args.command == "check":
        return cmd_check(args, paths)
    if args.command == "rescan":
        return cmd_rescan(args, paths)
    if args.command == "context":
        return cmd_context(args, paths)
    if args.command == "drive":
        return cmd_drive(args, paths)
    if args.command == "vet":
        return cmd_vet(args, paths)
    if args.command == "decide":
        return cmd_decide(args, paths)
    if args.command == "site":
        return cmd_site(args, paths)
    if args.command == "title":
        return cmd_title(args, paths)
    if args.command == "score":
        return cmd_score(args, paths)
    if args.command == "overview":
        return cmd_overview(args, paths)
    if args.command == "initials":
        return cmd_initials(args, paths)
    if args.command == "redact":
        return cmd_redact(args, paths)
    if args.command == "public":
        return cmd_public(args, paths)
    return cmd_transcribe(args, paths)


if __name__ == "__main__":
    sys.exit(main())
