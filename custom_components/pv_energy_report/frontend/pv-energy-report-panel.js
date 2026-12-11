/* PV Energy Report Sidebar Panel (zero external runtime dependencies) */

const PRESETS = [
  { key: "day", label: "Tag" },
  { key: "month", label: "Monat" },
  { key: "year", label: "Jahr" },
  { key: "since_commissioning", label: "Seit Inbetriebnahme" },
  { key: "custom", label: "Benutzerdefiniert" },
];

const CHART_CATEGORIES = [
  { key: "heat_pump", label: "Wärmepumpe", color: "#ef6c00" },
  { key: "ev", label: "Elektroauto", color: "#1e88e5" },
  { key: "other_total", label: "Andere Verbraucher", color: "#8e24aa" },
  { key: "residual", label: "Übriger Haushalt", color: "#78909c" },
];

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function fmtNum(val, digits = 2) {
  return Number(val || 0).toLocaleString("de-DE", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

class PvEnergyReportPanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._hass = null;
    this._narrow = false;
    this._activeTab = "report";
    this._preset = "month";
    this._startDate = "";
    this._endDate = "";
    this._report = null;
    this._admin = null;
    this._expandOther = true;
    this._showWarnings = false;
    this._csvPreview = null;
    this._csvText = "";
    this._statusMsg = "";
    this._errorMsg = "";
    this._initialized = false;
  }

  set hass(hass) {
    const firstAttach = !this._hass && Boolean(hass);
    this._hass = hass;
    if (firstAttach && !this._initialized) {
      this._initialized = true;
      this._loadAll();
    }
  }

  set narrow(val) {
    this._narrow = Boolean(val);
    this._render();
  }

  async _loadAll() {
    await Promise.all([this._loadReport(), this._loadAdmin()]);
    this._render();
  }

  async _loadReport() {
    if (!this._hass) return;
    try {
      const payload = {
        type: "pv_energy_report/get_report",
        preset: this._preset,
      };
      if (this._preset === "custom") {
        if (this._startDate) payload.start_date = this._startDate;
        if (this._endDate) payload.end_date = this._endDate;
      }
      this._report = await this._hass.callWS(payload);
      this._errorMsg = "";
    } catch (err) {
      this._errorMsg = err?.message || "Fehler beim Laden des Reports.";
    }
  }

  async _loadAdmin() {
    if (!this._hass) return;
    try {
      this._admin = await this._hass.callWS({ type: "pv_energy_report/get_admin_data" });
    } catch (err) {
      this._errorMsg = err?.message || "Fehler beim Laden der Verwaltungsdaten.";
    }
  }

  async _exportCsv() {
    if (!this._hass) return;
    try {
      const payload = {
        type: "pv_energy_report/export_csv",
        preset: this._preset,
      };
      if (this._preset === "custom") {
        if (this._startDate) payload.start_date = this._startDate;
        if (this._endDate) payload.end_date = this._endDate;
      }
      const res = await this._hass.callWS(payload);
      const blob = new Blob(["\ufeff" + res.csv_content], {
        type: "text/csv;charset=utf-8;",
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = res.filename || "pv_energy_report.csv";
      link.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      this._errorMsg = err?.message || "CSV-Export fehlgeschlagen.";
      this._render();
    }
  }

  _buildChartSvg(series) {
    if (!series || series.length === 0) {
      return `<div class="empty-state">Noch keine Verbrauchsdaten im gewählten Zeitraum.</div>`;
    }

    const width = 760;
    const height = 240;
    const padL = 48;
    const padR = 16;
    const padT = 16;
    const padB = 34;
    const plotW = width - padL - padR;
    const plotH = height - padT - padB;

    const totals = series.map((pt) =>
      CHART_CATEGORIES.reduce(
        (sum, cat) => sum + Number(pt.categories?.[cat.key]?.total_kwh || 0),
        0
      )
    );
    const maxVal = Math.max(1, ...totals);
    const barSlotW = plotW / series.length;
    const barW = Math.max(4, Math.min(34, barSlotW * 0.68));

    const gridLines = [0, 0.25, 0.5, 0.75, 1]
      .map((frac) => {
        const y = padT + plotH * (1 - frac);
        const val = maxVal * frac;
        return `
          <line x1="${padL}" y1="${y.toFixed(1)}" x2="${width - padR}" y2="${y.toFixed(1)}"
                stroke="var(--divider-color, #ddd)" stroke-dasharray="3 3" />
          <text x="${padL - 6}" y="${(y + 4).toFixed(1)}" text-anchor="end"
                font-size="10" fill="var(--secondary-text-color, #666)">${fmtNum(val, 1)}</text>
        `;
      })
      .join("");

    const labelStep = Math.max(1, Math.ceil(series.length / 12));
    const bars = series
      .map((pt, idx) => {
        const x = padL + idx * barSlotW + (barSlotW - barW) / 2;
        let currentY = padT + plotH;
        const rects = CHART_CATEGORIES.map((cat) => {
          const metrics = pt.categories?.[cat.key];
          const val = Number(metrics?.total_kwh || 0);
          const pv = Number(metrics?.pv_kwh || 0);
          if (val <= 0) return "";
          const h = (val / maxVal) * plotH;
          currentY -= h;
          return `
            <rect x="${x.toFixed(1)}" y="${currentY.toFixed(1)}" width="${barW.toFixed(1)}" height="${h.toFixed(1)}"
                  fill="${cat.color}" rx="1.5">
              <title>${escapeHtml(pt.label)} – ${escapeHtml(cat.label)}: ${fmtNum(val, 2)} kWh (PV: ${fmtNum(pv, 2)} kWh)</title>
            </rect>
          `;
        }).join("");

        const showLabel = idx % labelStep === 0;
        const xText = showLabel
          ? `<text x="${(x + barW / 2).toFixed(1)}" y="${height - 10}" text-anchor="middle"
                   font-size="10" fill="var(--secondary-text-color, #666)">${escapeHtml(pt.label)}</text>`
          : "";
        return rects + xText;
      })
      .join("");

    const legend = CHART_CATEGORIES.map(
      (c) => `
      <span class="legend-item">
        <span class="legend-dot" style="background:${c.color}"></span>
        ${escapeHtml(c.label)}
      </span>`
    ).join("");

    return `
      <div class="chart-wrap">
        <svg viewBox="0 0 ${width} ${height}" class="chart-svg" role="img" aria-label="Verbrauchsverlauf">
          ${gridLines}
          ${bars}
        </svg>
        <div class="legend">${legend}</div>
      </div>
    `;
  }

  _renderReportTab() {
    const r = this._report;
    const presetButtons = PRESETS.map(
      (p) => `
      <button class="chip ${this._preset === p.key ? "active" : ""}" data-preset="${p.key}">
        ${escapeHtml(p.label)}
      </button>`
    ).join("");

    const customControls =
      this._preset === "custom"
        ? `
      <div class="custom-dates">
        <label>Von <input type="date" id="custom-start" value="${escapeHtml(this._startDate || r?.period_start || "")}"></label>
        <label>Bis <input type="date" id="custom-end" value="${escapeHtml(this._endDate || r?.period_end || "")}"></label>
        <button class="btn" id="apply-custom">Anwenden</button>
      </div>`
        : "";

    if (!r) {
      return `
        <div class="toolbar">${presetButtons}</div>
        ${customControls}
        <div class="card">Lade Auswertung...</div>
      `;
    }

    const a = r.amortization;
    const rowsHtml = r.categories
      .map((cat) => {
        const hasChildren = cat.children && cat.children.length > 0;
        const toggleBtn = hasChildren
          ? `<button class="expand-btn" id="toggle-other">${this._expandOther ? "▾" : "▸"}</button>`
          : "";
        const mainRow = `
          <tr class="${cat.key === "total_house" ? "row-total" : ""}">
            <td>${toggleBtn}<strong>${escapeHtml(cat.label)}</strong></td>
            <td class="num">${fmtNum(cat.total_kwh, 2)} kWh</td>
            <td class="num pv-col">${fmtNum(cat.pv_kwh, 2)} kWh</td>
            <td class="num">${fmtNum(cat.grid_kwh, 2)} kWh</td>
            <td class="num">${fmtNum(cat.pv_share_pct, 1)} %</td>
            <td class="num">${fmtNum(cat.savings_eur, 2)} €</td>
          </tr>`;

        const childrenRows =
          hasChildren && this._expandOther
            ? cat.children
                .map(
                  (ch) => `
              <tr class="row-child">
                <td class="child-label">↳ ${escapeHtml(ch.label)}</td>
                <td class="num">${fmtNum(ch.total_kwh, 2)} kWh</td>
                <td class="num pv-col">${fmtNum(ch.pv_kwh, 2)} kWh</td>
                <td class="num">${fmtNum(ch.grid_kwh, 2)} kWh</td>
                <td class="num">${fmtNum(ch.pv_share_pct, 1)} %</td>
                <td class="num">${fmtNum(ch.savings_eur, 2)} €</td>
              </tr>`
                )
                .join("")
            : "";

        return mainRow + childrenRows;
      })
      .join("");

    const warningsHtml =
      r.warnings && r.warnings.length > 0
        ? `
      <div class="card warning-card">
        <div class="card-head">
          <span>Diagnosehinweise (${r.warnings.length})</span>
          <button class="btn-link" id="toggle-warnings">${this._showWarnings ? "Ausblenden" : "Anzeigen"}</button>
        </div>
        ${
          this._showWarnings
            ? `<ul class="warning-list">${r.warnings
                .map((w) => `<li><strong>${escapeHtml(w.code)}:</strong> ${escapeHtml(w.message)}</li>`)
                .join("")}</ul>`
            : ""
        }
      </div>`
        : "";

    return `
      <div class="toolbar">
        <div class="presets">${presetButtons}</div>
        <button class="btn" id="export-csv">CSV-Export</button>
      </div>
      ${customControls}
      <div class="subinfo">
        Zeitraum: <strong>${escapeHtml(r.period_start)}</strong> bis <strong>${escapeHtml(r.period_end)}</strong>
        · PV-Direkt: <strong>${fmtNum(r.pv_direct_kwh, 2)} kWh</strong>
        · PV-Batterie: <strong>${fmtNum(r.pv_battery_kwh, 2)} kWh</strong>
        · Netzeinspeisung: <strong>${fmtNum(r.grid_export_kwh, 2)} kWh</strong>
      </div>

      <div class="card">
        <div class="card-title">PV-Amortisation (seit ${escapeHtml(a.commissioning_date)})</div>
        <div class="kpi-grid">
          <div class="kpi">
            <div class="kpi-label">Netto-Investition</div>
            <div class="kpi-val">${fmtNum(a.net_investment_eur, 2)} €</div>
          </div>
          <div class="kpi">
            <div class="kpi-label">Netto-Gesamtertrag</div>
            <div class="kpi-val">${fmtNum(a.net_yield_eur, 2)} €</div>
            <div class="kpi-sub">Einsparung ${fmtNum(a.import_savings_eur, 2)} € + Einspeisung ${fmtNum(a.feedin_revenue_eur, 2)} €</div>
          </div>
          <div class="kpi">
            <div class="kpi-label">Amortisationsgrad</div>
            <div class="kpi-val">${fmtNum(a.amortization_pct, 1)} %</div>
            <div class="kpi-sub">Restbetrag: ${fmtNum(a.remaining_eur, 2)} €</div>
          </div>
          <div class="kpi">
            <div class="kpi-label">Prognose Amortisation</div>
            <div class="kpi-val">${a.is_amortized ? "Amortisiert" : escapeHtml(a.estimated_amortization_date || "–")}</div>
            <div class="kpi-sub">Ø ${fmtNum(a.avg_monthly_net_yield_eur, 2)} € / Monat (12M)</div>
          </div>
        </div>
        <div class="progress-track">
          <div class="progress-fill" style="width:${Math.min(100, Math.max(0, a.amortization_pct))}%"></div>
        </div>
      </div>

      <div class="card">
        <div class="card-title">Verbrauchsaufschlüsselung (Gesamt vs. PV)</div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Kategorie</th>
                <th class="num">Total</th>
                <th class="num">PV-Verbrauch</th>
                <th class="num">Netzbezug</th>
                <th class="num">PV-Anteil</th>
                <th class="num">Einsparung</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="card-title">Zeitverlauf nach Verbrauchskategorie (kWh)</div>
        ${this._buildChartSvg(r.series)}
      </div>

      ${warningsHtml}
    `;
  }

  _renderAdminTab() {
    const adm = this._admin || {
      tariffs: [],
      starting_balances: [],
      other_consumers: [],
      commissioning_date: "",
    };

    const consumerOptions = [
      `<option value="heat_pump">Wärmepumpe (Bosch HomeCom)</option>`,
      `<option value="ev">Elektroauto (go-e)</option>`,
      ...(adm.other_consumers || []).map(
        (sc) => `<option value="other:${escapeHtml(sc.consumer_id)}">Andere: ${escapeHtml(sc.name)}</option>`
      ),
      `<option value="house_balance">Haus-Gesamtbilanz (FEMS)</option>`,
    ].join("");

    const tariffRows = (adm.tariffs || [])
      .map(
        (t, idx) => `
      <tr data-tariff-idx="${idx}">
        <td><input type="date" class="t-date" value="${escapeHtml(t.valid_from)}"></td>
        <td><input type="number" step="0.001" class="t-imp" value="${escapeHtml(t.import_price_eur)}"></td>
        <td><input type="number" step="0.001" class="t-exp" value="${escapeHtml(t.feedin_price_eur)}"></td>
        <td><button class="btn-danger remove-tariff" data-idx="${idx}">✕</button></td>
      </tr>`
      )
      .join("");

    const balanceCats = [
      { key: "total_house", label: "Gesamtverbrauch" },
      { key: "heat_pump", label: "Wärmepumpe" },
      { key: "ev", label: "Elektroauto" },
      { key: "other_total", label: "Andere Verbraucher" },
    ];
    const balMap = Object.fromEntries((adm.starting_balances || []).map((b) => [b.category_key, b]));
    const balanceRows = balanceCats
      .map((c) => {
        const b = balMap[c.key] || {
          total_kwh: 0,
          pv_kwh: 0,
          import_savings_eur: 0,
          feedin_revenue_eur: 0,
        };
        return `
      <tr data-bal-key="${c.key}">
        <td>${escapeHtml(c.label)}</td>
        <td><input type="number" step="0.1" class="b-tot" value="${escapeHtml(b.total_kwh)}"></td>
        <td><input type="number" step="0.1" class="b-pv" value="${escapeHtml(b.pv_kwh)}"></td>
        <td><input type="number" step="0.01" class="b-sav" value="${escapeHtml(b.import_savings_eur)}"></td>
        <td><input type="number" step="0.01" class="b-feed" value="${escapeHtml(b.feedin_revenue_eur)}"></td>
      </tr>`;
      })
      .join("");

    const previewHtml = this._csvPreview
      ? `
      <div class="preview-box">
        <div><strong>Vorschau:</strong> ${this._csvPreview.count} Datensätze (${fmtNum(this._csvPreview.total_kwh, 2)} kWh), übersprungen: ${this._csvPreview.skipped_rows}</div>
        ${
          this._csvPreview.errors?.length
            ? `<div class="err">${this._csvPreview.errors.map(escapeHtml).join("<br>")}</div>`
            : ""
        }
      </div>`
      : "";

    return `
      <div class="admin-grid">
        <div class="card">
          <div class="card-title">Bosch HomeCom – Manuelle App-Eingabe</div>
          <p class="hint">Für Monats- (<code>YYYY-MM</code>) oder Tageswerte (<code>YYYY-MM-DD</code>) aus der Bosch HomeCom App.</p>
          <div class="form-row">
            <label>Zeitraum (YYYY-MM oder YYYY-MM-DD)
              <input type="text" id="manual-period" placeholder="2026-11">
            </label>
            <label>Verbrauch (kWh)
              <input type="number" step="0.1" id="manual-kwh" placeholder="320.5">
            </label>
            <label>Verbraucher
              <select id="manual-consumer">${consumerOptions}</select>
            </label>
            <label>Modus
              <select id="manual-mode">
                <option value="overwrite">Zeitraum überschreiben</option>
                <option value="fill_gaps">Nur Lücken füllen</option>
              </select>
            </label>
          </div>
          <button class="btn primary" id="save-manual">App-Wert speichern</button>
        </div>

        <div class="card">
          <div class="card-title">CSV-Import (go-e Sessions / Generisch)</div>
          <p class="hint">Importiert Ladesessions aus dem <em>go-e Charging Session Export Portal</em> (Deduplizierung per Session-ID) oder Tages-/Monats-CSVs.</p>
          <div class="form-row">
            <label>Import-Typ
              <select id="csv-type">
                <option value="goe_sessions">go-e Charging Session Export (CSV)</option>
                <option value="generic">Generisches Tages-/Monats-CSV (FEMS/Bosch)</option>
              </select>
            </label>
            <label>Ziel-Verbraucher (nur Generisch)
              <select id="csv-consumer">${consumerOptions}</select>
            </label>
            <label>Modus
              <select id="csv-mode">
                <option value="fill_gaps">Nur Lücken füllen (Standard)</option>
                <option value="overwrite">Zeitraum überschreiben</option>
              </select>
            </label>
            <label>CSV-Datei wählen
              <input type="file" id="csv-file" accept=".csv,.txt">
            </label>
          </div>
          <div class="btn-row">
            <button class="btn" id="preview-csv">Vorschau prüfen</button>
            <button class="btn primary" id="run-csv">Import ausführen</button>
          </div>
          ${previewHtml}
        </div>

        <div class="card">
          <div class="card-title">Tarifperioden</div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Gültig ab</th>
                  <th>Bezug (€/kWh)</th>
                  <th>Einspeisung (€/kWh)</th>
                  <th></th>
                </tr>
              </thead>
              <tbody id="tariff-body">${tariffRows}</tbody>
            </table>
          </div>
          <div class="btn-row">
            <button class="btn" id="add-tariff">+ Tarifperiode</button>
            <button class="btn primary" id="save-tariffs">Tarife speichern</button>
          </div>
        </div>

        <div class="card">
          <div class="card-title">HA-Langzeitstatistiken Backfill</div>
          <p class="hint">Übernimmt vorhandene stündliche Statistiken aus dem Home-Assistant-Recorder (FEMS, go-e live, Govee, Midea).</p>
          <div class="form-row">
            <label>Startdatum <input type="date" id="bf-start" value="${escapeHtml(adm.commissioning_date || "")}"></label>
            <label>Enddatum <input type="date" id="bf-end" value="${new Date().toISOString().slice(0, 10)}"></label>
            <label>Modus
              <select id="bf-mode">
                <option value="fill_gaps">Nur Lücken füllen</option>
                <option value="overwrite">Überschreiben</option>
              </select>
            </label>
          </div>
          <button class="btn primary" id="run-backfill">HA-Statistiken einlesen</button>
        </div>

        <div class="card full-span">
          <div class="card-title">Start-Salden (vor digitaler Aufzeichnung)</div>
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Kategorie</th>
                  <th>Total (kWh)</th>
                  <th>PV (kWh)</th>
                  <th>Einsparung (€)</th>
                  <th>Einspeisung (€)</th>
                </tr>
              </thead>
              <tbody id="balance-body">${balanceRows}</tbody>
            </table>
          </div>
          <div class="btn-row">
            <button class="btn primary" id="save-balances">Start-Salden speichern</button>
          </div>
        </div>
      </div>
    `;
  }

  _bindEvents() {
    const root = this.shadowRoot;
    root.querySelector("#tab-report")?.addEventListener("click", () => {
      this._activeTab = "report";
      this._render();
    });
    root.querySelector("#tab-admin")?.addEventListener("click", () => {
      this._activeTab = "admin";
      this._render();
    });
    root.querySelector("#menu-btn")?.addEventListener("click", () => {
      this.dispatchEvent(new CustomEvent("hass-toggle-menu", { bubbles: true, composed: true }));
    });

    root.querySelectorAll("[data-preset]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        this._preset = btn.getAttribute("data-preset");
        if (this._preset !== "custom") {
          await this._loadReport();
        }
        this._render();
      });
    });

    root.querySelector("#apply-custom")?.addEventListener("click", async () => {
      this._startDate = root.querySelector("#custom-start")?.value || "";
      this._endDate = root.querySelector("#custom-end")?.value || "";
      await this._loadReport();
      this._render();
    });

    root.querySelector("#export-csv")?.addEventListener("click", () => this._exportCsv());
    root.querySelector("#toggle-other")?.addEventListener("click", () => {
      this._expandOther = !this._expandOther;
      this._render();
    });
    root.querySelector("#toggle-warnings")?.addEventListener("click", () => {
      this._showWarnings = !this._showWarnings;
      this._render();
    });

    // Admin events
    root.querySelector("#save-manual")?.addEventListener("click", async () => {
      try {
        const res = await this._hass.callWS({
          type: "pv_energy_report/add_manual_entry",
          period: root.querySelector("#manual-period").value,
          total_kwh: parseFloat(root.querySelector("#manual-kwh").value),
          consumer_key: root.querySelector("#manual-consumer").value,
          mode: root.querySelector("#manual-mode").value,
        });
        this._statusMsg = `App-Wert gespeichert (${fmtNum(res.kwh_added, 2)} kWh).`;
        this._errorMsg = "";
        await this._loadAll();
      } catch (err) {
        this._errorMsg = err?.message || "Fehler beim Speichern.";
        this._render();
      }
    });

    root.querySelector("#csv-file")?.addEventListener("change", (ev) => {
      const file = ev.target.files?.[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        this._csvText = String(reader.result || "");
        this._csvPreview = null;
        this._statusMsg = `Datei geladen: ${file.name}`;
        this._render();
      };
      reader.readAsText(file);
    });

    const handleCsv = async (dryRun) => {
      if (!this._csvText) {
        this._errorMsg = "Bitte zuerst eine CSV-Datei auswählen.";
        this._render();
        return;
      }
      try {
        const res = await this._hass.callWS({
          type: "pv_energy_report/import_csv",
          import_type: root.querySelector("#csv-type").value,
          consumer_key: root.querySelector("#csv-consumer").value,
          mode: root.querySelector("#csv-mode").value,
          csv_text: this._csvText,
          dry_run: dryRun,
        });
        if (dryRun) {
          this._csvPreview = res;
          this._statusMsg = "";
          this._render();
        } else {
          this._csvPreview = null;
          this._statusMsg = `Import abgeschlossen: ${res.imported} importiert (${fmtNum(res.kwh_added, 2)} kWh).`;
          await this._loadAll();
        }
      } catch (err) {
        this._errorMsg = err?.message || "CSV-Import fehlgeschlagen.";
        this._render();
      }
    };
    root.querySelector("#preview-csv")?.addEventListener("click", () => handleCsv(true));
    root.querySelector("#run-csv")?.addEventListener("click", () => handleCsv(false));

    root.querySelector("#add-tariff")?.addEventListener("click", () => {
      if (!this._admin) return;
      this._admin.tariffs.push({
        valid_from: new Date().toISOString().slice(0, 10),
        import_price_eur: 0.32,
        feedin_price_eur: 0.082,
      });
      this._render();
    });

    root.querySelectorAll(".remove-tariff").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.getAttribute("data-idx"));
        this._admin.tariffs.splice(idx, 1);
        this._render();
      });
    });

    root.querySelector("#save-tariffs")?.addEventListener("click", async () => {
      const tariffs = [...root.querySelectorAll("#tariff-body tr")].map((tr) => ({
        valid_from: tr.querySelector(".t-date").value,
        import_price_eur: parseFloat(tr.querySelector(".t-imp").value),
        feedin_price_eur: parseFloat(tr.querySelector(".t-exp").value),
      }));
      try {
        await this._hass.callWS({ type: "pv_energy_report/save_tariffs", tariffs });
        this._statusMsg = "Tarifperioden gespeichert.";
        this._errorMsg = "";
        await this._loadAll();
      } catch (err) {
        this._errorMsg = err?.message || "Fehler beim Speichern der Tarife.";
        this._render();
      }
    });

    root.querySelector("#run-backfill")?.addEventListener("click", async () => {
      try {
        const res = await this._hass.callWS({
          type: "pv_energy_report/run_ha_backfill",
          start_date: root.querySelector("#bf-start").value,
          end_date: root.querySelector("#bf-end").value,
          mode: root.querySelector("#bf-mode").value,
        });
        this._statusMsg = `HA-Backfill abgeschlossen: ${res.slots_written} Intervalle (${fmtNum(res.kwh_added, 2)} kWh).`;
        await this._loadAll();
      } catch (err) {
        this._errorMsg = err?.message || "Backfill fehlgeschlagen.";
        this._render();
      }
    });

    root.querySelector("#save-balances")?.addEventListener("click", async () => {
      const balances = [...root.querySelectorAll("#balance-body tr")].map((tr) => ({
        category_key: tr.getAttribute("data-bal-key"),
        total_kwh: parseFloat(tr.querySelector(".b-tot").value || 0),
        pv_kwh: parseFloat(tr.querySelector(".b-pv").value || 0),
        import_savings_eur: parseFloat(tr.querySelector(".b-sav").value || 0),
        feedin_revenue_eur: parseFloat(tr.querySelector(".b-feed").value || 0),
      }));
      try {
        await this._hass.callWS({ type: "pv_energy_report/save_starting_balances", balances });
        this._statusMsg = "Start-Salden gespeichert.";
        await this._loadAll();
      } catch (err) {
        this._errorMsg = err?.message || "Fehler beim Speichern der Start-Salden.";
        this._render();
      }
    });
  }

  _render() {
    const statusBanner = this._statusMsg
      ? `<div class="banner ok">${escapeHtml(this._statusMsg)}</div>`
      : "";
    const errorBanner = this._errorMsg
      ? `<div class="banner err">${escapeHtml(this._errorMsg)}</div>`
      : "";

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          min-height: 100vh;
          background: var(--primary-background-color, #f5f5f5);
          color: var(--primary-text-color, #212121);
          font-family: var(--paper-font-body1_-_font-family, Roboto, sans-serif);
        }
        .header {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 12px;
          padding: 12px 20px;
          background: var(--app-header-background-color, var(--primary-color, #03a9f4));
          color: var(--app-header-text-color, #fff);
        }
        .header-left { display: flex; align-items: center; gap: 10px; font-size: 18px; font-weight: 500; }
        .tabs { display: flex; gap: 8px; }
        .tab-btn {
          background: rgba(255,255,255,0.16);
          color: inherit;
          border: none;
          border-radius: 16px;
          padding: 6px 14px;
          cursor: pointer;
          font-weight: 500;
        }
        .tab-btn.active { background: #fff; color: #1976d2; }
        .content { max-width: 1180px; margin: 0 auto; padding: 16px; }
        .toolbar { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 8px; margin-bottom: 12px; }
        .presets { display: flex; flex-wrap: wrap; gap: 6px; }
        .chip, .btn {
          border: 1px solid var(--divider-color, #ccc);
          background: var(--card-background-color, #fff);
          color: var(--primary-text-color, #212121);
          border-radius: 16px;
          padding: 6px 12px;
          cursor: pointer;
          font-size: 13px;
        }
        .chip.active, .btn.primary {
          background: var(--primary-color, #03a9f4);
          color: #fff;
          border-color: var(--primary-color, #03a9f4);
        }
        .btn-danger {
          background: transparent;
          border: none;
          color: #c62828;
          cursor: pointer;
          font-size: 14px;
        }
        .btn-link { background: none; border: none; color: var(--primary-color, #03a9f4); cursor: pointer; }
        .custom-dates { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; margin-bottom: 12px; }
        .subinfo { font-size: 13px; color: var(--secondary-text-color, #666); margin-bottom: 12px; }
        .card {
          background: var(--card-background-color, #fff);
          border-radius: 12px;
          padding: 16px;
          margin-bottom: 16px;
          box-shadow: 0 1px 3px rgba(0,0,0,0.08);
        }
        .card-title { font-size: 16px; font-weight: 600; margin-bottom: 12px; }
        .card-head { display: flex; justify-content: space-between; align-items: center; font-weight: 600; }
        .kpi-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin-bottom: 12px; }
        .kpi { padding: 10px; border-radius: 8px; background: var(--secondary-background-color, rgba(0,0,0,0.03)); }
        .kpi-label { font-size: 12px; color: var(--secondary-text-color, #666); }
        .kpi-val { font-size: 20px; font-weight: 600; margin: 4px 0; }
        .kpi-sub { font-size: 11px; color: var(--secondary-text-color, #666); }
        .progress-track { height: 10px; border-radius: 5px; background: var(--divider-color, #e0e0e0); overflow: hidden; }
        .progress-fill { height: 100%; background: #43a047; }
        .table-wrap { overflow-x: auto; }
        table { width: 100%; border-collapse: collapse; font-size: 14px; }
        th, td { padding: 8px 10px; border-bottom: 1px solid var(--divider-color, #eee); text-align: left; }
        th.num, td.num { text-align: right; font-variant-numeric: tabular-nums; }
        .pv-col { color: #2e7d32; font-weight: 500; }
        .row-total { background: var(--secondary-background-color, rgba(0,0,0,0.03)); }
        .child-label { padding-left: 26px; color: var(--secondary-text-color, #555); }
        .expand-btn { background: none; border: none; cursor: pointer; font-size: 14px; margin-right: 4px; color: inherit; }
        .chart-svg { width: 100%; height: auto; display: block; }
        .legend { display: flex; flex-wrap: wrap; gap: 14px; margin-top: 8px; font-size: 12px; }
        .legend-item { display: inline-flex; align-items: center; gap: 6px; }
        .legend-dot { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
        .admin-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 16px; }
        .full-span { grid-column: 1 / -1; }
        .form-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 10px; margin-bottom: 12px; }
        label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--secondary-text-color, #666); }
        input, select {
          padding: 7px 8px;
          border-radius: 6px;
          border: 1px solid var(--divider-color, #ccc);
          background: var(--primary-background-color, #fff);
          color: var(--primary-text-color, #212121);
          font-size: 13px;
        }
        .btn-row { display: flex; gap: 8px; margin-top: 8px; }
        .hint { font-size: 12px; color: var(--secondary-text-color, #666); margin-top: 0; }
        .banner { padding: 10px 14px; border-radius: 8px; margin-bottom: 12px; font-size: 13px; }
        .banner.ok { background: #e8f5e9; color: #1b5e20; }
        .banner.err { background: #ffebee; color: #b71c1c; }
        .preview-box { margin-top: 10px; padding: 10px; border-radius: 8px; background: var(--secondary-background-color, #f5f5f5); font-size: 12px; }
        .warning-list { margin: 10px 0 0; padding-left: 18px; font-size: 12px; }
      </style>

      <div class="header">
        <div class="header-left">
          ${this._narrow ? `<button class="tab-btn" id="menu-btn">☰</button>` : ""}
          <span>PV Energy Report</span>
        </div>
        <div class="tabs">
          <button class="tab-btn ${this._activeTab === "report" ? "active" : ""}" id="tab-report">Report</button>
          <button class="tab-btn ${this._activeTab === "admin" ? "active" : ""}" id="tab-admin">Verwaltung &amp; Import</button>
        </div>
      </div>

      <div class="content">
        ${statusBanner}
        ${errorBanner}
        ${this._activeTab === "report" ? this._renderReportTab() : this._renderAdminTab()}
      </div>
    `;
    this._bindEvents();
  }
}

if (!customElements.get("pv-energy-report-panel")) {
  customElements.define("pv-energy-report-panel", PvEnergyReportPanel);
}
