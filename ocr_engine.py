"""
MediAstra PaddleOCR & Image Ingestion Engine (ocr_engine.py)
------------------------------------------------------------
100% Offline, Zero-Cost, PaddleOCR-Primary OCR & Layout Pipeline for
born-digital PDFs, scanned pharma purchase invoices, mobile photos, and raster PDFs.

Key Features:
- Primary Engine: PaddleOCR 3.8 (PP-OCRv5_mobile_det + en_PP-OCRv5_mobile_rec with word-level bounding boxes).
- Optional Structure Engine: PaddleOCR TableRecognitionPipelineV2 (wired + wireless tables).
- Fallbacks: RapidOCR ONNX and pytesseract if PaddleOCR is unavailable.
- Image Preprocessing: 4-point homography perspective warp, shadow attenuation, auto-deskew, CLAHE.
- Scanned/Digital PDF Rendering: Renders PDF pages via PyMuPDF (fitz) or pypdfium2.
"""

import io
import os
import re
import threading
import logging
import cv2
import numpy as np
import pandas as pd
from PIL import Image
from typing import List, Dict, Tuple, Optional, Any, Union
from pathlib import Path

os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")

logger = logging.getLogger(__name__)

# 1. Lazy Singleton OCR Engines (PaddleOCR Primary, RapidOCR Fallback)
_paddle_lock = threading.Lock()
_paddle_ocr_engine = None
_paddle_init_attempted = False
_paddle_structure_engine = None
_paddle_structure_init_attempted = False
_rapid_ocr_engine = None
_rapid_init_attempted = False

_PaddleOCRClass = None
_TableRecV2Class = None


def get_paddle_ocr_engine():
    """Lazily imports and initializes the PaddleOCR v3.x mobile engine with word boxes."""
    global _paddle_ocr_engine, _paddle_init_attempted, _PaddleOCRClass
    if _paddle_ocr_engine is not None:
        return _paddle_ocr_engine
    if _paddle_init_attempted:
        return None
    with _paddle_lock:
        if _paddle_ocr_engine is not None:
            return _paddle_ocr_engine
        if _paddle_init_attempted:
            return None
        _paddle_init_attempted = True
        try:
            if _PaddleOCRClass is None:
                from paddleocr import PaddleOCR as _ImportedPaddleOCR
                _PaddleOCRClass = _ImportedPaddleOCR
            _paddle_ocr_engine = _PaddleOCRClass(
                text_detection_model_name="PP-OCRv5_mobile_det",
                text_recognition_model_name="en_PP-OCRv5_mobile_rec",
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_textline_orientation=False,
                text_recognition_batch_size=16,
                return_word_box=True,
            )
        except Exception as exc:
            logger.warning(f"Failed to initialize PaddleOCR primary engine: {exc}")
            _paddle_ocr_engine = None
    return _paddle_ocr_engine


def get_paddle_structure_engine():
    """Lazily imports and initializes PaddleOCR TableRecognitionPipelineV2 when explicitly needed."""
    global _paddle_structure_engine, _paddle_structure_init_attempted, _TableRecV2Class
    if _paddle_structure_engine is not None:
        return _paddle_structure_engine
    if _paddle_structure_init_attempted:
        return None
    with _paddle_lock:
        if _paddle_structure_engine is not None:
            return _paddle_structure_engine
        if _paddle_structure_init_attempted:
            return None
        _paddle_structure_init_attempted = True
        try:
            if _TableRecV2Class is None:
                from paddleocr import TableRecognitionPipelineV2 as _ImportedTableRecV2
                _TableRecV2Class = _ImportedTableRecV2
            _paddle_structure_engine = _TableRecV2Class(
                use_doc_orientation_classify=False,
                use_doc_unwarping=False,
                use_layout_detection=True,
                use_ocr_model=True,
            )
        except Exception as exc:
            logger.warning(f"Failed to initialize PaddleOCR TableRecognitionPipelineV2: {exc}")
            _paddle_structure_engine = None
    return _paddle_structure_engine


def get_rapid_ocr_engine():
    """Lazily imports and initializes RapidOCR ONNX (1.x or 2.x/3.x) as fallback."""
    global _rapid_ocr_engine, _rapid_init_attempted
    if _rapid_ocr_engine is not None:
        return _rapid_ocr_engine
    if _rapid_init_attempted:
        return None
    with _paddle_lock:
        if _rapid_ocr_engine is not None:
            return _rapid_ocr_engine
        if _rapid_init_attempted:
            return None
        _rapid_init_attempted = True
        try:
            try:
                from rapidocr_onnxruntime import RapidOCR
            except ImportError:
                from rapidocr import RapidOCR
            _rapid_ocr_engine = RapidOCR()
        except Exception as exc:
            logger.warning(f"Failed to initialize RapidOCR fallback engine: {exc}")
            _rapid_ocr_engine = None
    return _rapid_ocr_engine


