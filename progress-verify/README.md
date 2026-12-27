# Site checks (progress-verify)

Checks construction paperwork and tells you what does not add up:

- **Bill and progress:** the contractor's bill against the contract, the BOQ, site
  measurements and inspection checks. Works out what can be certified.
- **Quality:** test results against limits, and a defect register.
- **Procurement:** purchase orders, deliveries and supplier invoices. Works out what
  can be paid and what material is not accounted for.
- **Monitoring:** progress against the plan, and camera faults and movement.

It helps a person check. It does not replace one, and **it does not detect theft**.
Separate from the mail server in the folder above; it shares nothing with it.

## Start

Needs Python 3.10 or newer.

On Windows, double-click **`Start.bat`** (not yet tried on a Windows PC). The first
time, it sets itself up, which needs the internet. Then it opens the screen.

Anywhere else:

```bash
pip install -r requirements.txt
python -m progress_verify serve
```

The screen opens in the browser at `http://127.0.0.1:8765/`. Only the computer it
runs on can open it. Projects are kept in the `progress-verify-data` folder in your
home folder.

1. To see it work, press **Load the made-up demo project**, then **Run the checks**.
2. For your own job, make a **New project**, download the **blank workbook**, fill
   in the sheets you need, and upload it with the photos (a `.zip` is fine).
3. Press **Run the checks**. Open the report, or download the `.csv`.

## Filling in the workbook

Fill in only what you have. The "Read me" sheet explains every column.

| To check | Fill in | Can add |
| --- | --- | --- |
| Progress | BOQ, Bill, Measurements | Contract, Checks and SOPs, Plan, Milestones |
| A contractor's bill | the above plus Claim and Contract | Certified before, Deductions |
| Quality | the progress sheets plus Test limits and Tests, or Defects | |
| Invoices | Orders, Deliveries, Invoices | Specifications and Labels; Norms and Stock |

- One row of column headings on each sheet, and its own item number for each priced
  BOQ line.
- Type dates as dates, or as DD/MM/YYYY.
- Spell locations and material names the same way on every sheet.
- A table spread over two sheets is refused rather than half read.

Instead of the workbook, any table can be its own `.xlsx` or `.csv` file named
`boq`, `claim`, `measurements`, `checks`, `certified_previous`, `tests`,
`test_limits`, `defects`, `plan`, `orders`, `deliveries`, `invoices`,
`specifications`, `labels`, `norms` or `stock`, with the terms in `contract.json`,
`bill.json` and `sops.json`. The demo in `samples/demo_project` is laid out this way.

## How the money is worked out

**Contractor's bill.** For each BOQ item, *certified to date* is the smallest of:

1. the quantity claimed,
2. the quantity measured on site that passes its checks,
3. the BOQ quantity plus the allowed variation.

This bill is certified to date less certified earlier, never more than claimed, at
the **BOQ rate**. Then tax is added, and retention, advance recovery, delay damages
(after any extension of time) and other deductions are taken, as the contract
terms say.

A location is **not paid** while a check that holds payment is missing or failed, a
test there has failed, or a defect is open there. An AI reading nobody confirmed
counts for nothing.

**Supplier invoice.** The payable quantity is the smallest of the quantity billed,
the quantity accepted and not already billed, and the quantity ordered (plus any
allowed over-delivery). The rate is the billed rate if it is within the allowed
tolerance of the order rate, else the order rate. Nothing is payable on a line
entered twice, or with no matching order, the wrong supplier or the wrong unit. A
delivery whose label does not match the specification is not payable.

## What else it flags

- **Claim:** wrong arithmetic, rate or unit differing from the BOQ, wrong previous
  quantity, items not in the BOQ, quantities beyond the variation limit.
- **Photos:** missing, reused or near-copied across places, taken far from the site
  or long before the record.
- **Schedule:** behind plan, missed milestones, delay damages exposure.
- **Since the last check:** what moved, and quantities that went down.
- **Material:** more gone than the measured work, the stock count and the allowed
  wastage explain.

## Camera watch

On the screen under **Cameras and alerts**, or:

```bash
python -m progress_verify watch "rtsp://user:password@192.168.1.20/stream" --name gate --hours 08:00-18:00 --days mon-sat
```

The address can be a camera (`rtsp://` or `http://`), a webcam number, a video file
or a folder of pictures. Video needs `pip install opencv-python-headless`
(`Start.bat` installs it).

It reports: camera offline, picture frozen, too dark, blurred, view moved or
covered, and **movement outside working hours**. It does not know what moved: a
dog, rain, insects or headlights can set it off, and it cannot tell theft from
work.

- Alerts are listed on the screen and saved to `alerts.csv`, most with a picture.
- It watches only while the program is running.
- For a message on your phone, give a notify address that accepts a text post, such
  as an [ntfy](https://ntfy.sh) topic. Only the alert's words are sent, never a
  picture, but anyone who knows the topic name can read them.
- A camera's password is saved as typed, in `cameras.json` on the computer.

## Command line

```bash
python -m progress_verify PROJECT_FOLDER            # writes PROJECT_FOLDER/out
python -m progress_verify PROJECT_FOLDER --as-of 2026-12-27
python -m progress_verify templates project.xlsx    # the blank workbook
```

## Optional: a model looks at the photos

A local model names the trade it sees and the tool compares that with the BOQ
item. It never changes a quantity or an amount.

```bash
pip install openvino-genai huggingface_hub
hf download OpenVINO/Qwen3-VL-2B-Instruct-int4-ov --local-dir vision_model
python -m progress_verify YOUR_PROJECT --vision-model vision_model
```

Small test (December 2026): 17 frames of work in progress taken from short public
video clips, six trades. The right item was accepted for 16 frames; a wrong item
was flagged in 84 of 85 pairings; about 2 seconds a photo on 4 CPU cores.

It gave a trade name to a receipt and to plain coloured blocks, so it does not
reliably spot a photo that is not construction at all. Finished work, plaster,
tiling, painting and waterproofing were not tested. It reads text written on a
picture, so captions can sway it.

## Not proven yet, and not done

- Only made-up data has been run through it: **no real contract, BOQ, invoice or
  camera yet.** Compare its first real results with your own working.
- Nothing is measured from photos. Quantities come from the measurement records.
- It does not read PDFs or scans: invoices, test reports and labels are typed in.
- Photo dates and GPS can be edited.
- Not computed: price escalation, new rates for quantity deviations, interest.
  Procurement amounts are before tax.
- No sign-in or approval steps: whoever can use the computer can change the files.

## Tests

```bash
python -m pytest
```

The data in `samples/demo_project` is made up, with faults planted in it.
