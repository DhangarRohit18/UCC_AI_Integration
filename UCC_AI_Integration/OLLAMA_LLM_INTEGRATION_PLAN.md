# Local Vision-LLM (`qwen3-vl:2b`) Integration Plan

This plan outlines the exact steps to upgrade dimension extraction in the **Integrated Project** from PaddleOCR-only to a **local Vision-LLM (`qwen3-vl:2b` via Ollama)** with **automatic PaddleOCR fallback**, tailored for your hardware (**Intel i5-13420H · 16 GB RAM · NVIDIA RTX 3050 4 GB VRAM**).

---

## Architecture Overview

```mermaid
flowchart LR
    A["pdf_viewer.html / pdf_viewer.js<br/>Snip & crop PDF (3x PNG base64)"] -->|"POST /extract-dimension"| B["backend/main.py<br/>FastAPI endpoint"]
    B --> C["backend/ocr_service.py<br/>extract_text_from_base64()"]
    C -->|"mode: ollama / auto"| D["Ollama Local API<br/>http://localhost:11434/api/chat<br/>Model: qwen3-vl:2b"]
    D -->|"Success"| F["Return extracted text<br/>(preserved symbols, multi-line)"]
    D -->|"Unavailable / Timeout / Error"| E["Fallback: PaddleOCR 3.x<br/>predict() + TextRecognition"]
    E --> F
    F --> G["User selects/edits unit<br/>(in / mm / ft / cm / m)"]
    G --> H["backend/excel_mapping.py<br/>Converted to Inches & mm in Excel"]
```

### Why This Design Fits Your Setup
- **100% Free & Unlimited:** Ollama runs locally at `http://localhost:11434` with no API keys, rate limits, or external data sharing.
- **Fits 4 GB VRAM:** `qwen3-vl:2b` (~1.5–2.0 GB weights) fits inside your RTX 3050 4 GB VRAM alongside context/image tokens without heavy CPU/RAM spillover.
- **Zero Breaking Changes:** [pdf_viewer.js](frontend/pdf_viewer.js) already sends `{ image_base64 }` to `POST /extract-dimension` in [main.py](backend/main.py) and reads `data.extracted_text`, so the integration happens cleanly inside [ocr_service.py](backend/ocr_service.py).

---

## Phase 1: Install & Test Ollama + `qwen3-vl:2b`

