# 📋 MediAstra — Implementation Plan & Roadmap

> **Document Status**: Live & Up-to-Date  
> **Last Updated**: December 2026  
> **Project Phase**: Production-Ready Hybrid Extraction Engine + Multi-Engine Telemetry & Compliance Suite

---

## 🎯 1. Executive Summary & Problem Statement

### 🏪 Business Pain Point
Retail pharmacy stores and hospital pharmacies receive 10–50 purchase invoices daily from dozens of pharmaceutical distributors. Each distributor uses distinct billing software (Marg ERP, Busy, TallyPrime, Vyapar, MedPlus, custom DOS/ERP tools) with differing column ordering, merged cells, and terminology.
- **Current Manual Process**: Pharmacists spend 2–4 hours every night manually typing medicine names, pack sizes, batch numbers, expiry dates, HSN codes, MRP, PTR/rates, promotional schemes (`10+2`), and GST tax slabs into retail POS/ERP software.
- **Risks**: Manual entry errors lead to expired stock being dispensed, regulatory penalties, stock mismatches, and GST Input Tax Credit (ITC) discrepancies on GSTR-2B.
- **MediAstra Solution**: Fully automated, 100% offline-capable extraction of born-digital PDFs, scanned bills, and camera photos into structured Excel, CSV, Marg/Tally/Busy formats, and SQLite inventory ledgers with closed-form accounting validation and Human-in-the-Loop review.

---

## 🏗️ 2. Architectural Blueprint

```text
+-----------------------------------------------------------------------------------+
|                                 INPUT LAYER                                       |
|  - Born-Digital Invoices (PDF)       - Scanned Bills & Mobile Photos (PDF/Images) |
|  - Interactive Upload (app.py)       - Batch Folder / Hot-Folder Inbox (watcher.py)|
+------------------------------------------+----------------------------------------+
                                           |
                                           v
+-----------------------------------------------------------------------------------+
|                        HYBRID SMART ROUTING & VISION PREP                         |
|  Configurable engine_mode: "auto" | "dual_best" | "paddleocr" | "pdfplumber"      |
|  - Digital PDF (>=40 chars/pg): Fast pdfplumber coordinates first                 |
|      └─> Auto-recover via PaddleOCR 2D if non-AUTO_ACCEPT / math/total mismatch   |
|  - Dual Best-of-Both: Run both pdfplumber & PaddleOCR, pick higher quality score  |
|  - Scanned PDF / Photo: OpenCV 4-point warp, shadow removal, deskew, CLAHE ->     |
|    PaddleOCR 3.8 (PP-OCRv5 + word boxes) -> 2D Table Engine (paddle_table_engine) |
|    -> Lazy fallbacks: RapidOCR (1.x/2.x) / pytesseract                            |
+------------------------------------------+----------------------------------------+
                                           |
                                           v
+-----------------------------------------------------------------------------------+
|                 DETERMINISTIC PHARMA, ACCOUNTING & COMPLIANCE ENGINE              |
|  - Fuzzy Header Matcher (rapidfuzz ALIAS_DICT + priority scoring)                 |
|  - Column Bleeding & Sub-Column Splitters (regex + 1D ink-projection valleys)     |
|  - Compound & Fractional Scheme Unpacker (10+2, 9.50+.50, 10*10)                  |
|  - Multi-Page Continuation Filtering & Returns/Credit-Note Segmentation           |
|  - Closed-Form Accounting & Grand Total Solver (exact 2-decimal precision)        |
|  - Expiry Risk Sentinel, Margin/PPV Analytics, HSN/GST Audit & Product Aliases    |
+------------------------------------------+----------------------------------------+
                                           |
                                           v
+-----------------------------------------------------------------------------------+
|                         PERSISTENCE & LAYOUT MEMORY                               |
|  - SQLite WAL database (mediastra.db: 10 normalized tables in storage/)           |
|  - Keyed by Supplier GSTIN & Layout Signature + Drift Detection                   |
|  - Cache management: delete_cached_templates() (single or clear all)              |
+------------------------------------------+----------------------------------------+
                                           |
                                           v
+-----------------------------------------------------------------------------------+
|                      HUMAN-IN-THE-LOOP UI & AUTOMATION                            |
|  - Streamlit 4-tab UI (app.py): Single Invoice, Batch Queue, Watcher, Evaluation  |
|  - Side-by-side PDF preview, column remapper, expiry format & engine selector     |
+------------------------------------------+----------------------------------------+
                                           |
                                           v
+-----------------------------------------------------------------------------------+
|                              EXPORT & ERP ADAPTERS                                |
|  - Formatted Excel (.xlsx) with live =SUM() formulas & currency masks             |
|  - Marg ERP 9+ CSV, TallyPrime Purchase Voucher XML, Busy/Vyapar Excel            |
|  - Canonical Stock Payload JSON, Standard CSV & SQLite Stock Inventory Sync       |
+-----------------------------------------------------------------------------------+
```

