const state = {
  clients: [],
  rules: [],
  imports: [],
  reports: [],
  invoices: [],
  errors: [],
  audit: [],
};

const yen = new Intl.NumberFormat("ja-JP", { style: "currency", currency: "JPY", maximumFractionDigits: 0 });

document.addEventListener("DOMContentLoaded", () => {
  bindTabs();
  bindForms();
  refresh();
});

function actor() {
  return document.querySelector("#actor").value;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      "X-Actor": actor(),
      ...(options.headers || {}),
    },
  });
  const payload = await response.json();
  if (!response.ok || payload.error) {
    throw new Error(payload.error || "APIエラー");
  }
  return payload;
}

function bindTabs() {
  document.querySelectorAll(".tabs button").forEach((button) => {
    button.addEventListener("click", () => {
      document.querySelectorAll(".tabs button").forEach((item) => item.classList.remove("active"));
      document.querySelectorAll(".view").forEach((item) => item.classList.remove("active"));
      button.classList.add("active");
      document.querySelector(`#${button.dataset.tab}`).classList.add("active");
    });
  });
}

function bindForms() {
  document.querySelector("#clientForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(event.currentTarget));
    await api("/api/clients", { method: "POST", body: JSON.stringify(data) });
    event.currentTarget.reset();
    event.currentTarget.valid_from.value = "2026-01-01";
    toast("荷主を登録しました");
    refresh();
  });

  document.querySelector("#ruleForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(event.currentTarget));
    await api("/api/rate-rules", { method: "POST", body: JSON.stringify(data) });
    event.currentTarget.rule_name.value = "";
    event.currentTarget.unit_price.value = "";
    event.currentTarget.fixed_amount.value = "";
    event.currentTarget.min_amount.value = "";
    toast("単価ルールを追加しました");
    refresh();
  });

  document.querySelector("#uploadButton").addEventListener("click", uploadWmsFile);
  document.querySelector("#generateReports").addEventListener("click", generateReports);
  document.querySelector("#generateReportsTop").addEventListener("click", generateReports);

  const invoiceForm = document.querySelector("#invoiceForm");
  invoiceForm.period.value = new Date().toISOString().slice(0, 7);
  invoiceForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(event.currentTarget));
    const detail = await api("/api/invoice-runs", { method: "POST", body: JSON.stringify(data) });
    toast("請求を作成しました");
    await refresh();
    renderInvoiceDetail(detail);
  });
}

async function refresh() {
  const payload = await api("/api/bootstrap");
  Object.assign(state, payload);
  renderDashboard();
  renderMasters();
  renderImports();
  renderReports();
  renderInvoices();
  renderErrors();
}

function renderDashboard() {
  document.querySelector("#metric-imports").textContent = state.dashboard.imports;
  document.querySelector("#metric-open-reports").textContent = state.dashboard.open_reports;
  document.querySelector("#metric-errors").textContent = state.dashboard.errors;
  document.querySelector("#metric-invoice-total").textContent = yen.format(state.dashboard.invoice_total || 0);

  document.querySelector("#recentReports").innerHTML = state.reports.slice(0, 8).map(compactReportRow).join("");
  document.querySelector("#recentInvoices").innerHTML = state.invoices
    .slice(0, 8)
    .map((invoice) => `
      <tr>
        <td>${escapeHtml(invoice.period)}</td>
        <td>${escapeHtml(invoice.client_name)}</td>
        <td>${yen.format(invoice.total_amount || 0)}</td>
        <td><span class="status ${invoice.status}">${escapeHtml(invoice.status)}</span></td>
      </tr>
    `)
    .join("");
}

function renderMasters() {
  const clientOptions = state.clients
    .filter((client) => client.active)
    .map((client) => `<option value="${client.id}">${escapeHtml(client.name)} (${escapeHtml(client.code)})</option>`)
    .join("");
  document.querySelectorAll('select[name="client_id"]').forEach((select) => {
    select.innerHTML = clientOptions;
  });

  document.querySelector("#clientList").innerHTML = state.clients
    .map((client) => `
      <article class="item">
        <strong>${escapeHtml(client.name)} <span class="muted">${escapeHtml(client.code)}</span></strong>
        <small>${client.active ? "有効" : "停止"} / ${escapeHtml(client.valid_from)} から</small>
      </article>
    `)
    .join("");

  document.querySelector("#ruleRows").innerHTML = state.rules
    .map((rule) => `
      <tr>
        <td>${escapeHtml(rule.client_name)}</td>
        <td>${operationLabel(rule.operation)}</td>
        <td>${escapeHtml(rule.rule_name)}</td>
        <td>${yen.format(rule.unit_price || 0)}</td>
        <td>${yen.format(rule.fixed_amount || 0)}</td>
      </tr>
    `)
    .join("");
}

function renderImports() {
  document.querySelector("#importRows").innerHTML = state.imports
    .map((item) => `
      <tr>
        <td>${item.id}</td>
        <td>${escapeHtml(item.file_name)}</td>
        <td>${item.row_count}</td>
        <td>${item.error_count}</td>
        <td><span class="status ${item.status}">${escapeHtml(item.status)}</span></td>
        <td>${escapeHtml(item.imported_at)}</td>
      </tr>
    `)
    .join("");
}

function renderReports() {
  document.querySelector("#reportRows").innerHTML = state.reports
    .map((report) => `
      ${reportRow(report, true)}
    `)
    .join("");
}

function reportRow(report, withAction = false) {
  return `
    <tr>
      <td>${escapeHtml(report.work_date)}</td>
      <td>${escapeHtml(report.client_name)}</td>
      <td>${report.shipment_count}</td>
      <td>${report.receipt_count}</td>
      <td>${report.picking_count}</td>
      <td>${report.packing_count}</td>
      <td>${report.total_units ?? ""}</td>
      <td><span class="status ${report.status}">${escapeHtml(report.status)}</span></td>
      ${withAction ? `<td>${report.status === "closed" ? "" : `<button data-close-report="${report.id}">締め</button>`}</td>` : ""}
    </tr>
  `;
}

