"""The blank project workbook: one sheet for each table, with a sheet explaining them."""

from __future__ import annotations

import io
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

CONTRACT_TERMS = [
    ("Title", "Name shown on the report"), ("Contract no", ""), ("Currency", "INR if left empty"),
    ("Value", "BOQ total if left empty"), ("Start date", ""), ("Completion date", ""),
    ("Extension days", "Days of extension of time granted"), ("Retention %", ""), ("Retention cap %", "Of contract value"),
    ("Advance paid", ""), ("Advance recovery %", ""), ("Variation tolerance %", "How far above a BOQ quantity may be paid"),
    ("LD % per week", "Delay damages"), ("LD cap %", ""), ("Deduct LD", "yes to take delay damages from the bill"),
    ("Apply recoveries", "yes to take back earlier over-payment"), ("Tax %", "Added on top, for example GST"),
    ("Tender percentage", "Percentage-rate contracts only: -12.5 means quoted 12.5% below the BOQ rates"),
    ("Defect days", "An open defect older than this is flagged (14)"), ("Site latitude", "To check where photos were taken"),
    ("Site longitude", ""), ("Site radius (m)", "250"), ("Hold on photo errors", "yes to hold payment on photo problems"),
    ("Max photo age days", "30"), ("AI counts without confirmation", "Leave empty: a person should confirm"),
    ("Rate tolerance %", "Procurement: how far above the order rate is accepted"),
    ("Over delivery %", "Procurement: how far above the ordered quantity is accepted"),
    ("Delivery photo required", "yes to flag deliveries without a photo"),
]
BILL_TERMS = [("Bill no", ""), ("Period to", "Required: work up to this date"), ("Period from", ""), ("LD deducted previously", "")]

# sheet, what it is, [(column, meaning)]
TABLES = [
    ("BOQ", "The bill of quantities. Needed for the progress check.", [
        ("Item", "Item number"), ("Description", ""), ("Unit", ""), ("Quantity", ""), ("Rate", ""), ("Amount", "Optional"),
        ("SOP", "Optional: name of the procedure in the SOPs sheet")]),
    ("Claim", "The contractor's bill. Leave empty to check progress and quality only.", [
        ("Item", ""), ("Unit", ""), ("Previous qty", ""), ("This bill qty", ""), ("Cumulative qty", ""), ("Rate", ""),
        ("Amount this bill", "")]),
    ("Measurements", "Site measurements: the TOTAL done to date at each location.", [
        ("Item", ""), ("Location", "Same spelling in Checks, Tests and Defects"), ("Quantity", ""), ("Date", ""),
        ("Source", "site, survey, drone or ai"), ("Confirmed", "yes once a person has checked an ai reading"),
        ("Photos", "File names, ; between several"), ("Note", "")]),
    ("Checks", "Inspection results for the steps of each procedure.", [
        ("Item", ""), ("Location", ""), ("Step", "Step id or name from SOPs"), ("Date", ""), ("Result", "pass, fail or waived"),
        ("By", ""), ("Photos", ""), ("Note", "")]),
    ("SOPs", "The steps each kind of work must pass, one row a step.", [
        ("SOP", "Short name"), ("SOP name", ""), ("Step", "Step id"), ("Step name", ""), ("After", "Steps that must pass first"),
        ("Min days after", "For example pour:7"), ("Photo required", "yes or no"),
        ("Holds payment", "no for a step that happens after payment"), ("Required", "yes or no"),
        ("Items", "BOQ items this applies to, ; between")]),
    ("Test limits", "What a test result must reach. Take these from the specification.", [
        ("Test", ""), ("Items", "BOQ items, empty for any"), ("Min each", ""), ("Max each", ""), ("Min average", ""),
        ("Samples required", ""), ("Hold if failed", "yes unless you write no"), ("Hold if missing", "no unless you write yes")]),
    ("Tests", "Test results, one row a sample.", [
        ("Item", ""), ("Location", ""), ("Test", "Same name as in Test limits"), ("Date", ""), ("Value", ""),
        ("Batch", "Samples judged together; the date if empty"), ("Report", "Report number"), ("Photos", "Report file")]),
    ("Defects", "Defect or non-conformance register.", [
        ("NCR", "Reference"), ("Item", ""), ("Location", "Empty holds the whole item"), ("Description", ""), ("Raised", "Date"),
        ("Severity", "minor, major or critical"), ("Closed", "Date"), ("Closed by", ""), ("Hold payment", "yes unless you write no"),
        ("Photos", "Of the defect"), ("Closure photos", "Of the repair")]),
    ("Plan", "Planned dates, to compare progress with the programme.", [
        ("Item", ""), ("Planned start", ""), ("Planned finish", "")]),
    ("Milestones", "Dates by which a share of the work must be done.", [
        ("Milestone", ""), ("Due", ""), ("Items", "Empty for the whole BOQ"), ("Required %", "100 if empty")]),
    ("Deductions", "Other percentages taken from the bill, for example TDS or cess.", [("Deduction", ""), ("Percent", "")]),
    ("Certified before", "What earlier bills certified.", [("Item", ""), ("Qty certified", ""), ("Amount certified", "")]),
    ("Orders", "Purchase orders. Needed for the procurement check.", [
        ("Order no", ""), ("Date", ""), ("Supplier", ""), ("Material", "Use the same name in the other sheets"), ("Unit", ""),
        ("Quantity", ""), ("Rate", "Before tax"), ("Due date", "")]),
    ("Deliveries", "What arrived.", [
        ("Delivery note", ""), ("Date", ""), ("Order no", ""), ("Material", ""), ("Unit", ""), ("Quantity", "Received"),
        ("Rejected", "Damaged or refused"), ("Received by", ""), ("Photos", "")]),
    ("Invoices", "Supplier invoices, one row a material.", [
        ("Invoice no", ""), ("Date", ""), ("Supplier", ""), ("Order no", ""), ("Material", ""), ("Unit", ""), ("Quantity", ""),
        ("Rate", "Before tax"), ("Amount", "Before tax"), ("Paid", "yes if already paid")]),
    ("Specifications", "What a material's label or plate must say.", [
        ("Material", ""), ("Property", "For example grade or make"), ("Required", "; between acceptable values")]),
    ("Labels", "What the label actually says, read by a person from the photo.", [
        ("Delivery note", ""), ("Material", ""), ("Property", ""), ("Label says", ""), ("Photo", ""), ("Read by", ""),
        ("Confirmed", "yes once checked")]),
    ("Norms", "Material needed for each unit of work, to find material not accounted for.", [
        ("Item", "BOQ item"), ("Material", ""), ("Quantity per unit", ""), ("Unit", "Of the material"), ("Wastage %", "Allowed")]),
    ("Stock", "Material counted on site.", [("Material", ""), ("Quantity", ""), ("Date", "Date of the count")]),
]
TEXT_COLUMNS = {"Item", "Items", "Order no", "Delivery note", "Invoice no", "NCR", "After", "Min days after"}
DATE_COLUMNS = {"Date", "Due", "Due date", "Raised", "Closed", "Planned start", "Planned finish"}
HEAD = PatternFill("solid", fgColor="DDE7F3")
BLANK_ROWS = 300  # rows formatted in advance, so item numbers stay as typed


