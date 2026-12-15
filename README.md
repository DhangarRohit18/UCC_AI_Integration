# UCC AI Integration

This repository contains the UCC AI Integration backend and frontend for OCR-assisted
inspection report generation.

## Download

Clone the repository with Git:

```powershell
git clone https://github.com/DhangarRohit18/UCC_AI_Integration.git
cd UCC_AI_Integration
```

## Install dependencies

Use Python 3.10 or 3.11. From the repository root:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r .\UCC_AI_Integration\backend\requirements.txt
```

If PowerShell blocks activation, allow scripts for the current session:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

## Run the application

Start the backend from the repository root:

```powershell
python .\UCC_AI_Integration\backend\main.py
```

The API runs at `http://localhost:8000`.

In a second terminal, serve the frontend from the repository root:

```powershell
python -m http.server 5500 --directory .\UCC_AI_Integration\frontend
```

Open `http://localhost:5500/pdf_viewer.html` in a browser.

## Project layout

- `UCC_AI_Integration/backend/` - FastAPI backend, OCR service, and Excel report generator
- `UCC_AI_Integration/frontend/` - Browser interface
- `UCC_AI_Integration/QA 03Final Inspection Report.xlsx` - Excel template
- `UCC_AI_Integration/specification.txt` - Inspection specifications
- `UCC_AI_Integration/generated_reports/` - Generated report output

## Notes

- Keep the backend running while using the frontend.
- The OCR dependencies can be large and may take several minutes to install.
