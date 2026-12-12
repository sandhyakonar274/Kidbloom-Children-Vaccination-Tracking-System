// KidBloom Cost Comparison Calculator
document.addEventListener('DOMContentLoaded', () => {
  const filterInput = document.getElementById('costSearchInput');
  const tableRows = document.querySelectorAll('.cost-compare-row');

  if (filterInput && tableRows.length > 0) {
    filterInput.addEventListener('input', () => {
      const q = filterInput.value.toLowerCase().trim();
      tableRows.forEach(row => {
        const text = row.textContent.toLowerCase();
        row.style.display = text.includes(q) ? '' : 'none';
      });
    });
  }

  // Interactive Package Estimator
  const checkBoxes = document.querySelectorAll('.vaccine-cost-check');
  const totalGovtEl = document.getElementById('totalGovtCalc');
  const totalPvtEl = document.getElementById('totalPvtCalc');
  const totalSavingsEl = document.getElementById('totalSavingsCalc');

  function calculateTotals() {
    let govtTotal = 0;
    let pvtTotal = 0;

    checkBoxes.forEach(cb => {
      if (cb.checked) {
        govtTotal += parseFloat(cb.dataset.govt || 0);
        pvtTotal += parseFloat(cb.dataset.pvt || 0);
      }
    });

    if (totalGovtEl) totalGovtEl.textContent = `₹${govtTotal.toFixed(2)}`;
    if (totalPvtEl) totalPvtEl.textContent = `₹${pvtTotal.toFixed(2)}`;
    if (totalSavingsEl) {
      const diff = pvtTotal - govtTotal;
      totalSavingsEl.textContent = `₹${diff.toFixed(2)}`;
    }
  }

  checkBoxes.forEach(cb => cb.addEventListener('change', calculateTotals));
  calculateTotals();
});
