"""
Unit and Integration Tests for MediAstra Phase 9:
- PaddleOCR Primary Engine & Word-Box Extraction
- Multi-Panel Splitting (Side-by-Side OFFICE COPY vs TAX INVOICE)
- Data-Driven 2D Column Lane Discovery (Borderless / Right-Aligned Numerics)
- Hybrid Digital PDF Batch/HSN Verification
- Grand Total Mismatch AUTO_ACCEPT Blocker
"""

from PIL import Image, ImageDraw
import ocr_engine
from extractor import (
    match_column_name,
    _header_field_priority_score,
    is_serial_number_header,
    _is_footer_row,
    _is_letterhead_row,
    _merge_continuation_rows,
    _is_genuine_product_row,
    compute_global_validation_and_confidence,
)
from paddle_table_engine import (
    split_and_select_primary_panel,
    extract_paddle_table_from_words,
    _verify_alnum_cell_with_pdf,
)


def _w(text, x0, top, x1, bottom, conf=0.98):
    return {
        "text": text,
        "x0": float(x0),
        "x1": float(x1),
        "top": float(top),
        "bottom": float(bottom),
        "width": float(x1 - x0),
        "height": float(bottom - top),
        "center_x": (x0 + x1) * 0.5,
        "conf": conf,
    }


def test_split_horizontal_panels_selects_primary_tax_invoice():
    """Side-by-side OFFICE COPY + full TAX INVOICE splits cleanly and picks full panel."""
    words = [
        # Left panel (Office Copy - 5 cols)
        _w("Qty", 30, 100, 60, 120),
        _w("Pack", 70, 100, 110, 120),
        _w("Item Description", 120, 100, 260, 120),
        _w("Batch", 270, 100, 320, 120),
        _w("M.R.P", 330, 100, 380, 120),
        # Right panel (Full Tax Invoice - 9 cols)
        _w("Qty", 500, 100, 530, 120),
        _w("Sch Qty", 540, 100, 600, 120),
        _w("Pack", 610, 100, 650, 120),
        _w("Item Description", 660, 100, 820, 120),
        _w("Batch", 830, 100, 880, 120),
        _w("Exp Date", 890, 100, 960, 120),
        _w("M.R.P", 970, 100, 1020, 120),
        _w("PTR", 1030, 100, 1070, 120),
        _w("P Value", 1080, 100, 1140, 120),
    ]
    panel_words, px0, px1 = split_and_select_primary_panel(words, 1200.0, 800.0, match_column_name)
    assert px0 > 380.0
    assert px1 == 1200.0
    assert len(panel_words) == 9
    assert all(w["x0"] >= 490.0 for w in panel_words)


