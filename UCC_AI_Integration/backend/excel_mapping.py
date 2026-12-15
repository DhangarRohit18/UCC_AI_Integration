import os
import re
import shutil
import openpyxl
from copy import copy

UNIT_TO_INCHES = {
    "inches": 1.0,
    "mm": 1.0 / 25.4,
    "feet": 12.0,
    "cm": 1.0 / 2.54,
    "m": 1000.0 / 25.4,
}


def normalize_unit(unit_str: str) -> str:
    u = (unit_str or "inches").strip().lower()
    if "mm" in u or "millimeter" in u:
        return "mm"
    if "cm" in u or "centimeter" in u:
        return "cm"
    if "feet" in u or "foot" in u or re.search(r'\bft\b', u):
        return "feet"
    if u == "m" or "meter" in u:
        return "m"
    return "inches"


def _parse_number_or_fraction(text: str):
    """Parses a mixed fraction ('8 7/8'), simple fraction ('3/4'), or decimal float."""
    if not text:
        return None
    s = text.strip()
    mixed = re.search(r'([-+]?\d+)\s+(\d+)\s*/\s*(\d+)', s)
    if mixed:
        try:
            whole = float(mixed.group(1))
            frac = float(mixed.group(2)) / float(mixed.group(3))
            return whole - frac if whole < 0 else whole + frac
        except (ValueError, ZeroDivisionError):
            return None

    simple = re.search(r'([-+]?\d+)\s*/\s*(\d+)', s)
    if simple:
        try:
            return float(simple.group(1)) / float(simple.group(2))
        except (ValueError, ZeroDivisionError):
            return None

    num_m = re.search(r'[-+]?\d*\.?\d+', s)
    if num_m:
        try:
            return float(num_m.group(0))
        except ValueError:
            return None
    return None


def _parse_compound_feet_inches(nom_str: str):
    """
    Parses compound feet-and-inches strings like "5'-6\"", "5' 6\"", "5'-6 1/2\"", "5 ft 6 in".
    Returns total value in inches, or None if not compound feet-inches.
    """
    if not nom_str:
        return None
    ft_in = re.search(
        r"([-+]?\d+(?:\.\d+)?)\s*(?:'|ft|feet)\s*[-]?\s*(\d+(?:\s+\d+\s*/\s*\d+|\s*/\s*\d+|\.\d+)?)\s*(?:\"|in|inch|inches)?",
        nom_str,
        re.IGNORECASE,
    )
    if not ft_in:
        return None
    try:
        feet_val = float(ft_in.group(1))
    except ValueError:
        return None
    inch_val = _parse_number_or_fraction(ft_in.group(2))
    if inch_val is None:
        return None
    return feet_val * 12.0 + (-inch_val if feet_val < 0 else inch_val)


def _format_inches(val: float) -> str:
    return f"{val:.4f}".rstrip('0').rstrip('.') or "0"


def _format_mm(val: float) -> str:
    return f"{val:.2f}"


def _detect_unit_suffix(text: str, default_unit: str) -> str:
    if not text:
        return default_unit
    t = text.lower()
    if "mm" in t:
        return "mm"
    if "cm" in t:
        return "cm"
    if "'" in t or re.search(r'\b(ft|feet|foot)\b', t):
        return "feet"
    if '"' in t or re.search(r'\b(in|inch|inches)\b', t):
        return "inches"
    if re.search(r'\bm\b', t):
        return "m"
    return default_unit