def _run_rapid_ocr(rapid_engine, img_input) -> List[Tuple[Any, str, float]]:
    """Normalizes outputs from rapidocr_onnxruntime (tuple) and rapidocr>=2.0 (RapidOCROutput)."""
    raw = rapid_engine(img_input)
    if raw is None:
        return []
    # Legacy rapidocr_onnxruntime returns ([(box, text, score), ...], elapse)
    if isinstance(raw, tuple):
        items = raw[0] if raw else None
        if not items:
            return []
        out = []
        for item in items:
            if not item or len(item) < 2:
                continue
            box = item[0]
            text = str(item[1]).strip()
            try:
                score = float(item[2]) if len(item) > 2 else 0.85
            except (ValueError, TypeError):
                score = 0.85
            if text:
                out.append((box, text, score))
        return out
    # Modern rapidocr>=2.0 returns RapidOCROutput(.boxes, .txts, .scores)
    boxes = getattr(raw, "boxes", None)
    txts = getattr(raw, "txts", None)
    scores = getattr(raw, "scores", None)
    if boxes is not None and txts is not None:
        score_seq = scores if scores is not None else [0.85] * len(txts)
        out = []
        for box, text, sc in zip(boxes, txts, score_seq):
            t = str(text).strip()
            if not t:
                continue
            try:
                conf_v = float(sc)
            except (ValueError, TypeError):
                conf_v = 0.85
            out.append((box, t, conf_v))
        return out
    return []

# 3. PyMuPDF (and pypdfium2 fallback) for high-res PDF rendering
try:
    import fitz  # PyMuPDF
except ImportError:
    fitz = None

try:
    import pypdfium2
except ImportError:
    pypdfium2 = None

# 4. Optional Pytesseract fallback
try:
    import pytesseract
    tesseract_paths = [
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.expanduser(r"~\AppData\Local\Programs\Tesseract-OCR\tesseract.exe"),
    ]
    for p in tesseract_paths:
        if os.path.exists(p):
            pytesseract.pytesseract.tesseract_cmd = p
            break
except ImportError:
    pytesseract = None


def load_image_to_pil(image_input: Union[str, Path, bytes, io.BytesIO, Image.Image, np.ndarray]) -> Image.Image:
    """Standardizes various image inputs into a standard RGB PIL Image."""
    if isinstance(image_input, Image.Image):
        return image_input.convert("RGB")
    elif isinstance(image_input, np.ndarray):
        if len(image_input.shape) == 2:
            return Image.fromarray(image_input).convert("RGB")
        return Image.fromarray(image_input).convert("RGB")
    elif isinstance(image_input, (str, Path)):
        return Image.open(str(image_input)).convert("RGB")
    elif isinstance(image_input, (bytes, io.BytesIO)):
        if isinstance(image_input, bytes):
            image_input = io.BytesIO(image_input)
        return Image.open(image_input).convert("RGB")
    else:
        raise ValueError(f"Unsupported image input type: {type(image_input)}")


def order_corner_points(pts: np.ndarray) -> np.ndarray:
    """
    Orders 4 coordinates deterministically: [top-left, top-right, bottom-right, bottom-left].
    """
    rect = np.zeros((4, 2), dtype="float32")
    
    # Top-left has smallest sum (x + y), bottom-right has largest sum
    s = pts.sum(axis=1)
    rect[0] = pts[np.argmin(s)]
    rect[2] = pts[np.argmax(s)]
    
    # Top-right has smallest difference (y - x), bottom-left has largest difference
    diff = np.diff(pts, axis=1)
    rect[1] = pts[np.argmin(diff)]
    rect[3] = pts[np.argmax(diff)]
    
    return rect


def four_point_perspective_transform(image: np.ndarray, pts: np.ndarray) -> np.ndarray:
    """
    Applies 4-point homography perspective warp to transform an angled mobile photo
    into a flat, top-down rectangular scan.
    """
    rect = order_corner_points(pts)
    (tl, tr, br, bl) = rect

    # Compute width of new image
    width_a = np.sqrt(((br[0] - bl[0]) ** 2) + ((br[1] - bl[1]) ** 2))
    width_b = np.sqrt(((tr[0] - tl[0]) ** 2) + ((tr[1] - tl[1]) ** 2))
    max_width = max(int(width_a), int(width_b))

    # Compute height of new image
    height_a = np.sqrt(((tr[0] - br[0]) ** 2) + ((tr[1] - br[1]) ** 2))
    height_b = np.sqrt(((tl[0] - bl[0]) ** 2) + ((tl[1] - bl[1]) ** 2))
    max_height = max(int(height_a), int(height_b))

    if max_width <= 10 or max_height <= 10:
        return image

    dst = np.array([
        [0, 0],
        [max_width - 1, 0],
        [max_width - 1, max_height - 1],
        [0, max_height - 1],
    ], dtype="float32")

    M = cv2.getPerspectiveTransform(rect, dst)
    warped = cv2.warpPerspective(image, M, (max_width, max_height), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return warped


def detect_document_corners(image: np.ndarray, min_area_ratio: float = 0.20) -> Optional[np.ndarray]:
    """
    Detects the 4 corner coordinates of a rectangular invoice document in a camera photo.
    Returns np.ndarray of shape (4, 2) or None if no clear document polygon found.
    """
    if len(image.shape) == 3:
        gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY if image.shape[2] == 3 else cv2.COLOR_RGB2GRAY)
    else:
        gray = image.copy()

    orig_h, orig_w = gray.shape[:2]
    total_area = orig_h * orig_w

    # Resize to standardized height for robust edge detection
    target_height = 800.0
    scale = target_height / float(orig_h) if orig_h > target_height else 1.0
    if scale != 1.0:
        resized = cv2.resize(gray, (int(orig_w * scale), int(target_height)), interpolation=cv2.INTER_AREA)
    else:
        resized = gray

    # Bilateral filter to preserve document edges while smoothing background noise
    blurred = cv2.bilateralFilter(resized, 9, 75, 75)
    
    # Canny edge detector
    edged = cv2.Canny(blurred, 30, 150)
    
    # Morphological close to bridge edge gaps
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    closed = cv2.morphologyEx(edged, cv2.MORPH_CLOSE, kernel, iterations=2)

    # Find contours
    contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    contours = sorted(contours, key=cv2.contourArea, reverse=True)[:5]

    for c in contours:
        perimeter = cv2.arcLength(c, True)
        approx = cv2.approxPolyDP(c, 0.02 * perimeter, True)
        
        # We need a 4-sided polygon with sufficient area
        if len(approx) == 4:
            area = cv2.contourArea(approx)
            scaled_area = area / (scale * scale)
            if (scaled_area / total_area) >= min_area_ratio:
                # Convert back to original coordinate space
                pts = approx.reshape(4, 2).astype("float32")
                if scale != 1.0:
                    pts /= scale
                return order_corner_points(pts)

    return None


