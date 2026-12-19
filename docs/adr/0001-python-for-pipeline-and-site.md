# 1. Python for both the pipeline and the site

**Status:** Accepted · **Date:** 2026-12-02

## Context

The pipeline (ingest, scan check, transcribe, Drive export) and the site (browse, search, guide, invite links) need a language. TypeScript is the more familiar of the two candidates, but fit matters more.

## Decision

Use Python for everything in the repo: the pipeline and the site.

- **Site:** FastAPI with server-rendered pages, SQLite with FTS5 and sqlite-vec, and bge-small run through fastembed (ONNX, no PyTorch) to stay inside the Railway memory budget.
- **Pipeline:** the Anthropic Python SDK, the Ollama client for Qwen3-VL, Chandra OCR 2, and Pillow/OpenCV for blank and skew detection.

## Why not TypeScript

The site alone would be easy in TypeScript (better-sqlite3, sqlite-vec, transformers.js). But Chandra OCR 2 is a Python package, and image checks are easier in Python, so the pipeline would stay Python. One language lets the site reuse the pipeline's transcription parsing and the rules for which pages are visible, instead of reimplementing the privacy rule twice.

## Consequences

- One toolchain and one test runner (pytest) for the whole repo.
- The visible-page rule lives in one place and both the index build and the pipeline use it.

## Since then

- Chandra OCR 2 and Qwen3-VL were tried and dropped: neither marked the words it was unsure of. Claude does the reading.
- sqlite-vec wasn't needed. A few thousand passages are compared in memory with NumPy.
- Python still earned its place: the site and the pipeline share the rule for which pages are visible.
