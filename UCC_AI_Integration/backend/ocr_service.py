import base64
import logging
import os
import re
import sys
import threading
import types
from typing import Optional, Tuple

import cv2
import numpy as np
import requests

# Disable Paddle's PIR and oneDNN features that cause crashes on some Windows machines
os.environ["FLAGS_enable_pir_api"] = "0"
os.environ["FLAGS_enable_pir_in_executor"] = "0"
os.environ["FLAGS_use_mkldnn"] = "0"
# Avoid blocking PaddleOCR fallback startup on remote model hoster checks
os.environ.setdefault("PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK", "True")

logger = logging.getLogger(__name__)

DEFAULT_OCR_ENGINE = "auto"
DEFAULT_OLLAMA_API_URL = "http://localhost:11434/api/chat"
DEFAULT_OLLAMA_MODEL = "qwen3-vl:2b"
DEFAULT_OLLAMA_TIMEOUT = 60.0
OLLAMA_MAX_IMAGE_SIDE = 1024
VALID_ENGINES = {"auto", "ollama", "paddle"}

OCR_PROMPT = (
    "Transcribe all visible text, numbers, tolerances, leading decimal points (.), "
    "and engineering symbols (Ø, ±, +/-, °, ', \", /) from this cropped image.\n"
    "Output ONLY the exact transcribed text with original line breaks. No explanations or markdown."
)

REFINE_PROMPT_TEMPLATE = (
    "An OCR engine extracted this text from the cropped engineering drawing:\n"
    "{raw_text}\n\n"
    "Verify it against the image and output ONLY the corrected exact text. "
    "Fix OCR mistakes (missing leading '.', ∅ vs Ø, spacing, broken lines), "
    "preserve engineering symbols (Ø, ±, +/-, °, ', \", /) and line breaks, "
    "and output no explanations or markdown."
)

_paddle_lock = threading.Lock()
_ocr_instance = None
_text_recognizer_instance = None


def _ensure_paddlex_langchain_compat():
    """Shims legacy langchain.docstore / langchain.text_splitter imports required by PaddleX 3.x when langchain>=1.0 is installed."""
    try:
        import langchain  # noqa: F401
    except ImportError:
        return

    if "langchain.docstore.document" not in sys.modules:
        try:
            import langchain.docstore.document  # noqa: F401
        except ImportError:
            try:
                from langchain_core.documents import Document
            except ImportError:
                class Document:  # type: ignore[no-redef]
                    pass

            docstore_mod = types.ModuleType("langchain.docstore")
            doc_mod = types.ModuleType("langchain.docstore.document")
            doc_mod.Document = Document
            docstore_mod.document = doc_mod
            sys.modules["langchain.docstore"] = docstore_mod
            sys.modules["langchain.docstore.document"] = doc_mod

    if "langchain.text_splitter" not in sys.modules:
        try:
            import langchain.text_splitter  # noqa: F401
        except ImportError:
            splitter_mod = types.ModuleType("langchain.text_splitter")

            class RecursiveCharacterTextSplitter:
                pass

            splitter_mod.RecursiveCharacterTextSplitter = RecursiveCharacterTextSplitter
            sys.modules["langchain.text_splitter"] = splitter_mod


def _get_paddle_ocr():
    """Lazily initializes and caches PaddleOCR and TextRecognition instances."""
    global _ocr_instance, _text_recognizer_instance
    if _ocr_instance is None or _text_recognizer_instance is None:
        with _paddle_lock:
            if _ocr_instance is None or _text_recognizer_instance is None:
                _ensure_paddlex_langchain_compat()
                from paddleocr import PaddleOCR, TextRecognition

                _ocr_instance = PaddleOCR(
                    enable_mkldnn=False,
                    use_doc_orientation_classify=False,
                    use_doc_unwarping=False,
                    use_textline_orientation=False,
                )
                _text_recognizer_instance = TextRecognition(
                    model_name=_ocr_instance._params.get("text_recognition_model_name"),
                    enable_mkldnn=False,
                )
    return _ocr_instance, _text_recognizer_instance


def _strip_base64_prefix(base64_str: str) -> str:
    """Strips an optional data URI prefix and whitespace from a base64 image string."""
    if not base64_str or not base64_str.strip():
        raise ValueError("Empty base64 image string.")
    if "base64," in base64_str:
        return base64_str.split("base64,", 1)[1].strip()
    return base64_str.strip()


