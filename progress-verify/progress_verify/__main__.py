"""python -m progress_verify PROJECT_FOLDER"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .engine import verify
from .loaders import InputError, load_project
from .report import write_outputs


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="progress_verify",
        description="Check a contractor's bill against the contract, BOQ, SOP checks and site evidence.",
    )
    parser.add_argument("project", help="folder with contract.json, bill.json, boq, claim and evidence files")
    parser.add_argument("--out", help="where to write report.md and certificate.csv (default: PROJECT/out)")
    parser.add_argument("--vision-model", help="folder of an OpenVINO vision model, for an advisory look at photos")
    parser.add_argument("--device", default="CPU", help="device for the vision model (default: CPU)")
    args = parser.parse_args(argv)

    try:
        project = load_project(args.project)
        vision = None
        if args.vision_model:
            if not Path(args.vision_model).is_dir():
                raise InputError(f"vision model folder not found: {args.vision_model}")
            from .vision import OpenVinoBackend

            vision = OpenVinoBackend(args.vision_model, args.device)
    except InputError as exc:
        print(f"Input problem: {exc}", file=sys.stderr)
        return 2
    except ImportError as exc:
        print(f"The vision check needs 'pip install openvino-genai pillow numpy' ({exc})", file=sys.stderr)
        return 2

    result = verify(project, vision)
    report, certificate = write_outputs(result, Path(args.out) if args.out else project.root / "out")
    currency = project.contract.currency
    errors = sum(i.severity == "error" for i in result.issues)
    warnings = sum(i.severity == "warning" for i in result.issues)
    print(f"Claimed this bill:     {currency} {result.claimed_gross:,.2f}")
    print(f"Certifiable this bill: {currency} {result.certified_gross:,.2f}")
    print(f"Net payable:           {currency} {result.net:,.2f}")
    print(f"Errors: {errors}   Things to check: {warnings}")
    print(f"Report: {report}\nCertificate: {certificate}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
