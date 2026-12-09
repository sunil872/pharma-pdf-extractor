"""
MediAstra PaddleOCR-Primary 2D Table & Layout Reconstruction Engine (paddle_table_engine.py)
--------------------------------------------------------------------------------------------
Reconstructs arbitrary pharmaceutical invoice tables from PaddleOCR 2D word bounding boxes
(with optional digital-PDF exact glyph verification for alphanumeric batch/HSN tokens).

Key Capabilities (Supplier-Agnostic, Zero Per-Vendor Rules):
1. Multi-Panel Detection: Splits side-by-side duplicate copies (e.g. OFFICE COPY vs TAX INVOICE)
   and selects the primary full-detail invoice panel.
2. Multi-Word Header & Sub-Header Reconstruction: Groups adjacent header tokens semantically.
3. Data-Driven 2D Column Lane Discovery: Uses 1D horizontal ink-projection valleys across all
   body rows so right-aligned numbers and borderless/floating columns never bleed across boundaries.
4. Embedded Sub-Table & Footer Cutoff: Stops cleanly before 'Returns Adjusted', 'Credit Note',
   'Sub Total', 'Grand Total', and bank/terms footers.
5. Hybrid Digital Glyph Verification: On born-digital PDFs, optionally cross-checks low-confidence
   or alphanumeric Batch/HSN OCR cells against exact vector glyphs inside the same bounding box.
"""

import re
import logging
from typing import Any, Callable, Dict, List, Optional, Tuple
import numpy as np

logger = logging.getLogger(__name__)

FOOTER_CUTOFF_PHRASES = (
    "grand total",
    "sub total",
    "subtotal",
    "amount in words",
    "bank name",
    "bank details",
    "terms & condition",
    "terms and condition",
    "authorised signatory",
    "authorized signatory",
    "returns adjusted",
    "credit note no",
    "total items",
    "tot items",
    "total products",
    "total bills",
    "gst% taxable",
    "tax% taxable",
    "mrp value",
    "have a nice day",
    "class total",
)

_ALLOWED_HEADER_PREFIXES = {
    "old", "prev", "disc", "discount", "net", "gross", "gst", "taxable",
    "item", "product", "hsn", "batch", "exp", "expiry", "rack", "total",
    "unit", "qty", "billed", "free", "scheme", "sch", "cgst", "sgst",
    "igst", "mfac", "mkt", "sub", "line", "p", "pt", "unit", "trade",
}

NUMERIC_CANONICAL_FIELDS = {
    "quantity",
    "freeQuantity",
    "mrp",
    "rate",
    "discountPercent",
    "amount",
    "taxableAmount",
    "cgstPercent",
    "sgstPercent",
    "gstPercent",
    "netAmount",
    "hsnCode",
}

_NUM_RE = re.compile(r"^[-+]?\d[\d,]*(?:\.\d+)?%?$")
_DATE_RE = re.compile(r"^\d{1,2}[/\-.]\d{2,4}$")
_HSN_RE = re.compile(r"^\d{4,8}$")
_ALPHA_RE = re.compile(r"^[A-Za-z\s\(\)\/\-\+\.&]+$")


def _cluster_words_into_lines(
    words: List[Dict[str, Any]],
    y_tol: Optional[float] = None,
) -> List[List[Dict[str, Any]]]:
    """Clusters word bounding boxes into horizontal visual lines."""
    if not words:
        return []
    heights = [max(1.0, float(w.get("height", w.get("bottom", 0) - w.get("top", 0)))) for w in words]
    med_h = float(np.median(heights)) if heights else 14.0
    tol = y_tol if y_tol is not None else max(5.0, med_h * 0.58)

    sorted_w = sorted(words, key=lambda w: (w["top"], w["x0"]))
    lines: List[List[Dict[str, Any]]] = []
    curr: List[Dict[str, Any]] = []
    curr_y: Optional[float] = None

    for w in sorted_w:
        wy = (float(w["top"]) + float(w["bottom"])) * 0.5
        if curr_y is None or abs(wy - curr_y) <= tol:
            curr.append(w)
            curr_y = wy if curr_y is None else ((curr_y * (len(curr) - 1)) + wy) / len(curr)
        else:
            curr.sort(key=lambda item: item["x0"])
            lines.append(curr)
            curr = [w]
            curr_y = wy
    if curr:
        curr.sort(key=lambda item: item["x0"])
        lines.append(curr)
    return lines


_EXPLICIT_COMPOUND_HEADERS = {
    "sch qty", "scheme qty", "old mrp", "old m.r.p", "net value", "net amt",
    "net amount", "p value", "gst amt", "disc amt", "dis amt", "tax amt",
    "taxable amt", "taxable amount", "taxable value", "bill amt",
    "hsn code", "hsn /sac", "hsn/sac", "hsn/sac code", "hsn /sac code",
    "batch no", "batch no.", "exp date", "exp. date", "exp.date",
    "item description", "product name", "pack size", "rack no",
    "mfac/ mkt", "mfac/ mkt by", "mkt by", "billed quantity", "billed qty",
}


