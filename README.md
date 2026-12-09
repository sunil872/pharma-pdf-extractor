# 🏥 MediAstra — Pharma Purchase Invoice Extraction Engine

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Streamlit](https://img.shields.io/badge/UI-Streamlit-FF4B4B.svg)](https://streamlit.io)
[![PaddleOCR](https://img.shields.io/badge/OCR-PaddleOCR%20PP--OCRv5-0066FF.svg)](https://github.com/PaddlePaddle/PaddleOCR)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**MediAstra** is an intelligent, high-accuracy extraction engine engineered specifically for pharmaceutical distributor purchase invoices (born-digital PDFs, scanned documents, and bill photos).

It automates the tedious 2–4 hours of manual night-time invoice data entry performed by retail medical stores, hospital pharmacies, and pharma ERP operators—extracting medicine names, batches, expiry dates, HSN codes, MRP, rates, promotional schemes (`10+2`), and GST tax slabs with 99%+ accuracy and strict accounting validation.

---

## 📑 Table of Contents

- [Key Features](#-key-features)
- [System Architecture](#-system-architecture)
- [Supported Invoice Types](#-supported-invoice-types)
- [Quick Start](#-quick-start)
- [Component Overview](#-component-overview)
- [Extraction Pipeline & Heuristics](#-extraction-pipeline--heuristics)
- [Streamlit UI Walkthrough](#-streamlit-ui-walkthrough)
- [Batch Processing & Benchmarks](#-batch-processing--benchmarks)
- [Repository Structure](#-repository-structure)
- [Roadmap & Implementation Plan](#-roadmap--implementation-plan)

---

## ⚡ Key Features

1. **Hybrid Smart Extraction Router (`pdfplumber` + `PaddleOCR 3.8`)**:
   - **Born-Digital PDFs**: Fast, exact coordinate table parsing using `pdfplumber` first (`1.1–4.7s`), automatically escalating to **PaddleOCR 2D Vision recovery** whenever validation flags `REVIEW_REQUIRED` / `UNRESOLVED`, math mismatches, or grand total deltas.
   - **Scanned Invoices & Mobile Photos**: 100% offline, zero-API-cost OCR using **PaddleOCR (`PP-OCRv5_mobile_det` + `en_PP-OCRv5_mobile_rec` with word boxes)** + **2D data-driven column lanes** (`paddle_table_engine.py`) + **OpenCV** preprocessing (4-point homography warp, shadow removal, deskewing, CLAHE), with **RapidOCR ONNX** and **pytesseract** as automatic fallbacks.

2. **Pharma-Specific Intelligence**:
   - **Fuzzy Header Matching**: Auto-maps 50+ distributor header aliases (`Item Description`, `Particulars`, `PTR`, `D.O.E.`, `HSN`, `Batch No.`).
   - **Column Bleeding De-duplication**: Decomposes merged PDF coordinates (e.g., `MRP Rate` or `Batch Expiry` joined together).
   - **Compound Scheme Unpacker**: Splits schemes like `10+2`, `50+5`, or `10*10` into explicit billed quantity vs free promotional stock.
   - **Closed-Form Mathematical Solver**: Automatically repairs broken or misread digits using accounting invariance (`Net = (Qty * Rate - Disc) + GST`).

3. **Layout Profile Memory**:
   - Remembers user corrections keyed by Supplier GSTIN.
   - Supports transactional SQLite persistence (`mediastra.db`) and dual JSON sync (`supplier_profiles.json`, `templates.json`).

4. **Enterprise Formatted Excel Export (`export_engine.py`)**:
   - Generates beautifully styled `.xlsx` sheets with pharmacy headers, currency number formatting (`₹#,##0.00`), zebra striping, and live `=SUM()` formulas.

5. **Human-in-the-Loop Streamlit UI**:
   - Side-by-side interactive PDF/image inspection with editable column remapping and 1-click profile commitment.

---

## 🏛️ System Architecture

```
                                  ┌─────────────────────────────┐
                                  │   Supplier PDF / Images     │
                                  │ (Born-digital / Scanned / JPG)│
                                  └──────────────┬──────────────┘
                                                 │
                                                 ▼
                                  ┌──────────────────────────────────────────┐
                                  │         Hybrid Document Router           │
                                  │ - Digital -> pdfplumber first (~1-4s)    │
                                  │   └─> Auto-recover via PaddleOCR on err  │
                                  │ - Scanned/Photo -> PaddleOCR PP-OCRv5+CV │
                                  │   └─> Fallback: RapidOCR ONNX/Tesseract  │
                                  └────────────────────┬─────────────────────┘
                                                 │
                                                 ▼
                                  ┌─────────────────────────────┐
                                  │   Heuristic & Math Pipeline │
                                  │ - Fuzzy Aliases (rapidfuzz) │
                                  │ - Column Bleeding Repair    │
                                  │ - Compound Quantity Unpack  │
                                  │ - Closed-Form Math Solver   │
                                  └──────────────┬──────────────┘
                                                 │
                                  ┌──────────────┴──────────────┐
                                  ▼                             ▼
                  ┌──────────────────────────────┐ ┌──────────────────────────────┐
                  │ Layout Profile Memory Engine │ │  Streamlit Review UI         │
                  │ (SQLite DB / Profiles JSON)  │ │  (Interactive Column Mapper) │
                  └──────────────┬───────────────┘ └──────────────┬───────────────┘
                                 │                                │
                                 └────────────────┬───────────────┘
                                                  │
                                                  ▼
                                   ┌─────────────────────────────┐
                                   │ Export & Integration Layer  │
                                   │ - Formatted Excel (.xlsx)   │
                                   │ - Clean CSV / JSON          │
                                   │ - SQLite Ingestion          │
                                   └─────────────────────────────┘
```

---

## 🚀 Quick Start

### 1. Prerequisites
- Python 3.11+
- Virtual environment (recommended)

### 2. Installation

```bash
# Clone the repository
git clone https://github.com/sunil872/pharma-pdf-extractor.git
cd pharma-pdf-extractor

# Create & activate virtual environment
python -m venv .venv
# On Windows PowerShell:
.venv\Scripts\Activate.ps1
# On Linux / macOS:
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### 3. Run the Streamlit Application

```bash
streamlit run app.py
```
Open your browser at `http://localhost:8501`.

### 4. Run Batch Processing / Benchmark

```bash
# Process all sample invoices in batch mode
python batch_processor.py "Sample Invoices"
```

### 5. Deploying on Streamlit Community Cloud

- System packages are declared in [`packages.txt`](file:///packages.txt) (`libgl1`, `libgomp1`, `tesseract-ocr`).
- For full **PaddleOCR `PP-OCRv5`** support on Streamlit Cloud, select **Python 3.12** or **Python 3.13** under **Advanced settings** when deploying (`paddlepaddle` does not yet publish wheels for Python 3.14).
- If deployed on Python 3.14, [`requirements.txt`](file:///requirements.txt) automatically skips `paddlepaddle`/`paddleocr` so installation succeeds cleanly and falls back to `pdfplumber`, `RapidOCR` (`rapidocr>=2.0.0`), and `pytesseract`.

---

## 🧩 Component Overview

| Module | File | Description |
|---|---|---|
| **Core Extractor** | [`extractor.py`](file:///extractor.py) | Hybrid smart router (`pdfplumber` + `PaddleOCR` recovery), fuzzy aliases, boundary alignment, row accounting solver, profile lookup. |
| **Local OCR Engine** | [`ocr_engine.py`](file:///ocr_engine.py) | Lazy 100% offline OCR with **PaddleOCR (`PP-OCRv5`)** primary + OpenCV preprocessing + **RapidOCR ONNX** & **pytesseract** fallbacks. |
| **2D OCR Table Engine** | [`paddle_table_engine.py`](file:///paddle_table_engine.py) | Multi-panel splitting, data-driven 2D column lanes, headerless HSN/GST splitting, and digital glyph verification for OCR boxes. |
| **Excel & ERP Exporter** | [`export_engine.py`](file:///export_engine.py) | Formatted `.xlsx` exporter (live `=SUM()` formulas), plus Marg ERP 9+ CSV, TallyPrime XML, and Busy/Vyapar adapters. |
| **Streamlit Web UI** | [`app.py`](file:///app.py) | Interactive purchase import workspace, live PDF viewer, column remapping, batch execution UI. |
| **Batch Processor** | [`batch_processor.py`](file:///batch_processor.py) | Bulk ingestion engine for processing directories of invoices with failure isolation and metrics reporting. |
| **Storage & Persistence** | [`storage/`](file:///storage/) | SQLite database layer (`database.py`, `models.py`, `repositories.py`) with JSON profile sync. |
| **Evaluation Suite** | [`evaluation/`](file:///evaluation/) | Precision benchmark harness comparing extraction results against golden ground truth datasets. |
| **Token Reduction Tool** | [`scripts/file_to_md.py`](file:///scripts/file_to_md.py) | Universal document-to-markdown converter to minimize LLM token usage during inspections. |

---

## 🔬 Extraction Pipeline & Heuristics

1. **Header Identification**:
   - `rapidfuzz.fuzz.token_sort_ratio` matches header tokens against canonical fields (`itemName`, `batchNo`, `expiryDate`, `quantity`, `freeQuantity`, `mrp`, `rate`, `discountPercent`, `hsnCode`, `gstPercent`, `netAmount`).
2. **Column Bleeding Splitter**:
   - Separates merged text in overlapping bounding boxes using regex pattern matchers for alphanumeric tokens and decimal amounts.
3. **Compound Quantity Resolution**:
   - Handles patterns such as `"10+2"` -> `quantity=10, freeQuantity=2`, `"10*10"` -> `quantity=100`, `"2 BOX"` -> `quantity=2, unit="BOX"`.
4. **Closed-Form Accounting Solver**:
   $$\text{Amount} = \text{Quantity} \times \text{Rate}$$
   $$\text{Taxable} = \text{Amount} - \left(\text{Amount} \times \frac{\text{Disc\%}}{100}\right)$$
   $$\text{GST Amount} = \text{Taxable} \times \frac{\text{GST\%}}{100}$$
   $$\text{Net Amount} = \text{Taxable} + \text{GST Amount}$$
   If OCR misreads a single digit (e.g. `'8'` as `'3'`), the solver reconciles the row mathematically.

---

## 📊 Formats Supported

- **Digital PDFs**: Born-digital PDF invoices generated from Marg ERP, Busy, Tally, Vyapar, MedPlus, etc.
- **Scanned PDFs & Photos**: Multi-page scanned bills, PNG, JPEG, TIFF images.
- **Exports**:
  - **Formatted Excel (`.xlsx`)**: Ready for accountant review with formulas and styling.
  - **Standard CSV**: Ready for ERP import (Marg, Tally, Vyapar).
  - **Structured JSON**: Ready for REST APIs and cloud synchronization.
  - **SQLite Database**: Native transaction history stored locally.

---

## 📜 License

This project is licensed under the MIT License — see the LICENSE file for details.