def parse_dimension_and_tolerance(dim_str: str):
    """
    Parses a string like '2.500 +/- 0.005', '63.50 ± 0.13', or '8.250'
    Returns: (nominal_float, nominal_str, tolerance_float, tolerance_str)
    """
    if not dim_str:
        return None, "", None, ""
    
    s = dim_str.strip()
    tol_str = ""
    tol_float = None
    nom_str = s

    # Check for tolerance pattern
    match = re.search(
        r'(\+\/-\s*[\d\.\/]+\s*(?:"|\'|ft|in|mm|cm|m)?|±\s*[\d\.\/]+\s*(?:"|\'|ft|in|mm|cm|m)?|\+\s*[\d\.\/]+\s*\/\s*-\s*[\d\.\/]+\s*(?:"|\'|ft|in|mm|cm|m)?|MAX|MIN)',
        s,
        re.IGNORECASE,
    )
    if match:
        tol_str = match.group(0).strip()
        nom_str = (s[:match.start()] + " " + s[match.end():]).strip()
        tol_float = _parse_number_or_fraction(tol_str)

    # Clean nominal string
    cleaned_nom = re.sub(r'[Ø"\'a-zA-Z:]', '', nom_str).strip()
    nom_float = _parse_number_or_fraction(cleaned_nom)

    return nom_float, nom_str, tol_float, tol_str


def _convert_tolerance_str(tol_str: str, tol_unit: str):
    """Returns (tol_inch_str, tol_mm_str) for a parsed tolerance string."""
    if not tol_str:
        return "", ""

    # Bilateral asymmetric tolerance e.g. +0.02 / -0.01
    asym = re.match(r'^\+\s*([\d\s./]+)\s*/\s*-\s*([\d\s./]+)', tol_str)
    factor_to_in = UNIT_TO_INCHES[tol_unit]
    if asym:
        plus_val = _parse_number_or_fraction(asym.group(1))
        minus_val = _parse_number_or_fraction(asym.group(2))
        if plus_val is not None and minus_val is not None:
            p_in = plus_val * factor_to_in
            m_in = minus_val * factor_to_in
            tol_in = tol_str if tol_unit == "inches" else f"+{_format_inches(p_in)} / -{_format_inches(m_in)}"
            tol_mm = tol_str if tol_unit == "mm" else f"+{_format_mm(p_in * 25.4)} / -{_format_mm(m_in * 25.4)}"
            return tol_in, tol_mm

    tol_val = _parse_number_or_fraction(tol_str)
    if tol_val is None:
        return tol_str, tol_str

    tol_in_val = tol_val * factor_to_in
    tol_in_str = tol_str if tol_unit == "inches" else f"+/- {_format_inches(tol_in_val)}"
    tol_mm_str = tol_str if tol_unit == "mm" else f"+/- {_format_mm(tol_in_val * 25.4)}"
    return tol_in_str, tol_mm_str


def convert_dimension_data(item_data, unit_type="inches"):
    """
    Converts and formats a single dimension item ensuring both inches and mm are populated.
    Supports inches, mm, feet (including compound 5'-6\" notation), cm, and m.
    """
    raw_dim = item_data.get("dimension") or item_data.get("rawText") or ""
    req_dim = item_data.get("requiredDimension", {})
    
    # If requiredDimension is already fully formed
    inches_val = req_dim.get("inches", "")
    tol_inch = req_dim.get("tolerance", "")
    mm_val = req_dim.get("mm", "")
    tol_mm = req_dim.get("toleranceMm", "")
    
    item_unit = normalize_unit(item_data.get("unit", unit_type))

    # If inches or mm are missing, perform conversion
    if not inches_val and not mm_val and raw_dim:
        nom_float, nom_str, _, tol_str = parse_dimension_and_tolerance(raw_dim)
        compound_in = _parse_compound_feet_inches(nom_str)

        if compound_in is not None:
            nom_in = compound_in
        elif nom_float is not None:
            nom_in = nom_float * UNIT_TO_INCHES[item_unit]
        else:
            nom_in = None

        tol_unit = _detect_unit_suffix(tol_str, item_unit)
        tol_inch, tol_mm = _convert_tolerance_str(tol_str, tol_unit)

        if item_unit == "mm" and compound_in is None:
            mm_val = nom_str if nom_str else (_format_mm(nom_float) if nom_float is not None else "")
            if nom_in is not None:
                inches_val = _format_inches(nom_in)
        elif item_unit == "inches" and compound_in is None:
            inches_val = nom_str if nom_str else (_format_inches(nom_in) if nom_in is not None else "")
            if nom_in is not None:
                mm_val = _format_mm(nom_in * 25.4)
        else:
            # feet, cm, m, or compound feet-inches (e.g. 5'-6")
            if nom_in is not None:
                inches_val = _format_inches(nom_in)
                mm_val = _format_mm(nom_in * 25.4)
            else:
                inches_val = nom_str
                mm_val = nom_str
                
    elif inches_val and not mm_val:
        nom_float, _, tol_float, _ = parse_dimension_and_tolerance(inches_val)
        if nom_float is not None:
            mm_val = _format_mm(nom_float * 25.4)
        if tol_float is not None:
            tol_mm = f"+/- {_format_mm(tol_float * 25.4)}"
        elif tol_inch:
            tol_mm = tol_inch
            
    elif mm_val and not inches_val:
        nom_float, _, tol_float, _ = parse_dimension_and_tolerance(mm_val)
        if nom_float is not None:
            inches_val = _format_inches(nom_float / 25.4)
        if tol_float is not None:
            tol_inch = f"+/- {_format_inches(tol_float / 25.4)}"
        elif tol_mm:
            tol_inch = tol_mm

    return {
        "inches": str(inches_val),
        "tolerance": str(tol_inch),
        "mm": str(mm_val),
        "toleranceMm": str(tol_mm)
    }

