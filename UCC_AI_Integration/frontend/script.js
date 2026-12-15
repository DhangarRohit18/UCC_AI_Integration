// Load Saved Inspection Items from localStorage
let savedInspectionData = [];
let savedInspectionUnit = "inches";

try {
    const stored = localStorage.getItem('saved_inspection_items');
    if (stored) {
        savedInspectionData = JSON.parse(stored);
    }
    const unitStored = localStorage.getItem('saved_inspection_unit');
    if (unitStored) {
        savedInspectionUnit = unitStored;
    }
} catch (e) {
    savedInspectionData = [];
}

// Update Banner
const banner = document.getElementById('inspectionBanner');
const bannerSub = document.getElementById('bannerSub');

if (banner && bannerSub) {
    if (savedInspectionData.length > 0) {
        banner.classList.add('has-data');
        bannerSub.textContent = `${savedInspectionData.length} dimensions loaded from PDF Viewer (${savedInspectionUnit})`;
    } else {
        bannerSub.textContent = 'No dimensions saved yet. Default mock data will be used if generated.';
    }
}

document.getElementById('reportForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    
    const form = e.target;
    const btn = document.getElementById('generateBtn');
    const btnText = btn.querySelector('.btn-text');
    const btnLoader = btn.querySelector('.btn-loader');
    const statusMsg = document.getElementById('statusMessage');

    // Collect data
    const formData = new FormData(form);
    const data = Object.fromEntries(formData.entries());

    // Attach custom inspection data & unit from PDF viewer if available
    data.dimension_unit = savedInspectionUnit;
    if (savedInspectionData && savedInspectionData.length > 0) {
        data.inspection_data = savedInspectionData;
    }

    // Update UI
    btn.disabled = true;
    btnText.style.display = 'none';
    btnLoader.style.display = 'inline-block';
    
    statusMsg.className = 'status-message';
    statusMsg.textContent = '';

    try {
        const response = await fetch('http://localhost:8000/generate-report', {
            method: 'POST',
            headers: {
                'Content-Type': 'application/json',
            },
            body: JSON.stringify(data),
        });

        if (!response.ok) {
            let errorText = response.statusText;
            try {
                const errJson = await response.json();
                errorText = errJson.detail || errorText;
            } catch (err) {}
            throw new Error(`Failed to generate report: ${errorText}`);
        }

        // Handle file download
        const blob = await response.blob();
        const url = window.URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `Generated_Final_Inspection_Report_${data.report_no || 'Unknown'}.xlsx`;
        document.body.appendChild(a);
        a.click();
        window.URL.revokeObjectURL(url);
        document.body.removeChild(a);

        // Success message
        statusMsg.textContent = 'Report generated successfully! Download started.';
        statusMsg.classList.add('success', 'show');
        
    } catch (error) {
        console.error('Error:', error);
        statusMsg.textContent = error.message || 'Failed to generate report. Please try again.';
        statusMsg.classList.add('error', 'show');
    } finally {
        // Reset UI
        btn.disabled = false;
        btnText.style.display = 'inline-block';
        btnLoader.style.display = 'none';
    }
});