def remove_shadows_and_normalize_lighting(img_gray: np.ndarray) -> np.ndarray:
    """
    Attenuates severe shadows and uneven camera illumination on invoice paper
    using morphological background division.
    """
    kernel_size = max(19, min(img_gray.shape) // 12)
    if kernel_size % 2 == 0:
        kernel_size += 1
    
    structuring_element = cv2.getStructuringElement(cv2.MORPH_RECT, (kernel_size, kernel_size))
    bg_illumination = cv2.morphologyEx(img_gray, cv2.MORPH_DILATE, structuring_element)
    bg_illumination = np.maximum(bg_illumination, 1)
    
    # Level the background by division
    divided = (img_gray.astype(np.float32) / bg_illumination.astype(np.float32)) * 255.0
    return np.clip(divided, 0, 255).astype(np.uint8)


def deskew_image(img_gray: np.ndarray) -> np.ndarray:
    """Detects and corrects skew angle in invoice images using minimum bounding rectangle."""
    try:
        thresh = cv2.threshold(img_gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)[1]
        coords = np.column_stack(np.where(thresh > 0))
        if len(coords) < 50:
            return img_gray
        angle = cv2.minAreaRect(coords)[-1]
        if angle < -45:
            angle = -(90 + angle)
        elif angle > 45:
            angle = 90 - angle
        else:
            angle = -angle
        
        if 0.5 < abs(angle) < 15.0:
            (h, w) = img_gray.shape[:2]
            center = (w // 2, h // 2)
            M = cv2.getRotationMatrix2D(center, angle, 1.0)
            rotated = cv2.warpAffine(
                img_gray, M, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
            )
            return rotated
    except Exception:
        pass
    return img_gray


def preprocess_invoice_image(
    image_input: Union[Image.Image, np.ndarray, str, Path, bytes],
    auto_perspective: bool = True,
    remove_shadows: bool = True,
) -> np.ndarray:
    """
    Enhanced OpenCV image enhancement pipeline for mobile camera and scanned invoices:
    1. Standardize to NumPy array
    2. Document boundary detection & 4-point perspective warp (if auto_perspective=True)
    3. Grayscale conversion
    4. Shadow attenuation and lighting normalization (if remove_shadows=True)
    5. Minimum bounding box auto-deskew
    6. CLAHE (Contrast Limited Adaptive Histogram Equalization)
    """
    if isinstance(image_input, (Image.Image, str, Path, bytes, io.BytesIO)):
        pil_img = load_image_to_pil(image_input)
        img_np = np.array(pil_img)
    elif isinstance(image_input, np.ndarray):
        img_np = image_input
    else:
        raise ValueError(f"Unsupported image format: {type(image_input)}")

    # 1. Perspective correction
    if auto_perspective:
        corners = detect_document_corners(img_np)
        if corners is not None:
            img_np = four_point_perspective_transform(img_np, corners)

    # 2. Grayscale conversion
    if len(img_np.shape) == 3:
        gray = cv2.cvtColor(img_np, cv2.COLOR_RGB2GRAY)
    else:
        gray = img_np.copy()

    # 3. Shadow removal and illumination leveling
    if remove_shadows:
        gray = remove_shadows_and_normalize_lighting(gray)

    # 4. Auto-deskew
    deskewed = deskew_image(gray)

    # 5. CLAHE contrast boost
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    enhanced = clahe.apply(deskewed)
    return enhanced


def is_scanned_pdf(pdf_input: Union[str, Path, bytes, io.BytesIO], min_chars_per_page: int = 40) -> bool:
    """Detects if a PDF lacks digital vector text (scanned or image-only invoice)."""
    total_text_length = 0
    page_count = 0
    try:
        if hasattr(pdf_input, "seek"):
            pdf_input.seek(0)

        if fitz is not None:
            if isinstance(pdf_input, (str, Path)):
                doc = fitz.open(str(pdf_input))
            else:
                pdf_bytes = pdf_input if isinstance(pdf_input, bytes) else pdf_input.read()
                doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            try:
                page_count = len(doc)
                for page in doc:
                    total_text_length += len(page.get_text().strip())
            finally:
                doc.close()
        else:
            import pdfplumber
            with pdfplumber.open(pdf_input) as pdf:
                page_count = len(pdf.pages)
                for page in pdf.pages:
                    total_text_length += len((page.extract_text() or "").strip())

        if page_count <= 0:
            return False
        avg_chars = total_text_length / page_count
        return avg_chars < min_chars_per_page
    except Exception:
        return False
    finally:
        if hasattr(pdf_input, "seek"):
            try:
                pdf_input.seek(0)
            except Exception:
                pass


def render_pdf_to_images(pdf_input: Union[str, Path, bytes, io.BytesIO], dpi: int = 180) -> List[Image.Image]:
    """Renders PDF pages into high-resolution RGB PIL images using PyMuPDF (fitz) or pypdfium2."""
    if fitz is not None:
        if isinstance(pdf_input, (str, Path)):
            doc = fitz.open(str(pdf_input))
        else:
            if hasattr(pdf_input, "seek"):
                pdf_input.seek(0)
            pdf_bytes = pdf_input if isinstance(pdf_input, bytes) else pdf_input.getvalue()
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")

        images = []
        zoom = dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        for page in doc:
            pix = page.get_pixmap(matrix=mat, alpha=False)
            img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)
            images.append(img)
        doc.close()
        return images

    if pypdfium2 is not None:
        if isinstance(pdf_input, (str, Path)):
            doc = pypdfium2.PdfDocument(str(pdf_input))
        else:
            if hasattr(pdf_input, "seek"):
                pdf_input.seek(0)
            pdf_bytes = pdf_input if isinstance(pdf_input, bytes) else pdf_input.getvalue()
            doc = pypdfium2.PdfDocument(pdf_bytes)
        scale = dpi / 72.0
        images = [page.render(scale=scale).to_pil().convert("RGB") for page in doc]
        return images

    raise ImportError("PyMuPDF (fitz) or pypdfium2 is required to render PDF pages to images.")


def _split_line_words_by_gap(
    line_text: str,
    line_box: List[float],
    line_score: float,
    word_list: Optional[List[str]],
    word_boxes: Optional[List[Any]],
    split_gap_ratio: float = 0.85,
) -> List[Dict[str, Any]]:
    """
    Splits a PaddleOCR detected text line into finer word tokens when horizontal gaps
    or distinct multi-column values exist inside a single detection box, while keeping
    tightly-spaced phrases (e.g. 'AMARYL 1MG TAB') intact or word-grouped.
    """
    lx0, ly0, lx1, ly1 = [float(v) for v in line_box]
    line_h = max(1.0, ly1 - ly0)

    if not word_list or not word_boxes or len(word_list) != len(word_boxes):
        return [{
            "left": lx0,
            "top": ly0,
            "width": max(1.0, lx1 - lx0),
            "height": line_h,
            "conf": float(line_score),
            "text": line_text.strip(),
        }]

    # Filter non-space tokens with valid boxes
    tokens = []
    for w_txt, w_box in zip(word_list, word_boxes):
        wt = str(w_txt).strip()
        if not wt:
            continue
        bx0, by0, bx1, by1 = [float(v) for v in w_box]
        tokens.append({
            "text": wt,
            "x0": bx0,
            "top": by0,
            "x1": bx1,
            "bottom": by1,
        })

    if not tokens:
        return []

    tokens.sort(key=lambda t: t["x0"])

    # Compute average character width across tokens to decide wide inter-column gaps
    char_widths = [
        (t["x1"] - t["x0"]) / max(1, len(t["text"]))
        for t in tokens
        if (t["x1"] - t["x0"]) > 0
    ]
    avg_cw = float(np.median(char_widths)) if char_widths else max(4.0, line_h * 0.45)
    # Split on true inter-column gaps, while keeping normal multi-word labels intact.
    # Also split header-like words that belong to two distinct canonical fields (e.g. 'Rate AMOUNT').
    gap_threshold = max(10.0, line_h * 0.55, avg_cw * 1.6)

    num_pat = re.compile(r"^[-+]?\d+(?:\.\d+)?%?$")
    date_pat = re.compile(r"^\d{1,2}[/\-.]\d{2,4}$")
    distinct_hdr_pair = {
        frozenset({"rate", "amount"}),
        frozenset({"mrp", "rate"}),
        frozenset({"ptr", "rate"}),
        frozenset({"qty", "free"}),
        frozenset({"pack", "qty"}),
        frozenset({"batch", "exp"}),
        frozenset({"exp", "rate"}),
        frozenset({"ex", "rate"}),
        frozenset({"hsn", "gst"}),
        frozenset({"gst", "net"}),
        frozenset({"amt", "net"}),
        frozenset({"taxable", "gst"}),
        frozenset({"disc", "taxable"}),
        frozenset({"sgst", "cgst"}),
        frozenset({"cgst", "amount"}),
        frozenset({"sgst", "amount"}),
        frozenset({"cast", "amount"}),
        frozenset({"cost", "amount"}),
        frozenset({"sgst", "cast"}),
        frozenset({"sgst", "cost"}),
        frozenset({"dis", "mfg"}),
        frozenset({"mfg", "hsn"}),
        frozenset({"gst", "dis"}),
        frozenset({"amount", "gst"}),
        frozenset({"rate", "dis"}),
    }

    groups: List[List[Dict[str, Any]]] = [[tokens[0]]]
    for tok in tokens[1:]:
        prev = groups[-1][-1]
        gap = tok["x0"] - prev["x1"]
        both_numeric = bool(
            (num_pat.match(prev["text"]) or date_pat.match(prev["text"]))
            and (num_pat.match(tok["text"]) or date_pat.match(tok["text"]))
        )
        p_lo = re.sub(r"[^a-z]", "", prev["text"].lower())
        t_lo = re.sub(r"[^a-z]", "", tok["text"].lower())
        is_distinct_hdr = frozenset({p_lo, t_lo}) in distinct_hdr_pair and gap > 0.5
        is_serial_then_qty = bool(re.match(r"^\d{1,3}\.?$", prev["text"]) and num_pat.match(tok["text"].split("+")[0]))
        is_serial_then_item = bool(
            len(groups) == 1 and len(groups[0]) == 1
            and re.match(r"^\d{1,3}\.?$", prev["text"])
            and re.match(r"^[A-Za-z][A-Za-z0-9\-\.#]{2,}$", tok["text"])
            and gap > 4.0
        )
        is_disc_then_mfr = bool(
            re.match(r"^\d{1,2}$", prev["text"])
            and re.match(r"^[A-Z]{2,5}$", tok["text"])
            and tok["text"] not in {"MG", "ML", "GM", "TAB", "CAP", "SYP", "INJ", "GEL"}
            and gap >= 0.0
        )
        is_tax_then_hsn = bool(
            re.match(r"^\d{1,3}(?:\.\d{1,2})?%?$", prev["text"])
            and re.fullmatch(r"\d{4}|\d{6}|\d{8}", tok["text"])
            and int(tok["text"][:2]) >= 10
            and gap >= 1.0
        )
        if (
            gap > gap_threshold
            or is_distinct_hdr
            or is_disc_then_mfr
            or is_tax_then_hsn
            or (is_serial_then_qty and gap > 2.0)
            or is_serial_then_item
            or (both_numeric and gap > max(6.0, line_h * 0.35))
        ):
            groups.append([tok])
        else:
            groups[-1].append(tok)

    # If the entire detection box stayed as one group, still split explicit glued tax/amount + 4/6/8-digit HSN
    if len(groups) == 1:
        raw_line = line_text.strip()
        m_th = re.match(r"^(\d{1,3}(?:\.\d{1,2})?%?)\s+(\d{4}|\d{6}|\d{8})$", raw_line)
        if m_th and int(m_th.group(2)[:2]) >= 10:
            l_txt, r_txt = m_th.group(1), m_th.group(2)
            cum_chars = 0
            split_idx = None
            for ti, tk in enumerate(tokens):
                cum_chars += len(tk["text"])
                if cum_chars == len(l_txt) and ti + 1 < len(tokens):
                    split_idx = ti + 1
                    break
            if split_idx is not None:
                l_toks, r_toks = tokens[:split_idx], tokens[split_idx:]
                lx_end = max(t["x1"] for t in l_toks)
                rx_start = min(t["x0"] for t in r_toks)
            else:
                frac = max(0.2, min(0.65, len(l_txt) / max(1, len(raw_line))))
                lx_end = lx0 + (lx1 - lx0) * frac - 1.0
                rx_start = lx_end + 2.0
            return [
                {
                    "left": lx0,
                    "top": ly0,
                    "width": max(1.0, lx_end - lx0),
                    "height": line_h,
                    "conf": float(line_score),
                    "text": l_txt,
                },
                {
                    "left": rx_start,
                    "top": ly0,
                    "width": max(1.0, lx1 - rx_start),
                    "height": line_h,
                    "conf": float(line_score),
                    "text": r_txt,
                },
            ]
        return [{
            "left": lx0,
            "top": ly0,
            "width": max(1.0, lx1 - lx0),
            "height": line_h,
            "conf": float(line_score),
            "text": raw_line,
        }]

    def _smart_join(grp_tokens: List[Dict[str, Any]]) -> str:
        out = grp_tokens[0]["text"]
        for tk in grp_tokens[1:]:
            t = tk["text"]
            if t in (".", ",", "%", ")", "]", ":") or out.endswith((".", "/", "-", "(", "[")):
                out += t
            elif t.startswith(("/", ".")) and len(out) <= 4:
                out += t
            else:
                out += " " + t
        return out.strip()

    records = []
    for grp in groups:
        gx0 = min(t["x0"] for t in grp)
        gtop = min(t["top"] for t in grp)
        gx1 = max(t["x1"] for t in grp)
        gbot = max(t["bottom"] for t in grp)
        gtext = _smart_join(grp)
        if gtext:
            records.append({
                "left": gx0,
                "top": gtop,
                "width": max(1.0, gx1 - gx0),
                "height": max(1.0, gbot - gtop),
                "conf": float(line_score),
                "text": gtext,
            })
    return records


def extract_ocr_dataframe_from_image(
    image_input: Union[Image.Image, np.ndarray, str, Path],
    preprocess_photo: bool = True,
    split_words: bool = True,
) -> pd.DataFrame:
    """
    Extracts word bounding boxes, confidence, and text from an invoice image.
    Primary Engine: PaddleOCR 3.x (PP-OCRv5_mobile_det + en_PP-OCRv5_mobile_rec with word boxes).
    Fallbacks: RapidOCR ONNX -> pytesseract.
    Returns a DataFrame with columns: [left, top, width, height, conf, text].
    """
    pil_img = load_image_to_pil(image_input)
    img_np = np.array(pil_img)

    # For camera photos / noisy scans run OpenCV rectification; for clean digital renders keep crisp RGB
    if preprocess_photo:
        gray_check = cv2.cvtColor(img_np, cv2.COLOR_RGB2GRAY) if len(img_np.shape) == 3 else img_np
        # Only run heavy shadow removal/perspective warp if background isn't already crisp white
        white_ratio = float(np.mean(gray_check > 240))
        if white_ratio < 0.78:
            enhanced = preprocess_invoice_image(img_np)
            ocr_input_rgb = cv2.cvtColor(enhanced, cv2.COLOR_GRAY2RGB)
            rapid_input = enhanced
        else:
            ocr_input_rgb = img_np
            rapid_input = gray_check
    else:
        ocr_input_rgb = img_np
        rapid_input = cv2.cvtColor(img_np, cv2.COLOR_RGB2GRAY) if len(img_np.shape) == 3 else img_np

    records = []

    # 1. Primary Engine: PaddleOCR 3.x (locked & contiguous to avoid transient C++/oneDNN exceptions)
    paddle_ocr = get_paddle_ocr_engine()
    if paddle_ocr is not None:
        rgb_contig = np.ascontiguousarray(ocr_input_rgb)
        last_exc = None
        for _attempt in range(2):
            try:
                with _paddle_lock:
                    results = list(paddle_ocr.predict(rgb_contig))
                records = []
                for res in results:
                    payload = res.json if hasattr(res, "json") else res
                    inner = payload.get("res", payload) if isinstance(payload, dict) else {}
                    rec_texts = inner.get("rec_texts", []) or []
                    rec_scores = inner.get("rec_scores", []) or []
                    rec_boxes = inner.get("rec_boxes", []) or []
                    word_lists = inner.get("text_word", []) or []
                    word_boxes_lists = inner.get("text_word_boxes", []) or []

                    for idx, txt in enumerate(rec_texts):
                        txt_clean = str(txt).strip()
                        if not txt_clean or idx >= len(rec_boxes):
                            continue
                        box = rec_boxes[idx]
                        score = float(rec_scores[idx]) if idx < len(rec_scores) else 0.90
                        if split_words and idx < len(word_lists) and idx < len(word_boxes_lists):
                            recs = _split_line_words_by_gap(
                                txt_clean, box, score, word_lists[idx], word_boxes_lists[idx]
                            )
                            records.extend(recs)
                        else:
                            bx0, by0, bx1, by1 = [float(v) for v in box]
                            records.append({
                                "left": bx0,
                                "top": by0,
                                "width": max(1.0, bx1 - bx0),
                                "height": max(1.0, by1 - by0),
                                "conf": score,
                                "text": txt_clean,
                            })
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                records = []
        if last_exc is not None:
            logger.warning(f"PaddleOCR predict failed, falling back: {last_exc}")

    # 2. Secondary Fallback: RapidOCR ONNX (only initialized if needed)
    if not records:
        rapid_engine = get_rapid_ocr_engine()
        if rapid_engine is not None:
            try:
                results = _run_rapid_ocr(rapid_engine, rapid_input)
                if results:
                    for item in results:
                        box, text, score = item
                        text_clean = str(text).strip()
                        if not text_clean:
                            continue
                        pts = np.array(box)
                        left = float(pts[:, 0].min())
                        top = float(pts[:, 1].min())
                        right = float(pts[:, 0].max())
                        bottom = float(pts[:, 1].max())
                        try:
                            conf_val = float(score)
                        except (ValueError, TypeError):
                            conf_val = 0.85

                        # Split glued tax/amount + 4/6/8-digit HSN tokens in RapidOCR fallback (e.g. '5.00 30049099')
                        m_tax_hsn = re.match(r"^(\d{1,3}(?:\.\d{1,2})?%?)\s+(\d{4}|\d{6}|\d{8})$", text_clean)
                        if m_tax_hsn and int(m_tax_hsn.group(2)[:2]) >= 10:
                            l_txt, r_txt = m_tax_hsn.group(1), m_tax_hsn.group(2)
                            total_w = max(2.0, right - left)
                            l_frac = max(0.2, min(0.65, len(l_txt) / max(1, len(text_clean))))
                            mid_x = left + total_w * l_frac
                            records.append({
                                "left": left,
                                "top": top,
                                "width": max(1.0, mid_x - left - 1.0),
                                "height": max(1.0, bottom - top),
                                "conf": conf_val,
                                "text": l_txt,
                            })
                            records.append({
                                "left": mid_x + 1.0,
                                "top": top,
                                "width": max(1.0, right - mid_x - 1.0),
                                "height": max(1.0, bottom - top),
                                "conf": conf_val,
                                "text": r_txt,
                            })
                        else:
                            records.append({
                                "left": left,
                                "top": top,
                                "width": max(1.0, right - left),
                                "height": max(1.0, bottom - top),
                                "conf": conf_val,
                                "text": text_clean,
                            })
            except Exception:
                pass

    # 3. Tertiary Fallback: pytesseract
    if not records and pytesseract is not None:
        try:
            data = pytesseract.image_to_data(rapid_input, output_type=pytesseract.Output.DATAFRAME)
            data = data.dropna(subset=["text"])
            data["text"] = data["text"].astype(str).str.strip()
            data = data[data["text"] != ""]
            return data
        except Exception:
            pass

    return pd.DataFrame(records)


def extract_paddle_words_from_image(
    image_input: Union[Image.Image, np.ndarray, str, Path],
    preprocess_photo: bool = True,
) -> Tuple[List[Dict[str, Any]], float, float, str]:
    """
    Runs PaddleOCR (with fallback) on an image and returns:
    (word_dicts_for_table_engine, img_width, img_height, full_text)
    where each word dict matches pdfplumber's coordinate schema:
    {text, x0, x1, top, bottom, width, height, center_x, conf}.
    """
    pil_img = load_image_to_pil(image_input)
    img_w, img_h = float(pil_img.width), float(pil_img.height)
    df = extract_ocr_dataframe_from_image(pil_img, preprocess_photo=preprocess_photo, split_words=True)
    if df.empty:
        return [], img_w, img_h, ""

    words: List[Dict[str, Any]] = []
    for row in df.to_dict("records"):
        txt = str(row.get("text", "")).strip()
        if not txt:
            continue
        x0 = float(row["left"])
        top = float(row["top"])
        w = float(row["width"])
        h = float(row["height"])
        # Filter vertical/sideways margin watermarks (tall & narrow multi-char boxes)
        if len(txt) >= 3 and h > max(24.0, w * 2.2):
            continue
        x1 = x0 + w
        bot = top + h
        words.append({
            "text": txt,
            "x0": x0,
            "x1": x1,
            "top": top,
            "bottom": bot,
            "width": w,
            "height": h,
            "center_x": (x0 + x1) / 2.0,
            "conf": float(row.get("conf", 0.9)),
        })

    # Reconstruct reading-order text lines for metadata & summary extraction
    lines = reconstruct_lines_from_ocr(df, y_threshold=max(8, int(np.median([w["height"] for w in words]) * 0.55)) if words else 12)
    full_text = "\n".join(" ".join(line) for line in lines)
    return words, img_w, img_h, full_text


def reconstruct_lines_from_ocr(data: pd.DataFrame, y_threshold: int = 14) -> List[List[str]]:
    """
    Clusters OCR word bounding boxes into structured tabular rows by grouping near Y-coordinates.
    """
    if data.empty:
        return []

    # Sort primarily by vertical Y position (top) then horizontal X position (left)
    sorted_words = data.sort_values(by=['top', 'left']).to_dict('records')
    
    lines = []
    current_line = []
    current_y = None

    for item in sorted_words:
        word_top = item['top']
        word_text = item['text']

        if current_y is None:
            current_y = word_top
            current_line.append(word_text)
        elif abs(word_top - current_y) <= y_threshold:
            current_line.append(word_text)
        else:
            if current_line:
                lines.append(current_line)
            current_line = [word_text]
            current_y = word_top

    if current_line:
        lines.append(current_line)

    return lines


def crop_and_reocr_cell(
    image_input: Union[Image.Image, np.ndarray],
    bbox: Tuple[int, int, int, int],
    padding: int = 4,
) -> Dict[str, Any]:
    """
    Selectively crops a single cell bounding box [left, top, right, bottom],
    applies localized CLAHE & adaptive binarization, and re-runs OCR.
    Used exclusively for low-confidence or mathematically suspicious cells.
    """
    pil_img = load_image_to_pil(image_input)
    w, h = pil_img.size
    left, top, right, bottom = bbox

    # Pad bounding box safely within image limits
    pad_left = max(0, int(left) - padding)
    pad_top = max(0, int(top) - padding)
    pad_right = min(w, int(right) + padding)
    pad_bottom = min(h, int(bottom) + padding)

    if pad_right <= pad_left or pad_bottom <= pad_top:
        return {"text": "", "conf": 0.0, "re_ocred": False}

    cropped = pil_img.crop((pad_left, pad_top, pad_right, pad_bottom))
    cropped_np = np.array(cropped)

    # Local enhancement
    if len(cropped_np.shape) == 3:
        gray = cv2.cvtColor(cropped_np, cv2.COLOR_RGB2GRAY)
    else:
        gray = cropped_np.copy()

    # Scale up small cells for OCR clarity
    if gray.shape[0] < 32 or gray.shape[1] < 64:
        gray = cv2.resize(gray, (gray.shape[1] * 2, gray.shape[0] * 2), interpolation=cv2.INTER_CUBIC)

    clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(4, 4))
    enhanced = clahe.apply(gray)

    # 1. Try PaddleOCR on cropped cell first
    paddle_ocr = get_paddle_ocr_engine()
    if paddle_ocr is not None:
        try:
            enhanced_rgb = np.ascontiguousarray(cv2.cvtColor(enhanced, cv2.COLOR_GRAY2RGB))
            with _paddle_lock:
                results = list(paddle_ocr.predict(enhanced_rgb))
            if results:
                inner = results[0].json.get("res", results[0].json) if hasattr(results[0], "json") else {}
                texts = [str(t).strip() for t in (inner.get("rec_texts") or []) if str(t).strip()]
                scores = [float(s) for s in (inner.get("rec_scores") or [])]
                if texts:
                    avg_score = sum(scores) / max(1, len(scores)) if scores else 0.85
                    return {
                        "text": " ".join(texts),
                        "conf": round(avg_score, 3),
                        "re_ocred": True,
                    }
        except Exception:
            pass

    # 2. Fallback: RapidOCR on cropped cell
    rapid_engine = get_rapid_ocr_engine()
    if rapid_engine is not None:
        try:
            results = _run_rapid_ocr(rapid_engine, enhanced)
            if results:
                texts = [str(r[1]).strip() for r in results if str(r[1]).strip()]
                scores = [float(r[2]) for r in results]
                avg_score = sum(scores) / max(1, len(scores))
                return {
                    "text": " ".join(texts),
                    "conf": round(avg_score, 3),
                    "re_ocred": True,
                }
        except Exception:
            pass

    return {"text": "", "conf": 0.0, "re_ocred": False}


