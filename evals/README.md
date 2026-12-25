# Evaluation dataset

`evals/dataset/` holds 40 synthetic PDF invoices and `expected.jsonl`, the values
and the decision a perfect reader would produce for each one. It is used to
measure extraction methods against the same documents, for example Claude
reading the PDF versus Textract OCR followed by Claude.

**All data is fictional.** Company names are clearly fake ("Esempio S.r.l.",
"Beispiel GmbH", "Exemple SARL", "Ejemplo S.L.", "Muster AG", "Voorbeeld BV",
"Example Ltd"), streets are invented, and VAT IDs are random numbers that only
follow the national format. Every page carries the footer
"Synthetic test document - fictional data".

## What is in it

| | Count |
|---|---|
| Invoices | 40 (`inv-001.pdf` ... `inv-040.pdf`) |
| One-page invoices | 36 (29 text PDFs, 7 scans) |
| Multi-page invoices | 4 (2 or 3 pages, totals on the last page) |
| Countries | IT, DE, FR, ES, CH, BE (6 each); AT, NL, PT (4 in total, not covered by the pack) |
| Languages | Italian, English, and bilingual Italian / English labels |
| Layouts | 3 (`classic`, `boxed`, `bilingual`) |
| Currency | CHF for Switzerland, EUR otherwise |
| Total size | about 1.1 MB; largest file about 170 KB |

- **Scans** are drawn as images at 150 dpi, rotated by 0.5-3 degrees, grained
  and slightly blurred, and saved as image-only PDFs: there is no text layer,
  as with a real scanner.
- **Injected errors** (16 invoices from covered countries): wrong total,
  VAT ID that does not match the national format, VAT rate not allowed in the
  country, a missing field (no VAT ID, no currency, or no VAT amount), and one
  invoice that prints the literal text `VAT ID: INVALID`.
- **Out of scope**: 4 invoices from countries without reference data. One of
  them also has a wrong total, to show that "out of scope" goes to review and
  is never rejected.

Expected decisions: 20 approved, 11 rejected, 9 review (4 out of scope,
3 failed VAT ID checks on invoices without a usable VAT ID, 1 missing value, 1 skipped check).

## expected.jsonl

One JSON object per line, sorted by file name.

| Key | Meaning |
|---|---|
| `file` | PDF file name |
| `language` | `it`, `en` or `it+en` (bilingual labels) |
| `country_printed` | ISO code of the supplier's country, as printed on the invoice |
| `layout` | `classic`, `boxed` or `bilingual` |
| `kind` | `clean` (text PDF), `scan` (image-only PDF) or `multipage` (text PDF) |
| `pages` | number of pages |
| `one_page` | `true` for one-page invoices (usable by one-page-only methods) |
| `injected_error` | `none`, `wrong_total`, `invalid_vat_id`, `wrong_rate`, `missing_field`, `vat_id_literal_invalid`, `out_of_scope` or `out_of_scope_wrong_total` |
| `note` | the error in plain words (for missing fields: which one) |
| `expected_fields` | the seven fields of the pack schema, as printed (see below) |
| `expected_pages` | page where each field is printed; `null` when it is not printed |
| `expected_decision` | `approved`, `rejected` or `review` |
| `expected_reason_code` | `""` when approved; otherwise one of the engine's reason codes |

`expected_fields` records what is **printed**, not what would be correct: a
wrong total stays wrong, a field that is not printed is `null`. Rates are
fractions (`0.22`), the country is an ISO code (`CH` for Switzerland), the
currency is the printed code, and VAT IDs have no spaces, dots or dashes
(`CHE-123.456.789 MWST` becomes `CHE123456789`). `VAT ID: INVALID` is not a VAT
ID, so its expected value is `null` and the invoice goes to review.

`expected_pages` gives page 1 for the VAT ID and the country (header) and the
last page for the rate, the amounts and the currency (totals block).

The expected decision is not written by hand: the generator runs the real
engine (the `vat_invoice_eu` pack, its rules and the decision step) on the
expected fields, with evidence for every printed field. A test repeats this for
every line.

## Regenerate

The generator is local and deterministic: a fixed seed, a fixed PDF creation
date, no compression and only fonts that ship with the libraries, so every run
writes the same bytes. It needs the `dev` dependency group (fpdf2 and Pillow,
never part of the Lambda).

```bash
pip install --group dev
python -m evals.generator --out evals/dataset
```

`tests/unit/test_dataset.py` generates the dataset twice and checks that both
runs and the committed files are identical, byte for byte. If you change the
generator, regenerate and commit the new files together with the code.

Code: `evals/generator/` (`spec.py` lists the 40 invoices, `invoice.py` builds
their content and expected values, `layouts.py` draws them, `scan.py` adds the
scan look, `dataset.py` writes the files).