def _merge_header_line_tokens(
    line_words: List[Dict[str, Any]],
    match_fn: Callable[[str], Optional[str]],
    med_h: float,
) -> List[Dict[str, Any]]:
    """
    Reconstructs multi-word header labels (e.g. 'PRODUCT NAME', 'HSN CODE', 'Exp Date')
    while keeping distinct adjacent column headers separate.
    """
    if not line_words:
        return []
    sorted_w = sorted(line_words, key=lambda w: w["x0"])
    gap_limit = max(10.0, med_h * 0.72)

    merged: List[Dict[str, Any]] = []
    for w in sorted_w:
        txt = str(w.get("text", "")).strip()
        if not txt:
            continue
        if not merged:
            d = dict(w)
            d["_orig_ids"] = {id(w)}
            merged.append(d)
            continue

        prev = merged[-1]
        gap = float(w["x0"]) - float(prev["x1"])
        prev_txt = prev["text"].strip()
        comb_txt = f"{prev_txt} {txt}".strip()
        comb_lo = re.sub(r"\s+", " ", comb_txt.lower())
        is_explicit_pair = comb_lo in _EXPLICIT_COMPOUND_HEADERS

        if gap <= (max(gap_limit, med_h * 1.45) if is_explicit_pair else gap_limit):
            f_prev = match_fn(prev_txt)
            f_curr = match_fn(txt)
            f_comb = match_fn(comb_txt)
            prev_alpha = re.sub(r"[^a-z]", "", prev_txt.lower())

            should_merge = False
            if is_explicit_pair:
                should_merge = True
            elif f_prev and f_curr and f_prev != f_curr:
                # Never merge two distinct canonical fields (e.g. Rate + Amount, SGST + CGST, Pack + Qty)
                should_merge = False
            elif f_curr and prev_alpha not in _ALLOWED_HEADER_PREFIXES:
                # Prevent unknown/misread adjacent label (e.g. 'COST' -> CGST) from merging with 'Amount'
                should_merge = False
            elif f_comb is not None or (not f_prev and not f_curr) or txt.lower() in ("name", "description", "code", "no", "no.", "date", "by", "%"):
                should_merge = True

            if should_merge:
                prev["text"] = comb_txt
                prev["x1"] = max(float(prev["x1"]), float(w["x1"]))
                prev["top"] = min(float(prev["top"]), float(w["top"]))
                prev["bottom"] = max(float(prev["bottom"]), float(w["bottom"]))
                prev["width"] = prev["x1"] - prev["x0"]
                prev["height"] = prev["bottom"] - prev["top"]
                prev["center_x"] = (prev["x0"] + prev["x1"]) * 0.5
                prev.setdefault("_orig_ids", set()).add(id(w))
                continue

        d = dict(w)
        d["_orig_ids"] = {id(w)}
        merged.append(d)

    return merged


def split_and_select_primary_panel(
    words: List[Dict[str, Any]],
    page_width: float,
    page_height: float,
    match_fn: Callable[[str], Optional[str]],
) -> Tuple[List[Dict[str, Any]], float, float]:
    """
    Detects side-by-side duplicate invoice panels (e.g. 'OFFICE COPY' beside 'TAX INVOICE'
    on landscape sheets) and selects the primary full-column invoice panel.
    Returns (panel_words, panel_x0, panel_x1).
    """
    if not words:
        return words, 0.0, page_width

    lines = _cluster_words_into_lines(words)
    heights = [max(1.0, float(w.get("height", 14.0))) for w in words]
    med_h = float(np.median(heights)) if heights else 14.0

    best_split_x: Optional[float] = None
    best_left_score = 0
    best_right_score = 0

    for line in lines:
        avg_y = sum(w["top"] for w in line) / len(line)
        if avg_y > page_height * 0.65:
            continue

        merged = _merge_header_line_tokens(line, match_fn, med_h)
        mapped = [(w, match_fn(w["text"])) for w in merged]
        mapped_valid = [(w, f) for w, f in mapped if f is not None]
        if len(mapped_valid) < 6:
            continue

        # Check if canonical core fields repeat across a large panel-level horizontal distance (> 12% of page width)
        seen_fields: Dict[str, List[Dict[str, Any]]] = {}
        for w, f in mapped_valid:
            if f in ("itemName", "quantity", "batchNo", "expiryDate", "mrp", "pack"):
                seen_fields.setdefault(f, []).append(w)

        repeated = {}
        for f, ws in seen_fields.items():
            if len(ws) >= 2:
                ws_sorted = sorted(ws, key=lambda item: item["x0"])
                if ws_sorted[-1]["x0"] - ws_sorted[0]["x0"] > page_width * 0.12:
                    repeated[f] = ws_sorted

        if len(repeated) >= 2:
            sorted_m = sorted(merged, key=lambda x: x["x0"])
            second_starts = [
                next((item["x0"] for item in ws[1:] if item["x0"] - ws[0]["x0"] > page_width * 0.12), ws[-1]["x0"])
                for ws in repeated.values()
            ]
            panel2_min_x = min(second_starts)

            # Walk left from panel2_min_x to find the boundary separating Panel 1's tail from Panel 2's start
            # (e.g. between left-panel 'GST' and right-panel 'Qty').
            best_cand_x = None
            best_balance_score = -1e9
            for i in range(len(sorted_m) - 1):
                if sorted_m[i + 1]["x0"] > panel2_min_x + 2.0:
                    continue
                cand_x = (float(sorted_m[i]["x1"]) + float(sorted_m[i + 1]["x0"])) * 0.5
                left_fields = {f for w, f in mapped_valid if w["center_x"] < cand_x}
                right_fields = {f for w, f in mapped_valid if w["center_x"] > cand_x}
                # Both panels must carry core headers, and no repeated field should appear twice on either side if avoidable
                if len(left_fields) >= 4 and len(right_fields) >= 4:
                    left_dups = sum(1 for f, ws in repeated.items() if sum(1 for w in ws if w["center_x"] < cand_x) > 1)
                    right_dups = sum(1 for f, ws in repeated.items() if sum(1 for w in ws if w["center_x"] > cand_x) > 1)
                    b_score = (len(left_fields) + len(right_fields)) * 10.0 - (left_dups + right_dups) * 50.0
                    if b_score > best_balance_score:
                        best_balance_score = b_score
                        best_cand_x = cand_x

            if best_cand_x is not None:
                left_fields = {f for w, f in mapped_valid if w["center_x"] < best_cand_x}
                right_fields = {f for w, f in mapped_valid if w["center_x"] > best_cand_x}
                best_split_x = best_cand_x
                best_left_score = len(left_fields)
                best_right_score = len(right_fields)
                break

    if best_split_x is None:
        return words, 0.0, page_width

    # Select the richer panel (or right panel if tied, since primary Tax Invoice sits right of Office Copy)
    if best_right_score >= best_left_score:
        panel_x0, panel_x1 = best_split_x, page_width
    else:
        panel_x0, panel_x1 = 0.0, best_split_x

    panel_words = [w for w in words if panel_x0 - 2.0 <= w["center_x"] <= panel_x1 + 2.0]
    logger.info(
        f"Multi-panel invoice detected: split_x={best_split_x:.1f}, "
        f"left_fields={best_left_score}, right_fields={best_right_score}. Selected [{panel_x0:.1f}, {panel_x1:.1f}]."
    )
    return panel_words, panel_x0, panel_x1


