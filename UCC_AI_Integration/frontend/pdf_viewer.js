// ==========================================
// IndexedDB Helper for Persistent PDF Storage
// ==========================================
const DB_NAME = "PDF_OCR_PERSIST_DB";
const STORE_NAME = "pdf_store";

function openPdfDB() {
    return new Promise((resolve, reject) => {
        try {
            const req = indexedDB.open(DB_NAME, 1);
            req.onupgradeneeded = (e) => {
                const db = e.target.result;
                if (!db.objectStoreNames.contains(STORE_NAME)) {
                    db.createObjectStore(STORE_NAME);
                }
            };
            req.onsuccess = (e) => resolve(e.target.result);
            req.onerror = (e) => reject(e.target.error);
        } catch (err) {
            reject(err);
        }
    });
}

async function savePdfToDB(arrayBuffer, fileName) {
    try {
        const db = await openPdfDB();
        return new Promise((resolve, reject) => {
            const tx = db.transaction(STORE_NAME, "readwrite");
            const store = tx.objectStore(STORE_NAME);
            const clonedBuffer = arrayBuffer.slice(0);
            store.put({ buffer: clonedBuffer, name: fileName, timestamp: Date.now() }, "current_pdf");
            tx.oncomplete = () => resolve();
            tx.onerror = (e) => reject(e.target.error);
        });
    } catch (e) {
        console.warn("IndexedDB save failed (non-critical):", e);
    }
}

async function loadPdfFromDB() {
    try {
        const db = await openPdfDB();
        return new Promise((resolve, reject) => {
            const tx = db.transaction(STORE_NAME, "readonly");
            const store = tx.objectStore(STORE_NAME);
            const req = store.get("current_pdf");
            req.onsuccess = () => resolve(req.result);
            req.onerror = (e) => reject(e.target.error);
        });
    } catch (e) {
        console.warn("IndexedDB load failed (non-critical):", e);
        return null;
    }
}

async function clearPdfFromDB() {
    try {
        const db = await openPdfDB();
        return new Promise((resolve, reject) => {
            const tx = db.transaction(STORE_NAME, "readwrite");
            const store = tx.objectStore(STORE_NAME);
            store.delete("current_pdf");
            tx.oncomplete = () => resolve();
            tx.onerror = (e) => reject(e.target.error);
        });
    } catch (e) {
        console.warn("IndexedDB clear failed:", e);
    }
}

// ==========================================
// Application State & Elements
// ==========================================
let pdfDoc = null;
let pendingPdfDoc = null;
let pendingPdfBuffer = null;
let pendingPdfFileName = "";
let pageNum = 1;
let currentRenderTask = null;

let canvas = document.getElementById('pdfCanvas');
let overlayCanvas = document.getElementById('overlayCanvas');
let ctx = canvas.getContext('2d');
let overlayCtx = overlayCanvas.getContext('2d');
let scale = 1.5; // Default scale factor for rendering

let isDrawing = false;
let startX = 0;
let startY = 0;
let rectWidth = 0;
let rectHeight = 0;
let lastSelection = null; // Stores last snipped box { normBox, pageNum }

// Unit & Inspection State
let activeUnit = "Inches (in)";
let savedDimensions = [];

// DOM Elements
const sidebar = document.getElementById('sidebar');
const toggleSidebarBtn = document.getElementById('toggleSidebar');
const closeSidebarBtn = document.getElementById('closeSidebarBtn');
const toggleIcon = document.getElementById('toggleIcon');
const uploadInput = document.getElementById('pdfUpload');
const resultBox = document.getElementById('resultBox');
const extractedText = document.getElementById('extractedText');
const loader = document.getElementById('loader');
const copyBtn = document.getElementById('copyBtn');
const dimensionUnitSelect = document.getElementById('dimensionUnitSelect');
const saveDimensionBtn = document.getElementById('saveDimensionBtn');
const zoomInBtn = document.getElementById('zoomIn');
const zoomOutBtn = document.getElementById('zoomOut');
const zoomLevelSpan = document.getElementById('zoomLevel');
const zoomControls = document.getElementById('zoomControls');
const checkpointSelect = document.getElementById('checkpointSelect');
const ocrEngineSelect = document.getElementById('ocrEngineSelect');
const engineBadge = document.getElementById('engineBadge');
const unitBadgeContainer = document.getElementById('unitBadgeContainer');
const activeUnitDisplay = document.getElementById('activeUnitDisplay');
const changeUnitBtn = document.getElementById('changeUnitBtn');
const savedList = document.getElementById('savedList');
const savedCount = document.getElementById('savedCount');
const clearAllBtn = document.getElementById('clearAllBtn');
const goToReportBtn = document.getElementById('goToReportBtn');
const downloadBalloonedBtn = document.getElementById('downloadBalloonedBtn');

