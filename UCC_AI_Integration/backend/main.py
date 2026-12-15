import os
import json
import uuid
from typing import List, Dict, Any, Optional
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from excel_mapping import generate_excel_report

app = FastAPI(title="Final Inspection Report Generator & Multi-line OCR")

# Allow CORS for frontend interaction
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Setup directories
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
APP_ROOT = os.path.abspath(os.path.join(BASE_DIR, ".."))
PARENT_ROOT = os.path.abspath(os.path.join(BASE_DIR, "..", ".."))
TEMPLATE_FILENAME = "QA 03Final Inspection Report.xlsx"
TEMPLATE_CANDIDATES = [
    os.path.join(APP_ROOT, TEMPLATE_FILENAME),
    os.path.join(APP_ROOT, "templates", TEMPLATE_FILENAME),
    os.path.join(BASE_DIR, TEMPLATE_FILENAME),
    os.path.join(PARENT_ROOT, "templates", TEMPLATE_FILENAME),
]
TEMPLATE_PATH = next((p for p in TEMPLATE_CANDIDATES if os.path.exists(p)), TEMPLATE_CANDIDATES[0])
GENERATED_DIR = os.path.join(APP_ROOT, "generated_reports")
MOCK_DATA_PATH = os.path.join(BASE_DIR, "mock_data.json")

# Ensure output directory exists
os.makedirs(GENERATED_DIR, exist_ok=True)

class ReportRequest(BaseModel):
    report_no: str
    date: str
    project_no: str
    qty_id_no: str
    description: str
    item_type: str
    dgr_no: str
    ucc_drg_no: str
    form_no: str
    rev: str
    sheet: str
    dimension_unit: Optional[str] = "inches"
    inspection_data: Optional[List[Dict[str, Any]]] = None

class OcrRequest(BaseModel):
    image_base64: str
    engine: Optional[str] = None  # "auto", "ollama", or "paddle"

@app.get("/specifications")
async def get_specifications():
    spec_path = os.path.abspath(os.path.join(APP_ROOT, "specification.txt"))
    if not os.path.exists(spec_path):
        spec_path = os.path.abspath(os.path.join(PARENT_ROOT, "specification.txt"))
    
    if os.path.exists(spec_path):
        try:
            with open(spec_path, "r", encoding="utf-8") as f:
                content = f.read().strip()
                # Parse if format is (["..."]) or ["..."]
                content = content.lstrip("(").rstrip(")")
                specs = json.loads(content)
                return {"specifications": specs}
        except Exception as e:
            print(f"Error parsing specification.txt: {e}")
            
    # Default fallback list
    return {"specifications": [
        "Boss thickness", "Center Distance", "Cut Section", "Depth", 
        "Dimension", "Diameter", "Drill Depth", "Flatness of Ø 11 top Plane", 
        "Radius", "Surface Roughness of top plane of boss Ø 11", 
        "Tapp Depth", "Tapping", "Notes"
    ]}

@app.post("/extract-dimension")
async def extract_dimension(request: OcrRequest):
    try:
        from ocr_service import extract_text_with_engine
        text, used_engine = extract_text_with_engine(request.image_base64, engine=request.engine)
        return {"extracted_text": text, "engine": used_engine}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        import traceback
        error_msg = f"OCR failed: {str(e)} | Traceback: {traceback.format_exc()}"
        print(error_msg)
        raise HTTPException(status_code=500, detail=error_msg)

@app.post("/generate-report")
async def create_report(request: ReportRequest):
    # Load mock data
    if not os.path.exists(MOCK_DATA_PATH):
        raise HTTPException(status_code=500, detail="Mock data file not found.")
    
    with open(MOCK_DATA_PATH, "r") as f:
        mock_data = json.load(f)

    # Validate template exists
    if not os.path.exists(TEMPLATE_PATH):
        raise HTTPException(status_code=500, detail="Excel template not found.")

    # Prepare output filename
    output_filename = f"Generated_Report_{uuid.uuid4().hex[:8]}.xlsx"
    output_path = os.path.join(GENERATED_DIR, output_filename)

    try:
        # Convert Pydantic model to dict
        form_data = request.dict()
        custom_inspection = request.inspection_data
        
        # Generate the report with custom inspection items or fallback to mock
        generate_excel_report(
            form_data, 
            mock_data, 
            TEMPLATE_PATH, 
            output_path, 
            custom_inspection_data=custom_inspection
        )
        
        # Return the generated file as a downloadable response
        return FileResponse(
            path=output_path, 
            filename="Generated_Final_Inspection_Report.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to generate report: {str(e)}")

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