def detect_paddle_header_band(
    words: List[Dict[str, Any]],
    page_height: float,
    match_fn: Callable[[str], Optional[str]],
    priority_fn: Callable[[str, str], float],
    is_serial_fn: Callable[[str], bool],
) -> Tuple[List[Dict[str, Any]], float, float, float]:
    """
    Locates the primary table header row (and merges multi-word column headers)
    from PaddleOCR word tokens.
    Returns (header_tokens, header_top, header_bottom, confidence).
    """
    if not words:
        return [], 0.0, 0.0, 0.0

    heights = [max(1.0, float(w.get("height", 14.0))) for w in words]
    med_h = float(np.median(heights)) if heights else 14.0
    lines = _cluster_words_into_lines(words, y_tol=max(5.0, med_h * 0.62))

    best_score = -1.0
    best_line_idx = -1
    best_merged: List[Dict[str, Any]] = []

    for idx, line in enumerate(lines):
        avg_y = sum(w["top"] for w in line) / len(line)
        if avg_y > page_height * 0.65:
            continue

        merged = _merge_header_line_tokens(line, match_fn, med_h)
        if len(merged) < 4:
            continue

        mapped_fields = set()
        known_hits = 0
        numeric_tokens = 0
        prio_sum = 0.0

        for tok in merged:
            txt = tok["text"].strip()
            if _NUM_RE.match(txt) or _DATE_RE.match(txt):
                numeric_tokens += 1
            f = match_fn(txt)
            if f:
                mapped_fields.add(f)
                known_hits += 1
                prio_sum += priority_fn(f, txt)
            elif is_serial_fn(txt):
                known_hits += 1

        if len(mapped_fields) < 3:
            continue

        # Must include core product/commercial anchors to avoid footer tax summary tables
        core_hits = len(mapped_fields & {"itemName", "batchNo", "expiryDate", "quantity", "rate", "mrp", "amount", "netAmount", "taxableAmount"})
        if core_hits < 2:
            continue

        score = (len(mapped_fields) * 18.0) + (known_hits * 6.0) + prio_sum - (numeric_tokens * 12.0)
        # Prefer first table header over footer summary tables
        if "itemName" in mapped_fields:
            score += 25.0
        if "batchNo" in mapped_fields:
            score += 12.0
        if "expiryDate" in mapped_fields:
            score += 10.0

        if score > best_score:
            best_score = score
            best_line_idx = idx
            best_merged = merged

    if best_line_idx < 0 or not best_merged:
        return [], 0.0, 0.0, 0.0

    # Check if the very next line is a sub-header line (no heavy numbers, maps to fields)
    h_top = min(float(t["top"]) for t in best_merged)
    h_bot = max(float(t["bottom"]) for t in best_merged)

    if best_line_idx + 1 < len(lines):
        next_line = lines[best_line_idx + 1]
        next_top = min(float(w["top"]) for w in next_line)
        if next_top - h_bot <= med_h * 1.35:
            next_merged = _merge_header_line_tokens(next_line, match_fn, med_h)
            has_data_numbers = sum(1 for w in next_merged if _NUM_RE.match(w["text"]) or _DATE_RE.match(w["text"]))
            sub_hits = sum(1 for w in next_merged if match_fn(w["text"]) is not None)
            if has_data_numbers == 0 and sub_hits >= 2 and len(next_merged) <= len(best_merged) + 3:
                # Merge sub-header words vertically into overlapping parent headers or add new sub-columns
                for sub_w in next_merged:
                    sub_cx = sub_w["center_x"]
                    sub_f = match_fn(sub_w["text"])
                    matched_parent = None
                    for par in best_merged:
                        if par["x0"] - 8.0 <= sub_cx <= par["x1"] + 8.0:
                            matched_parent = par
                            break
                    if matched_parent and sub_f and match_fn(matched_parent["text"]) is None:
                        matched_parent["text"] = f"{matched_parent['text']} {sub_w['text']}".strip()
                        matched_parent["bottom"] = max(matched_parent["bottom"], sub_w["bottom"])
                    elif matched_parent is None and sub_f:
                        best_merged.append(sub_w)
                best_merged.sort(key=lambda t: t["center_x"])
                h_bot = max(float(t["bottom"]) for t in best_merged)

    header_tokens = []
    for t in best_merged:
        txt = t["text"].strip()
        header_tokens.append({
            "raw": txt,
            "text": txt,
            "field": match_fn(txt),
            "x0": float(t["x0"]),
            "x1": float(t["x1"]),
            "top": float(t["top"]),
            "bottom": float(t["bottom"]),
            "center_x": float(t["center_x"]),
            "_orig_ids": set(t.get("_orig_ids", ())),
        })

    # Contextual header fix inside lane engine: 'COST' immediately after 'sgstPercent' is 'cgstPercent'
    for hi in range(1, len(header_tokens)):
        ht = header_tokens[hi]
        if ht["field"] is None and re.sub(r"[^a-z]", "", ht["text"].lower()) == "cost":
            if header_tokens[hi - 1].get("field") == "sgstPercent":
                ht["field"] = "cgstPercent"

    conf = min(1.0, max(0.0, best_score / 150.0))
    return header_tokens, h_top, h_bot, conf


