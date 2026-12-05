# Scrambled text layers: when pdfminer reads words out of order

> Distilled from the `fodor-special-sciences` project (2026-11-29). Status: validated on one JSTOR scan.

## Symptom

`pdf-extract.py blocks` produced 806 tiny units for a 19-page article, many classified as `heading`, with sentences cut apart and reordered:

```
of science in the special sciences should reduce to physical
thesis of positivistic philosophy
is that all true
A
typical
```

The rendered page looked normal, so the defect is in the PDF's text layer, not the image.

## Diagnosis

Two cheap checks separate a text-layer defect from a layout-analysis defect:

1. `pdftotext -f 2 -l 2 -layout file.pdf -` — if the output is readable, the text is there and positions are usable.
2. `pdftotext -f 2 -l 2 -raw file.pdf -` — if this is also readable, the content stream itself is in reading order.

Here both were readable, while pdfminer returned fragments with noisy baselines (e.g. two words of one visual line 2.3 pt apart). pdfminer's layout analysis sorts those fragments by bounding box, so the line interleaves. Lowering `char_margin` did not help.

## Fix

OCR the pages and force the extractor to use OCR lines:

```bash
py Framework/Workflow/Scripts/pdf-extract.py ocr PDF --pages 1-20
py Framework/Workflow/Scripts/pdf-extract.py blocks PDF --key KEY --ocr --force
```

`--ocr` requires an OCR record for every selected page (the command fails with the exact missing pages and the `ocr` invocation to run). The OCR path reuses the existing paragraph grouping, running-head, footnote, and page-label logic; no separate extractor is needed. `pdf-extract.py blocks --help` documents the flag.

Then rebuild translations; old unit IDs and hashes no longer apply.

## Residual work after OCR

- **Formulas and subscripts.** Tesseract flattens `S₁x → S₂x` into `S,x > Sx`. Correct the formula units by hand against the rendered page (render with `pdf-render.ps1`) before translating, and recompute `unit_sha256`. Prose that mentions the variables is usually recovered by the translation model from context.
- **Running heads.** OCR often merges the folio and the head into one line (`98 J. A. FODOR`), so repeat detection misses it. The heads survive as small body units; remove them after extraction or widen the header band for OCR pages.
- **Diagrams.** A figure like Fodor's (5) becomes several OCR fragments (`BBS`, `Ka`). Drop the fragments and keep one linear transcription of the labels.

## When not to use it

Do not default to OCR when pdfminer output is coherent: it is slower and loses font-size data. Reach for `--ocr` only after the two `pdftotext` checks show that the text layer is sound but pdfminer's ordering is not.
