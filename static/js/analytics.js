(function initNepalAnalytics() {
  'use strict';

  let currentSource = 'sample';
  let currentScale = 1;
  let lastPayload = null;
  let hasLoadedOnce = false;

  const charts = {
    volume: null,
    classes: null,
    speedDensity: null,
  };

  if (window.Chart) {
    Chart.defaults.color = '#94a3b8';
    Chart.defaults.font.family = "'Inter', system-ui, sans-serif";
  }

  function formatCompact(num) {
    if (num >= 1e7) return `${(num / 1e7).toFixed(2)} Cr`;
    if (num >= 1e5) return `${(num / 1e5).toFixed(2)} Lakh`;
    return Math.round(num).toLocaleString('en-US');
  }

  function formatNumber(num, decimals = 0) {
    return Number(num || 0).toLocaleString('en-US', {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    });
  }

  function destroyChart(key) {
    if (charts[key]) {
      charts[key].destroy();
      charts[key] = null;
    }
  }

  function renderVolumeChart(payload) {
    destroyChart('volume');
    const ctx = document.getElementById('chart-volume').getContext('2d');
    const ts = payload.time_series;

    charts.volume = new Chart(ctx, {
      type: 'line',
      data: {
        labels: ts.labels,
        datasets: [
          {
            label: 'Total Vehicles',
            data: ts.vehicles,
            borderColor: '#e5e7eb',
            backgroundColor: 'rgba(229, 231, 235, 0.06)',
            borderWidth: 1.8,
            fill: true,
            tension: 0.25,
            pointRadius: ts.labels.length > 30 ? 0 : 2.5,
            pointHoverRadius: 4,
          },
          {
            label: 'PCU Load',
            data: ts.pcu_load,
            borderColor: '#f59e0b',
            backgroundColor: 'rgba(245, 158, 11, 0.07)',
            borderWidth: 1.8,
            fill: true,
            tension: 0.25,
            pointRadius: ts.labels.length > 30 ? 0 : 2,
            pointHoverRadius: 4,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: 'index', intersect: false },
        plugins: {
          legend: {
            position: 'top',
            align: 'end',
            labels: { boxWidth: 8, usePointStyle: true, color: '#9ca3af', font: { size: 11 } },
          },
          tooltip: {
            backgroundColor: '#111419',
            borderColor: '#242a33',
            borderWidth: 1,
            padding: 8,
            titleColor: '#ffffff',
          },
        },
        scales: {
          x: {
            grid: { color: '#1d222a' },
            ticks: { maxTicksLimit: 12, color: '#8b94a3', font: { size: 10, family: "'JetBrains Mono', monospace" } },
          },
          y: {
            beginAtZero: true,
            grid: { color: '#1d222a' },
            ticks: { color: '#8b94a3', font: { size: 10, family: "'JetBrains Mono', monospace" } },
          },
        },
      },
    });
  }

  function renderClassDoughnutChart(payload) {
    destroyChart('classes');
    const ctx = document.getElementById('chart-classes').getContext('2d');
    const c = payload.class_breakdown;
    const total = (c.motorcycles + c.cars + c.buses + c.trucks) || 1;

    const labels = ['Motorcycles', 'Cars / Taxis', 'Buses / Micros', 'Trucks'];
    const values = [c.motorcycles, c.cars, c.buses, c.trucks];
    const colors = ['#60a5fa', '#d1d5db', '#eab308', '#ef4444'];

    const centerTextPlugin = {
      id: 'motorbikeCenterLabel',
      afterDraw(chart) {
        const { ctx: c2, chartArea } = chart;
        if (!chartArea) return;
        const cx = (chartArea.left + chartArea.right) / 2;
        const cy = (chartArea.top + chartArea.bottom) / 2;
        const pct = ((c.motorcycles / total) * 100).toFixed(1);

        c2.save();
        c2.textAlign = 'center';
        c2.textBaseline = 'middle';
        c2.fillStyle = '#ffffff';
        c2.font = '600 20px "JetBrains Mono", monospace';
        c2.fillText(`${pct}%`, cx, cy - 7);
        c2.fillStyle = '#8b94a3';
        c2.font = '500 10px "Inter", sans-serif';
        c2.fillText('TWO-WHEELERS', cx, cy + 12);
        c2.restore();
      },
    };

    charts.classes = new Chart(ctx, {
      type: 'doughnut',
      data: {
        labels,
        datasets: [
          {
            data: values,
            backgroundColor: colors,
            borderColor: '#111419',
            borderWidth: 2,
            hoverOffset: 4,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        cutout: '68%',
        plugins: {
          legend: { display: false },
          tooltip: {
            backgroundColor: 'rgba(10, 16, 30, 0.95)',
            borderColor: 'rgba(148, 163, 184, 0.25)',
            borderWidth: 1,
            callbacks: {
              label(item) {
                const val = item.raw || 0;
                const pct = ((val / total) * 100).toFixed(1);
                return ` ${item.label}: ${formatNumber(val)} (${pct}%)`;
              },
            },
          },
        },
      },
      plugins: [centerTextPlugin],
    });

    const legendEl = document.getElementById('an-class-legend');
    legendEl.innerHTML = labels.map((lbl, idx) => {
      const pct = ((values[idx] / total) * 100).toFixed(1);
      return `
        <div class="subpanel flex items-center justify-between rounded px-2 py-1">
          <span class="flex items-center gap-1.5 text-[#9ca3af]">
            <span class="h-2 w-2 rounded-full" style="background:${colors[idx]}"></span>
            ${lbl.split(' ')[0]}
          </span>
          <span class="font-medium text-white">${pct}%</span>
        </div>
      `;
    }).join('');
  }

  function renderSpeedDensityChart(payload) {
    destroyChart('speedDensity');
    const ctx = document.getElementById('chart-speed-density').getContext('2d');
    const pts = payload.speed_vs_density || [];

    const scatterData = pts.map((p) => ({
      x: p.pcu,
      y: p.speed_kmh,
      label: p.label,
      vehicles: p.vehicles,
    }));

    const sorted = [...scatterData].sort((a, b) => a.x - b.x);
    const trendData = [];
    if (sorted.length >= 4) {
      const numBins = Math.min(10, Math.max(4, Math.floor(sorted.length / 5)));
      const minX = sorted[0].x;
      const maxX = sorted[sorted.length - 1].x;
      const step = (maxX - minX) / numBins || 1;
      for (let b = 0; b < numBins; b++) {
        const lo = minX + b * step;
        const hi = b === numBins - 1 ? maxX + 0.01 : lo + step;
        const inBin = sorted.filter((p) => p.x >= lo && p.x < hi);
        if (inBin.length > 0) {
          const avgX = inBin.reduce((s, p) => s + p.x, 0) / inBin.length;
          const avgY = inBin.reduce((s, p) => s + p.y, 0) / inBin.length;
          trendData.push({ x: Number(avgX.toFixed(1)), y: Number(avgY.toFixed(1)) });
        }
      }
    }

    charts.speedDensity = new Chart(ctx, {
      type: 'scatter',
      data: {
        datasets: [
          {
            label: 'Observed Road Speed',
            data: scatterData,
            backgroundColor: 'rgba(52, 211, 153, 0.52)',
            borderColor: 'rgba(52, 211, 153, 0.85)',
            pointRadius: 4,
            pointHoverRadius: 6,
          },
          {
            label: 'Speed Trend',
            type: 'line',
            data: trendData,
            borderColor: '#fb7185',
            borderWidth: 2.6,
            tension: 0.35,
            pointRadius: 3,
            pointBackgroundColor: '#fb7185',
            fill: false,
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
          legend: {
            position: 'top',
            align: 'end',
            labels: { boxWidth: 10, usePointStyle: true, color: '#cbd5e1', font: { size: 11 } },
          },
          tooltip: {
            backgroundColor: 'rgba(10, 16, 30, 0.95)',
            borderColor: 'rgba(148, 163, 184, 0.25)',
            borderWidth: 1,
            callbacks: {
              label(item) {
                const raw = item.raw;
                if (raw.label) {
                  return ` [${raw.label}] Density: ${raw.x} PCU · Speed: ${raw.y} km/h (${raw.vehicles} veh)`;
                }
                return ` Trend: ${raw.x} PCU → ${raw.y} km/h`;
              },
            },
          },
        },
        scales: {
          x: {
            title: { display: true, text: 'Traffic Density (PCU Load)', color: '#94a3b8', font: { size: 11 } },
            grid: { color: 'rgba(148, 163, 184, 0.08)' },
            ticks: { font: { size: 10, family: "'JetBrains Mono', monospace" } },
          },
          y: {
            beginAtZero: true,
            title: { display: true, text: 'Average Road Speed (km/h)', color: '#94a3b8', font: { size: 11 } },
            grid: { color: 'rgba(148, 163, 184, 0.08)' },
            ticks: { font: { size: 10, family: "'JetBrains Mono', monospace" } },
          },
        },
      },
    });
  }

  function renderImpactCard(payload) {
    const imp = payload.impact_projection;
    if (!imp) return;

    const s = currentScale;
    const dailyHrs = imp.daily.commuter_hours_saved * s;
    const annualHrs = imp.annual.commuter_hours_saved * s;
    const dailyLiters = imp.daily.fuel_saved_liters * s;
    const dailyNpr = imp.daily.fuel_saved_npr * s;
    const annualNpr = imp.annual.fuel_saved_npr * s;
    const dailyCo2Kg = imp.daily.co2_avoided_kg * s;
    const annualCo2Tonnes = imp.annual.co2_avoided_tonnes * s;

    document.getElementById('impact-subtitle').textContent =
      s === 1
        ? `1 Intersection (~${formatNumber(imp.estimated_daily_vehicles)} veh/day)`
        : `${s} Kathmandu Chowks (~${formatCompact(imp.estimated_daily_vehicles * s)} veh/day)`;

    document.getElementById('impact-daily-hours').textContent = `${formatNumber(dailyHrs, 0)} hrs`;
    document.getElementById('impact-annual-hours').textContent = formatCompact(annualHrs);

    document.getElementById('impact-daily-npr').textContent = `NPR ${formatCompact(dailyNpr)}`;
    document.getElementById('impact-daily-liters').textContent = `${formatNumber(dailyLiters, 0)} L / day`;
    document.getElementById('impact-annual-npr').textContent = `NPR ${formatCompact(annualNpr)}`;

    document.getElementById('impact-daily-co2').textContent =
      dailyCo2Kg >= 1000 ? `${(dailyCo2Kg / 1000).toFixed(2)} t` : `${formatNumber(dailyCo2Kg, 0)} kg`;
    document.getElementById('impact-annual-co2').textContent = `${formatNumber(annualCo2Tonnes, 1)} t`;

    const zonesStrip = document.getElementById('an-zones-strip');
    const zones = payload.zones || [];
    zonesStrip.innerHTML = zones.map((z) => `
      <div class="subpanel rounded-md px-3 py-2">
        <div class="flex items-center justify-between">
          <span class="text-[11px] font-medium text-[#e6e9ef]">${z.zone}</span>
          <span class="font-mono text-[10px] font-medium text-emerald-400">Green ${z.recommended_green_sec}s</span>
        </div>
        <div class="mt-1 flex justify-between font-mono text-[10px] text-[#8b94a3]">
          <span>Avg PCU: ${z.avg_pcu}</span>
          <span>Avg Speed: ${z.avg_speed_kmh} km/h</span>
        </div>
      </div>
    `).join('');
  }

  function renderAnalytics(payload) {
    lastPayload = payload;
    const emptyEl = document.getElementById('analytics-empty');
    const contentEl = document.getElementById('analytics-content');

    if (!payload.available) {
      emptyEl.classList.remove('hidden');
      contentEl.classList.add('hidden');
      return;
    }

    emptyEl.classList.add('hidden');
    contentEl.classList.remove('hidden');

    document.getElementById('analytics-title').textContent = payload.dataset_title;
    document.getElementById('btn-download-csv').href = `/api/telemetry/download?source=${payload.source}`;

    const kpis = payload.kpis;
    document.getElementById('an-kpi-peak-window').textContent = kpis.peak_window;
    document.getElementById('an-kpi-peak-sub').textContent = payload.is_24h
      ? 'Morning (09-11) & Evening (16-19) peaks'
      : 'Peak second in CCTV clip';
    document.getElementById('an-kpi-peak-pcu').textContent = `${kpis.peak_pcu_load} PCU`;
    document.getElementById('an-kpi-bike-share').textContent = `${kpis.motorbike_share_pct}%`;
    document.getElementById('an-kpi-peak-speed').textContent = `${kpis.peak_speed_kmh} km/h`;
    document.getElementById('an-kpi-overall-speed').textContent = `Overall avg: ${kpis.avg_speed_overall_kmh} km/h`;

    const peakBadges = document.getElementById('an-peak-badges');
    peakBadges.innerHTML = (kpis.congestion_windows || []).map((w) => `
      <span class="subpanel rounded px-1.5 py-0.5 font-mono text-[10px] text-[#c9d1dc]">${w}</span>
    `).join('');

    const imp = payload.impact_projection;
    if (imp && imp.percentages) {
      const p = imp.percentages;
      document.getElementById('an-pct-wait').textContent = `-${p.wait_time_reduction_pct}%`;
      document.getElementById('an-pct-wait-sub').textContent =
        `${imp.baseline_wait_sec}s → ${imp.adaptive_wait_sec}s avg wait`;
      document.getElementById('an-pct-co2').textContent = `-${p.co2_reduction_pct}%`;
      document.getElementById('an-pct-co2-sub').textContent =
        `${formatNumber(imp.daily.co2_avoided_kg, 0)} kg avoided/day`;
      document.getElementById('an-pct-fuel').textContent = `-${p.fuel_reduction_pct}%`;
      document.getElementById('an-pct-fuel-sub').textContent =
        `NPR ${formatCompact(imp.daily.fuel_saved_npr)} saved/day`;
      document.getElementById('an-pct-throughput').textContent = `+${p.throughput_gain_pct}%`;
      document.getElementById('an-pct-throughput-sub').textContent =
        `${formatNumber(imp.estimated_daily_vehicles)} veh/day capacity`;
    }

    const actionsEl = document.getElementById('an-actions-grid');
    if (actionsEl) {
      const actions = payload.data_actions || [];
      actionsEl.innerHTML = actions.map((item) => `
        <div class="subpanel rounded-md p-3">
          <div class="flex items-center justify-between gap-2">
            <span class="text-[10px] uppercase tracking-wider text-[#8b94a3]">${item.category}</span>
            <span class="font-mono text-[11px] font-medium text-emerald-400">${item.metric}</span>
          </div>
          <div class="mt-1 text-xs font-semibold text-white">${item.title}</div>
          <p class="mt-1.5 text-[11px] leading-relaxed text-[#9ca3af]">${item.detail}</p>
        </div>
      `).join('');
    }

    const schedBody = document.getElementById('an-schedule-tbody');
    if (schedBody) {
      const sched = payload.time_of_day_schedule || [];
      schedBody.innerHTML = sched.map((row) => {
        const splitText = Object.entries(row.green_splits || {})
          .map(([z, sec]) => `${z.split('(')[0].trim()}: ${sec}s`)
          .join(' · ');
        return `
          <tr class="hover:bg-[#171b22]">
            <td class="px-3 py-2">
              <div class="font-sans text-xs font-medium text-white">${row.period}</div>
              <div class="text-[10px] text-[#6b7280]">${row.hours}</div>
            </td>
            <td class="px-3 py-2 text-[#c9d1dc]">${row.avg_speed_kmh} km/h</td>
            <td class="px-3 py-2 text-emerald-400">${splitText}</td>
          </tr>
        `;
      }).join('');
    }

    renderVolumeChart(payload);
    renderClassDoughnutChart(payload);
    renderSpeedDensityChart(payload);
    renderImpactCard(payload);
  }

  function updateSourceButtons(source) {
    document.querySelectorAll('.analytics-src-btn').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.source === source);
    });
  }

  async function loadSource(source) {
    currentSource = source;
    updateSourceButtons(source);
    try {
      const res = await fetch(`/api/telemetry?source=${encodeURIComponent(source)}`);
      const payload = await res.json();
      hasLoadedOnce = true;
      renderAnalytics(payload);
    } catch (err) {
      console.error(err);
    }
  }

  document.querySelectorAll('.analytics-src-btn').forEach((btn) => {
    btn.addEventListener('click', () => loadSource(btn.dataset.source));
  });

  document.querySelectorAll('.impact-scale-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      currentScale = Number(btn.dataset.scale) || 1;
      document.querySelectorAll('.impact-scale-btn').forEach((b) => {
        b.classList.toggle('active', b === btn);
      });
      if (lastPayload && lastPayload.available) {
        renderImpactCard(lastPayload);
      }
    });
  });

  document.getElementById('btn-jump-cv').addEventListener('click', () => {
    if (window.switchCommandTab) window.switchCommandTab('cv');
  });

  document.getElementById('btn-back-sample').addEventListener('click', () => {
    loadSource('sample');
  });

  window.NepalAnalytics = {
    loadSource,
    ensureLoaded() {
      if (!hasLoadedOnce) {
        loadSource(currentSource);
      }
    },
  };
})();