def _find_footer_cutoff_y(
    body_words: List[Dict[str, Any]],
    header_bottom: float,
    med_h: float,
    page_height: float,
) -> float:
    """
    Finds the top Y coordinate where the line-item table ends
    (footer summary, tax slab table, returns adjusted section, or bank details).
    """
    lines = _cluster_words_into_lines(body_words, y_tol=max(5.0, med_h * 0.58))
    cutoff_y = page_height
    min_body_y = header_bottom + med_h * 1.2

    for line in lines:
        line_top = min(float(w["top"]) for w in line)
        if line_top < min_body_y:
            continue
        joined = " ".join(w["text"] for w in line).lower()
        joined_norm = re.sub(r"\s+", " ", joined).strip()
        if any(phrase in joined_norm for phrase in FOOTER_CUTOFF_PHRASES):
            cutoff_y = min(cutoff_y, line_top - 1.0)
            break
    return cutoff_y


def build_adaptive_column_lanes(
    header_tokens: List[Dict[str, Any]],
    body_words: List[Dict[str, Any]],
    panel_x0: float,
    panel_x1: float,
    match_fn: Callable[[str], Optional[str]],
) -> List[Dict[str, Any]]:
    """
    Computes column [x0, x1] lanes using 1D horizontal ink-projection valleys across
    all body item rows, plus header bounds. Prevents right-aligned numbers and left-aligned
    text from getting sliced across rigid header midpoints.
    """
    if not header_tokens:
        return []

    sorted_h = sorted(header_tokens, key=lambda h: h["center_x"])
    n = len(sorted_h)

    # 1. Build 1D ink occupancy histogram across [0, max_x] at 1px resolution
    max_x = int(max(panel_x1, max((h["x1"] for h in sorted_h), default=panel_x1)) + 20)
    ink = np.zeros(max_x + 1, dtype=np.int32)
    for w in body_words:
        bx0 = max(0, int(round(w["x0"])))
        bx1 = min(max_x, int(round(w["x1"])))
        if bx1 > bx0:
            ink[bx0:bx1] += 1

    cut_points = [0.0] * (n + 1)

    # Left outer bound: exclude left-margin clipped serial numbers (e.g. '0'..'9' left of 'Qty')
    h0_is_serial = re.sub(r"[^a-z]", "", sorted_h[0]["text"].lower()) in {"s", "sn", "sno", "srno", "slno", "rn"}
    left_body = [w["x0"] for w in body_words if w["center_x"] <= sorted_h[0]["center_x"] + 25.0]
    cut_points[0] = max(panel_x0, min([sorted_h[0]["x0"]] + left_body) - 6.0) if left_body else max(panel_x0, sorted_h[0]["x0"] - 6.0)
    if not h0_is_serial and sorted_h[0]["x0"] >= panel_x0 + 18.0:
        margin_sn = [
            w for w in body_words
            if w["x1"] < sorted_h[0]["x0"] - 10.0
            and re.match(r"^\d{1,2}\.?$", str(w.get("text", "")).strip())
        ]
        aligned_h0 = [
            w for w in body_words
            if (sorted_h[0]["x0"] - 6.0) <= w["center_x"] <= sorted_h[0]["x1"] + 20.0
        ]
        if len(margin_sn) >= 3 and len(aligned_h0) >= 3:
            max_sn_x1 = max(float(w["x1"]) for w in margin_sn)
            min_al_x0 = min(float(w["x0"]) for w in aligned_h0)
            if min_al_x0 > max_sn_x1 + 8.0:
                cut_points[0] = (max_sn_x1 + min_al_x0) * 0.5

    # Right outer bound
    right_body = [w["x1"] for w in body_words if w["center_x"] >= sorted_h[-1]["center_x"] - 25.0]
    cut_points[n] = min(panel_x1 + 12.0, max([sorted_h[-1]["x1"]] + right_body) + 16.0) if right_body else min(panel_x1 + 12.0, sorted_h[-1]["x1"] + 16.0)

    # Intermediate cuts via body-ink valley search
    for i in range(n - 1):
        hl = sorted_h[i]
        hr = sorted_h[i + 1]
        lf = hl.get("field") or match_fn(hl["text"])
        rf = hr.get("field") or match_fn(hr["text"])

        is_left_item = (lf == "itemName")
        numeric_pair = (lf in NUMERIC_CANONICAL_FIELDS) and (rf in NUMERIC_CANONICAL_FIELDS)

        is_left_serial = re.sub(r"[^a-z]", "", hl["text"].lower()) in {"s", "sn", "sno", "srno", "slno"}
        if is_left_serial:
            win_lo = int(max(cut_points[i] + 4.0, hl["x1"] - 2.0))
            win_hi = int(min(hr["x0"] - 4.0, hl["x1"] + 24.0))
            default_cut = float(min(win_hi, hl["x1"] + 10.0))
        elif is_left_item:
            # Product names often extend near the start of the next column (Rack / Pack / Batch / Qty)
            win_lo = int(max(cut_points[i] + 15.0, hl["center_x"], hr["x0"] - 60.0))
            win_hi = int(min(hr["x1"], hr["center_x"]))
            default_cut = max(float(win_lo), hr["x0"] - 5.0)
        elif (lf in {"discountPercent", "gstPercent", "sgstPercent", "cgstPercent", "company"}) and (rf in {"company", "hsnCode", "itemName"}) and hl["x1"] <= hr["x0"] + 6.0:
            # Right-aligned % values under Dis/GST can butt right up to MFG/HSN; keep cut near header boundary, not inside hl's left gutter
            if lf == "discountPercent" and rf == "company":
                win_lo = int(max(cut_points[i] + 4.0, hl["x1"] - 4.0, hr["x0"] - 4.0))
            else:
                win_lo = int(max(cut_points[i] + 4.0, hl["center_x"]))
            win_hi = int(min(hr["center_x"], hr["x0"] + 6.0))
            default_cut = (hl["x1"] + hr["x0"]) * 0.5
        elif numeric_pair:
            # Right-aligned numbers may start slightly left of header x0, but never split hl in half when hl & hr have a gap
            if hl["x1"] < hr["x0"]:
                win_lo = int(max(cut_points[i] + 4.0, hl["center_x"] + 2.0))
                win_hi = int(min(hr["x1"], hr["center_x"] + 2.0))
                default_cut = (hl["x1"] + hr["x0"]) * 0.5
            else:
                win_lo = int(max(cut_points[i] + 4.0, hl["center_x"]))
                win_hi = int(min(hr["x1"], hr["center_x"]))
                default_cut = (hl["center_x"] + hr["center_x"]) * 0.5
        else:
            win_lo = int(max(cut_points[i] + 4.0, hl["center_x"]))
            win_hi = int(max(win_lo + 2, hr["center_x"]))
            default_cut = (hl["x1"] + hr["x0"]) * 0.5 if hl["x1"] < hr["x0"] else (hl["center_x"] + hr["center_x"]) * 0.5

        if win_hi <= win_lo + 1:
            win_lo = int(cut_points[i] + 4.0)
            win_hi = int(max(win_lo + 4, hr["center_x"]))

        chosen_cut = max(float(win_lo), min(float(win_hi), default_cut))

        if body_words and win_hi > win_lo + 2:
            sub_ink = ink[win_lo:win_hi + 1]
            min_ink = int(np.min(sub_ink))
            # Find contiguous valley runs near min_ink (tolerate 1 occasional stray pixel/row)
            thresh = min_ink if min_ink == 0 else min_ink + 1
            runs = []
            in_run = False
            r_start = 0
            for offset, val in enumerate(sub_ink):
                if val <= thresh:
                    if not in_run:
                        in_run = True
                        r_start = win_lo + offset
                else:
                    if in_run:
                        runs.append((r_start, win_lo + offset - 1))
                        in_run = False
            if in_run:
                runs.append((r_start, win_hi))

            if runs:
                # Score each valley: prefer zero/low ink, wider gutter, sitting inside header gap [hl.x1-6, hr.x0+6]
                best_run_score = -1e9
                for rs, re_idx in runs:
                    r_mid = (rs + re_idx) * 0.5
                    r_width = max(1.0, float(re_idx - rs + 1))
                    avg_run_ink = float(np.mean(ink[rs:re_idx + 1]))
                    dist = abs(r_mid - default_cut)
                    hdr_gap_bonus = 25.0 if (hl["x1"] - 6.0 <= r_mid <= hr["x0"] + 6.0) else 0.0
                    score = (-avg_run_ink * 40.0) + min(25.0, r_width * 1.5) + hdr_gap_bonus - (dist * 0.18)
                    if score > best_run_score:
                        best_run_score = score
                        chosen_cut = r_mid

        if chosen_cut <= cut_points[i] + 3.0:
            chosen_cut = cut_points[i] + max(4.0, (default_cut - cut_points[i]) * 0.5)
        cut_points[i + 1] = chosen_cut

    if cut_points[n] <= cut_points[n - 1] + 4.0:
        cut_points[n] = cut_points[n - 1] + 20.0

    columns = []
    for i, h in enumerate(sorted_h):
        columns.append({
            "index": i,
            "header_raw": h["raw"],
            "header_text": h["text"],
            "field": h["field"],
            "x0": cut_points[i],
            "x1": cut_points[i + 1],
            "hdr_x0": float(h["x0"]),
            "hdr_x1": float(h["x1"]),
            "center_x": h["center_x"],
        })

    # Discover trailing unnamed column (e.g. headerless HSN at far right)
    last_h = sorted_h[-1]
    far_right = [w for w in body_words if w["center_x"] > last_h["x1"] + 15.0]
    min_far_hsn = sum(1 for w in far_right if _HSN_RE.match(str(w.get("text", "")).strip()) and len(str(w["text"]).strip()) in (4, 6, 8))
    if len(far_right) >= 3 or min_far_hsn >= 2:
        # Look for a genuine whitespace valley between last header's body tokens and far-right tokens
        search_lo = int(max(columns[-1]["x0"] + 6.0, last_h["center_x"] - 10.0))
        search_hi = int(max((w["x0"] for w in far_right), default=search_lo) + 4)
        found_trailing = False
        if search_hi > search_lo + 8:
            sub_ink = ink[search_lo:search_hi]
            low_ink_thresh = max(0, int(np.min(sub_ink)))
            # Allow tolerating at most 1 stray token if strict 0-ink isn't found
            for tol_ink in (0, max(1, low_ink_thresh)):
                zero_runs = []
                in_r = False
                rs = 0
                for off, v in enumerate(sub_ink):
                    if v <= tol_ink:
                        if not in_r:
                            in_r = True
                            rs = search_lo + off
                    else:
                        if in_r:
                            zero_runs.append((rs, search_lo + off - 1))
                            in_r = False
                if in_r:
                    zero_runs.append((rs, search_hi - 1))
                valid_splits = []
                req_right = 2 if min_far_hsn >= 2 else 3
                for zs, ze in zero_runs:
                    if ze - zs + 1 >= 1:
                        cand = (zs + ze) * 0.5
                        right_cnt = sum(1 for w in body_words if w["center_x"] > cand)
                        left_cnt = sum(1 for w in body_words if columns[-1]["x0"] <= w["center_x"] < cand)
                        if right_cnt >= req_right and left_cnt >= 2:
                            valid_splits.append((cand, ze - zs + 1))
                if valid_splits:
                    split_x = valid_splits[-1][0]
                    max_rx1 = max(w["x1"] for w in body_words if w["center_x"] > split_x)
                    min_rx0 = min(w["x0"] for w in body_words if w["center_x"] > split_x)
                    columns[-1]["x1"] = split_x
                    u_idx = len(columns)
                    columns.append({
                        "index": u_idx,
                        "header_raw": f"Unnamed_Col_{u_idx}",
                        "header_text": f"Unnamed_Col_{u_idx}",
                        "field": None,
                        "x0": split_x,
                        "x1": min(panel_x1 + 12.0, max_rx1 + 16.0),
                        "hdr_x0": min_rx0,
                        "hdr_x1": max_rx1,
                        "center_x": (min_rx0 + max_rx1) * 0.5,
                    })
                    found_trailing = True
                    break
        if not found_trailing:
            # Dense narrow-gap HSN fallback (e.g. GST at 1868-1925 and HSN at 1923-2034)
            hsn_like = [w for w in far_right if _HSN_RE.match(str(w.get("text", "")).strip()) and len(str(w["text"]).strip()) in (4, 6, 8)]
            left_last = [w for w in body_words if columns[-1]["x0"] <= w["center_x"] <= last_h["x1"] + 4.0 and w not in far_right]
            if len(hsn_like) >= 2 and len(left_last) >= 2:
                split_x = max(float(w["x1"]) for w in left_last) * 0.5 + min(float(w["x0"]) for w in hsn_like) * 0.5
                if split_x > columns[-1]["x0"] + 6.0:
                    max_rx1 = max(float(w["x1"]) for w in hsn_like)
                    min_rx0 = min(float(w["x0"]) for w in hsn_like)
                    columns[-1]["x1"] = split_x
                    u_idx = len(columns)
                    columns.append({
                        "index": u_idx,
                        "header_raw": f"Unnamed_Col_{u_idx}",
                        "header_text": f"Unnamed_Col_{u_idx}",
                        "field": None,
                        "x0": split_x,
                        "x1": min(panel_x1 + 12.0, max_rx1 + 16.0),
                        "hdr_x0": min_rx0,
                        "hdr_x1": max_rx1,
                        "center_x": (min_rx0 + max_rx1) * 0.5,
                    })

    return columns