function compactReportRow(report) {
  return `
    <tr>
      <td>${escapeHtml(report.work_date)}</td>
      <td>${escapeHtml(report.client_name)}</td>
      <td>${report.shipment_count}</td>
      <td>${report.receipt_count}</td>
      <td>${report.picking_count}</td>
      <td><span class="status ${report.status}">${escapeHtml(report.status)}</span></td>
    </tr>
  `;
}

function renderInvoices() {
  document.querySelector("#invoiceRows").innerHTML = state.invoices
    .map((invoice) => `
      <tr>
        <td>${invoice.id}</td>
        <td>${escapeHtml(invoice.period)}</td>
        <td>${escapeHtml(invoice.client_name)}</td>
        <td>${yen.format(invoice.total_amount || 0)}</td>
        <td><button data-invoice="${invoice.id}">明細</button></td>
      </tr>
    `)
    .join("");

  document.querySelectorAll("[data-invoice]").forEach((button) => {
    button.addEventListener("click", async () => {
      const detail = await api(`/api/invoice-runs/${button.dataset.invoice}`);
      renderInvoiceDetail(detail);
    });
  });
}

function renderInvoiceDetail(detail) {
  const adjustmentTotal = (detail.adjustments || []).reduce((sum, item) => sum + Number(item.amount || 0), 0);
  document.querySelector("#invoiceDetail").classList.remove("empty");
  document.querySelector("#invoiceDetail").innerHTML = `
    <h3>${escapeHtml(detail.client_name)} / ${escapeHtml(detail.period)}</h3>
    <p><strong>${yen.format(detail.total_amount || 0)}</strong> <span class="muted">調整 ${yen.format(adjustmentTotal)}</span></p>
    <div class="line-items">
      ${(detail.lines || [])
        .map((line) => `
          <div class="line-item">
            <div>
              <strong>${escapeHtml(line.rule_name)} / ${operationLabel(line.operation)}</strong>
              <small>${escapeHtml(line.formula)}</small>
            </div>
            <strong>${yen.format(line.amount || 0)}</strong>
          </div>
        `)
        .join("")}
    </div>
    <form id="adjustmentForm" class="form-grid narrow">
      <input name="label" placeholder="調整名" required />
      <input name="amount" type="number" step="1" placeholder="金額" required />
      <button>調整追加</button>
    </form>
  `;
  document.querySelector("#adjustmentForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(event.currentTarget));
    data.invoice_run_id = detail.id;
    const updated = await api("/api/invoice-adjustments", { method: "POST", body: JSON.stringify(data) });
    toast("請求調整を追加しました");
    await refresh();
    renderInvoiceDetail(updated);
  });
}

function renderErrors() {
  document.querySelector("#errorList").innerHTML = state.errors
    .map((error) => `
      <article class="item">
        <strong>${escapeHtml(error.error)}</strong>
        <small>${escapeHtml(error.work_date)} / ${escapeHtml(error.client_code)} / ${escapeHtml(error.sku)} / ${escapeHtml(error.operation)}</small>
      </article>
    `)
    .join("");
  document.querySelector("#auditList").innerHTML = state.audit
    .map((log) => `
      <article class="item">
        <strong>${escapeHtml(log.action)} ${escapeHtml(log.entity)} #${escapeHtml(log.entity_id || "")}</strong>
        <small>${escapeHtml(log.actor)} / ${escapeHtml(log.created_at)}</small>
      </article>
    `)
    .join("");
}

async function uploadWmsFile() {
  const file = document.querySelector("#wmsFile").files[0];
  if (!file) {
    toast("CSVまたはExcelを選択してください");
    return;
  }
  const buffer = await file.arrayBuffer();
  const contentBase64 = arrayBufferToBase64(buffer);
  const result = await api("/api/imports", {
    method: "POST",
    body: JSON.stringify({ file_name: file.name, content_base64: contentBase64 }),
  });
  toast(result.duplicate ? "同一ファイルは取込済みです" : "WMSファイルを取り込みました");
  refresh();
}

async function generateReports() {
  const payload = {
    start_date: document.querySelector("#reportStart").value || undefined,
    end_date: document.querySelector("#reportEnd").value || undefined,
  };
  const reports = await api("/api/daily-reports/generate", { method: "POST", body: JSON.stringify(payload) });
  toast(`${reports.length}件の日報を更新しました`);
  refresh();
}

document.addEventListener("click", async (event) => {
  const target = event.target.closest("[data-close-report]");
  if (!target) return;
  await api("/api/daily-reports/close", { method: "POST", body: JSON.stringify({ id: target.dataset.closeReport }) });
  toast("日報を締めました");
  refresh();
});

function operationLabel(operation) {
  return {
    shipment: "出荷",
    receipt: "入荷",
    picking: "ピッキング",
    packing: "梱包",
    base: "基本料金",
  }[operation] || operation;
}

function arrayBufferToBase64(buffer) {
  let binary = "";
  const bytes = new Uint8Array(buffer);
  const chunk = 0x8000;
  for (let index = 0; index < bytes.length; index += chunk) {
    binary += String.fromCharCode(...bytes.subarray(index, index + chunk));
  }
  return btoa(binary);
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#039;");
}

function toast(message) {
  const element = document.querySelector("#toast");
  element.textContent = message;
  element.classList.add("show");
  window.clearTimeout(toast.timer);
  toast.timer = window.setTimeout(() => element.classList.remove("show"), 2600);
}
