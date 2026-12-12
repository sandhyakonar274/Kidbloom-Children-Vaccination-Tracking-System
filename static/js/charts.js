// KidBloom Chart.js Visualizations

function initParentProgressChart(canvasId, completed, pending, missed, rescheduled) {
  const ctx = document.getElementById(canvasId);
  if (!ctx) return;

  new Chart(ctx, {
    type: 'doughnut',
    data: {
      labels: ['Completed', 'Pending', 'Missed', 'Rescheduled'],
      datasets: [{
        data: [completed, pending, missed, rescheduled],
        backgroundColor: ['#C5DCCF', '#A9C9EC', '#E8B7CC', '#C7B8E8'],
        borderWidth: 2,
        borderColor: '#ffffff',
        hoverOffset: 6
      }]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: {
          position: 'bottom',
          labels: { boxWidth: 12, font: { size: 12 } }
        }
      },
      cutout: '70%'
    }
  });
}

function initAdminAnalyticsChart(canvasId) {
  const ctx = document.getElementById(canvasId);
  if (!ctx) return;

  new Chart(ctx, {
    type: 'bar',
    data: {
      labels: ['Birth Doses', '6 Weeks', '10 Weeks', '14 Weeks', '9 Months', '16-24 Months', '5-6 Years', '10+ Years'],
      datasets: [
        {
          label: 'Completed Doses',
          data: [45, 38, 32, 28, 20, 15, 12, 8],
          backgroundColor: '#C5DCCF',
          borderRadius: 6
        },
        {
          label: 'Pending / Due',
          data: [5, 12, 16, 18, 22, 25, 18, 14],
          backgroundColor: '#A9C9EC',
          borderRadius: 6
        }
      ]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: {
        x: { grid: { display: false } },
        y: { beginAtZero: true, grid: { color: '#f1f5f9' } }
      },
      plugins: {
        legend: { position: 'top' }
      }
    }
  });
}