def generate_excel_report(form_data, mock_data, template_path, output_path, custom_inspection_data=None):
    """
    Generates an Excel report using the provided template, form data, and custom or mock JSON inspection data.
    """
    # Create a copy of the template
    shutil.copy2(template_path, output_path)

    wb = openpyxl.load_workbook(output_path)
    ws = wb.active

    # 1. Map Form Data (Headers)
    ws['B10'] = form_data.get('report_no', '')
    ws['J10'] = form_data.get('date', '')
    ws['B12'] = form_data.get('project_no', '')
    ws['J12'] = form_data.get('qty_id_no', '')
    ws['B14'] = form_data.get('description', '')
    
    # Overwrite TYPE OF ITEM text to only show the selected value
    ws['I14'] = "TYPE OF ITEM : "
    ws['J14'] = f"{form_data.get('item_type', '')}"
    ws['I15'] = "" 
    ws['J15'] = ""
    
    ws['B17'] = form_data.get('dgr_no', '')
    ws['B19'] = form_data.get('ucc_drg_no', '')
    ws['K4'] = form_data.get('form_no', '')
    ws['K5'] = form_data.get('rev', '')
    ws['K6'] = form_data.get('sheet', '')

    # 2. Map Inspection Data (Table)
    if custom_inspection_data and len(custom_inspection_data) > 0:
        items = custom_inspection_data
    else:
        items = mock_data.get('inspectionData', [])

    start_row = 25
    default_unit = form_data.get('dimension_unit', 'inches')
    
    for idx, item in enumerate(items):
        current_row = start_row + (idx * 2)
        
        ws[f'A{current_row}'] = item.get('srNo', idx + 1)
        ws[f'B{current_row}'] = item.get('characteristicCheckPoint', '')
        
        # Convert dimensions and tolerances
        req_dim = convert_dimension_data(item, default_unit)
        
        ws[f'C{current_row}'] = req_dim.get('inches', '')
        ws[f'D{current_row}'] = req_dim.get('tolerance', '')
        ws[f'E{current_row}'] = req_dim.get('mm', '')
        ws[f'F{current_row}'] = req_dim.get('toleranceMm', '')
        
        meas_dim = item.get('measuredDimensions', {})
        if meas_dim:
            ws[f'G{current_row}'] = meas_dim.get('SR-01', '')
            ws[f'H{current_row}'] = meas_dim.get('SR-02', '')
            ws[f'I{current_row}'] = meas_dim.get('SR-03', '')
            ws[f'J{current_row}'] = meas_dim.get('SR-04', '')
            ws[f'K{current_row}'] = meas_dim.get('SR-05', '')

    # Save the modified workbook
    wb.save(output_path)
    return output_path
