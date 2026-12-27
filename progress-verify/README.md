# progress-verify

Checks a contractor's running bill against the contract, the BOQ, the SOP
(inspection) checks and the site records, and works out what can be certified.

Separate from the mail server in the folder above; it shares nothing with it.

## The rule

For each BOQ item, **certified to date** is the smallest of:

1. the quantity claimed,
2. the quantity measured on site that passes its SOP checks,
3. the BOQ quantity plus the allowed variation.

This bill = certified to date − certified earlier, never more than the
contractor claimed for this bill, paid at the **BOQ rate**. Retention, advance
recovery and delay damages then follow the contract terms.

## Run

Python 3.10 or newer (tested with 3.13).

```bash
pip install -r requirements.txt
python -m progress_verify samples/demo_project
```

This writes `report.md` and `certificate.csv` into `samples/demo_project/out/`.
The demo data is made up and has faults planted in it.

## Files in a project folder

Tables may be `.xlsx` or `.csv`. Common column names are recognised. A price
marked with another currency than the contract's is refused (`currency` defaults
to INR).

| File | Holds | Columns or fields |
| --- | --- | --- |
| `contract.json` | contract terms | see below |
| `bill.json` | this bill | `bill_no`, `period_to`, `ld_deducted_previously` |
| `boq` | the BOQ | Item, Description, Unit, Quantity, Rate; optional Amount, SOP |
| `claim` | contractor's bill | Item, Previous qty, This bill qty, Cumulative qty, Unit, Rate, Amount this bill |
| `measurements` | site measurements, **total done to date** per location | Item, Location, Quantity, Date, Source (`site`, `survey`, `drone`, `ai`), Confirmed, Photos, Note |
| `checks` | inspection results | Item, Location, Step, Date, Result (`pass`, `fail`, `waived`), By, Photos, Note |
| `sops.json` | the steps each kind of work must pass | see below |
| `certified_previous` | what earlier bills certified | Item, Qty certified, Amount certified |
| `photos/` | the images named in the Photos columns (`;` between several) | |

`contract.json`, all fields optional: `contract_no`, `title`, `currency`,
`value` (else the BOQ total), `start_date`, `completion_date`, `retention_pct`,
`retention_cap_pct`, `advance_paid`, `advance_recovery_pct`,
`variation_tolerance_pct`, `ld_pct_per_week`, `ld_cap_pct`, `deduct_ld` (off),
`apply_recoveries` (off), `milestones` (`name`, `due`, `items`, `required_pct`),
`site` (`lat`, `lon`, `radius_m`), `evidence`
(`ai_counts_without_confirmation`, `hold_on_photo_errors`, `max_photo_age_days`).
An unknown field is an error, so a misspelt term is not silently ignored.

`sops.json`: `{"sops": {"<name>": {"name": ..., "items": [...], "steps": [...]}}}`.
An item gets its SOP from the BOQ's SOP column or from `items`. Each step has an
`id`, `name`, and optionally `after` (steps that must pass first),
`min_days_after`, `photo_required`, `blocking` (default true: unmet means that
location is not paid) and `required`. Make a step that happens after payment,
such as a 28-day test, `"blocking": false`.

## What it flags

- **Claim:** wrong arithmetic, rate differing from the BOQ, unit differing from
  the BOQ (nothing new certified until corrected), wrong
  previous quantity, item claimed twice, item not in the BOQ, quantity beyond
  the variation limit, claim above what is verified.
- **Records:** AI-only readings nobody confirmed (not paid), work paid earlier
  with no record now, measurements adding up beyond the BOQ.
- **SOP:** step missing, failed, done out of order, done too soon, or without
  its photo. A `waived` result releases it and is listed.
- **Photos:** missing, reused or near-copied across locations, taken far from
  the site or long before the record.
- **Schedule:** missed milestones, delay damages exposure.

The report also shows progress weighted by contract value, item by item, and how
much of that value has no measurement record at all.

## Optional: a model looks at the photos

A local model names the trade it sees and the tool compares that with the BOQ
item. It never changes a quantity or an amount.

```bash
pip install openvino-genai pillow numpy huggingface_hub
hf download OpenVINO/Qwen3-VL-2B-Instruct-int4-ov --local-dir vision_model
python -m progress_verify YOUR_PROJECT --vision-model vision_model
```

Small test (December 2026): 17 frames of work in progress taken from short public
video clips, six trades. The right item was accepted for 16 frames; a wrong item
was flagged in 84 of 85 pairings; about 2 seconds a photo on 4 CPU cores.

Know its limits:

- It gave a trade name to a receipt and to plain coloured blocks, so it does not
  reliably spot a photo that is not construction at all.
- Photos of finished work, and plaster, tiling, painting and waterproofing, were
  not tested.
- It reads text written on a picture, so captions can sway it.
- Asked "does this show X?", the same model said yes to nearly everything, which
  is why it is asked to name the trade instead.

## Limits

- Only the made-up demo has been run through the whole tool: no real contract,
  BOQ or bill yet.
- Quantities come from the measurement records; nothing is measured from photos.
- Photo dates and GPS can be edited.
- Not computed: taxes, price escalation, extensions of time, new rates for
  quantity deviations, material reconciliation.
- Location names must match between `measurements` and `checks`.

## Tests

```bash
python -m pytest
```