*(Experimental parallel engine: [`standalone_extractor/`](standalone_extractor/) provides a PyMuPDF + `pdfplumber` stated-value extractor that preserves printed invoice figures directly into `StatedInvoice` / `StatedLineItem` Pydantic models without synthetic recalculation.)*

---

## 📅 3. Completed Implementation Phases (Phases 1–15)

### ✅ Phase 1: Foundational Table & Coordinate Extraction
- **Status**: Completed
- **Deliverables**:
  - `pdfplumber`-based coordinate and table extraction pipeline in [`extractor.py`](extractor.py).
  - Comprehensive `ALIAS_DICT` mapping 50+ distributor column header variations (`itemName`, `pack`, `company`, `batchNo`, `expiryDate`, `mrp`, `rate`, `quantity`, `freeQuantity`, `discountPercent`, `amount`, `taxableAmount`, `cgstPercent`, `sgstPercent`, `gstPercent`, `netAmount`, `hsnCode`).
  - Dynamic header band detection and column boundary alignment.

### ✅ Phase 2: Column Bleeding Repair & Compound Quantities
- **Status**: Completed
- **Deliverables**:
  - Regex coordinate decomposition and logical sub-column splitting for adjacent merged columns (e.g., `MRP Rate`, `Batch Expiry`, glued serials/HSN).
  - Compound quantity parser unpacking promotional schemes (`10+2` → 10 billed, 2 free) and pack multipliers (`10*10`).

### ✅ Phase 3: Financial & Tax Reconciliation Engine
- **Status**: Completed
- **Deliverables**:
  - Row-level accounting invariance validation:
    $$\text{Amount} = \text{Quantity} \times \text{Rate}, \quad \text{Taxable} = \text{Amount} - \text{Discount}, \quad \text{Net} = \text{Taxable} + \text{GST}$$
  - Closed-form mathematical constraint solver (`solve_row_accounting_constraints`, `repair_row_accounting`) to reconcile corrupted OCR digits and infer missing/ambiguous column values.

### ✅ Phase 4: Supplier Profile Memory & SQLite Storage
- **Status**: Completed
- **Deliverables**:
  - Layout memory keyed by supplier GSTIN / name and layout signature with layout drift detection.
  - Transactional SQLite persistence in [`storage/`](storage/) (`database.py`, `models.py`, `repositories.py`) with WAL mode and 10 normalized tables (`suppliers`, `supplier_layout_profiles`, `invoice_documents`, `extraction_runs`, `review_sessions`, `audit_events`, `stock_inventory`, `stock_movements`, `pharmacy_master_items`, `product_aliases`).
  - Legacy JSON migration helper in [`scripts/migrate_json_to_sqlite.py`](scripts/migrate_json_to_sqlite.py).

### ✅ Phase 5: Human-in-the-Loop Streamlit Review UI
- **Status**: Completed
- **Deliverables**:
  - Interactive Streamlit workspace in [`app.py`](app.py) with draggable side-by-side PDF/image preview (`render_pdf_preview`), editable supplier name, column remapper, expiry date format selector, and 1-click template saving.

### ✅ Phase 6: Token Economy & Multi-Format Markdown Utility
- **Status**: Completed
- **Deliverables**:
  - [`scripts/file_to_md.py`](scripts/file_to_md.py) converting PDF, XLSX, CSV, DOCX, JSON, and image files into compact Markdown tables for LLM inspection with token statistics (`--stats`).

### ✅ Phase 7: Offline Local OCR & Formatted Excel Export
- **Status**: Completed
- **Deliverables**:
  - [`ocr_engine.py`](ocr_engine.py) providing 100% offline OCR with OpenCV preprocessing, cell-crop re-OCR (`crop_and_reocr_cell`), and PDF raster rendering via PyMuPDF / `pypdfium2`.
  - [`export_engine.py`](export_engine.py) (`export_to_formatted_excel` at line 69) generating styled OpenPyXL workbooks with header cards, currency masks (`₹#,##0.00`), zebra striping, dynamic column widths, and live `=SUM()` formulas.