### Step 1.1 — Install Ollama
1. Download and install Ollama for Windows from [ollama.com](https://ollama.com).
2. Verify installation in PowerShell:
   ```powershell
   ollama --version
   ```

### Step 1.2 — Pull the Vision Model
Pull `qwen3-vl:2b` (recommended for 4 GB VRAM):
```powershell
ollama pull qwen3-vl:2b
```
*(Optional later comparison: `ollama pull qwen3-vl:4b`, though 4B is tight on 4 GB VRAM and may spill into system RAM.)*

### Step 1.3 — Verify Ollama API is Running
1. Confirm the local server responds:
   ```powershell
   Invoke-RestMethod http://localhost:11434/api/tags
   ```
2. Quick CLI smoke test with any cropped dimension image:
   ```powershell
   ollama run qwen3-vl:2b "Extract only the dimension text from this image: C:\path\to\sample_snip.png"
   ```
3. Check GPU usage while running (`nvidia-smi` in another terminal) to confirm `qwen3-vl:2b` is loaded onto the RTX 3050.

---

## Phase 2: Backend Dependencies & Configuration

### Step 2.1 — Add HTTP Client Dependency
Add `requests` to [backend/requirements.txt](backend/requirements.txt):
```text
fastapi
uvicorn
openpyxl
pydantic
paddlepaddle
paddleocr
opencv-python-headless
python-multipart
requests
```
Install into your Python 3.10 virtual environment:
```powershell
cd f:\adi\UCC_project\Excel-Module\Integrated_Project\backend
.\.venv\Scripts\python.exe -m pip install requests
```

### Step 2.2 — Environment Configuration (Optional Overrides)
Use environment variables with sensible defaults so you can switch models or engines without editing code:
- `OCR_ENGINE`: `auto` (default: try Ollama first, fallback to PaddleOCR), `ollama`, or `paddle`
- `OLLAMA_API_URL`: `http://localhost:11434/api/chat`
- `OLLAMA_MODEL`: `qwen3-vl:2b`
- `OLLAMA_TIMEOUT`: `30` (seconds)

---

## Phase 3: Update `backend/ocr_service.py`

### Step 3.1 — Prompt Engineering for Engineering Drawings
Keep the prompt strict so the LLM returns **only** the extracted text (no explanations, no markdown code blocks, no guesses) and preserves symbols needed by [backend/excel_mapping.py](backend/excel_mapping.py):

```text
You are an exact OCR engine for mechanical and engineering drawings.
Transcribe all text, numbers, tolerances, and symbols visible in this cropped image.
Rules:
- Output ONLY the exact transcribed text, nothing else (no explanations, no quotes, no markdown).
- Preserve engineering symbols accurately: Ø, ±, +/-, °, ', ", fractions (e.g. 1/2, 8 7/8), and feet-inches (e.g. 5'-6").
- Preserve multi-line layout using line breaks.
- If no text is readable, output an empty string.
```

### Step 3.2 — Lazy-Load PaddleOCR for Faster Startup
Currently [backend/ocr_service.py](backend/ocr_service.py) initializes `PaddleOCR(...)` and `TextRecognition(...)` at module import time.
- Moving PaddleOCR initialization into a lazy helper (`_get_paddle_ocr()`) means:
  - When `OCR_ENGINE=auto` or `ollama` is active and Ollama succeeds, PaddleOCR models don't consume RAM/VRAM unnecessarily.
  - If Ollama is stopped or times out, `_get_paddle_ocr()` initializes once and handles the fallback seamlessly.

### Step 3.3 — Exact Implementation Structure for `backend/ocr_service.py`
1. **Clean Base64 Input:**
   - Strip `"data:image/png;base64,"` prefix once so `clean_b64` can be passed directly to Ollama's `images: [clean_b64]` field or decoded for OpenCV/PaddleOCR.
2. **Ollama Vision Request (`_extract_with_ollama`):**
   - `POST` to `OLLAMA_API_URL` (`/api/chat`) with:
     ```json
     {
       "model": "qwen3-vl:2b",
       "stream": false,
       "options": {
         "temperature": 0,
         "num_ctx": 2048
       },
       "messages": [
         {
           "role": "user",
           "content": "<strict OCR prompt>",
           "images": ["<clean_b64>"]
         }
       ]
     }
     ```
   - Keeping `temperature: 0` ensures deterministic transcription.
   - Keeping `num_ctx: 2048` minimizes KV-cache VRAM so `qwen3-vl:2b` stays completely inside your 4 GB RTX 3050 VRAM.
   - Post-process response: `.strip()`, and strip accidental markdown fences (` ``` `) if the model ever wraps output.
3. **Fallback & Routing (`extract_text_from_base64`):**
   - Accept optional `engine: str = None` parameter (defaults to `os.getenv("OCR_ENGINE", "auto")`).
   - If `engine in ("auto", "ollama")`:
     - Try `_extract_with_ollama(clean_b64)`.
     - If non-empty result is returned, return it (along with engine metadata if desired).
     - On `requests.RequestException` or empty result:
       - If `engine == "ollama"`, raise an informative error.
       - If `engine == "auto"`, log a warning and fall back to `_extract_with_paddle(clean_b64)`.
   - If `engine == "paddle"`: run `_extract_with_paddle(clean_b64)` directly.

---

## Phase 4: Optional Frontend & API Enhancements

### Step 4.1 — Update `backend/main.py` (Backward-Compatible)
In [backend/main.py](backend/main.py):
1. Extend `OcrRequest`:
   ```python
   class OcrRequest(BaseModel):
       image_base64: str
       engine: Optional[str] = None  # "auto", "ollama", or "paddle"
   ```
2. Return both text and which engine produced it:
   ```python
   return {"extracted_text": text, "engine": used_engine}
   ```
   *(Existing frontend code reads `data.extracted_text`, so this remains 100% backward-compatible.)*

### Step 4.2 — Optional Engine Selector in `pdf_viewer.html` & `pdf_viewer.js`
If you want to toggle between **Qwen3-VL** and **PaddleOCR** in the sidebar:
1. In [frontend/pdf_viewer.html](frontend/pdf_viewer.html), add a small dropdown in the sidebar or `#resultBox`:
   - `auto` → `Auto (Qwen3-VL + Fallback)`
   - `ollama` → `Qwen3-VL 2B (Local LLM)`
   - `paddle` → `PaddleOCR`
2. In [frontend/pdf_viewer.js](frontend/pdf_viewer.js), pass `engine` in the `POST /extract-dimension` JSON body and optionally display a small badge (`Extracted via qwen3-vl:2b` or `Extracted via PaddleOCR`) above `#extractedText`.

### Step 4.3 — Check Image Scaling in `pdf_viewer.js`
In [frontend/pdf_viewer.js](frontend/pdf_viewer.js) (lines ~785–797), snips are currently upscaled `3x` before sending to the backend.
- **Test both `3x` and `2x`** once `qwen3-vl:2b` is wired up: very large upscaled crops use more vision tokens (more VRAM + slower latency), while small text benefits from crisp scaling. Keep `3x` initially and reduce to `2x` (or cap max width/height on the backend) only if large multi-line snips feel slow.

---

## Phase 5: Running & Verification Checklist

### Step 5.1 — Start Order
1. **Ensure Ollama is running** (Ollama desktop app runs in background, or run `ollama serve` in a terminal).
2. **Start Backend** (Terminal 1):
   ```powershell
   cd f:\adi\UCC_project\Excel-Module\Integrated_Project\backend
   .\.venv\Scripts\python.exe main.py
   ```
3. **Start Frontend** (Terminal 2):
   ```powershell
   cd f:\adi\UCC_project\Excel-Module\Integrated_Project\frontend
   python -m http.server 5500
   ```
4. Open `http://localhost:5500/pdf_viewer.html`.

### Step 5.2 — Test Cases to Verify
1. **Simple numeric + tolerance:** Snip `2.500 +/- 0.005` → verify exact text, latency (~1–3s after first warm-up call), and Excel cols `C`–`F`.
2. **Engineering symbols:** Snip `Ø 11.5 ± 0.1`, `45°`, `2X M8` → verify `Ø` and `±` are preserved without distortion.
3. **Multi-line callout:** Snip a 2–3 line note/dimension block → verify line breaks are preserved.
4. **Mixed units (Feet in Inches drawing):** Snip `5'-6"` or `2.5'` → select `Feet (ft)` in the **Dimension Unit** dropdown → save → verify Excel converts to `66` in / `1676.40` mm (or `30` in / `762.00` mm).
5. **Fallback verification:** Stop Ollama temporarily (`Quit Ollama`), snip a dimension with `OCR_ENGINE=auto` → confirm backend falls back cleanly to PaddleOCR without breaking the UI.