def extract_table_grid_from_image(
    image_input: Union[Image.Image, np.ndarray, str, Path],
    use_table_structure: bool = False,
) -> List[List[Dict[str, Any]]]:
    """
    Extracts structured table cells from an invoice image.
    1. If use_table_structure=True and PaddleOCR TableRecognitionPipelineV2 is present, parses HTML grid.
    2. Otherwise uses PaddleOCR word bounding boxes (with RapidOCR fallback) and Y/X clustering.
    3. Triggers selective cell-level re-OCR for low-confidence tokens (conf < 0.65).
    """
    pil_img = load_image_to_pil(image_input)
    img_np = np.array(pil_img)

    # 1. Optional TableRecognitionPipelineV2 HTML-grid extraction
    if use_table_structure:
        struct_engine = get_paddle_structure_engine()
        if struct_engine is not None:
            try:
                from bs4 import BeautifulSoup
                results = list(struct_engine.predict(img_np))
                for res in results:
                    payload = res.json if hasattr(res, "json") else res
                    inner = payload.get("res", payload) if isinstance(payload, dict) else {}
                    for tbl in inner.get("table_res_list", []) or []:
                        html = tbl.get("pred_html", "")
                        if not html:
                            continue
                        soup = BeautifulSoup(html, "html.parser")
                        parsed_rows: List[List[Dict[str, Any]]] = []
                        for tr in soup.find_all("tr"):
                            row_cells = []
                            for td in tr.find_all(["td", "th"]):
                                row_cells.append({
                                    "text": td.get_text(" ", strip=True),
                                    "conf": 0.90,
                                    "left": 0.0,
                                    "top": 0.0,
                                    "width": 0.0,
                                    "height": 0.0,
                                })
                            if row_cells:
                                parsed_rows.append(row_cells)
                        if parsed_rows:
                            return parsed_rows
            except Exception as exc:
                logger.warning(f"TableRecognitionPipelineV2 failed, using PaddleOCR grid: {exc}")

    # 2. Fast PaddleOCR Primary Extraction with selective re-OCR
    df = extract_ocr_dataframe_from_image(img_np)
    if df.empty:
        return []

    # Sort primarily by vertical Y position (top) then horizontal X position (left)
    sorted_words = df.sort_values(by=["top", "left"]).to_dict("records")

    rows = []
    current_row = []
    current_y = None
    med_h = float(np.median([max(1.0, float(w.get("height", 14.0))) for w in sorted_words]))
    y_threshold = max(10.0, med_h * 0.60)

    for item in sorted_words:
        word_top = item["top"]
        word_left = item["left"]
        word_w = item["width"]
        word_h = item["height"]
        word_text = item["text"]
        word_conf = item["conf"]

        # Check for selective re-OCR if confidence is low
        if word_conf < 0.65 and len(word_text) > 0:
            bbox = (int(word_left), int(word_top), int(word_left + word_w), int(word_top + word_h))
            re_res = crop_and_reocr_cell(img_np, bbox)
            if re_res["re_ocred"] and re_res["conf"] > word_conf and re_res["text"]:
                word_text = re_res["text"]
                word_conf = re_res["conf"]

        cell_rec = {
            "text": word_text,
            "conf": word_conf,
            "left": word_left,
            "top": word_top,
            "width": word_w,
            "height": word_h,
        }

        if current_y is None:
            current_y = word_top
            current_row.append(cell_rec)
        elif abs(word_top - current_y) <= y_threshold:
            current_row.append(cell_rec)
        else:
            if current_row:
                current_row.sort(key=lambda c: c["left"])
                rows.append(current_row)
            current_row = [cell_rec]
            current_y = word_top

    if current_row:
        current_row.sort(key=lambda c: c["left"])
        rows.append(current_row)

    return rows


def extract_text_from_image(image_input: Union[Image.Image, np.ndarray, str, Path]) -> str:
    """Extract full page text from an image using PaddleOCR (with RapidOCR / pytesseract fallback)."""
    df = extract_ocr_dataframe_from_image(image_input)
    if df.empty:
        return ""
    lines = reconstruct_lines_from_ocr(df)
    return "\n".join(" ".join(line) for line in lines)