// Modal Elements
const uploadModal = document.getElementById('uploadModal');
const modalCloseBtn = document.getElementById('modalCloseBtn');
const modalCancelBtn = document.getElementById('modalCancelBtn');
const modalConfirmBtn = document.getElementById('modalConfirmBtn');
const modalPreviewCanvas = document.getElementById('modalPreviewCanvas');
const modalPreviewLoader = document.getElementById('modalPreviewLoader');
const modalFileName = document.getElementById('modalFileName');
const modalPageCount = document.getElementById('modalPageCount');
const modalUnitSelect = document.getElementById('modalUnitSelect');

// Default Specifications List (from specification.txt)
const DEFAULT_SPECIFICATIONS = [
    "Boss thickness",
    "Center Distance",
    "Cut Section",
    "Depth",
    "Dimension",
    "Diameter",
    "Drill Depth",
    "Flatness of Ø 11 top Plane",
    "Radius",
    "Surface Roughness of top plane of boss Ø 11",
    "Tapp Depth",
    "Tapping",
    "Notes"
];

// Load Specifications into the sidebar dropdown
async function loadSpecifications() {
    let specs = DEFAULT_SPECIFICATIONS;
    
    // 1. Try backend
    try {
        const res = await fetch('http://localhost:8000/specifications');
        if (res.ok) {
            const data = await res.json();
            if (data.specifications && Array.isArray(data.specifications)) {
                specs = data.specifications;
            }
        }
    } catch (e) {
        // 2. Fallback local text file
        try {
            const res = await fetch('../specification.txt');
            if (res.ok) {
                const text = await res.text();
                const cleaned = text.trim().replace(/^\(/, '').replace(/\)$/, '');
                const parsed = JSON.parse(cleaned);
                if (Array.isArray(parsed)) {
                    specs = parsed;
                }
            }
        } catch (err) {
            // Keep default
        }
    }

    checkpointSelect.innerHTML = '<option value="" disabled selected>Select checkpoint...</option>';
    specs.forEach(item => {
        const opt = document.createElement('option');
        opt.value = item;
        opt.textContent = item;
        checkpointSelect.appendChild(opt);
    });
}

loadSpecifications();

// ==========================================
// Saved Dimensions & Ballooning Logic
// ==========================================
const LENGTH_UNITS = [
    { value: 'inches', label: 'Inches (in)' },
    { value: 'mm', label: 'Millimeters (mm)' },
    { value: 'feet', label: 'Feet (ft)' },
    { value: 'cm', label: 'Centimeters (cm)' },
    { value: 'm', label: 'Meters (m)' }
];

const UNIT_TO_INCHES = {
    inches: 1.0,
    mm: 1.0 / 25.4,
    feet: 12.0,
    cm: 1.0 / 2.54,
    m: 1000.0 / 25.4
};

function normalizeUnitKey(unitStr) {
    const u = (unitStr || 'inches').toString().trim().toLowerCase();
    if (u.includes('mm') || u.includes('millimeter')) return 'mm';
    if (u.includes('cm') || u.includes('centimeter')) return 'cm';
    if (u.includes('feet') || u.includes('foot') || /\bft\b/.test(u)) return 'feet';
    if (u === 'm' || u.includes('meter')) return 'm';
    return 'inches';
}

function syncDefaultDimensionUnit() {
    if (dimensionUnitSelect) {
        dimensionUnitSelect.value = normalizeUnitKey(activeUnit);
    }
}

function initSavedDimensions() {
    try {
        const stored = localStorage.getItem('saved_inspection_items');
        if (stored) {
            savedDimensions = JSON.parse(stored);
        }
        const storedUnit = localStorage.getItem('saved_inspection_unit');
        if (storedUnit) {
            activeUnit = storedUnit;
            activeUnitDisplay.textContent = activeUnit;
            unitBadgeContainer.style.display = 'flex';
        }
    } catch (e) {
        savedDimensions = [];
    }
    syncDefaultDimensionUnit();
    renderSavedList();
}

