# Licences of what Site checks uses

The programs and models below are not copied into this repository: they are
downloaded from their publishers (the helmet and vest checker the first time a
rule needs it). One thing is copied: `progress_verify/cameras/ppe.py` contains a
shortened form of the post-processing code of PPE RF-DETR Small
(Copyright 2026 Infra Intelligence, [Apache 2.0](licenses/apache-2.0.txt)).

| Part | What it does here | Licence |
| --- | --- | --- |
| D-FINE nano detector, trained on COCO (`ustc-community/dfine-nano-coco`, ONNX copy by `onnx-community`) | finds people, vehicles and animals | Apache 2.0 |
| [PPE RF-DETR Small](https://huggingface.co/infra-intelligence/ppe-rfdetr-small) detector and head classifier, built on RF-DETR (Roboflow) and DINOv2-small (Meta) | says who wears a helmet and a vest | Apache 2.0 |
| ONNX Runtime | runs the models | MIT |
| OpenCV (`opencv-python-headless`) | video files and streams, areas, teaching | Apache 2.0. Its packages include FFmpeg, under LGPL 2.1 |
| NumPy | arithmetic on pictures | BSD 3-Clause, with smaller parts under MIT, Zlib, 0BSD and CC0 |
| Pillow | pictures | MIT-CMU |
| openpyxl | Excel files | MIT |
| xlrd | old-format `.xls` files | BSD (its own licence text comes with the package) |
| pypdf | text of PDF contracts | BSD 3-Clause |
| cryptography (installed with pypdf) | opens PDFs locked with a blank password | Apache 2.0 or BSD 3-Clause |

The helmet and vest checker was trained by its authors on Construction Site Safety
(CC BY 4.0), Hard Hat Workers (public domain), Open Images V7 (CC BY) and Wikimedia
Commons pictures; 351 of the last are CC BY-SA. Its authors release the weights
under Apache 2.0 on their view that trained weights are not copies of the pictures,
which no court has confirmed. Every picture is credited in `ATTRIBUTION.csv` at the
project's page.

If you pass Site checks on to customers already installed, pass these licences on
with it. This list is not legal advice.