def workbook() -> Workbook:
    book = Workbook()
    readme = book.active
    readme.title = "Read me"
    readme.append(["Fill in only the sheets you need. Leave the others empty."])
    readme.append(["Progress and quality check: Bill, BOQ and whatever records you have. Add Claim to certify a bill."])
    readme.append(["Procurement check: Orders, Deliveries and Invoices."])
    readme.append(["Keep the sheet names and column headings. Put photo files in the same upload."])
    readme.append([])
    readme.append(["Sheet", "Column", "What to enter"])
    readme.cell(readme.max_row, 1).font = readme.cell(readme.max_row, 2).font = readme.cell(readme.max_row, 3).font = Font(bold=True)

    def fields(title: str, terms: list) -> None:
        sheet = book.create_sheet(title)
        sheet.append(["Field", "Value", "Help"])
        for name, help_text in terms:
            sheet.append([name, None, help_text])
            readme.append([title, name, help_text])
        for cell in sheet[1]:
            cell.font, cell.fill = Font(bold=True), HEAD
        sheet.column_dimensions["A"].width, sheet.column_dimensions["B"].width = 30, 24
        sheet.column_dimensions["C"].width = 60

    fields("Contract", CONTRACT_TERMS)
    fields("Bill", BILL_TERMS)
    for title, purpose, columns in TABLES:
        readme.append([title, "", purpose])
        readme.cell(readme.max_row, 1).font = Font(bold=True)
        sheet = book.create_sheet(title)
        sheet.append([name for name, _ in columns])
        for index, (name, help_text) in enumerate(columns, start=1):
            readme.append([title, name, help_text])
            cell = sheet.cell(1, index)
            cell.font, cell.fill, cell.alignment = Font(bold=True), HEAD, Alignment(wrap_text=True, vertical="top")
            sheet.column_dimensions[get_column_letter(index)].width = max(14, len(name) + 4)
            style = "@" if name in TEXT_COLUMNS else "yyyy-mm-dd" if name in DATE_COLUMNS else None
            if style:
                for row in range(2, BLANK_ROWS + 2):
                    sheet.cell(row, index).number_format = style
        sheet.freeze_panes = "A2"
    readme.column_dimensions["A"].width, readme.column_dimensions["B"].width = 18, 30
    readme.column_dimensions["C"].width = 80
    return book


def workbook_bytes() -> bytes:
    buffer = io.BytesIO()
    workbook().save(buffer)
    return buffer.getvalue()


def write(path: str | Path) -> None:
    Path(path).write_bytes(workbook_bytes())