function saveToLocalStorage() {
    localStorage.setItem('saved_inspection_items', JSON.stringify(savedDimensions));
    localStorage.setItem('saved_inspection_unit', activeUnit);
}

function renderSavedList() {
    savedCount.textContent = savedDimensions.length;
    if (savedDimensions.length === 0) {
        savedList.innerHTML = '<div class="saved-empty">No dimensions saved yet. Snip text and click "Save Dimension".</div>';
        drawBalloons();
        return;
    }

    savedList.innerHTML = '';
    savedDimensions.forEach((item, index) => {
        item.srNo = index + 1; // Keep numbers sequential
        
        const itemEl = document.createElement('div');
        itemEl.className = 'saved-item';
        
        let subText = "";
        if (item.converted) {
            subText = item.converted.unit
                ? `⇄ ${item.converted.val} ${item.converted.unit}`
                : `⇄ ${item.converted.val}`;
        }

        const itemUnitKey = normalizeUnitKey(item.unit || activeUnit);
        const unitOptionsHtml = LENGTH_UNITS.map(u =>
            `<option value="${u.value}" ${u.value === itemUnitKey ? 'selected' : ''}>${u.label}</option>`
        ).join('');

        itemEl.innerHTML = `
            <div class="saved-item-info">
                <div class="saved-item-checkpoint">
                    <span class="balloon-badge">#${item.srNo}</span> ${escapeHtml(item.characteristicCheckPoint || 'Dimension')}
                </div>
                <div class="saved-item-val">${escapeHtml(item.rawText)} (${escapeHtml(itemUnitKey)})</div>
                ${subText ? `<div class="saved-item-sub">${escapeHtml(subText)}</div>` : ''}
                <div class="saved-item-unit-row">
                    <span class="saved-item-unit-label">Unit:</span>
                    <select class="saved-item-unit-select" data-index="${index}" title="Change dimension unit">${unitOptionsHtml}</select>
                </div>
            </div>
            <button class="btn-del-item" data-index="${index}" title="Remove item">&times;</button>
        `;

        itemEl.addEventListener('mouseenter', () => highlightBalloon(item.srNo));
        itemEl.addEventListener('mouseleave', () => drawBalloons());

        savedList.appendChild(itemEl);
    });

    // Change unit for an individual saved item
    savedList.querySelectorAll('.saved-item-unit-select').forEach(sel => {
        sel.addEventListener('change', (e) => {
            const idx = parseInt(e.currentTarget.getAttribute('data-index'), 10);
            const newUnit = normalizeUnitKey(e.currentTarget.value);
            if (savedDimensions[idx]) {
                savedDimensions[idx].unit = newUnit;
                savedDimensions[idx].converted = calculateConversion(savedDimensions[idx].rawText, newUnit);
                saveToLocalStorage();
                renderSavedList();
            }
        });
    });

    // Delete single item
    savedList.querySelectorAll('.btn-del-item').forEach(btn => {
        btn.addEventListener('click', (e) => {
            e.stopPropagation();
            const idx = parseInt(e.currentTarget.getAttribute('data-index'), 10);
            savedDimensions.splice(idx, 1);
            savedDimensions.forEach((it, i) => { it.srNo = i + 1; });
            saveToLocalStorage();
            renderSavedList();
            drawBalloons();
        });
    });

    drawBalloons();
}