### ✅ Phase 8: Deterministic Scheme Normalizer & Section Segmentation
- **Status**: Completed
- **Deliverables**:
  - Fractional scheme support (`9.50+.50`, `5.40+.60`, `10+2`) with OCR character repair.
  - Candidate-based accounting classification (`GROSS`, `TAXABLE_PRE_GST`, `NET_POST_GST`).
  - Section segmentation (`segment_invoice_sections` in [`extractor.py`](extractor.py#L4304)) separating `Returns Adjusted` / credit-note rows from purchase line items, plus wrapped description merging.

### ✅ Phase 9: Multi-ERP Output Adapters & Stock Inventory Sync
- **Status**: Completed
- **Deliverables**:
  - **Marg ERP 9+ CSV Adapter**: [`export_to_marg_csv`](export_engine.py#L316).
  - **TallyPrime XML Voucher Generator**: [`export_to_tally_xml`](export_engine.py#L408) with batch allocations and CGST/SGST/IGST ledgers.
  - **Busy & Vyapar Excel Exporter**: [`export_to_busy_vyapar_excel`](export_engine.py#L584).
  - **Canonical Stock JSON & Ledger Sync**: [`export_to_canonical_json`](export_engine.py#L237) and [`StorageService.ingest_stock_payload`](storage/repositories.py#L900) updating batch stock (`Billed + Free`) and deducting return adjustments.

### ✅ Phase 10: Automatic Image Preprocessing, 4-Point Warp & Shadow Attenuation
- **Status**: Completed
- **Deliverables**:
  - [`four_point_perspective_transform`](ocr_engine.py#L236) and [`detect_document_corners`](ocr_engine.py#L269) rectifying angled/skewed mobile photos into flat top-down sheets.
  - [`remove_shadows_and_normalize_lighting`](ocr_engine.py#L322), `deskew_image`, and CLAHE contrast enhancement applied transparently during image/scan ingestion.

### ✅ Phase 11: Multi-Page Continuity, Subtotal Suppression & Grand Total Reconciliation
- **Status**: Completed
- **Deliverables**:
  - Continuation page artifact filtering (`filter_continuation_header_and_subtotal_rows`) suppressing repeated headers and `B/F` / `C/F` running subtotals across multi-page invoices.
  - Closed-form grand total balancing ([`reconcile_invoice_grand_totals`](extractor.py#L4578)) enforcing exact 2-decimal precision without artificial integer rounding.
  - Streamlined retail pharmacy schema (removed unused generic drug-master bloat across models, repositories, and UI).

### ✅ Phase 12: Expiry Sentinel, Margin Analytics, Hot-Folder Watcher, Alias Engine & Tax Audit
- **Status**: Completed
- **Deliverables**:
  - **Expiry Normalizer & Shelf-Life Sentinel**: [`standardize_pharma_expiry_date`](extractor.py#L3314) and [`analyze_expiry_shelf_life`](extractor.py#L3450) (leap-year aware end-of-month dates; classifies `EXPIRED_STOCK`, `CRITICAL_SHORT_EXPIRY`, `SHORT_EXPIRY_RISK`).
  - **Retail Margin & PPV Solver**: [`compute_purchase_margin_and_ppv`](extractor.py#L3542) factoring free scheme units into effective unit cost and scheme value benefit.
  - **Hot-Folder Watcher Daemon**: [`watcher.py`](watcher.py) (`InvoiceFolderWatcher`) with file write-lock probing, automated `AUTO_ACCEPT` SQLite stock sync, multi-ERP export generation, and folder routing (`incoming_invoices` → `processed_invoices` / `review_queue` / `corrupted_invoices`).
  - **Product Alias Engine**: [`product_alias_engine.py`](product_alias_engine.py) resolving supplier drug names to `pharmacy_master_items` via token normalization, supplier/global alias memory, and fuzzy matching.
  - **HSN & GST Tax Sentinel**: [`hsn_tax_sentinel.py`](hsn_tax_sentinel.py) validating Indian pharma HSN chapters, statutory GST slabs (`0/5/12/18/28%`), CGST/SGST/IGST splits, and ITC eligibility.

### ✅ Phase 13: Evaluation & Field-Level Ground Truth Framework
- **Status**: Completed
- **Deliverables**:
  - [`evaluation/`](evaluation/) harness separating datasets into `GOLDEN`, `REAL`, `SYNTHETIC`, and `EDGE_CASE`.
  - Immutable [`evaluation/golden_manifest_v1.json`](evaluation/golden_manifest_v1.json) (9-invoice SHA-256 baseline) and [`evaluation/field_ground_truth_manifest.json`](evaluation/field_ground_truth_manifest.json) (cell-by-cell ground truth across 17 canonical fields).
  - Confusion matrix, confidence calibration, `AUTO_ACCEPT` safety analysis, and root-cause pipeline taxonomy integrated into the UI *Evaluation & Error Analysis* tab.

### ✅ Phase 14: PaddleOCR 3.8 (`PP-OCRv5`) 2D Engine & Hybrid Smart Router
- **Status**: Completed
- **Deliverables**:
  - Upgraded primary vision OCR to lazy-loaded **PaddleOCR 3.8** ([`get_paddle_ocr_engine`](ocr_engine.py#L44): `PP-OCRv5_mobile_det` + `en_PP-OCRv5_mobile_rec` with `return_word_box=True`) + [`_split_line_words_by_gap`](ocr_engine.py#L492).
  - Built [`paddle_table_engine.py`](paddle_table_engine.py) for multi-panel copy splitting (`OFFICE COPY` vs `TAX INVOICE`), multi-word header grouping, 1D horizontal ink-projection column lanes, footer/returns cutoff, and digital PDF glyph verification (`_verify_alnum_cell_with_pdf`).
  - Hybrid router in [`extract_pdf_table`](extractor.py#L6762) dispatching scanned/image documents directly to PaddleOCR and automatically escalating failed/mismatched born-digital `pdfplumber` passes to `paddleocr_hybrid_recovery`.

### ✅ Phase 15: Configurable Engine Modes, Telemetry, Template Management & Packaging Hardening
- **Status**: Completed
- **Deliverables**:
  - **Selectable Extraction Modes**: Added `engine_mode` (`auto`, `dual_best`, `paddleocr`, `pdfplumber`) across [`extract_pdf_table`](extractor.py#L6762), [`batch_processor.py`](batch_processor.py), and the [`app.py`](app.py) sidebar selector.
  - **Dual Best-of-Both Telemetry**: `dual_best` runs both `pdfplumber` and `PaddleOCR`, compares candidates via `_candidate_quality_score`, selects the winner, and exposes `dual_engine_comparison` metrics in metadata and UI.
  - **Cached Template Deletion**: Added [`delete_cached_templates`](extractor.py#L1449) and sidebar delete / clear-all buttons in [`app.py`](app.py) synced across `templates.json` and `supplier_profiles.json`.
  - **RapidOCR 2.x & Python 3.14 Compatibility**: Added `_run_rapid_ocr` normalizing `rapidocr_onnxruntime` and `rapidocr>=2.0.0` outputs, plus Python version markers in [`requirements.txt`](requirements.txt) and system packages in [`packages.txt`](packages.txt) for Streamlit Community Cloud.
  - **Experimental Stated-Value Engine & Repo Hygiene**: Added [`standalone_extractor/`](standalone_extractor/) (`extract_stated_invoice`), organized evaluation outputs into `evaluation/results/`, moved migration script to [`scripts/migrate_json_to_sqlite.py`](scripts/migrate_json_to_sqlite.py), and gitignored runtime databases/profiles.

---

## 🔮 4. Next Horizons (Upcoming Roadmap)

1. **Multimodal VLM Fallback Tier (Tier 3 Escalation)**:
   - Route severely degraded scans, handwritten bills, or legacy dot-matrix invoices that fail both `pdfplumber` and `PaddleOCR` accounting checks to an optional local or API-based Vision-Language Model with strict Pydantic schema output.
2. **Modularization of `extractor.py`**:
   - Gradually extract cohesive sub-modules out of `extractor.py` (e.g., `header_mapper.py`, `accounting_solver.py`, `expiry_margin.py`) and unify or retire the experimental `standalone_extractor/` surface.
3. **Direct ERP Push Connectors & Multi-Store Auth**:
   - Add REST/webhook connectors for Marg/Tally/cloud pharmacy ERPs and optional multi-user role authentication for multi-branch pharmacy chains.
4. **Expanded Real-World & Edge-Case Benchmarks**:
   - Grow `evaluation/manifest.json` beyond the 9 `GOLDEN` invoices into `REAL` and `EDGE_CASE` datasets (including mobile photos and credit-note-heavy bills) with automated regression gating.

---

## 🧪 5. Quality, Verification & Environment Matrix

| Verification Area | Current Verified Status | Command / Source |
|---|---|---|
| **Automated Unit & Integration Tests** | **71/71 passing** (Phases 1–9) | `python -m pytest tests/ -v` |
| **Golden Benchmark Dataset** | 9 canonical SHA-256 PDFs + cell-level GT | [`evaluation/golden_manifest_v1.json`](evaluation/golden_manifest_v1.json) |
| **Sample Invoices Corpus** | 19 distributor PDFs in `Sample Invoices/` | `python benchmark_samples.py` |
| **Accounting Precision** | Exact 2-decimal invariance enforced | `solve_row_accounting_constraints`, `reconcile_invoice_grand_totals` |
| **Python & Cloud Compatibility** | Python 3.11–3.13 (full PaddleOCR); Python 3.14+ (RapidOCR/Tesseract fallback) | [`requirements.txt`](requirements.txt), [`packages.txt`](packages.txt) |