def _decode_base64_to_bgr(clean_b64: str) -> np.ndarray:
    img_bytes = base64.b64decode(clean_b64)
    np_arr = np.frombuffer(img_bytes, np.uint8)
    img = cv2.imdecode(np_arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("Failed to decode image from base64 string.")
    return img


def _extract_clean_gray(cv_img: np.ndarray) -> np.ndarray:
    """Converts BGR image to grayscale while neutralizing blue UI selection tints/borders if present."""
    if cv_img.ndim == 2:
        return cv_img
    b, _, r = cv2.split(cv_img)
    gray = cv2.cvtColor(cv_img, cv2.COLOR_BGR2GRAY)
    b_minus_r = b.astype(np.int16) - r.astype(np.int16)
    blue_tint = (b_minus_r > 25) & (r > 150)
    blue_border = (b_minus_r > 40) & (r < 120)
    gray[blue_tint | blue_border] = 255
    return gray


def _normalize_stacked_division(cv_img: np.ndarray) -> Optional[np.ndarray]:
    """
    Detects a stacked fraction or upper/lower limit bar (horizontal line with numerator ink above
    and denominator ink below, plus optional prefix/suffix like 'DIA').
    Rearranges it into a clean horizontal BGR image: [prefix] [top] / [bottom] [suffix]
    so both Vision-LLMs and PaddleOCR read numerator/denominator together instead of interleaving units.
    Returns None if no stacked division/limit bar is present.
    """
    gray = _extract_clean_gray(cv_img)
    h, w = gray.shape
    if h < 16 or w < 20:
        return None

    _, bin_inv = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    if np.count_nonzero(bin_inv) == 0:
        return None

    min_bar_w = max(18, int(w * 0.16))
    horiz_kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (min_bar_w, 1))
    horiz = cv2.morphologyEx(bin_inv, cv2.MORPH_OPEN, horiz_kernel)

    num_labels, _, stats, _ = cv2.connectedComponentsWithStats(horiz)
    best_bar = None
    best_score = -1.0

    for i in range(1, num_labels):
        bx, by, bw, bh, area = stats[i]
        if bh > max(6, int(h * 0.10)) or bw < bh * 3:
            continue
        if bw < min_bar_w or bw > int(w * 0.88):
            continue
        if by < int(h * 0.18) or (by + bh) > int(h * 0.82):
            continue
        if area < bw * bh * 0.55:
            continue

        # Extend left slightly for leading decimal dots (e.g. .510") without absorbing tall prefixes (e.g. '8' in 8 7/8).
        max_left_ext = max(8, int(bw * 0.22))
        x1 = max(0, bx - max_left_ext)
        band_y1 = max(0, by - 2)
        band_y2 = min(h, by + bh + 2)
        for col in range(bx - 1, x1 - 1, -1):
            col_has_bar_level_ink = np.any(bin_inv[band_y1:band_y2, col] > 0)
            col_spans_both = (
                np.any(bin_inv[0:max(1, by - 2), col] > 0)
                and np.any(bin_inv[min(h, by + bh + 2):h, col] > 0)
            )
            if col_has_bar_level_ink and col_spans_both:
                x1 = col + 1
                break

        x2 = min(w, bx + bw + max(6, int(bw * 0.15)))
        # Trim right extension before any tall suffix column that spans across the bar level.
        for col in range(bx + bw + 1, x2):
            col_has_bar_level_ink = np.any(bin_inv[band_y1:band_y2, col] > 0)
            col_spans_both = (
                np.any(bin_inv[0:max(1, by - 2), col] > 0)
                and np.any(bin_inv[min(h, by + bh + 2):h, col] > 0)
            )
            if col_has_bar_level_ink and col_spans_both:
                x2 = col
                break

        above = bin_inv[max(0, by - int(h * 0.55)):max(0, by - 1), x1:x2]
        below = bin_inv[min(h, by + bh + 1):min(h, by + bh + int(h * 0.55)), x1:x2]
        if above.size == 0 or below.size == 0:
            continue

        above_ink = np.count_nonzero(above)
        below_ink = np.count_nonzero(below)
        min_ink = max(15, int(bw * 0.4))
        if above_ink < min_ink or below_ink < min_ink:
            continue

        score = float(bw) + min(above_ink, below_ink) * 0.1
        if score > best_score:
            best_score = score
            best_bar = (bx, by, bw, bh, x1, x2)

    if best_bar is None:
        return None

    bx, by, bw, bh, x1, x2 = best_bar

    def crop_ink(region: Optional[np.ndarray]) -> Optional[np.ndarray]:
        if region is None or region.size == 0:
            return None
        ys, xs = np.where(region < 200)
        if len(xs) == 0 or len(ys) == 0:
            return None
        return region[ys.min():ys.max() + 1, xs.min():xs.max() + 1]

    top_crop = crop_ink(gray[0:max(1, by - 1), x1:x2])
    bot_crop = crop_ink(gray[min(h, by + bh + 1):h, x1:x2])
    if top_crop is None or bot_crop is None:
        return None

    left_crop = crop_ink(gray[:, 0:x1]) if x1 > 4 else None
    right_crop = crop_ink(gray[:, x2:w]) if (w - x2) > 4 else None

    ref_h = max(top_crop.shape[0], bot_crop.shape[0])
    scale = min(3.0, max(1.0, 64.0 / float(ref_h)))

    def upscale(crop: np.ndarray) -> np.ndarray:
        if abs(scale - 1.0) < 0.05:
            return crop
        new_w = max(1, int(round(crop.shape[1] * scale)))
        new_h = max(1, int(round(crop.shape[0] * scale)))
        return cv2.resize(crop, (new_w, new_h), interpolation=cv2.INTER_CUBIC)

    parts = []
    if left_crop is not None and left_crop.shape[0] >= 4 and left_crop.shape[1] >= 4:
        parts.append(upscale(left_crop))

    top_up = upscale(top_crop)
    bot_up = upscale(bot_crop)
    parts.append(top_up)

    target_h = max(top_up.shape[0], bot_up.shape[0])
    slash_w = max(24, int(target_h * 0.45))
    slash = np.full((target_h, slash_w), 255, dtype=np.uint8)
    cv2.line(
        slash,
        (int(slash_w * 0.78), int(target_h * 0.12)),
        (int(slash_w * 0.22), int(target_h * 0.88)),
        0,
        max(3, target_h // 16),
        cv2.LINE_AA,
    )
    parts.append(slash)
    parts.append(bot_up)

    if right_crop is not None and right_crop.shape[0] >= 4 and right_crop.shape[1] >= 4:
        parts.append(upscale(right_crop))

    gap = 20
    canvas_h = max(p.shape[0] for p in parts) + 48
    canvas_w = sum(p.shape[1] for p in parts) + gap * (len(parts) - 1) + 48
    canvas = np.full((canvas_h, canvas_w), 255, dtype=np.uint8)

    cur_x = 24
    for p in parts:
        ph, pw = p.shape
        y_off = (canvas_h - ph) // 2
        canvas[y_off:y_off + ph, cur_x:cur_x + pw] = p
        cur_x += pw + gap

    return cv2.cvtColor(canvas, cv2.COLOR_GRAY2BGR)


def _prepare_image_for_ocr(clean_b64: str) -> Tuple[np.ndarray, str]:
    """
    Decodes base64 image, normalizes stacked division/limit bars if present,
    and returns (cv_bgr_image, ollama_ready_base64) with oversized dimensions capped.
    """
    img = _decode_base64_to_bgr(clean_b64)
    normalized = _normalize_stacked_division(img)
    ocr_img = normalized if normalized is not None else img

    h, w = ocr_img.shape[:2]
    max_side = max(h, w)
    ollama_img = ocr_img
    if max_side > OLLAMA_MAX_IMAGE_SIDE:
        scale = OLLAMA_MAX_IMAGE_SIDE / float(max_side)
        new_w = max(1, int(round(w * scale)))
        new_h = max(1, int(round(h * scale)))
        ollama_img = cv2.resize(ocr_img, (new_w, new_h), interpolation=cv2.INTER_AREA)

    if normalized is None and max_side <= OLLAMA_MAX_IMAGE_SIDE:
        return ocr_img, clean_b64

    ok, buf = cv2.imencode(".png", ollama_img)
    ollama_b64 = base64.b64encode(buf.tobytes()).decode("ascii") if ok else clean_b64
    return ocr_img, ollama_b64


def _clean_llm_output(raw_text: str) -> str:
    """Strips surrounding whitespace, accidental thinking tags, and markdown fences."""
    text = (raw_text or "").strip()
    if not text:
        return ""

    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    # If a <think> block was cut off before </think>, drop the incomplete reasoning rather than returning it as OCR text.
    text = re.sub(r"<think>.*", "", text, flags=re.DOTALL)
    text = text.replace("</think>", "").strip()

    if "\n\n\n" in text:
        text = text.split("\n\n\n", 1)[0].strip()

    if text.startswith("```") and text.endswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2:
            lines = lines[1:-1]
        text = "\n".join(lines).strip()

    return text


def group_and_sort_ocr_results(ocr_boxes_and_texts):
    """
    Groups bounding boxes into lines based on vertical overlap/proximity,
    sorts lines top-to-bottom, and sorts words within lines left-to-right.
    Returns the formatted multi-line string.
    """
    items = []
    for item in ocr_boxes_and_texts:
        if not item or len(item) < 2:
            continue
        box = item[0]
        text_info = item[1]

        # Handle format: [box, (text, conf)] or [box, [text, conf]]
        text = ""
        if isinstance(text_info, (list, tuple)) and len(text_info) > 0:
            text = str(text_info[0]).strip()
        elif isinstance(text_info, str):
            text = text_info.strip()

        if not text:
            continue

        xs = [pt[0] for pt in box]
        ys = [pt[1] for pt in box]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        center_y = sum(ys) / len(ys)
        center_x = sum(xs) / len(xs)
        height = max(max_y - min_y, 1.0)

        items.append({
            "text": text,
            "min_x": min_x,
            "max_x": max_x,
            "min_y": min_y,
            "max_y": max_y,
            "center_y": center_y,
            "center_x": center_x,
            "height": height,
        })

    if not items:
        return ""

    # Sort primarily by vertical center
    items.sort(key=lambda x: x["center_y"])

    # Group items into lines
    lines = []
    current_line = [items[0]]

    for item in items[1:]:
        avg_h = sum(it["height"] for it in current_line) / len(current_line)
        avg_cy = sum(it["center_y"] for it in current_line) / len(current_line)

        # If vertical distance is within 50% of the line height, consider it the same line
        if abs(item["center_y"] - avg_cy) < (avg_h * 0.5):
            current_line.append(item)
        else:
            # Sort current line horizontally (left to right)
            current_line.sort(key=lambda it: it["min_x"])
            lines.append(" ".join(it["text"] for it in current_line))
            current_line = [item]

    if current_line:
        current_line.sort(key=lambda it: it["min_x"])
        lines.append(" ".join(it["text"] for it in current_line))

    return "\n".join(lines).strip()


def _post_ollama_chat(api_url: str, payload: dict, timeout: float) -> dict:
    response = requests.post(api_url, json=payload, timeout=timeout)
    response.raise_for_status()
    return response.json()


def _is_paddle_refine_enabled() -> bool:
    return os.getenv("PADDLE_LLM_REFINE", "true").strip().lower() not in {"0", "false", "no", "off"}


def _call_ollama_vision(prompt: str, ollama_b64: str) -> Tuple[str, str]:
    """Sends a prompt + prepared base64 image to Ollama Vision API and returns (cleaned_text, model)."""
    api_url = os.getenv("OLLAMA_API_URL", DEFAULT_OLLAMA_API_URL)
    model = os.getenv("OLLAMA_MODEL", DEFAULT_OLLAMA_MODEL)
    timeout = float(os.getenv("OLLAMA_TIMEOUT", str(DEFAULT_OLLAMA_TIMEOUT)))

    # Keep num_ctx=2048 so Qwen3-VL's vision encoder (mtmd) stays on the 4 GB RTX 3050 GPU instead of spilling to CPU.
    base_options = {
        "temperature": 0.2,
        "repeat_penalty": 1.15,
        "num_ctx": 2048,
    }

    # Try empty-think prefill first for fast (~1.5-2.5s) direct OCR output without long reasoning chains.
    messages = [
        {
            "role": "user",
            "content": prompt,
            "images": [ollama_b64],
        }
    ]
    if "qwen3" in model.lower():
        messages.append({"role": "assistant", "content": "<think>\n\n</think>\n\n"})

    payload = {
        "model": model,
        "stream": False,
        "keep_alive": "10m",
        "options": {**base_options, "num_predict": 160, "stop": ["</think>\n\n</think>", "\n\n\n"]},
        "messages": messages,
    }

    data = _post_ollama_chat(api_url, payload, timeout)
    cleaned = _clean_llm_output(data.get("message", {}).get("content", ""))

    # If the prefill path only emitted </think> tags or truncated reasoning, retry once with think=False (reusing cached image).
    if not cleaned and "qwen3" in model.lower():
        retry_payload = {
            "model": model,
            "stream": False,
            "keep_alive": "10m",
            "think": False,
            "options": {**base_options, "num_predict": 640},
            "messages": [
                {
                    "role": "user",
                    "content": prompt,
                    "images": [ollama_b64],
                }
            ],
        }
        retry_data = _post_ollama_chat(api_url, retry_payload, timeout)
        cleaned = _clean_llm_output(retry_data.get("message", {}).get("content", ""))

    return cleaned, model


def _extract_with_ollama(ollama_b64: str) -> Tuple[str, str]:
    """Runs direct Vision-LLM OCR via Ollama and returns (text, model)."""
    return _call_ollama_vision(OCR_PROMPT, ollama_b64)


def _refine_with_ollama(ollama_b64: str, raw_text: str) -> Optional[Tuple[str, str]]:
    """Refines PaddleOCR text against the cropped image using Ollama; returns None if unavailable or empty."""
    if not raw_text or not raw_text.strip():
        return None
    try:
        refined, model = _call_ollama_vision(
            REFINE_PROMPT_TEMPLATE.format(raw_text=raw_text.strip()),
            ollama_b64,
        )
        if refined:
            return refined, model
    except (requests.RequestException, ValueError) as exc:
        logger.warning("PaddleOCR LLM refinement skipped (%s). Keeping raw PaddleOCR text.", exc)
    return None


def _extract_with_paddle(img: np.ndarray) -> str:
    """Runs PaddleOCR detection + recognition on a decoded BGR image."""
    ocr, text_recognizer = _get_paddle_ocr()

    # 1. Primary Strategy: Use detection + recognition via PaddleOCR 3.x predict()
    results = ocr.predict(img)

    extracted_text = ""
    if results:
        res = results[0]
        polys = res.get("rec_polys")
        texts = res.get("rec_texts")
        scores = res.get("rec_scores")
        if polys is not None and texts is not None and len(texts) > 0:
            if scores is None:
                scores = [1.0] * len(texts)
            boxes_and_texts = [
                [poly, (txt, score)]
                for poly, txt, score in zip(polys, texts, scores)
            ]
            extracted_text = group_and_sort_ocr_results(boxes_and_texts)

    # 2. Fallback Strategy: If detection found nothing (e.g. extremely tight single-line crop),
    # run the text recognizer directly (equivalent to det=False).
    if not extracted_text:
        rec_results = text_recognizer.predict(img)
        if rec_results:
            rec_text = rec_results[0].get("rec_text", "")
            if isinstance(rec_text, (list, tuple)) and rec_text:
                rec_text = rec_text[0]
            extracted_text = str(rec_text).strip()

    return extracted_text.strip()


def extract_text_with_engine(base64_str: str, engine: Optional[str] = None) -> Tuple[str, str]:
    """
    Extracts text from a base64 image using the selected OCR engine ('auto', 'ollama', or 'paddle').
    Returns a tuple of (extracted_text, used_engine).
    """
    selected_engine = (engine or os.getenv("OCR_ENGINE", DEFAULT_OCR_ENGINE)).strip().lower()
    if selected_engine not in VALID_ENGINES:
        raise ValueError(
            f"Unsupported OCR engine '{selected_engine}'. Expected one of: {sorted(VALID_ENGINES)}"
        )

    clean_b64 = _strip_base64_prefix(base64_str)
    ocr_img, ollama_b64 = _prepare_image_for_ocr(clean_b64)

    if selected_engine in ("auto", "ollama"):
        ollama_unreachable = False
        try:
            text, model_name = _extract_with_ollama(ollama_b64)
            if text:
                return text, model_name
            reason = f"Ollama model '{model_name}' returned empty text."
        except (requests.RequestException, ValueError) as exc:
            ollama_unreachable = True
            reason = f"Ollama request failed: {exc}"

        if selected_engine == "ollama":
            raise RuntimeError(reason)

        logger.warning("%s Falling back to PaddleOCR.", reason)
        paddle_text = _extract_with_paddle(ocr_img)
        if not ollama_unreachable and _is_paddle_refine_enabled():
            refined = _refine_with_ollama(ollama_b64, paddle_text)
            if refined:
                return refined[0], f"paddleocr + {refined[1]}"
        return paddle_text, "paddleocr"

    paddle_text = _extract_with_paddle(ocr_img)
    if _is_paddle_refine_enabled():
        refined = _refine_with_ollama(ollama_b64, paddle_text)
        if refined:
            return refined[0], f"paddleocr + {refined[1]}"
    return paddle_text, "paddleocr"


def extract_text_from_base64(base64_str: str, engine: Optional[str] = None) -> str:
    """
    Decodes a base64 image string, processes it with the configured OCR engine
    (Ollama Vision-LLM with automatic PaddleOCR fallback), and returns the extracted text.
    """
    try:
        text, _ = extract_text_with_engine(base64_str, engine=engine)
        return text
    except Exception as e:
        print(f"OCR Error: {str(e)}")
        raise e