// Draw inspection balloons on the overlay canvas
function drawBalloons(highlightSrNo = null) {
    if (!overlayCanvas || overlayCanvas.width === 0) return;
    overlayCtx.clearRect(0, 0, overlayCanvas.width, overlayCanvas.height);

    const currentPageItems = savedDimensions.filter(item => item.pageNum === pageNum && item.normBox);

    currentPageItems.forEach(item => {
        const box = item.normBox;
        const bx = box.x * overlayCanvas.width;
        const by = box.y * overlayCanvas.height;
        const bw = box.w * overlayCanvas.width;
        const bh = box.h * overlayCanvas.height;

        const isHighlighted = (highlightSrNo !== null && item.srNo === highlightSrNo);

        // 1. Draw Bounding Box
        overlayCtx.save();
        overlayCtx.fillStyle = isHighlighted ? 'rgba(239, 68, 68, 0.25)' : 'rgba(59, 130, 246, 0.15)';
        overlayCtx.fillRect(bx, by, bw, bh);

        overlayCtx.strokeStyle = isHighlighted ? '#ef4444' : '#3b82f6';
        overlayCtx.lineWidth = isHighlighted ? 3 : 2;
        overlayCtx.setLineDash(isHighlighted ? [] : [4, 4]);
        overlayCtx.strokeRect(bx, by, bw, bh);
        overlayCtx.restore();

        // 2. Draw Numbered Balloon Badge (#1, #2, #3...)
        const radius = 13;
        const cx = Math.max(radius + 2, bx);
        const cy = Math.max(radius + 2, by);

        overlayCtx.save();
        overlayCtx.shadowColor = 'rgba(0, 0, 0, 0.5)';
        overlayCtx.shadowBlur = 4;
        overlayCtx.shadowOffsetX = 1;
        overlayCtx.shadowOffsetY = 1;

        overlayCtx.beginPath();
        overlayCtx.arc(cx, cy, radius, 0, 2 * Math.PI);
        overlayCtx.fillStyle = isHighlighted ? '#ef4444' : '#2563eb';
        overlayCtx.fill();

        overlayCtx.lineWidth = 2;
        overlayCtx.strokeStyle = '#ffffff';
        overlayCtx.stroke();
        overlayCtx.restore();

        // Serial Number Text
        overlayCtx.save();
        overlayCtx.fillStyle = '#ffffff';
        overlayCtx.font = 'bold 12px Inter, sans-serif';
        overlayCtx.textAlign = 'center';
        overlayCtx.textBaseline = 'middle';
        overlayCtx.fillText(item.srNo.toString(), cx, cy + 1);
        overlayCtx.restore();
    });
}

function highlightBalloon(srNo) {
    drawBalloons(srNo);
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
}