def test_extract_paddle_table_handles_borderless_right_aligned_and_returns_cutoff():
    """Data-driven ink valleys align right-shifted numbers and stop before Returns Adjusted."""
    words = [
        # Header
        _w("Qty", 40, 100, 75, 120),
        _w("Pack", 95, 100, 145, 120),
        _w("Product Name", 160, 100, 340, 120),
        _w("Batch", 420, 100, 480, 120),
        _w("Exp", 500, 100, 540, 120),
        _w("M.R.P", 590, 100, 645, 120),
        _w("Rate", 680, 100, 730, 120),
        _w("Amount", 770, 100, 850, 120),
        # Row 1 (right-aligned MRP/Rate/Amount sitting slightly left of header centers)
        _w("5", 50, 140, 65, 160),
        _w("10S", 98, 140, 138, 160),
        _w("FITLIVON XP POWDER", 160, 140, 360, 160),
        _w("RN260132", 418, 140, 492, 160),
        _w("01-28", 500, 140, 545, 160),
        _w("1465.00", 575, 140, 638, 160),
        _w("1116.18", 662, 140, 725, 160),
        _w("5580.90", 755, 140, 835, 160),
        # Row 2
        _w("2", 50, 175, 65, 195),
        _w("15S", 98, 175, 138, 195),
        _w("TELMA 40MG TAB", 160, 175, 330, 195),
        _w("B24091", 418, 175, 485, 195),
        _w("11-27", 500, 175, 545, 195),
        _w("210.00", 582, 175, 638, 195),
        _w("150.00", 670, 175, 725, 195),
        _w("300.00", 765, 175, 835, 195),
        # Embedded returns section that must be excluded
        _w("Returns Adjusted In This Invoice", 160, 220, 450, 240),
        _w("1", 50, 255, 65, 275),
        _w("COMBISAFE TAB", 160, 255, 310, 275),
    ]
    hdrs, rows, conf, _ = extract_paddle_table_from_words(
        words=words,
        page_width=900.0,
        page_height=600.0,
        match_fn=match_column_name,
        priority_fn=_header_field_priority_score,
        is_serial_fn=is_serial_number_header,
        is_footer_fn=_is_footer_row,
        is_letterhead_fn=_is_letterhead_row,
        merge_cont_fn=_merge_continuation_rows,
        genuine_row_fn=_is_genuine_product_row,
    )
    assert len(hdrs) == 8
    assert len(rows) == 2
    assert rows[0][2] == "FITLIVON XP POWDER"
    assert rows[0][5] == "1465.00"
    assert rows[0][6] == "1116.18"
    assert rows[0][7] == "5580.90"


def test_verify_alnum_cell_with_pdf_fixes_ocr_confusables_and_skips_underlines():
    """Digital PDF verification fixes 0/O in Batch but ignores corrupted underline PDF tokens."""
    cw = [_w("2523O530", 100, 100, 180, 120, conf=0.88)]
    pdf_clean = [_w("2523053O", 101, 101, 179, 119)]
    assert _verify_alnum_cell_with_pdf("2523O530", 0.88, "batchNo", cw, pdf_clean) == "2523053O"

    pdf_corrupt = [_w("A__E_O__C_A_L", 101, 101, 179, 119)]
    assert _verify_alnum_cell_with_pdf("AEOCAL", 0.88, "batchNo", cw, pdf_corrupt) == "AEOCAL"


def test_grand_total_mismatch_blocks_auto_accept():
    """An invoice with a large grand total delta must never be classified AUTO_ACCEPT."""
    headers = ["Product Name", "Batch", "Exp", "Qty", "Rate", "Amount"]
    mappings = {
        "Product Name": {"mapped_to": "itemName", "status": "known_header", "confidence": 100.0},
        "Batch": {"mapped_to": "batchNo", "status": "known_header", "confidence": 100.0},
        "Exp": {"mapped_to": "expiryDate", "status": "known_header", "confidence": 100.0},
        "Qty": {"mapped_to": "quantity", "status": "known_header", "confidence": 100.0},
        "Rate": {"mapped_to": "rate", "status": "known_header", "confidence": 100.0},
        "Amount": {"mapped_to": "amount", "status": "known_header", "confidence": 100.0},
    }
    rows = [
        ["TELMA 40MG TAB", "B101", "12/28", "10", "100.00", "1000.00"],
        ["AMARYL 1MG TAB", "B102", "11/27", "5", "80.00", "400.00"],
    ]
    res = compute_global_validation_and_confidence(
        headers,
        None,
        mappings,
        rows,
        metadata={"grand_total": 2500.0},
    )
    assert res["classification"] != "AUTO_ACCEPT"
    assert any("Grand total" in b for b in res["auto_accept_blockers"])