def assign_paddle_tokens_to_columns(
    row_words: List[Dict[str, Any]],
    columns: List[Dict[str, Any]],
) -> Tuple[Dict[int, List[Dict[str, Any]]], List[Dict[str, Any]]]:
    """Assigns row word tokens to column lanes using overlap, center distance, and data-type affinity."""
    cell_words: Dict[int, List[Dict[str, Any]]] = {i: [] for i in range(len(columns))}
    diagnostics: List[Dict[str, Any]] = []

    for w in row_words:
        wx0 = float(w["x0"])
        wx1 = float(w["x1"])
        ww = max(1.0, wx1 - wx0)
        wcx = float(w.get("center_x", (wx0 + wx1) * 0.5))
        wtxt = str(w.get("text", "")).strip()

        # Skip clipped left-margin serial digits sitting well left of a non-serial first column (e.g. '0'..'9' left of 'Qty')
        if columns and columns[0].get("field") in ("quantity", "itemName"):
            c0_hx0 = float(columns[0].get("hdr_x0", columns[0]["x0"]))
            if wx1 < c0_hx0 - 12.0 and re.match(r"^\d{1,2}\.?$", wtxt):
                continue

        is_num = bool(_NUM_RE.match(wtxt))
        is_date = bool(_DATE_RE.match(wtxt))
        is_hsn = bool(_HSN_RE.match(wtxt) and len(wtxt) in (4, 6, 8))
        is_alpha = bool(_ALPHA_RE.match(wtxt) and not is_num)

        scores = []
        for ci, col in enumerate(columns):
            cx0, cx1 = col["x0"], col["x1"]
            ccx = col["center_x"]
            cf = col.get("field")

            overlap = max(0.0, min(wx1, cx1) - max(wx0, cx0))
            ov_ratio = overlap / ww
            contained = (cx0 <= wcx <= cx1)
            dist = abs(wcx - ccx)

            s = ov_ratio * 65.0 + (30.0 if contained else 0.0) - dist * 0.12
            if is_alpha and ww > 30.0:
                if cf in NUMERIC_CANONICAL_FIELDS:
                    s -= 35.0
                elif cf == "itemName":
                    s += 20.0
            if is_num:
                if cf in NUMERIC_CANONICAL_FIELDS:
                    s += 14.0
                elif cf == "itemName" and not contained:
                    s -= 18.0
            if is_date and cf == "expiryDate":
                s += 25.0
            if is_hsn and cf == "hsnCode":
                s += 20.0
            scores.append((ci, s))

        scores.sort(key=lambda item: item[1], reverse=True)
        best_ci, best_s = scores[0]
        second_s = scores[1][1] if len(scores) > 1 else -1e9
        cell_words[best_ci].append(w)

        if len(scores) > 1 and (best_s - second_s < 8.0) and best_s > 10.0 and second_s > 10.0:
            diagnostics.append({
                "token": wtxt,
                "assigned_column": columns[best_ci]["header_text"],
                "assigned_field": columns[best_ci].get("field"),
                "best_score": round(best_s, 2),
                "second_score": round(second_s, 2),
                "is_ambiguous": True,
            })

    return cell_words, diagnostics