// Parse a numeric/fractional value from text and return its value in inches
function parseValueInInches(rawText, unitKey) {
    if (!rawText) return null;

    // Strip trailing tolerance part so "+/- 0.1" is not parsed as nominal or feet-inches
    const nomOnly = rawText.replace(/(\+\/-\s*[\d./]+|±\s*[\d./]+|\+\s*[\d./]+\s*\/\s*-\s*[\d./]+|MAX|MIN).*/i, '').trim();

    // Compound feet-and-inches e.g. 5'-6", 5' 6", 5'-6 1/2", 5 ft 6 in
    const ftInMatch = nomOnly.match(/([-+]?\d+(?:\.\d+)?)\s*(?:'|ft|feet)\s*[-]?\s*(\d+(?:\s+\d+\s*\/\s*\d+|\s*\/\s*\d+|\.\d+)?)\s*(?:"|in|inch|inches)?/i);
    if (ftInMatch) {
        const feetPart = parseFloat(ftInMatch[1]);
        const inchStr = ftInMatch[2].trim();
        let inchPart = NaN;
        const mixedFrac = inchStr.match(/^(\d+)\s+(\d+)\s*\/\s*(\d+)$/);
        const simpleFrac = inchStr.match(/^(\d+)\s*\/\s*(\d+)$/);
        if (mixedFrac) {
            inchPart = parseFloat(mixedFrac[1]) + parseFloat(mixedFrac[2]) / parseFloat(mixedFrac[3]);
        } else if (simpleFrac) {
            inchPart = parseFloat(simpleFrac[1]) / parseFloat(simpleFrac[2]);
        } else {
            inchPart = parseFloat(inchStr);
        }
        if (!isNaN(feetPart) && !isNaN(inchPart)) {
            return feetPart * 12.0 + (feetPart < 0 ? -inchPart : inchPart);
        }
    }

    const cleaned = nomOnly.replace(/[Ø"'a-zA-Z:]/g, '').trim();
    let num = NaN;
    const mixedFrac = cleaned.match(/([-+]?\d+)\s+(\d+)\s*\/\s*(\d+)/);
    const simpleFrac = cleaned.match(/([-+]?\d+)\s*\/\s*(\d+)/);
    if (mixedFrac) {
        const whole = parseFloat(mixedFrac[1]);
        const fracVal = parseFloat(mixedFrac[2]) / parseFloat(mixedFrac[3]);
        num = whole < 0 ? whole - fracVal : whole + fracVal;
    } else if (simpleFrac) {
        num = parseFloat(simpleFrac[1]) / parseFloat(simpleFrac[2]);
    } else {
        const match = cleaned.match(/[-+]?\d*\.?\d+/);
        if (match) num = parseFloat(match[0]);
    }

    if (isNaN(num)) return null;
    const factor = UNIT_TO_INCHES[normalizeUnitKey(unitKey)] || 1.0;
    return num * factor;
}

// Convert Dimension Helper
function calculateConversion(rawText, unit) {
    const unitKey = normalizeUnitKey(unit);
    const inchesVal = parseValueInInches(rawText, unitKey);
    if (inchesVal === null) return null;

    const inFormatted = inchesVal.toFixed(4).replace(/\.?0+$/, "");
    const mmFormatted = (inchesVal * 25.4).toFixed(2);

    if (unitKey === 'mm') {
        return { val: inFormatted, unit: 'inches' };
    } else if (unitKey === 'inches') {
        return { val: mmFormatted, unit: 'mm' };
    } else {
        return { val: `${inFormatted} in | ${mmFormatted} mm`, unit: '' };
    }
}

// Save Dimension Button Handler
if (saveDimensionBtn) {
    saveDimensionBtn.addEventListener('click', () => {
        const textVal = extractedText.value.trim();
        if (!textVal || textVal === "No text detected.") {
            alert('Please snip and extract a valid dimension first.');
            return;
        }

        const selectedCheckpoint = checkpointSelect.value || "Dimension";
        const unitType = dimensionUnitSelect
            ? normalizeUnitKey(dimensionUnitSelect.value)
            : normalizeUnitKey(activeUnit);
        const converted = calculateConversion(textVal, unitType);

        let normBox = null;
        let itemPageNum = pageNum;
        if (lastSelection && lastSelection.normBox) {
            normBox = lastSelection.normBox;
            itemPageNum = lastSelection.pageNum;
        }

        const nextSrNo = savedDimensions.length + 1;

        const newItem = {
            srNo: nextSrNo,
            characteristicCheckPoint: selectedCheckpoint,
            rawText: textVal,
            dimension: textVal,
            unit: unitType,
            converted: converted,
            pageNum: itemPageNum,
            normBox: normBox
        };

        savedDimensions.push(newItem);
        saveToLocalStorage();
        renderSavedList();
        syncDefaultDimensionUnit();

        const originalText = saveDimensionBtn.innerHTML;
        saveDimensionBtn.innerHTML = `<span>✅ Saved #${nextSrNo} with Balloon!</span>`;
        saveDimensionBtn.style.background = 'linear-gradient(135deg, #059669, #047857)';
        setTimeout(() => {
            saveDimensionBtn.innerHTML = originalText;
            saveDimensionBtn.style.background = '';
        }, 1200);
    });
}

// Clear All Saved Dimensions
if (clearAllBtn) {
    clearAllBtn.addEventListener('click', () => {
        if (savedDimensions.length === 0) return;
        if (confirm('Are you sure you want to clear all saved dimensions and balloons?')) {
            savedDimensions = [];
            lastSelection = null;
            saveToLocalStorage();
            renderSavedList();
        }
    });
}

// Download Ballooned Drawing Image
if (downloadBalloonedBtn) {
    downloadBalloonedBtn.addEventListener('click', () => {
        if (!pdfDoc || !canvas || canvas.width === 0) {
            alert('Please upload and open a PDF document first.');
            return;
        }

        try {
            // Create an offscreen export canvas combining PDF and balloons overlay
            const exportCanvas = document.createElement('canvas');
            exportCanvas.width = canvas.width;
            exportCanvas.height = canvas.height;
            const eCtx = exportCanvas.getContext('2d');

            // 1. Fill white background
            eCtx.fillStyle = '#ffffff';
            eCtx.fillRect(0, 0, exportCanvas.width, exportCanvas.height);

            // 2. Draw base PDF canvas
            eCtx.drawImage(canvas, 0, 0);

            // 3. Draw overlay balloons canvas
            if (overlayCanvas && overlayCanvas.width > 0) {
                eCtx.drawImage(overlayCanvas, 0, 0);
            }

            // 4. Trigger download
            const dataUrl = exportCanvas.toDataURL('image/png');
            const a = document.createElement('a');
            const baseName = pendingPdfFileName ? pendingPdfFileName.replace(/\.pdf$/i, '') : 'Inspection_Drawing';
            a.download = `${baseName}_Ballooned_Page_${pageNum}.png`;
            a.href = dataUrl;
            document.body.appendChild(a);
            a.click();
            document.body.removeChild(a);

            // Visual feedback
            const originalText = downloadBalloonedBtn.innerHTML;
            downloadBalloonedBtn.innerHTML = '<span>✅ Image Downloaded!</span>';
            setTimeout(() => {
                downloadBalloonedBtn.innerHTML = originalText;
            }, 1500);
        } catch (err) {
            console.error('Failed to export ballooned image:', err);
            alert('Failed to export ballooned image: ' + err.message);
        }
    });
}

// Navigate to Report Generation Page (index.html)
if (goToReportBtn) {
    goToReportBtn.addEventListener('click', () => {
        saveToLocalStorage();
        window.location.href = 'index.html';
    });
}

// ==========================================
// Auto-Restore Persistent PDF on Page Load
// ==========================================
async function tryRestorePreviousPdf() {
    initSavedDimensions();

    try {
        const storedPdf = await loadPdfFromDB();
        if (storedPdf && storedPdf.buffer && storedPdf.buffer.byteLength > 0) {
            const dataCopy = new Uint8Array(storedPdf.buffer.slice(0));
            pdfDoc = await pdfjsLib.getDocument({ data: dataCopy }).promise;
            
            document.getElementById('pageCount').textContent = pdfDoc.numPages;
            document.getElementById('pageControls').style.display = 'flex';
            if (zoomControls) zoomControls.style.display = 'flex';
            
            pageNum = 1;
            renderPage(pageNum);
        }
    } catch (err) {
        console.warn("Failed to restore saved PDF from DB:", err);
    }
}

tryRestorePreviousPdf();

// ==========================================
// Sidebar Collapse / Expand
// ==========================================
function toggleSidebar() {
    sidebar.classList.toggle('collapsed');
    const isCollapsed = sidebar.classList.contains('collapsed');
    document.body.classList.toggle('sidebar-is-collapsed', isCollapsed);
    if (toggleIcon) {
        toggleIcon.textContent = isCollapsed ? '▶' : '◀';
    }
}

if (toggleSidebarBtn) {
    toggleSidebarBtn.addEventListener('click', toggleSidebar);
}

if (closeSidebarBtn) {
    closeSidebarBtn.addEventListener('click', toggleSidebar);
}

// Copy to Clipboard
if (copyBtn) {
    copyBtn.addEventListener('click', () => {
        if (extractedText && extractedText.value) {
            navigator.clipboard.writeText(extractedText.value);
            const originalText = copyBtn.textContent;
            copyBtn.textContent = 'Copied!';
            setTimeout(() => {
                copyBtn.textContent = originalText;
            }, 1500);
        }
    });
}

// Zoom Handlers
if (zoomInBtn) {
    zoomInBtn.addEventListener('click', () => {
        if (!pdfDoc) return;
        scale = Math.min(scale + 0.25, 4.0);
        if (zoomLevelSpan) zoomLevelSpan.textContent = `${Math.round(scale * 100)}%`;
        renderPage(pageNum);
    });
}

if (zoomOutBtn) {
    zoomOutBtn.addEventListener('click', () => {
        if (!pdfDoc) return;
        scale = Math.max(scale - 0.25, 0.5);
        if (zoomLevelSpan) zoomLevelSpan.textContent = `${Math.round(scale * 100)}%`;
        renderPage(pageNum);
    });
}

// ==========================================
// PDF Upload & Modal Handling
// ==========================================
uploadInput.addEventListener('change', function(e) {
    const file = e.target.files[0];
    if (!file || file.type !== 'application/pdf') {
        alert('Please upload a valid PDF file.');
        return;
    }

    pendingPdfFileName = file.name;
    modalFileName.textContent = file.name;
    modalPreviewLoader.style.display = 'block';
    modalPreviewCanvas.style.display = 'none';
    uploadModal.style.display = 'flex';

    const fileReader = new FileReader();
    fileReader.onload = function() {
        pendingPdfBuffer = this.result;
        
        // Pass a copy so original buffer is not detached
        const previewData = new Uint8Array(pendingPdfBuffer.slice(0));
        
        pdfjsLib.getDocument({ data: previewData }).promise.then(pdf => {
            pendingPdfDoc = pdf;
            modalPageCount.textContent = pdf.numPages;

            // Render thumbnail on modal preview canvas
            pdf.getPage(1).then(page => {
                const previewViewport = page.getViewport({ scale: 0.35 });
                modalPreviewCanvas.width = previewViewport.width;
                modalPreviewCanvas.height = previewViewport.height;
                const pCtx = modalPreviewCanvas.getContext('2d');

                const renderContext = {
                    canvasContext: pCtx,
                    viewport: previewViewport
                };

                page.render(renderContext).promise.then(() => {
                    modalPreviewLoader.style.display = 'none';
                    modalPreviewCanvas.style.display = 'block';
                });
            });
        }).catch(err => {
            console.error("PDF preview error:", err);
            modalPreviewLoader.style.display = 'none';
            alert('Error reading PDF for preview: ' + err.message);
        });
    };
    fileReader.readAsArrayBuffer(file);
});

// Modal Actions
function closeModal() {
    uploadModal.style.display = 'none';
    uploadInput.value = '';
}

modalCloseBtn.addEventListener('click', closeModal);
modalCancelBtn.addEventListener('click', closeModal);

modalConfirmBtn.addEventListener('click', async () => {
    if (!pendingPdfBuffer) {
        if (pdfDoc) {
            activeUnit = modalUnitSelect.value;
            activeUnitDisplay.textContent = activeUnit;
            unitBadgeContainer.style.display = 'flex';
            syncDefaultDimensionUnit();
            saveToLocalStorage();
            uploadModal.style.display = 'none';
        }
        return;
    }

    try {
        // Clear previous dimensions & balloons when a new PDF is opened
        savedDimensions = [];
        lastSelection = null;
        localStorage.removeItem('saved_inspection_items');

        // Save new PDF buffer to IndexedDB
        await savePdfToDB(pendingPdfBuffer, pendingPdfFileName);

        // Load document for main viewer with fresh buffer copy
        const mainData = new Uint8Array(pendingPdfBuffer.slice(0));
        pdfDoc = await pdfjsLib.getDocument({ data: mainData }).promise;
        pageNum = 1;

        // Apply Unit Selection
        activeUnit = modalUnitSelect.value;
        activeUnitDisplay.textContent = activeUnit;
        unitBadgeContainer.style.display = 'flex';
        syncDefaultDimensionUnit();
        saveToLocalStorage();

        // Reset Saved List UI
        renderSavedList();

        // Update UI controls
        document.getElementById('pageCount').textContent = pdfDoc.numPages;
        document.getElementById('pageControls').style.display = 'flex';
        if (zoomControls) zoomControls.style.display = 'flex';

        // Render page 1 on main canvas
        renderPage(pageNum);

        // Close Modal
        uploadModal.style.display = 'none';
    } catch (err) {
        console.error("Error opening PDF:", err);
        alert("Error opening PDF: " + err.message);
    }
});

// Change Unit Button in Sidebar
if (changeUnitBtn) {
    changeUnitBtn.addEventListener('click', () => {
        uploadModal.style.display = 'flex';
    });
}

function renderPage(num) {
    if (!pdfDoc) return;
    
    // Cancel in-flight render task if user zooms or changes page rapidly
    if (currentRenderTask) {
        currentRenderTask.cancel();
        currentRenderTask = null;
    }

    pdfDoc.getPage(num).then(page => {
        const viewport = page.getViewport({ scale: scale });
        
        canvas.height = viewport.height;
        canvas.width = viewport.width;
        overlayCanvas.height = viewport.height;
        overlayCanvas.width = viewport.width;

        const renderContext = {
            canvasContext: ctx,
            viewport: viewport
        };
        
        currentRenderTask = page.render(renderContext);
        currentRenderTask.promise.then(() => {
            currentRenderTask = null;
            document.getElementById('pageNum').textContent = num;
            drawBalloons();
        }).catch(err => {
            if (err && err.name !== 'RenderingCancelledException') {
                console.error("Render error:", err);
            }
        });
    });
}

document.getElementById('prevPage').addEventListener('click', () => {
    if (pageNum <= 1) return;
    pageNum--;
    renderPage(pageNum);
});

document.getElementById('nextPage').addEventListener('click', () => {
    if (!pdfDoc || pageNum >= pdfDoc.numPages) return;
    pageNum++;
    renderPage(pageNum);
});

// ==========================================
// Snipping Tool & OCR Logic
// ==========================================
overlayCanvas.addEventListener('mousedown', (e) => {
    isDrawing = true;
    const rect = overlayCanvas.getBoundingClientRect();
    startX = e.clientX - rect.left;
    startY = e.clientY - rect.top;
});

overlayCanvas.addEventListener('mousemove', (e) => {
    if (!isDrawing) return;
    const rect = overlayCanvas.getBoundingClientRect();
    const currentX = e.clientX - rect.left;
    const currentY = e.clientY - rect.top;

    rectWidth = currentX - startX;
    rectHeight = currentY - startY;

    // Redraw balloons + active selection rectangle
    drawBalloons();
    
    overlayCtx.save();
    overlayCtx.strokeStyle = '#3b82f6';
    overlayCtx.lineWidth = 2;
    overlayCtx.setLineDash([6, 3]);
    overlayCtx.strokeRect(startX, startY, rectWidth, rectHeight);
    overlayCtx.fillStyle = 'rgba(59, 130, 246, 0.2)';
    overlayCtx.fillRect(startX, startY, rectWidth, rectHeight);
    overlayCtx.restore();
});

overlayCanvas.addEventListener('mouseup', () => {
    if (!isDrawing) return;
    isDrawing = false;
    
    if (Math.abs(rectWidth) > 10 && Math.abs(rectHeight) > 10) {
        extractAndSendImage();
    } else {
        drawBalloons();
    }
});

async function extractAndSendImage() {
    if (sidebar.classList.contains('collapsed')) {
        toggleSidebar();
    }

    // Normalize coordinates
    const x = rectWidth > 0 ? startX : startX + rectWidth;
    const y = rectHeight > 0 ? startY : startY + rectHeight;
    const w = Math.abs(rectWidth);
    const h = Math.abs(rectHeight);

    // Save normalized selection box for ballooning
    lastSelection = {
        pageNum: pageNum,
        normBox: {
            x: x / overlayCanvas.width,
            y: y / overlayCanvas.height,
            w: w / overlayCanvas.width,
            h: h / overlayCanvas.height
        }
    };

    // Add padding
    const padding = 5;
    const sx = Math.max(0, x - padding);
    const sy = Math.max(0, y - padding);
    const sw = Math.min(canvas.width - sx, w + padding * 2);
    const sh = Math.min(canvas.height - sy, h + padding * 2);

    // Scale up 3x for OCR clarity
    const scaleFactor = 3;
    const tempCanvas = document.createElement('canvas');
    tempCanvas.width = sw * scaleFactor;
    tempCanvas.height = sh * scaleFactor;
    const tCtx = tempCanvas.getContext('2d');

    // Fill white background
    tCtx.fillStyle = '#ffffff';
    tCtx.fillRect(0, 0, tempCanvas.width, tempCanvas.height);
    tCtx.imageSmoothingEnabled = false;

    // Draw cropped portion from main PDF canvas
    tCtx.drawImage(canvas, sx, sy, sw, sh, 0, 0, tempCanvas.width, tempCanvas.height);

    const base64Image = tempCanvas.toDataURL('image/png');

    resultBox.style.display = 'flex';
    syncDefaultDimensionUnit();
    if (engineBadge) {
        engineBadge.style.display = 'none';
        engineBadge.textContent = '';
    }
    extractedText.value = '';
    extractedText.style.display = 'none';
    loader.style.display = 'block';

    const selectedEngine = ocrEngineSelect ? ocrEngineSelect.value : 'auto';

    try {
        const response = await fetch('http://localhost:8000/extract-dimension', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({
                image_base64: base64Image,
                engine: selectedEngine
            })
        });

        if (!response.ok) {
            let errorDetail = response.statusText;
            try {
                const errorData = await response.json();
                errorDetail = errorData.detail || errorDetail;
            } catch (e) {}
            throw new Error(`Server Error: ${errorDetail}`);
        }

        const data = await response.json();
        
        loader.style.display = 'none';
        if (engineBadge && data.engine) {
            const label = data.engine === 'paddleocr'
                ? 'PaddleOCR'
                : data.engine.replace(/^paddleocr\s*\+\s*/i, 'PaddleOCR + ');
            engineBadge.textContent = `Extracted via ${label}`;
            engineBadge.className = `engine-badge ${data.engine === 'paddleocr' ? 'engine-paddle' : 'engine-ollama'}`;
            engineBadge.style.display = 'inline-flex';
        }
        extractedText.style.display = 'block';
        extractedText.value = data.extracted_text || "No text detected.";
        
    } catch (error) {
        loader.style.display = 'none';
        if (engineBadge) {
            engineBadge.style.display = 'none';
        }
        extractedText.style.display = 'block';
        extractedText.value = `${error.message}`;
    }
}