def test_paddleocr_extract_words_on_synthetic_image():
    """End-to-end check that PaddleOCR extracts words and boxes from a crisp synthetic image."""
    img = Image.new("RGB", (600, 160), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((20, 20), "PRODUCT NAME", fill=(0, 0, 0))
    draw.text((260, 20), "BATCH", fill=(0, 0, 0))
    draw.text((400, 20), "AMOUNT", fill=(0, 0, 0))
    draw.text((20, 70), "TELMA 40MG TAB", fill=(0, 0, 0))
    draw.text((260, 70), "B2401", fill=(0, 0, 0))
    draw.text((400, 70), "1450.00", fill=(0, 0, 0))

    words, w, h, full_text = ocr_engine.extract_paddle_words_from_image(img, preprocess_photo=False)
    assert w == 600.0 and h == 160.0
    assert len(words) >= 3
    assert "TELMA" in full_text.upper() or "1450" in full_text


def test_reconcile_invoice_level_summary_discount_and_credit_note():
    """Summary-level discount/markup + credit note returns reconcile cleanly when lines have 0% line discount."""
    from extractor import reconcile_invoice_grand_totals

    line_items = [
        {
            "itemName": "FITLIVON XP POWDER 400GM",
            "quantity": 5.0,
            "rate": 1116.18,
            "discountPercent": 0.0,
            "gstPercent": 5.0,
            "amount": 5580.90,
            "taxableAmount": 5580.90,
            "netAmount": 5859.95,
        }
    ]
    metadata = {
        "invoice_subtotal": 5580.90,
        "cash_discount": 334.85,
        "taxable_amount": 5580.90,
        "gst_amount": 262.30,
        "credit_note_amount": 444.00,
        "round_off": -0.35,
        "grand_total": 5064.00,
    }
    recon = reconcile_invoice_grand_totals(line_items, metadata=metadata)
    assert recon["reconciliation_status"] == "RECONCILED_BALANCED"
    assert recon["deltas"]["grand_total_delta"] <= 0.05


def test_clipped_left_serial_excluded_and_narrow_hsn_split():
    """Left-clipped margin serials ('1', '2') never pollute Qty, and narrow trailing HSN separates from GST."""
    from extractor import (
        match_column_name,
        _header_field_priority_score,
        is_serial_number_header,
        _is_footer_row,
        _is_letterhead_row,
        _merge_continuation_rows,
        _is_genuine_product_row,
    )

    words = [
        _w("Qty", 42, 40, 78, 60),
        _w("Product Name", 110, 40, 260, 60),
        _w("Batch", 300, 40, 360, 60),
        _w("Exp", 390, 40, 430, 60),
        _w("Rate", 460, 40, 510, 60),
        _w("Amount", 540, 40, 610, 60),
        _w("GST", 635, 40, 675, 60),

        # Row 1: clipped '1' at x=[0-9], real Qty '10' at x=[46-72], HSN touching closely after GST
        _w("1", 0, 90, 9, 110),
        _w("10", 46, 90, 72, 110),
        _w("TELMA 40MG TAB", 110, 90, 250, 110),
        _w("B101", 300, 90, 355, 110),
        _w("12/28", 390, 90, 435, 110),
        _w("100.00", 455, 90, 515, 110),
        _w("1000.00", 535, 90, 610, 110),
        _w("5.00", 628, 90, 668, 110),
        _w("30049099", 670, 90, 755, 110),

        # Row 2
        _w("2", 0, 120, 9, 140),
        _w("5", 50, 120, 68, 140),
        _w("DOLO 650 TAB", 110, 120, 230, 140),
        _w("B102", 300, 120, 355, 140),
        _w("10/28", 390, 120, 435, 140),
        _w("20.00", 460, 120, 515, 140),
        _w("100.00", 540, 120, 610, 140),
        _w("5.00", 628, 120, 668, 140),
        _w("30049011", 670, 120, 755, 140),

        # Row 3
        _w("3", 0, 150, 9, 170),
        _w("4", 50, 150, 68, 170),
        _w("PANTOP 40 TAB", 110, 150, 235, 170),
        _w("B103", 300, 150, 355, 170),
        _w("09/28", 390, 150, 435, 170),
        _w("50.00", 460, 150, 515, 170),
        _w("200.00", 540, 150, 610, 170),
        _w("12.00", 622, 150, 668, 170),
        _w("30049039", 670, 150, 755, 170),
    ]
    hdrs, rows, _, _ = extract_paddle_table_from_words(
        words=words,
        page_width=800.0,
        page_height=400.0,
        match_fn=match_column_name,
        priority_fn=_header_field_priority_score,
        is_serial_fn=is_serial_number_header,
        is_footer_fn=_is_footer_row,
        is_letterhead_fn=_is_letterhead_row,
        merge_cont_fn=_merge_continuation_rows,
        genuine_row_fn=_is_genuine_product_row,
    )
    assert len(rows) == 3
    assert rows[0][0] == "10"
    assert rows[1][0] == "5"
    assert rows[2][0] == "4"
    assert len(hdrs) == 8
    assert rows[0][7] == "30049099"
    assert rows[2][6] == "12.00"


def test_glued_tax_and_headerless_hsn_split_and_inference():
    """Headerless 4/6/8-digit HSN glued to GST ('5.00 30049099') is split and inferred cleanly."""
    from extractor import _split_glued_hsn_columns, infer_unresolved_column_semantics

    headers = ["Product Name", "Qty", "Rate", "Amount", "GST"]
    rows = [
        ["GLUCONORM G1 FORTE TAB", "9", "167.85", "1510.65", "5.00 30049099"],
        ["GLUCONORM PG 2 TAB", "5", "275.32", "1376.60", "5.00 30045039"],
        ["TONACT 20 TAB", "10", "153.32", "1533.20", "5.00 30049079"],
        ["SUNKROMA SUNSCREEN", "2.50", "467.82", "1169.55", "18.00 21069099"],
        ["CUSTOM DEVICE", "1", "100.00", "100.00", "12.00 841989"],
    ]
    new_headers, new_rows = _split_glued_hsn_columns(headers, rows)
    assert len(new_headers) == 6
    assert new_rows[0][4] == "5.00"
    assert new_rows[0][5] == "30049099"
    assert new_rows[4][5] == "841989"

    mappings = infer_unresolved_column_semantics(new_headers, new_rows)
    hsn_hdr = new_headers[5]
    assert mappings[hsn_hdr]["mapped_to"] == "hsnCode"


def test_paddle_gap_splitter_separates_gst_from_hsn_on_tight_gap():
    """Even with a 2px gap, a tax % followed by a 6/8-digit HSN integer is split into separate word boxes."""
    recs = ocr_engine._split_line_words_by_gap(
        "5.00 30049099",
        [100.0, 200.0, 250.0, 224.0],
        0.95,
        ["5", ".", "0", "0", "3", "0", "0", "4", "9", "0", "9", "9"],
        [
            [100, 200, 110, 224],
            [110, 200, 115, 224],
            [115, 200, 125, 224],
            [125, 200, 135, 224],
            [137, 200, 150, 224],
            [150, 200, 165, 224],
            [165, 200, 180, 224],
            [180, 200, 195, 224],
            [195, 200, 210, 224],
            [210, 200, 225, 224],
            [225, 200, 240, 224],
            [240, 200, 250, 224],
        ],
    )
    assert [r["text"] for r in recs] == ["5.00", "30049099"]


def test_hybrid_router_uses_digital_fast_path_without_ocr(monkeypatch):
    """Clean born-digital PDFs use pdfplumber_digital directly without invoking PaddleOCR."""
    import extractor

    called = {"ocr": 0}

    def _fail_if_called(*args, **kwargs):
        called["ocr"] += 1
        raise AssertionError("PaddleOCR should not run when pdfplumber cleanly AUTO_ACCEPTs")

    monkeypatch.setattr(ocr_engine, "extract_paddle_words_from_image", _fail_if_called)
    monkeypatch.setattr(extractor, "update_supplier_profile_memory", lambda *a, **k: {"action": "skipped"})

    meta, headers, col_map, rows = extractor.extract_pdf_table("Sample Invoices/INVOICE_7GU0X28XM.PDF")
    assert called["ocr"] == 0
    assert meta["extraction_engine"] == "pdfplumber_digital"
    assert meta["classification"] == "AUTO_ACCEPT"
    assert len(rows) == 11


def test_hybrid_router_recovers_via_paddleocr_when_digital_has_errors(tmp_path, monkeypatch):
    """Born-digital PDFs with pdfplumber math errors/REVIEW_REQUIRED auto-recover with PaddleOCR."""
    import fitz
    import extractor

    # Build a crisp born-digital vector PDF (>=40 chars/page)
    doc = fitz.open()
    page = doc.new_page(width=900, height=450)
    page.insert_text((30, 45), "MEDI ASTRA PHARMA DISTRIBUTORS GSTIN: 36ABCDE1234F1Z5", fontsize=14)
    page.insert_text((30, 100), "Qty", fontsize=12)
    page.insert_text((110, 100), "Product Name", fontsize=12)
    page.insert_text((360, 100), "Batch", fontsize=12)
    page.insert_text((470, 100), "Exp", fontsize=12)
    page.insert_text((560, 100), "Rate", fontsize=12)
    page.insert_text((660, 100), "Amount", fontsize=12)

    page.insert_text((30, 140), "10", fontsize=12)
    page.insert_text((110, 140), "TELMA 40MG TAB", fontsize=12)
    page.insert_text((360, 140), "B2401", fontsize=12)
    page.insert_text((470, 140), "12/28", fontsize=12)
    page.insert_text((560, 140), "100.00", fontsize=12)
    page.insert_text((660, 140), "1000.00", fontsize=12)

    page.insert_text((30, 180), "5", fontsize=12)
    page.insert_text((110, 180), "DOLO 650MG TAB", fontsize=12)
    page.insert_text((360, 180), "B2402", fontsize=12)
    page.insert_text((470, 180), "11/28", fontsize=12)
    page.insert_text((560, 180), "20.00", fontsize=12)
    page.insert_text((660, 180), "100.00", fontsize=12)
    digital_pdf = tmp_path / "synthetic_digital_recovery.pdf"
    doc.save(str(digital_pdf))
    doc.close()

    # Simulate a corrupted pdfplumber parse with severe accounting mismatches so recovery triggers
    def _corrupted_digital_pass(*args, **kwargs):
        return (
            ["Qty", "Product Name", "Batch", "Exp", "Rate", "Amount"],
            [
                ["10", "TELMA 40MG TAB", "B2401", "12/28", "100.00", "9999.00"],
                ["5", "DOLO 650MG TAB", "B2402", "11/28", "20.00", "8888.00"],
            ],
            None,
            1,
            612.0,
        )

    monkeypatch.setattr(extractor, "_run_pdfplumber_pages", _corrupted_digital_pass)
    monkeypatch.setattr(extractor, "update_supplier_profile_memory", lambda *a, **k: {"action": "skipped"})

    meta, headers, col_map, rows = extractor.extract_pdf_table(str(digital_pdf))
    assert meta["extraction_engine"] == "paddleocr_hybrid_recovery"
    assert meta["classification"] == "AUTO_ACCEPT"
    assert meta["validation"]["accounting_summary"]["critical_mismatches"] == 0
    assert len(rows) == 2


def test_hybrid_router_routes_image_only_scanned_pdf_to_paddleocr(tmp_path, monkeypatch):
    """Scanned / image-only PDFs (<40 digital chars/page) route directly to paddleocr_primary."""
    import io
    from PIL import ImageFont
    import extractor

    monkeypatch.setattr(extractor, "update_supplier_profile_memory", lambda *a, **k: {"action": "skipped"})

    # Create a genuine 0-text image-only raster PDF containing an invoice table
    img = Image.new("RGB", (1000, 420), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", 22)
    except Exception:
        font = ImageFont.load_default()

    draw.text((30, 30), "MEDI ASTRA PHARMA DISTRIBUTORS GSTIN: 36ABCDE1234F1Z5", fill=(0, 0, 0), font=font)
    draw.text((30, 90), "Qty", fill=(0, 0, 0), font=font)
    draw.text((130, 90), "Product Name", fill=(0, 0, 0), font=font)
    draw.text((430, 90), "Batch", fill=(0, 0, 0), font=font)
    draw.text((570, 90), "Exp", fill=(0, 0, 0), font=font)
    draw.text((680, 90), "Rate", fill=(0, 0, 0), font=font)
    draw.text((810, 90), "Amount", fill=(0, 0, 0), font=font)

    draw.text((30, 145), "10", fill=(0, 0, 0), font=font)
    draw.text((130, 145), "TELMA 40MG TAB", fill=(0, 0, 0), font=font)
    draw.text((430, 145), "B2401", fill=(0, 0, 0), font=font)
    draw.text((570, 145), "12/28", fill=(0, 0, 0), font=font)
    draw.text((680, 145), "100.00", fill=(0, 0, 0), font=font)
    draw.text((810, 145), "1000.00", fill=(0, 0, 0), font=font)

    draw.text((30, 200), "5", fill=(0, 0, 0), font=font)
    draw.text((130, 200), "DOLO 650MG TAB", fill=(0, 0, 0), font=font)
    draw.text((430, 200), "B2402", fill=(0, 0, 0), font=font)
    draw.text((570, 200), "11/28", fill=(0, 0, 0), font=font)
    draw.text((680, 200), "20.00", fill=(0, 0, 0), font=font)
    draw.text((810, 200), "100.00", fill=(0, 0, 0), font=font)

    scanned_pdf = tmp_path / "scanned_bill.pdf"
    img.save(str(scanned_pdf), "PDF", resolution=150.0)

    buf = io.BytesIO(scanned_pdf.read_bytes())
    buf.seek(10)
    assert ocr_engine.is_scanned_pdf(buf) is True
    assert buf.tell() == 0

    meta, headers, col_map, rows = extractor.extract_pdf_table(str(scanned_pdf))
    assert meta["extraction_engine"] == "paddleocr_primary"
    assert len(rows) >= 2


def test_delete_cached_templates_single_and_all(tmp_path):
    """Deleting a single cached template or clearing all updates both templates.json and supplier_profiles.json."""
    import json
    from extractor import delete_cached_templates

    tmpl_p = tmp_path / "templates.json"
    prof_p = tmp_path / "supplier_profiles.json"

    tmpl_p.write_text(json.dumps({"SUP_A": {"Qty": "quantity"}, "SUP_B": {"Rate": "rate"}}), encoding="utf-8")
    prof_p.write_text(
        json.dumps({
            "version": 1,
            "profiles": {
                "SUP_A": {"supplier_name": "SUP_A", "layout_profiles": {}},
                "SUP_B": {"supplier_name": "SUP_B", "layout_profiles": {}},
            },
        }),
        encoding="utf-8",
    )

    removed_one = delete_cached_templates("SUP_A", profiles_path=str(prof_p), templates_path=str(tmpl_p))
    assert removed_one == 1
    assert list(json.loads(tmpl_p.read_text(encoding="utf-8")).keys()) == ["SUP_B"]
    assert list(json.loads(prof_p.read_text(encoding="utf-8"))["profiles"].keys()) == ["SUP_B"]

    removed_all = delete_cached_templates(None, profiles_path=str(prof_p), templates_path=str(tmpl_p))
    assert removed_all == 1
    assert json.loads(tmpl_p.read_text(encoding="utf-8")) == {}
    assert json.loads(prof_p.read_text(encoding="utf-8"))["profiles"] == {}


def test_dual_best_mode_runs_both_and_picks_better_candidate(monkeypatch):
    """engine_mode='dual_best' runs both pdfplumber and PaddleOCR and picks the higher-scoring result."""
    import extractor

    monkeypatch.setattr(extractor, "update_supplier_profile_memory", lambda *a, **k: {"action": "skipped"})

    # 1. Case A: PaddleOCR scores higher (more mapped fields / higher confidence) -> dual_best_paddleocr wins
    calls = {"digital": 0, "paddle": 0}
    orig_pdfplumber = extractor._run_pdfplumber_pages

    def _wrapped_digital(*args, **kwargs):
        calls["digital"] += 1
        return orig_pdfplumber(*args, **kwargs)

    def _fake_paddle_better(pdf_file, pdf, base_metadata, engine_label, saved_template=None, debug=False):
        calls["paddle"] += 1
        hdrs = ["Qty", "Pack", "Item Description", "Batch", "Exp", "HSN", "M.R.P", "Rate", "GST%", "Amount"]
        rows = [
            ["10", "10S", "TELMA 40MG TAB", "B101", "12/28", "30049099", "200.00", "100.00", "5.00", "1000.00"],
            ["5", "10S", "DOLO 650 TAB", "B102", "11/28", "30049011", "40.00", "20.00", "5.00", "100.00"],
        ] * 6  # 12 clean rows, AUTO_ACCEPT, 0 math errors
        return extractor._finalize_table_candidate(
            dict(base_metadata),
            hdrs,
            rows,
            None,
            2,
            612.0,
            extraction_engine_used=engine_label,
            saved_template=saved_template,
            debug=debug,
        )

    monkeypatch.setattr(extractor, "_run_pdfplumber_pages", _wrapped_digital)
    monkeypatch.setattr(extractor, "_run_paddleocr_candidate", _fake_paddle_better)
    # Give digital slightly fewer mapped fields by passing digital through a 3-col table once
    def _small_digital(*args, **kwargs):
        calls["digital"] += 1
        return (
            ["Item Description", "Qty", "Amount"],
            [["TELMA 40MG TAB", "10", "1000.00"]],
            None,
            0,
            612.0,
        )

    monkeypatch.setattr(extractor, "_run_pdfplumber_pages", _small_digital)
    meta, hdrs, maps, rows = extractor.extract_pdf_table(
        "Sample Invoices/INVOICE_7GU0X28XM.PDF",
        engine_mode="dual_best",
    )
    assert calls["digital"] == 1 and calls["paddle"] == 1
    assert meta["extraction_engine"] == "dual_best_paddleocr"
    assert meta["engine_mode"] == "dual_best"
    assert meta["dual_engine_comparison"]["winner"] == "paddleocr"

    # 2. Case B: pdfplumber scores higher than empty/poor PaddleOCR -> dual_best_pdfplumber wins
    monkeypatch.setattr(extractor, "_run_pdfplumber_pages", orig_pdfplumber)
    monkeypatch.setattr(
        extractor,
        "_run_paddleocr_candidate",
        lambda *a, **k: None,
    )
    meta2, hdrs2, maps2, rows2 = extractor.extract_pdf_table(
        "Sample Invoices/INVOICE_7GU0X28XM.PDF",
        engine_mode="dual_best",
    )
    assert meta2["extraction_engine"] == "dual_best_pdfplumber"
    assert meta2["dual_engine_comparison"]["winner"] == "pdfplumber"
    assert len(rows2) == 11

    # 3. Case C: explicit 'pdfplumber' mode works cleanly without OCR
    meta3, _, _, rows3 = extractor.extract_pdf_table(
        "Sample Invoices/INVOICE_7GU0X28XM.PDF",
        engine_mode="pdfplumber",
    )
    assert meta3["extraction_engine"] == "pdfplumber_digital"
    assert meta3["engine_mode"] == "pdfplumber"
    assert len(rows3) == 11