def _verify_alnum_cell_with_pdf(
    ocr_text: str,
    ocr_conf: float,
    field: Optional[str],
    cell_words: List[Dict[str, Any]],
    pdf_words_scaled: Optional[List[Dict[str, Any]]],
) -> str:
    """
    Hybrid digital precision check: when extracting from a born-digital PDF,
    cross-checks Batch/HSN/Expiry and numeric cells against exact vector PDF words in
    the same bounding box to eliminate 0/O, 1/I/l, 5/S, 8/B OCR confusions and CropBox
    or thin-digit clipping (e.g. '1586' vs '1586.18', '%' vs '5%', '8.00' vs '18.00').
    Never overwrites if PDF text contains underscore/broken-glyph artifacts.
    """
    if not pdf_words_scaled or not cell_words:
        return ocr_text
    if field not in (
        "batchNo", "hsnCode", "expiryDate", "company",
        "gstPercent", "cgstPercent", "sgstPercent", "discountPercent",
        "netAmount", "amount", "taxableAmount", "rate", "mrp", "quantity", "freeQuantity",
    ):
        return ocr_text

    cx0 = min(w["x0"] for w in cell_words)
    cx1 = max(w["x1"] for w in cell_words)
    bx0 = cx0 - 10.0
    by0 = min(w["top"] for w in cell_words) - 4.0
    bx1 = cx1 + 4.0
    by1 = max(w["bottom"] for w in cell_words) + 4.0

    overlapping = []
    for pw in pdf_words_scaled:
        pcx = (pw["x0"] + pw["x1"]) * 0.5
        pcy = (pw["top"] + pw["bottom"]) * 0.5
        if bx0 <= pcx <= bx1 and by0 <= pcy <= by1:
            overlapping.append(pw)

    if not overlapping:
        return ocr_text

    # When tight adjacent columns (SGST|CGST, GST|HSN) cause >1 PDF token in window, keep strongest X-overlap match
    if len(overlapping) > 1 and field in (
        "gstPercent", "cgstPercent", "sgstPercent", "discountPercent",
        "quantity", "freeQuantity", "hsnCode", "rate", "mrp", "amount", "netAmount",
    ):
        overlapping.sort(
            key=lambda w: max(0.0, min(float(w["x1"]), cx1 + 2.0) - max(float(w["x0"]), cx0 - 6.0)),
            reverse=True,
        )
        overlapping = [overlapping[0]]

    overlapping.sort(key=lambda w: w["x0"])
    pdf_cand = " ".join(w["text"] for w in overlapping).strip()
    if not pdf_cand or "__" in pdf_cand or len(pdf_cand) > len(ocr_text) + 6:
        return ocr_text

    clean_ocr = re.sub(r"\s+", "", ocr_text).upper()
    clean_ocr_num = clean_ocr.strip("|[]")
    clean_pdf = re.sub(r"\s+", "", pdf_cand).upper()
    if clean_ocr == clean_pdf or clean_ocr_num == clean_pdf:
        return pdf_cand

    # For numeric commercial fields, repair clipped/misread OCR values against single clean digital vector word
    if field in (
        "gstPercent", "cgstPercent", "sgstPercent", "discountPercent",
        "netAmount", "amount", "taxableAmount", "rate", "mrp", "quantity", "freeQuantity",
    ):
        if "+" in clean_ocr_num:
            return ocr_text
        if re.match(r"^[-+]?\d[\d,]*(?:\.\d+)?%?$", clean_pdf):
            if len(clean_pdf) >= len(clean_ocr_num) and (
                clean_ocr_num == "%"
                or clean_pdf.startswith(clean_ocr_num)
                or clean_pdf.endswith(clean_ocr_num)
                or (
                    len(overlapping) == 1
                    and len(clean_pdf) == len(clean_ocr_num)
                    and clean_ocr_num in ("0.00", "0", "O", "o", "8.00")
                )
                or (ocr_conf < 0.85 and abs(len(clean_pdf) - len(clean_ocr_num)) <= 2)
            ):
                return pdf_cand
        return ocr_text

    # Repair clipped partial dates (e.g. '/28', '§/27', '8/28') against clean vector date token
    if field == "expiryDate" and re.match(r"^\d{1,2}[/\-.]\d{2,4}$", clean_pdf):
        if clean_ocr.startswith("/") or not re.match(r"^\d{1,2}[/\-.]\d{2,4}$", clean_ocr):
            return pdf_cand
        if clean_ocr.split("/")[-1:] == clean_pdf.split("/")[-1:]:
            return pdf_cand

    # Repair clipped 7-digit HSN when digital PDF has full 8-digit HSN ending with OCR suffix (e.g. '1069099' -> '21069099')
    if field == "hsnCode" and _HSN_RE.match(clean_pdf) and len(clean_pdf) in (4, 6, 8):
        if clean_pdf.endswith(clean_ocr) or clean_pdf.startswith(clean_ocr):
            return clean_pdf

    # For Batch / HSN / Expiry / Company, fix classic OCR confusables or low-confidence tokens
    if len(clean_ocr) == len(clean_pdf):
        confusables = {("0", "O"), ("O", "0"), ("1", "I"), ("I", "1"), ("1", "L"), ("L", "1"), ("5", "S"), ("S", "5"), ("8", "B"), ("B", "8"), ("2", "Z"), ("Z", "2")}
        diffs = [(a, b) for a, b in zip(clean_ocr, clean_pdf) if a != b]
        if diffs and all((a, b) in confusables for a, b in diffs):
            return pdf_cand
    if ocr_conf < 0.88 and re.match(r"^[A-Za-z0-9/\-\.]+$", clean_pdf):
        return pdf_cand
    return ocr_text


