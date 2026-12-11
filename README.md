# 🏥 MediAstra — Pharma Purchase Invoice Extraction Engine

[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![Streamlit](https://img.shields.io/badge/UI-Streamlit-FF4B4B.svg)](https://streamlit.io)
[![PaddleOCR](https://img.shields.io/badge/OCR-PaddleOCR%20PP--OCRv5-0066FF.svg)](https://github.com/PaddlePaddle/PaddleOCR)
[![SQLite](https://img.shields.io/badge/Storage-SQLite%20WAL-003B57.svg)](https://www.sqlite.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

**MediAstra** is an offline-capable, deterministic + vision-assisted extraction engine built for pharmaceutical distributor purchase invoices (born-digital PDFs, scanned bills, and mobile camera photos).

It eliminates the 2–4 hours of daily manual invoice data entry performed by retail medical stores, hospital pharmacies, and pharma ERP operators—extracting medicine names, pack sizes, batch numbers, expiry dates, HSN codes, MRP, PTR/rates, promotional schemes (`10+2`, `9.50+.50`), discounts, and GST tax slabs with strict accounting validation and Human-in-the-Loop review.

---

## 📑 Table of Contents

- [Key Features](#-key-features)
- [System Architecture](#-system-architecture)
- [Supported Invoice & Export Formats](#-supported-invoice--export-formats)
- [Quick Start](#-quick-start)
- [Component Overview](#-component-overview)
- [Extraction Pipeline & Engine Modes](#-extraction-pipeline--engine-modes)
- [Streamlit UI Walkthrough](#-streamlit-ui-walkthrough)
- [Batch Processing, Evaluation & Testing](#-batch-processing-evaluation--testing)
- [Repository Structure](#-repository-structure)
- [Roadmap & Implementation Plan](#-roadmap--implementation-plan)
- [License](#-license)

---

## ⚡ Key Features

1. **Hybrid Smart Document Router & Configurable Engine Modes (`extractor.py`)**:
   - Supports 4 selectable modes across both UI and batch processing:
     - `auto` (**Smart Hybrid**): Uses fast `pdfplumber` coordinate extraction first on born-digital PDFs and automatically escalates to **PaddleOCR 2D Vision recovery** (`paddleocr_hybrid_recovery`) whenever validation flags non-`AUTO_ACCEPT`, math mismatches, or grand total deltas. Routes scanned PDFs (`<40` digital chars/page) and images directly to PaddleOCR.
     - `dual_best` (**Dual Best-of-Both**): Executes both `pdfplumber` and `PaddleOCR` on digital PDFs, scores both candidates with `_candidate_quality_score`, selects the winner, and emits `dual_engine_comparison` telemetry.
     - `paddleocr` (**Force PaddleOCR 2D Vision**): Runs PaddleOCR `PP-OCRv5` + 2D table reconstruction first (with `pdfplumber` fallback only if empty/failed).
     - `pdfplumber` (**Force Digital Only**): Runs pure coordinate/table extraction with zero OCR overhead.

2. **100% Offline Local OCR & 2D Table Engine (`ocr_engine.py`, `paddle_table_engine.py`)**:
   - **Primary Vision OCR**: Lazy-loaded **PaddleOCR 3.8+** (`PP-OCRv5_mobile_det` + `en_PP-OCRv5_mobile_rec` with `return_word_box=True`) paired with gap-based word splitting (`_split_line_words_by_gap`).
   - **2D Table Reconstruction**: Multi-panel copy splitting (`OFFICE COPY` vs `TAX INVOICE`), multi-word header grouping, 1D horizontal ink-projection column lanes, footer/credit-note cutoff, and optional digital glyph cross-verification for alphanumeric Batch/HSN cells.
   - **Mobile Photo Preprocessing**: OpenCV 4-point homography perspective warp (`detect_document_corners`, `four_point_perspective_transform`), morphological shadow attenuation, auto-deskewing, and CLAHE contrast enhancement.
   - **Automatic Fallbacks**: Supports `RapidOCR` (`rapidocr>=2.0.0` or `rapidocr_onnxruntime`) and `pytesseract` if PaddleOCR is unavailable.

3. **Pharma Domain Intelligence & Accounting Invariance**:
   - **Fuzzy Header Alias Mapping**: `rapidfuzz`-powered `ALIAS_DICT` covering 50+ distributor column variations (`Particulars`, `Item Description`, `PTR`, `D.O.E.`, `SCH`, `Mfac/Mkt By`, `HSN`, `Batch No.`).
   - **Column Bleeding & Sub-Column Repair**: Splits merged cells and floating right-aligned numeric columns via regex decomposition and logical sub-column detection.
   - **Scheme & Compound Quantity Parser**: Unpacks `10+2`, `50+5`, `9.50+.50`, and `10*10` into billed `quantity` vs promotional `freeQuantity`.
   - **Multi-Page Continuity & Section Segmentation**: Suppresses repeated page headers and `B/F`/`C/F` running subtotals while separating `Returns Adjusted` / credit-note sub-tables from purchase items.
   - **Closed-Form Accounting & Grand Total Solver**: Validates and reconciles `Amount = Qty × Rate`, `Taxable = Amount - Disc`, `Net = Taxable + GST`, and invoice-level grand total deltas while preserving exact 2-decimal precision.

4. **Pharmacy Compliance, Expiry Sentinel & Product Alias Engine**:
   - **Expiry Normalizer & Shelf-Life Sentinel**: Normalizes 100+ expiry formats (`DEC-28`, `1228`, `02/2028`, leap-year aware end-of-month dates) and flags `EXPIRED_STOCK`, `CRITICAL_SHORT_EXPIRY`, and `SHORT_EXPIRY_RISK`.
   - **HSN & Statutory GST Tax Sentinel (`hsn_tax_sentinel.py`)**: Validates Indian pharma HSN chapters, GST slabs (`0%`, `5%`, `12%`, `18%`, `28%`), CGST/SGST/IGST splits, and Input Tax Credit (ITC) eligibility.
   - **Master Product Alias Engine (`product_alias_engine.py`)**: Maps distributor drug descriptions to internal pharmacy ERP item codes (`pharmacy_master_items` & `product_aliases`) via token normalization and fuzzy matching.

5. **Supplier Layout Memory & SQLite Persistence (`storage/`)**:
   - Transactional SQLite database (`mediastra.db`, WAL mode) with 10 normalized tables for suppliers, layout profiles, documents, extraction runs, review sessions, audit events, stock inventory, stock movements, master items, and product aliases.
   - Sidebar UI and backend support (`delete_cached_templates()`) to inspect and remove individual or all cached supplier templates.

6. **Multi-ERP Export Adapters (`export_engine.py`) & Autonomous Watcher (`watcher.py`)**:
   - Generates **Marg ERP 9+ CSV**, **TallyPrime Purchase Voucher XML**, **Busy/Vyapar Excel**, **Formatted Excel (`.xlsx`)** with live `=SUM()` formulas, **Canonical Stock Sync JSON**, and standard **CSV**.
   - Background `InvoiceFolderWatcher` monitors `incoming_invoices/`, probes file write locks, processes invoices, auto-syncs `AUTO_ACCEPT` bills to SQLite stock inventory, and routes files to `processed_invoices/`, `review_queue/`, or `corrupted_invoices/`.

---

## 🏛️ System Architecture

```text
                        ┌───────────────────────────────────────┐
                        │     Distributor PDF / Image / Photo   │
                        │ (Born-digital, Scanned, PNG/JPG/TIFF) │
                        └───────────────────┬───────────────────┘
                                            │
                                            ▼
┌───────────────────────────────────────────────────────────────────────────────┐
│                  Hybrid Smart Document Router (extractor.py)                  │
│  engine_mode: "auto" | "dual_best" | "paddleocr" | "pdfplumber"               │
│  - Born-Digital (>=40 chars/pg) -> pdfplumber coordinates first               │
│      └─> Auto-recover via PaddleOCR 2D on math errors / non-AUTO_ACCEPT       │
│  - Scanned / Image / Photo -> OpenCV Rectify + PaddleOCR PP-OCRv5             │
│      └─> 2D Table Engine (paddle_table_engine.py) | Fallback: RapidOCR/Tesseract│
└───────────────────────────────────────┬───────────────────────────────────────┘
                                        │
                                        ▼
┌───────────────────────────────────────────────────────────────────────────────┐
│                 Deterministic Pharma & Accounting Pipeline                    │
│  - Fuzzy Headers (rapidfuzz) & Column Bleeding / Sub-Column Reconstruction    │
│  - Compound & Fractional Scheme Unpacker (10+2, 9.50+.50)                     │
│  - Multi-Page Continuation Filtering & Returns/Credit-Note Segmentation       │
│  - Closed-Form Row Solver & Grand Total Reconciliation                        │
│  - Expiry Risk Sentinel, Margin/PPV Analytics & HSN/GST Tax Audit             │
└───────────────────────────────────────┬───────────────────────────────────────┘
                                        │
                        ┌───────────────┴───────────────┐
                        ▼                               ▼
      ┌───────────────────────────────────┐ ┌───────────────────────────────────┐
      │ Persistence & Alias Memory        │ │ Streamlit Review & Ops UI (app.py)│
      │ - SQLite WAL (mediastra.db)       │ │ - Single Invoice + PDF Preview    │
      │ - Supplier Layout Profiles        │ │ - Batch Queue & Hot-Folder Daemon │
      │ - Product Aliases & Stock Ledger  │ │ - Evaluation & Error Analysis     │
      └─────────────────┬─────────────────┘ └─────────────────┬─────────────────┘
                        │                                     │
                        └──────────────────┬──────────────────┘
                                           │
                                           ▼
                        ┌───────────────────────────────────────┐
                        │   Export & ERP Integration Layer      │
                        │ - Formatted Excel (.xlsx) w/ =SUM()   │
                        │ - Marg ERP 9+ CSV & TallyPrime XML    │
                        │ - Busy/Vyapar Excel & Canonical JSON  │
                        └───────────────────────────────────────┘
```

*(Note: The repository also includes an experimental `standalone_extractor/` package for extracting stated invoice values directly via PyMuPDF + `pdfplumber` without synthetic recalculations.)*

---

## 📊 Supported Invoice & Export Formats

- **Inputs**:
  - **Born-Digital PDFs**: Invoices generated by Marg ERP, Busy, TallyPrime, Vyapar, MedPlus, and custom distributor ERPs.
  - **Scanned PDFs & Camera Photos**: Multi-page raster PDFs and `.png`, `.jpg`, `.jpeg`, `.tiff`, `.bmp` images.
- **Outputs**:
  - **Formatted Excel (`.xlsx`)**: Styled pharmacy sheet with header card, currency masks (`₹#,##0.00`), zebra striping, and live `=SUM()` formulas.
  - **Marg ERP 9+ CSV**: Ready-to-import distributor purchase CSV (`export_to_marg_csv`).
  - **TallyPrime XML**: Purchase voucher XML with batch allocations and CGST/SGST/IGST ledgers (`export_to_tally_xml`).
  - **Busy / Vyapar Excel (`.xlsx`)**: Retail POS purchase import workbook (`export_to_busy_vyapar_excel`).
  - **Canonical Stock Payload (`.json`) & Standard CSV**: Normalized line items, returns, and tax metadata for ERP/API sync.
  - **SQLite Stock Ledger (`mediastra.db`)**: Atomic stock receipts (`Billed + Free`) and credit-note return deductions.

---

## 🚀 Quick Start

### 1. Prerequisites

- **Python 3.11 – 3.13** recommended for full PaddleOCR `PP-OCRv5` support (`paddlepaddle` does not yet publish wheels for Python 3.14).
- Virtual environment recommended.

### 2. Installation

```bash
# Clone the repository
git clone https://github.com/sunil872/pharma-pdf-extractor.git
cd pharma-pdf-extractor

# Create & activate virtual environment
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt
```

### 3. Run the Streamlit Application

```bash
streamlit run app.py
```

Open `http://localhost:8501` in your browser.

### 4. Run Tests, Benchmarks & Utilities

```bash
# 1. Run full automated unit & integration test suite (Phases 1-9)
python -m pytest tests/ -v

# 2. Run benchmark across Sample Invoices/
python benchmark_samples.py

# 3. Run experimental standalone stated-value benchmark
python standalone_extractor/test_benchmark.py

# 4. Convert any PDF/XLSX/CSV/JSON/Image into token-optimized Markdown
python scripts/file_to_md.py "Sample Invoices/Sunil_Medicare_Sample_Invoice.pdf" --stats

# 5. Migrate legacy JSON profiles/templates into SQLite (if upgrading from JSON-only state)
python scripts/migrate_json_to_sqlite.py
```

### 5. Deploying on Streamlit Community Cloud

- System libraries are declared in [`packages.txt`](packages.txt) (`libgl1`, `libgomp1`, `tesseract-ocr`).
- For full **PaddleOCR `PP-OCRv5`** support on Streamlit Cloud, choose **Python 3.12** or **Python 3.13** under **Advanced settings**.
- On Python 3.14+, [`requirements.txt`](requirements.txt) automatically skips `paddlepaddle` / `paddleocr` via environment markers and falls back cleanly to `pdfplumber`, `RapidOCR` (`rapidocr>=2.0.0`), and `pytesseract`.

---

## 🧩 Component Overview

| Module | File / Directory | Description |
|---|---|---|
| **Core Extractor** | [`extractor.py`](extractor.py) | Hybrid smart router (`auto`, `dual_best`, `paddleocr`, `pdfplumber`), fuzzy header matching, column bleeding & sub-column repair, scheme parsing, multi-page continuity, expiry/margin analytics, closed-form accounting solver, and profile memory. |
| **Local OCR & Vision Prep** | [`ocr_engine.py`](ocr_engine.py) | Lazy 100% offline OCR (`PaddleOCR 3.8 PP-OCRv5` primary with word-box gap splitting, `RapidOCR` 1.x/2.x & `pytesseract` fallbacks) and OpenCV perspective warp, shadow attenuation, deskewing, and CLAHE. |
| **2D OCR Table Engine** | [`paddle_table_engine.py`](paddle_table_engine.py) | Multi-panel splitting, multi-word header reconstruction, 1D horizontal ink-projection column lanes, footer cutoff, and digital PDF glyph verification. |
| **Standalone Stated Extractor** | [`standalone_extractor/`](standalone_extractor/) | Experimental PyMuPDF + `pdfplumber` stated-value engine (`StatedInvoice`, `StatedLineItem`, `StatedTaxSlab`) extracting printed numbers without synthetic recalculation. |
| **Streamlit Web UI** | [`app.py`](app.py) | 4-tab workspace for single-invoice inspection, batch processing & review queue, hot-folder watcher + alias management, and evaluation diagnostics, plus sidebar engine selector & template cache manager. |
| **Batch Processor** | [`batch_processor.py`](batch_processor.py) | Error-isolated multi-document pipeline with SHA-256 deduplication, SQLite audit logging, batch exports, and stock inventory sync. |
| **Hot-Folder Watcher** | [`watcher.py`](watcher.py) | Background daemon (`InvoiceFolderWatcher`) with file write-lock probing, automatic `AUTO_ACCEPT` stock sync, multi-ERP export generation, and folder routing. |
| **HSN & GST Tax Sentinel** | [`hsn_tax_sentinel.py`](hsn_tax_sentinel.py) | Validates pharma HSN chapters, statutory GST slabs (`0/5/12/18/28%`), CGST/SGST/IGST line splits, and ITC eligibility. |
| **Product Alias Engine** | [`product_alias_engine.py`](product_alias_engine.py) | Token normalization, supplier/global alias resolution, and fuzzy matching against the internal pharmacy master item catalog. |
| **Export & ERP Adapters** | [`export_engine.py`](export_engine.py) | Formatted `.xlsx` (live `=SUM()` formulas), canonical JSON, Marg ERP 9+ CSV, TallyPrime XML vouchers, and Busy/Vyapar Excel. |
| **Storage & Persistence** | [`storage/`](storage/) | SQLite WAL database (`database.py`, `models.py`, `repositories.py`) managing 10 normalized tables and bidirectional profile sync. |
| **Evaluation Suite** | [`evaluation/`](evaluation/) | Ground-truth dataset manifest, cell-level field accuracy (`field_accuracy.py`), confusion matrix & root-cause taxonomy (`evaluator.py`), and report generators. |
| **Utility Scripts** | [`scripts/`](scripts/) | `file_to_md.py` (token-optimized Markdown converter) and `migrate_json_to_sqlite.py` (JSON-to-SQLite migration). |

---

## 🔬 Extraction Pipeline & Engine Modes

1. **Document Routing (`extract_pdf_table`)**:
   - Inspects digital character density (`avg_digital_chars < 40` or `ocr_engine.is_scanned_pdf()`).
   - Executes according to `engine_mode`:
     - **`auto`** (default): Born-digital PDFs run `pdfplumber` coordinate/table extraction first; if validation flags `REVIEW_REQUIRED`, `UNRESOLVED`, `critical_mismatches > 0`, or `UNRECONCILED_MISMATCH`, `PaddleOCR` 2D recovery runs automatically and wins if `_candidate_quality_score` is higher. Scanned PDFs & images go directly to `PaddleOCR` primary.
     - **`dual_best`**: Runs both `pdfplumber` and `PaddleOCR` on digital PDFs, compares quality scores, picks the winner, and attaches `dual_engine_comparison` metrics.
     - **`paddleocr`**: Forces `PaddleOCR` 2D vision first (`pdfplumber` fallback only if empty/failed).
     - **`pdfplumber`**: Forces pure digital `pdfplumber` parsing without invoking OCR.
2. **Header Identification & Column Reconstruction**:
   - Matches distributor headers against canonical fields (`itemName`, `pack`, `company`, `batchNo`, `expiryDate`, `quantity`, `freeQuantity`, `mrp`, `rate`, `discountPercent`, `amount`, `taxableAmount`, `cgstPercent`, `sgstPercent`, `gstPercent`, `netAmount`, `hsnCode`) using `rapidfuzz` + priority scoring.
   - Splits bleeding columns and glued numeric sub-columns; uses ink-projection valleys in `paddle_table_engine.py` for borderless/right-aligned OCR tables.
3. **Compound & Fractional Quantity Resolution**:
   - `"10+2"` → `quantity = 10`, `freeQuantity = 2`; `"9.50+.50"` → `quantity = 9.50`, `freeQuantity = 0.50`; `"10*10"` → `quantity = 100`.
4. **Closed-Form Accounting & Grand Total Solver**:
   $$\text{Amount} = \text{Quantity} \times \text{Rate}$$
   $$\text{Taxable} = \text{Amount} - \left(\text{Amount} \times \frac{\text{Disc\%}}{100}\right)$$
   $$\text{GST Amount} = \text{Taxable} \times \frac{\text{GST\%}}{100}$$
   $$\text{Net Amount} = \text{Taxable} + \text{GST Amount}$$
   Reconciles line totals against printed invoice totals (`reconcile_invoice_grand_totals`) while preserving exact 2-decimal precision.

---

## 🖥️ Streamlit UI Walkthrough

### Sidebar Controls
- **Extraction Engine Selector**: Switch live between `Smart Hybrid`, `Dual Best-of-Both`, `Force PaddleOCR`, and `Force pdfplumber`.
- **Cached Templates Manager**: View total saved supplier templates, delete any single supplier template (`✕`), or clear all templates (`🗑️ Clear All Templates`).

### Main Workspace Tabs
1. **📄 Single Invoice Extraction**:
   - Upload a PDF or image (`pdf`, `png`, `jpg`, `jpeg`, `tiff`, `bmp`).
   - Inspect auto-detected Supplier Name (editable), GSTIN, Invoice No/Date, Engine Confidence (`AUTO_ACCEPT` / `REVIEW_REQUIRED` / `UNRESOLVED`), active engine label, and Dual Comparison telemetry (when `dual_best` is active).
   - Side-by-side **Interactive Column Mapper** (with draggable splitter + Expiry Date Format selector + 1-click *Save as Supplier Template*) and **PDF/Image Preview** (multi-page navigation).
   - Verified Purchase Line Items preview with multi-page continuation filtering notice, Returns/Credit Notes sub-table, HSN & Statutory GST ITC Breakdown expander, 5 download buttons (Marg CSV, Tally XML, Excel `.xlsx`, Stock Payload `.json`, Standard CSV), and 1-click **Commit to Stock Inventory Database**.
2. **📦 Batch Processing & Review Queue**:
   - Upload multiple files or point to a local folder path, run batch extraction using the selected `engine_mode`, inspect KPIs + Review Queue warnings, and download consolidated CSV, Excel, or JSON.
3. **📁 Hot-Folder Ingestion Daemon**:
   - Start/stop the background `InvoiceFolderWatcher` or trigger *Scan & Ingest Now*, inspect inbox/archive/review/error folder metrics, seed default pharmacy master items, and register custom supplier product aliases.
4. **📊 Evaluation & Error Analysis**:
   - Run the manifest evaluation suite directly from the UI and inspect overview KPIs, field-level metrics, mapping confusion matrix, `AUTO_ACCEPT` safety analysis, and engineering priorities.

---

## 🧪 Batch Processing, Evaluation & Testing

- **Automated Test Suite (`tests/`)**:
  71 tests across 9 phase test modules covering scheme accounting, row reconstruction, OCR preprocessing & RapidOCR 2.x compatibility, multi-ERP export & stock sync, 4-point mobile perspective warp, multi-page continuity, expiry & margin engine, hot-folder watcher + alias + tax sentinel, PaddleOCR 2D table engine, template deletion, and dual-engine routing:
  ```bash
  python -m pytest tests/ -v
  ```
- **Evaluation Harness (`evaluation/`)**:
  Separates datasets into `GOLDEN`, `REAL`, `SYNTHETIC`, and `EDGE_CASE`, backed by [`evaluation/golden_manifest_v1.json`](evaluation/golden_manifest_v1.json) (immutable 9-document SHA-256 baseline) and [`evaluation/field_ground_truth_manifest.json`](evaluation/field_ground_truth_manifest.json) (cell-by-cell ground truth across 17 canonical fields). See [`evaluation/README.md`](evaluation/README.md) for details.

---

## 📁 Repository Structure

```text
pharma-pdf-extractor/
├── app.py                              # Streamlit 4-tab UI & sidebar engine/template controls
├── extractor.py                        # Core hybrid extraction, normalization & accounting engine
├── ocr_engine.py                       # Offline PaddleOCR PP-OCRv5 / RapidOCR / Tesseract + OpenCV prep
├── paddle_table_engine.py              # 2D OCR word-box table & multi-panel reconstruction engine
├── batch_processor.py                  # Batch ingestion, deduplication & consolidated exports
├── watcher.py                          # Autonomous hot-folder ingestion daemon
├── export_engine.py                    # Formatted Excel, Marg CSV, Tally XML, Busy/Vyapar & JSON exports
├── hsn_tax_sentinel.py                 # Pharma HSN & statutory GST / ITC compliance auditor
├── product_alias_engine.py             # Drug token normalizer & pharmacy master alias resolver
├── benchmark_samples.py                # Sample Invoices/ benchmark runner
├── benchmark_manifest.json             # Legacy 9-invoice benchmark manifest
├── requirements.txt                    # Python deps with Python <3.14 / >=3.14 markers
├── packages.txt                        # System apt deps for Streamlit Cloud (libgl1, libgomp1, tesseract-ocr)
├── PROJECT_STATE.md                    # Cross-IDE memory ledger & development phase history
├── IMPLEMENTATION_PLAN.md              # Architecture blueprint & phase-by-phase roadmap
├── AGENTS.md                           # Root AI agent guidelines
├── docs/
│   └── ARCHITECTURE_AND_CONVERSATIONS.md
├── standalone_extractor/               # Experimental stated-value PyMuPDF + pdfplumber engine
│   ├── api.py
│   ├── column_classifier.py
│   ├── models.py
│   ├── normalizers.py
│   ├── table_engine.py
│   └── test_benchmark.py
├── storage/                            # SQLite WAL persistence layer (10 tables)
│   ├── database.py
│   ├── models.py
│   └── repositories.py
├── evaluation/                         # Evaluation harness, manifests, results & reports
│   ├── evaluator.py
│   ├── field_accuracy.py
│   ├── field_ground_truth.py
│   ├── field_ground_truth_manifest.json
│   ├── golden_manifest_v1.json
│   ├── ground_truth.py
│   ├── manifest.json
│   ├── models.py
│   ├── report_generator.py
│   ├── README.md
│   ├── reports/
│   └── results/
├── scripts/
│   ├── file_to_md.py                   # Token-optimized file-to-Markdown converter
│   └── migrate_json_to_sqlite.py       # JSON profile/template migration script
├── tests/                              # Pytest suite (71 unit & integration tests across Phases 1-9)
├── Sample Invoices/                    # Distributor PDF invoice samples
└── .agents/                            # Agent rules & file-to-md skill definitions
```

---

## 🗺️ Roadmap & Implementation Plan

See [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md) for the complete phase-by-phase breakdown (Phases 1–15 completed and upcoming horizons) and [`PROJECT_STATE.md`](PROJECT_STATE.md) for the cross-IDE operational ledger.

---

## 📜 License

This project is licensed under the MIT License — see the `LICENSE` file for details.