def extract_paddle_table_from_words(
    words: List[Dict[str, Any]],
    page_width: float,
    page_height: float,
    match_fn: Callable[[str], Optional[str]],
    priority_fn: Callable[[str, str], float],
    is_serial_fn: Callable[[str], bool],
    is_footer_fn: Callable[[List[str]], bool],
    is_letterhead_fn: Callable[[List[str]], bool],
    merge_cont_fn: Callable[..., List[List[str]]],
    genuine_row_fn: Callable[..., bool],
    pdf_words_scaled: Optional[List[Dict[str, Any]]] = None,
    debug: bool = False,
) -> Tuple[List[str], List[List[str]], float, Dict[str, Any]]:
    """
    Extracts structured headers and line-item rows from 2D PaddleOCR word boxes on a page.
    """
    if not words:
        return [], [], 0.0, {}

    # 1. Multi-panel isolation (handles side-by-side OFFICE COPY / TAX INVOICE pages)
    panel_words, panel_x0, panel_x1 = split_and_select_primary_panel(
        words, page_width, page_height, match_fn
    )
    if not panel_words:
        return [], [], 0.0, {}

    # 2. Header band & multi-word header detection
    header_tokens, h_top, h_bot, h_conf = detect_paddle_header_band(
        panel_words, page_height, match_fn, priority_fn, is_serial_fn
    )
    if not header_tokens or h_conf < 0.35:
        return [], [], 0.0, {}

    heights = [max(1.0, float(w.get("height", 14.0))) for w in panel_words]
    med_h = float(np.median(heights)) if heights else 14.0

    # 3. Isolate body words below header band (using center_y so Row 1 tokens whose top slightly overlaps tallest header box are preserved)
    header_ids = set()
    for t in header_tokens:
        header_ids.update(t.get("_orig_ids", ()))
    med_h_bot = float(np.median([float(t["bottom"]) for t in header_tokens]))
    raw_body = [
        w for w in panel_words
        if id(w) not in header_ids
        and ((float(w["top"]) + float(w["bottom"])) * 0.5) > max(med_h_bot - 1.0, h_bot - 4.0)
        and float(w["top"]) >= h_top + med_h * 0.5
    ]
    cutoff_y = _find_footer_cutoff_y(raw_body, h_bot, med_h, page_height)
    body_words = [w for w in raw_body if float(w["bottom"]) <= cutoff_y + 2.0]
    if not body_words:
        return [], [], 0.0, {}

    # 4. Data-driven 2D column lanes
    columns = build_adaptive_column_lanes(
        header_tokens, body_words, panel_x0, panel_x1, match_fn
    )
    headers = [c["header_text"] for c in columns]

    item_idx = None
    for i, c in enumerate(columns):
        if c.get("field") == "itemName" or match_fn(c["header_text"]) == "itemName":
            item_idx = i
            break

    # 5. Row Y-clustering & token assignment
    row_lines = _cluster_words_into_lines(body_words, y_tol=max(4.5, med_h * 0.55))
    raw_rows: List[List[str]] = []
    all_diag: List[Dict[str, Any]] = []
    ambiguous_tokens = 0

    for line in row_lines:
        cell_words, r_diag = assign_paddle_tokens_to_columns(line, columns)
        all_diag.extend(r_diag)
        ambiguous_tokens += sum(1 for d in r_diag if d.get("is_ambiguous"))

        row_cells = [""] * len(columns)
        r_top = min(float(w["top"]) for w in line)
        r_bot = max(float(w["bottom"]) for w in line)
        for ci, cw_list in cell_words.items():
            cf = columns[ci].get("field")
            if cw_list:
                cw_list.sort(key=lambda x: x["x0"])
                txt = " ".join(str(x["text"]).strip() for x in cw_list).strip()
                avg_conf = sum(float(x.get("conf", 0.95)) for x in cw_list) / len(cw_list)
                txt = _verify_alnum_cell_with_pdf(
                    txt, avg_conf, cf, cw_list, pdf_words_scaled
                )
                row_cells[ci] = txt
            elif (
                pdf_words_scaled
                and cf in ("quantity", "freeQuantity", "gstPercent", "cgstPercent", "sgstPercent", "discountPercent", "hsnCode")
            ):
                # Recover narrow 1-digit cells missed by OCR detector on born-digital PDFs
                cx0 = columns[ci]["x0"]
                cx1 = columns[ci]["x1"]
                cands = []
                for pw in pdf_words_scaled:
                    pcx = (pw["x0"] + pw["x1"]) * 0.5
                    pcy = (pw["top"] + pw["bottom"]) * 0.5
                    ptxt = str(pw.get("text", "")).strip()
                    if cx0 <= pcx <= cx1 and (r_top - 3.0) <= pcy <= (r_bot + 3.0) and ptxt and "__" not in ptxt:
                        if cf == "hsnCode" and _HSN_RE.match(ptxt):
                            cands.append(ptxt)
                        elif cf != "hsnCode" and re.match(r"^[-+]?\d+(?:\.\d+)?%?$", ptxt):
                            cands.append(ptxt)
                if len(cands) == 1:
                    row_cells[ci] = cands[0]

        if is_footer_fn(row_cells) or is_letterhead_fn(row_cells):
            continue
        raw_rows.append(row_cells)

    merged_rows = merge_cont_fn(raw_rows, item_idx=item_idx)
    genuine_rows = [r for r in merged_rows if genuine_row_fn(r, item_idx=item_idx)]

    amb_penalty = min(0.15, ambiguous_tokens * 0.02)
    row_factor = 1.0 if len(genuine_rows) >= 2 else (0.85 if len(genuine_rows) == 1 else 0.0)
    conf = min(1.0, max(0.0, h_conf * row_factor - amb_penalty))

    debug_info = {
        "engine": "paddleocr_2d",
        "panel_bounds": [panel_x0, panel_x1],
        "header_top": h_top,
        "header_bottom": h_bot,
        "logical_columns": columns,
        "token_assignment_diagnostics": all_diag,
        "raw_rows_count": len(raw_rows),
        "genuine_rows_count": len(genuine_rows),
        "confidence": conf,
    } if debug else {"logical_columns": columns}

    return headers, genuine_rows, conf, debug_info
