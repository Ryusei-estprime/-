from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import mimetypes
import os
import sqlite3
import sys
import time
import zipfile
from datetime import date, datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse
from xml.etree import ElementTree


ROOT = Path(__file__).resolve().parent
STATIC_ROOT = ROOT / "static"
DATA_ROOT = ROOT / "data"
DB_PATH = DATA_ROOT / "app.db"


SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS clients (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT NOT NULL UNIQUE,
  name TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  valid_from TEXT NOT NULL DEFAULT '2000-01-01',
  valid_to TEXT
);

CREATE TABLE IF NOT EXISTS warehouses (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS products (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client_id INTEGER NOT NULL REFERENCES clients(id),
  sku TEXT NOT NULL,
  name TEXT NOT NULL,
  UNIQUE(client_id, sku)
);

CREATE TABLE IF NOT EXISTS workers (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'operator'
);

CREATE TABLE IF NOT EXISTS calendar (
  work_date TEXT PRIMARY KEY,
  is_business_day INTEGER NOT NULL DEFAULT 1,
  memo TEXT
);

CREATE TABLE IF NOT EXISTS wms_imports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  file_name TEXT NOT NULL,
  file_size INTEGER NOT NULL,
  sha256 TEXT NOT NULL UNIQUE,
  status TEXT NOT NULL,
  imported_at TEXT NOT NULL,
  row_count INTEGER NOT NULL DEFAULT 0,
  error_count INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS raw_import_rows (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  import_id INTEGER NOT NULL REFERENCES wms_imports(id),
  row_hash TEXT NOT NULL UNIQUE,
  client_code TEXT NOT NULL,
  client_name TEXT NOT NULL,
  work_date TEXT NOT NULL,
  slip_no TEXT NOT NULL,
  sku TEXT NOT NULL,
  quantity INTEGER NOT NULL,
  operation TEXT NOT NULL,
  error TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS shipments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  raw_row_id INTEGER NOT NULL UNIQUE REFERENCES raw_import_rows(id),
  client_id INTEGER NOT NULL REFERENCES clients(id),
  work_date TEXT NOT NULL,
  slip_no TEXT NOT NULL,
  sku TEXT NOT NULL,
  quantity INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS receipts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  raw_row_id INTEGER NOT NULL UNIQUE REFERENCES raw_import_rows(id),
  client_id INTEGER NOT NULL REFERENCES clients(id),
  work_date TEXT NOT NULL,
  slip_no TEXT NOT NULL,
  sku TEXT NOT NULL,
  quantity INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS picking_tasks (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  raw_row_id INTEGER NOT NULL UNIQUE REFERENCES raw_import_rows(id),
  client_id INTEGER NOT NULL REFERENCES clients(id),
  work_date TEXT NOT NULL,
  slip_no TEXT NOT NULL,
  sku TEXT NOT NULL,
  quantity INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS billing_periods (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client_id INTEGER NOT NULL REFERENCES clients(id),
  period TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open',
  closed_at TEXT,
  UNIQUE(client_id, period)
);

CREATE TABLE IF NOT EXISTS daily_reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client_id INTEGER NOT NULL REFERENCES clients(id),
  work_date TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft',
  shipment_count INTEGER NOT NULL DEFAULT 0,
  receipt_count INTEGER NOT NULL DEFAULT 0,
  picking_count INTEGER NOT NULL DEFAULT 0,
  packing_count INTEGER NOT NULL DEFAULT 0,
  total_units INTEGER NOT NULL DEFAULT 0,
  closed_at TEXT,
  updated_at TEXT NOT NULL,
  UNIQUE(client_id, work_date)
);

CREATE TABLE IF NOT EXISTS rate_rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client_id INTEGER NOT NULL REFERENCES clients(id),
  operation TEXT NOT NULL,
  rule_name TEXT NOT NULL,
  unit_price REAL NOT NULL,
  min_amount REAL NOT NULL DEFAULT 0,
  fixed_amount REAL NOT NULL DEFAULT 0,
  valid_from TEXT NOT NULL DEFAULT '2000-01-01',
  valid_to TEXT,
  active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS invoice_runs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client_id INTEGER NOT NULL REFERENCES clients(id),
  period TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'draft',
  total_amount REAL NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  UNIQUE(client_id, period)
);

CREATE TABLE IF NOT EXISTS invoice_lines (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  invoice_run_id INTEGER NOT NULL REFERENCES invoice_runs(id) ON DELETE CASCADE,
  rule_id INTEGER,
  rule_name TEXT NOT NULL,
  operation TEXT NOT NULL,
  quantity INTEGER NOT NULL,
  unit_price REAL NOT NULL,
  formula TEXT NOT NULL,
  amount REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS invoice_adjustments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  invoice_run_id INTEGER NOT NULL REFERENCES invoice_runs(id) ON DELETE CASCADE,
  label TEXT NOT NULL,
  amount REAL NOT NULL,
  memo TEXT
);

CREATE TABLE IF NOT EXISTS audit_logs (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  entity TEXT NOT NULL,
  entity_id TEXT,
  before_json TEXT,
  after_json TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS storage_snapshots (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  snapshot_date TEXT NOT NULL,
  client_id INTEGER NOT NULL REFERENCES clients(id),
  sku TEXT NOT NULL,
  quantity INTEGER NOT NULL,
  pallet_count INTEGER NOT NULL DEFAULT 0,
  memo TEXT
);

CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT 'operator'
);

CREATE TABLE IF NOT EXISTS roles (
  name TEXT PRIMARY KEY,
  description TEXT NOT NULL
);
"""


OPERATIONS = {
    "shipment": "出荷",
    "receipt": "入荷",
    "picking": "ピッキング",
    "packing": "梱包",
}


def now_iso() -> str:
    return datetime.now().replace(microsecond=0).isoformat()


def connect() -> sqlite3.Connection:
    DATA_ROOT.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def migrate() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        seed(conn)


def seed(conn: sqlite3.Connection) -> None:
    if conn.execute("SELECT COUNT(*) FROM roles").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO roles(name, description) VALUES(?, ?)",
            [
                ("admin", "全操作、締め解除、ルール変更、ユーザー管理"),
                ("manager", "WMS取込、日報確認、日報締め、請求確認"),
                ("operator", "現場入力、日報閲覧"),
            ],
        )
    if conn.execute("SELECT COUNT(*) FROM warehouses").fetchone()[0] == 0:
        conn.execute("INSERT INTO warehouses(name) VALUES(?)", ("メイン倉庫",))
    if conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0] == 0:
        conn.execute(
            "INSERT INTO clients(code, name, valid_from) VALUES(?, ?, ?)",
            ("ACME", "ACME商事", "2026-01-01"),
        )
        client_id = conn.execute("SELECT id FROM clients WHERE code = 'ACME'").fetchone()[0]
        conn.executemany(
            """
            INSERT INTO rate_rules(client_id, operation, rule_name, unit_price, min_amount, fixed_amount, valid_from)
            VALUES(?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (client_id, "shipment", "出荷単価", 120, 0, 0, "2026-01-01"),
                (client_id, "receipt", "入荷単価", 90, 0, 0, "2026-01-01"),
                (client_id, "picking", "ピッキング単価", 45, 0, 0, "2026-01-01"),
                (client_id, "packing", "梱包単価", 65, 0, 0, "2026-01-01"),
                (client_id, "base", "基本料金", 0, 0, 30000, "2026-01-01"),
            ],
        )
    conn.commit()


def rows(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute(sql, params).fetchall()]


def one(conn: sqlite3.Connection, sql: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    row = conn.execute(sql, params).fetchone()
    return dict(row) if row else None


def audit(
    conn: sqlite3.Connection,
    action: str,
    entity: str,
    entity_id: Any = None,
    before: Any = None,
    after: Any = None,
    actor: str = "system",
) -> None:
    conn.execute(
        """
        INSERT INTO audit_logs(actor, action, entity, entity_id, before_json, after_json, created_at)
        VALUES(?, ?, ?, ?, ?, ?, ?)
        """,
        (
            actor,
            action,
            entity,
            str(entity_id) if entity_id is not None else None,
            json.dumps(before, ensure_ascii=False) if before is not None else None,
            json.dumps(after, ensure_ascii=False) if after is not None else None,
            now_iso(),
        ),
    )


def normalize_operation(value: str) -> str:
    raw = (value or "").strip().lower()
    aliases = {
        "出荷": "shipment",
        "shipment": "shipment",
        "ship": "shipment",
        "入荷": "receipt",
        "receipt": "receipt",
        "receive": "receipt",
        "ピッキング": "picking",
        "picking": "picking",
        "梱包": "packing",
        "packing": "packing",
    }
    return aliases.get(raw, raw)


def parse_csv_bytes(content: bytes) -> list[dict[str, str]]:
    text = content.decode("utf-8-sig")
    return list(csv.DictReader(io.StringIO(text)))


def parse_xlsx_bytes(content: bytes) -> list[dict[str, str]]:
    ns = {"main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(io.BytesIO(content)) as book:
        shared: list[str] = []
        if "xl/sharedStrings.xml" in book.namelist():
            root = ElementTree.fromstring(book.read("xl/sharedStrings.xml"))
            for item in root.findall("main:si", ns):
                shared.append("".join(t.text or "" for t in item.findall(".//main:t", ns)))

        sheet_name = next(name for name in book.namelist() if name.startswith("xl/worksheets/sheet"))
        root = ElementTree.fromstring(book.read(sheet_name))
        matrix: list[list[str]] = []
        for row in root.findall(".//main:row", ns):
            values: list[str] = []
            current_col = 0
            for cell in row.findall("main:c", ns):
                ref = cell.attrib.get("r", "")
                col_name = "".join(ch for ch in ref if ch.isalpha())
                col_index = column_index(col_name) if col_name else current_col
                while len(values) < col_index:
                    values.append("")
                value_node = cell.find("main:v", ns)
                value = value_node.text if value_node is not None else ""
                if cell.attrib.get("t") == "s" and value:
                    value = shared[int(value)]
                values.append(value or "")
                current_col = col_index + 1
            matrix.append(values)

    if not matrix:
        return []
    headers = [str(v).strip() for v in matrix[0]]
    return [
        {headers[index]: str(value).strip() for index, value in enumerate(row) if index < len(headers)}
        for row in matrix[1:]
        if any(str(value).strip() for value in row)
    ]


def column_index(column_name: str) -> int:
    index = 0
    for char in column_name:
        index = index * 26 + (ord(char.upper()) - ord("A") + 1)
    return index - 1


def parse_import_file(file_name: str, content: bytes) -> list[dict[str, str]]:
    if file_name.lower().endswith(".xlsx"):
        return parse_xlsx_bytes(content)
    return parse_csv_bytes(content)


def mapped_value(row: dict[str, str], *names: str) -> str:
    normalized = {key.strip().lower(): value for key, value in row.items()}
    for name in names:
        if name.lower() in normalized:
            return str(normalized[name.lower()]).strip()
    return ""


def import_wms_file(conn: sqlite3.Connection, file_name: str, content: bytes, actor: str = "manager") -> dict[str, Any]:
    digest = hashlib.sha256(content).hexdigest()
    existing = one(conn, "SELECT * FROM wms_imports WHERE sha256 = ?", (digest,))
    if existing:
        return {"duplicate": True, "import": existing}

    imported_at = now_iso()
    parsed_rows = parse_import_file(file_name, content)
    cursor = conn.execute(
        """
        INSERT INTO wms_imports(file_name, file_size, sha256, status, imported_at)
        VALUES(?, ?, ?, ?, ?)
        """,
        (file_name, len(content), digest, "processing", imported_at),
    )
    import_id = cursor.lastrowid
    row_count = 0
    error_count = 0
    inserted = 0

    for index, raw in enumerate(parsed_rows, start=1):
        client_code = mapped_value(raw, "client_code", "client", "client_code_or_name", "荷主コード") or "ACME"
        client_name = mapped_value(raw, "client_name", "荷主名") or client_code
        work_date = mapped_value(raw, "work_date", "date", "作業日")
        slip_no = mapped_value(raw, "slip_no", "伝票番号", "slip") or f"{import_id}-{index}"
        sku = mapped_value(raw, "sku", "SKU", "商品コード")
        quantity_text = mapped_value(raw, "quantity", "qty", "数量")
        operation = normalize_operation(mapped_value(raw, "operation", "工程種別", "type"))
        error = validate_import_row(conn, client_code, work_date, slip_no, sku, quantity_text, operation)
        quantity = int(float(quantity_text)) if quantity_text and not error else 0
        row_hash = hashlib.sha256(
            "|".join([client_code, work_date, slip_no, sku, str(quantity), operation]).encode("utf-8")
        ).hexdigest()
        try:
            row_cursor = conn.execute(
                """
                INSERT INTO raw_import_rows(
                  import_id, row_hash, client_code, client_name, work_date, slip_no, sku,
                  quantity, operation, error, created_at
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    import_id,
                    row_hash,
                    client_code,
                    client_name,
                    work_date,
                    slip_no,
                    sku,
                    quantity,
                    operation,
                    error,
                    imported_at,
                ),
            )
            row_id = row_cursor.lastrowid
        except sqlite3.IntegrityError:
            error = "重複行のため取込対象外"
            error_count += 1
            row_count += 1
            continue

        row_count += 1
        if error:
            error_count += 1
            continue
        inserted += materialize_operation(conn, row_id, client_code, work_date, slip_no, sku, quantity, operation)

    status = "error" if error_count else "imported"
    conn.execute(
        "UPDATE wms_imports SET status = ?, row_count = ?, error_count = ? WHERE id = ?",
        (status, row_count, error_count, import_id),
    )
    audit(conn, "import", "wms_imports", import_id, after={"rows": row_count, "errors": error_count}, actor=actor)
    return {"duplicate": False, "import": one(conn, "SELECT * FROM wms_imports WHERE id = ?", (import_id,)), "inserted": inserted}


def validate_import_row(
    conn: sqlite3.Connection,
    client_code: str,
    work_date: str,
    slip_no: str,
    sku: str,
    quantity_text: str,
    operation: str,
) -> str | None:
    if operation not in OPERATIONS:
        return "工程種別が不正です"
    if not one(conn, "SELECT * FROM clients WHERE code = ? AND active = 1", (client_code,)):
        return "荷主が未登録です"
    try:
        date.fromisoformat(work_date)
    except ValueError:
        return "作業日が不正です"
    if not slip_no:
        return "伝票番号が空です"
    if not sku:
        return "SKUが空です"
    try:
        quantity = int(float(quantity_text))
    except ValueError:
        return "数量が不正です"
    if quantity <= 0:
        return "数量は1以上が必要です"
    return None


def materialize_operation(
    conn: sqlite3.Connection,
    raw_row_id: int,
    client_code: str,
    work_date: str,
    slip_no: str,
    sku: str,
    quantity: int,
    operation: str,
) -> int:
    client = one(conn, "SELECT id FROM clients WHERE code = ?", (client_code,))
    if not client:
        return 0
    client_id = client["id"]
    conn.execute(
        "INSERT OR IGNORE INTO products(client_id, sku, name) VALUES(?, ?, ?)",
        (client_id, sku, sku),
    )
    table = {"shipment": "shipments", "receipt": "receipts", "picking": "picking_tasks"}.get(operation)
    if not table:
        return 1
    conn.execute(
        f"""
        INSERT OR IGNORE INTO {table}(raw_row_id, client_id, work_date, slip_no, sku, quantity)
        VALUES(?, ?, ?, ?, ?, ?)
        """,
        (raw_row_id, client_id, work_date, slip_no, sku, quantity),
    )
    return 1


def generate_daily_reports(conn: sqlite3.Connection, start_date: str | None = None, end_date: str | None = None) -> list[dict[str, Any]]:
    params: list[Any] = []
    where = "WHERE error IS NULL"
    if start_date:
        where += " AND work_date >= ?"
        params.append(start_date)
    if end_date:
        where += " AND work_date <= ?"
        params.append(end_date)
    source_rows = rows(
        conn,
        f"""
        SELECT c.id AS client_id, r.work_date, r.operation, COUNT(*) AS count, SUM(r.quantity) AS units
        FROM raw_import_rows r
        JOIN clients c ON c.code = r.client_code
        {where}
        GROUP BY c.id, r.work_date, r.operation
        """,
        tuple(params),
    )
    by_key: dict[tuple[int, str], dict[str, int]] = {}
    for item in source_rows:
        key = (item["client_id"], item["work_date"])
        by_key.setdefault(key, {"shipment": 0, "receipt": 0, "picking": 0, "packing": 0, "units": 0})
        by_key[key][item["operation"]] = int(item["count"])
        by_key[key]["units"] += int(item["units"] or 0)

    changed: list[dict[str, Any]] = []
    for (client_id, work_date), counts in by_key.items():
        existing = one(conn, "SELECT * FROM daily_reports WHERE client_id = ? AND work_date = ?", (client_id, work_date))
        if existing and existing["status"] == "closed":
            continue
        conn.execute(
            """
            INSERT INTO daily_reports(
              client_id, work_date, status, shipment_count, receipt_count, picking_count,
              packing_count, total_units, updated_at
            )
            VALUES(?, ?, 'draft', ?, ?, ?, ?, ?, ?)
            ON CONFLICT(client_id, work_date) DO UPDATE SET
              shipment_count = excluded.shipment_count,
              receipt_count = excluded.receipt_count,
              picking_count = excluded.picking_count,
              packing_count = excluded.packing_count,
              total_units = excluded.total_units,
              updated_at = excluded.updated_at
            """,
            (
                client_id,
                work_date,
                counts["shipment"],
                counts["receipt"],
                counts["picking"],
                counts["packing"],
                counts["units"],
                now_iso(),
            ),
        )
        changed.append(one(conn, "SELECT * FROM daily_reports WHERE client_id = ? AND work_date = ?", (client_id, work_date)))
    audit(conn, "generate", "daily_reports", after={"count": len(changed)})
    return changed


def close_daily_report(conn: sqlite3.Connection, report_id: int, actor: str = "manager") -> dict[str, Any]:
    before = one(conn, "SELECT * FROM daily_reports WHERE id = ?", (report_id,))
    if not before:
        raise ValueError("日報が見つかりません")
    conn.execute(
        "UPDATE daily_reports SET status = 'closed', closed_at = ?, updated_at = ? WHERE id = ?",
        (now_iso(), now_iso(), report_id),
    )
    after = one(conn, "SELECT * FROM daily_reports WHERE id = ?", (report_id,))
    audit(conn, "close", "daily_reports", report_id, before=before, after=after, actor=actor)
    return after


def generate_invoice(conn: sqlite3.Connection, client_id: int, period: str, actor: str = "manager") -> dict[str, Any]:
    start_date = f"{period}-01"
    end_date = f"{period}-31"
    conn.execute(
        """
        INSERT INTO billing_periods(client_id, period, status)
        VALUES(?, ?, 'open')
        ON CONFLICT(client_id, period) DO NOTHING
        """,
        (client_id, period),
    )
    reports = rows(
        conn,
        """
        SELECT * FROM daily_reports
        WHERE client_id = ? AND work_date >= ? AND work_date <= ? AND status = 'closed'
        """,
        (client_id, start_date, end_date),
    )
    if not reports:
        raise ValueError("締め済み日報がありません")

    conn.execute(
        """
        INSERT INTO invoice_runs(client_id, period, status, created_at)
        VALUES(?, ?, 'draft', ?)
        ON CONFLICT(client_id, period) DO UPDATE SET created_at = excluded.created_at
        """,
        (client_id, period, now_iso()),
    )
    invoice = one(conn, "SELECT * FROM invoice_runs WHERE client_id = ? AND period = ?", (client_id, period))
    invoice_id = invoice["id"]
    before_lines = rows(conn, "SELECT * FROM invoice_lines WHERE invoice_run_id = ?", (invoice_id,))
    conn.execute("DELETE FROM invoice_lines WHERE invoice_run_id = ?", (invoice_id,))

    quantities = {
        "shipment": sum(int(report["shipment_count"]) for report in reports),
        "receipt": sum(int(report["receipt_count"]) for report in reports),
        "picking": sum(int(report["picking_count"]) for report in reports),
        "packing": sum(int(report["packing_count"]) for report in reports),
        "base": 1,
    }
    rules = rows(
        conn,
        """
        SELECT * FROM rate_rules
        WHERE client_id = ? AND active = 1 AND valid_from <= ? AND (valid_to IS NULL OR valid_to >= ?)
        ORDER BY id
        """,
        (client_id, end_date, start_date),
    )
    total = 0.0
    for rule in rules:
        quantity = int(quantities.get(rule["operation"], 0))
        if rule["operation"] != "base" and quantity == 0:
            continue
        amount = max(quantity * float(rule["unit_price"]) + float(rule["fixed_amount"]), float(rule["min_amount"]))
        total += amount
        formula = f"{quantity} * {rule['unit_price']} + {rule['fixed_amount']} (最低 {rule['min_amount']})"
        conn.execute(
            """
            INSERT INTO invoice_lines(invoice_run_id, rule_id, rule_name, operation, quantity, unit_price, formula, amount)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (invoice_id, rule["id"], rule["rule_name"], rule["operation"], quantity, rule["unit_price"], formula, amount),
        )

    adjustments = rows(conn, "SELECT * FROM invoice_adjustments WHERE invoice_run_id = ?", (invoice_id,))
    total += sum(float(item["amount"]) for item in adjustments)
    conn.execute("UPDATE invoice_runs SET total_amount = ? WHERE id = ?", (round(total, 2), invoice_id))
    after = one(conn, "SELECT * FROM invoice_runs WHERE id = ?", (invoice_id,))
    audit(conn, "generate", "invoice_runs", invoice_id, before=before_lines, after=after, actor=actor)
    return detail_invoice(conn, invoice_id)


def detail_invoice(conn: sqlite3.Connection, invoice_id: int) -> dict[str, Any]:
    invoice = one(
        conn,
        """
        SELECT i.*, c.name AS client_name, c.code AS client_code
        FROM invoice_runs i
        JOIN clients c ON c.id = i.client_id
        WHERE i.id = ?
        """,
        (invoice_id,),
    )
    if not invoice:
        raise ValueError("請求が見つかりません")
    invoice["lines"] = rows(conn, "SELECT * FROM invoice_lines WHERE invoice_run_id = ? ORDER BY id", (invoice_id,))
    invoice["adjustments"] = rows(conn, "SELECT * FROM invoice_adjustments WHERE invoice_run_id = ? ORDER BY id", (invoice_id,))
    return invoice


def dashboard(conn: sqlite3.Connection) -> dict[str, Any]:
    period = date.today().strftime("%Y-%m")
    return {
        "period": period,
        "imports": one(conn, "SELECT COUNT(*) AS count FROM wms_imports")["count"],
        "open_reports": one(conn, "SELECT COUNT(*) AS count FROM daily_reports WHERE status != 'closed'")["count"],
        "errors": one(conn, "SELECT COUNT(*) AS count FROM raw_import_rows WHERE error IS NOT NULL")["count"],
        "invoice_total": one(conn, "SELECT COALESCE(SUM(total_amount), 0) AS total FROM invoice_runs WHERE period = ?", (period,))[
            "total"
        ],
    }


class ApiHandler(SimpleHTTPRequestHandler):
    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/"):
            self.handle_api("GET", parsed.path, parse_qs(parsed.query), None)
            return
        self.serve_static(parsed.path)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length) if length else b"{}"
        payload = json.loads(body.decode("utf-8") or "{}")
        self.handle_api("POST", parsed.path, parse_qs(parsed.query), payload)

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        self.handle_api("DELETE", parsed.path, parse_qs(parsed.query), None)

    def serve_static(self, path: str) -> None:
        target = STATIC_ROOT / ("index.html" if path in {"", "/"} else path.lstrip("/"))
        if not target.exists() or not target.is_file():
            self.send_error(404)
            return
        content_type = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(target.read_bytes())

    def handle_api(self, method: str, path: str, query: dict[str, list[str]], payload: dict[str, Any] | None) -> None:
        try:
            with connect() as conn:
                result = route_api(conn, method, path, query, payload or {}, self.headers.get("X-Actor", "user"))
                conn.commit()
            self.send_json(result)
        except Exception as exc:
            self.send_json({"error": str(exc)}, status=400)

    def send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def route_api(
    conn: sqlite3.Connection,
    method: str,
    path: str,
    query: dict[str, list[str]],
    payload: dict[str, Any],
    actor: str,
) -> Any:
    if method == "GET" and path == "/api/bootstrap":
        return {
            "dashboard": dashboard(conn),
            "clients": rows(conn, "SELECT * FROM clients ORDER BY id"),
            "rules": rows(
                conn,
                """
                SELECT r.*, c.name AS client_name FROM rate_rules r
                JOIN clients c ON c.id = r.client_id
                ORDER BY r.client_id, r.operation, r.id
                """,
            ),
            "imports": rows(conn, "SELECT * FROM wms_imports ORDER BY id DESC LIMIT 20"),
            "reports": rows(
                conn,
                """
                SELECT d.*, c.name AS client_name FROM daily_reports d
                JOIN clients c ON c.id = d.client_id
                ORDER BY d.work_date DESC, d.id DESC LIMIT 60
                """,
            ),
            "invoices": rows(
                conn,
                """
                SELECT i.*, c.name AS client_name FROM invoice_runs i
                JOIN clients c ON c.id = i.client_id
                ORDER BY i.id DESC LIMIT 30
                """,
            ),
            "errors": rows(conn, "SELECT * FROM raw_import_rows WHERE error IS NOT NULL ORDER BY id DESC LIMIT 50"),
            "audit": rows(conn, "SELECT * FROM audit_logs ORDER BY id DESC LIMIT 50"),
        }

    if method == "POST" and path == "/api/clients":
        client_id = payload.get("id")
        before = one(conn, "SELECT * FROM clients WHERE id = ?", (client_id,)) if client_id else None
        if client_id:
            conn.execute(
                "UPDATE clients SET code = ?, name = ?, active = ?, valid_from = ?, valid_to = ? WHERE id = ?",
                (
                    payload["code"].strip(),
                    payload["name"].strip(),
                    int(payload.get("active", 1)),
                    payload.get("valid_from") or "2000-01-01",
                    payload.get("valid_to") or None,
                    client_id,
                ),
            )
            after = one(conn, "SELECT * FROM clients WHERE id = ?", (client_id,))
            audit(conn, "update", "clients", client_id, before, after, actor)
            return after
        cursor = conn.execute(
            "INSERT INTO clients(code, name, active, valid_from, valid_to) VALUES(?, ?, ?, ?, ?)",
            (
                payload["code"].strip(),
                payload["name"].strip(),
                int(payload.get("active", 1)),
                payload.get("valid_from") or "2000-01-01",
                payload.get("valid_to") or None,
            ),
        )
        after = one(conn, "SELECT * FROM clients WHERE id = ?", (cursor.lastrowid,))
        audit(conn, "create", "clients", cursor.lastrowid, after=after, actor=actor)
        return after

    if method == "DELETE" and path.startswith("/api/clients/"):
        client_id = int(path.rsplit("/", 1)[1])
        before = one(conn, "SELECT * FROM clients WHERE id = ?", (client_id,))
        conn.execute("UPDATE clients SET active = 0 WHERE id = ?", (client_id,))
        audit(conn, "delete", "clients", client_id, before=before, after={"active": 0}, actor=actor)
        return {"ok": True}

    if method == "POST" and path == "/api/rate-rules":
        cursor = conn.execute(
            """
            INSERT INTO rate_rules(client_id, operation, rule_name, unit_price, min_amount, fixed_amount, valid_from, valid_to, active)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                int(payload["client_id"]),
                normalize_operation(payload["operation"]),
                payload["rule_name"].strip(),
                float(payload.get("unit_price") or 0),
                float(payload.get("min_amount") or 0),
                float(payload.get("fixed_amount") or 0),
                payload.get("valid_from") or "2000-01-01",
                payload.get("valid_to") or None,
                int(payload.get("active", 1)),
            ),
        )
        after = one(conn, "SELECT * FROM rate_rules WHERE id = ?", (cursor.lastrowid,))
        audit(conn, "create", "rate_rules", cursor.lastrowid, after=after, actor=actor)
        return after

    if method == "POST" and path == "/api/imports":
        content = base64.b64decode(payload["content_base64"])
        return import_wms_file(conn, payload["file_name"], content, actor)

    if method == "GET" and path == "/api/imports":
        return rows(conn, "SELECT * FROM wms_imports ORDER BY id DESC")

    if method == "POST" and path == "/api/daily-reports/generate":
        return generate_daily_reports(conn, payload.get("start_date"), payload.get("end_date"))

    if method == "POST" and path == "/api/daily-reports/close":
        return close_daily_report(conn, int(payload["id"]), actor)

    if method == "GET" and path == "/api/daily-reports":
        return rows(
            conn,
            """
            SELECT d.*, c.name AS client_name FROM daily_reports d
            JOIN clients c ON c.id = d.client_id
            ORDER BY d.work_date DESC, d.id DESC
            """,
        )

    if method == "GET" and path.startswith("/api/daily-reports/"):
        report_id = int(path.rsplit("/", 1)[1])
        report = one(
            conn,
            """
            SELECT d.*, c.name AS client_name FROM daily_reports d
            JOIN clients c ON c.id = d.client_id
            WHERE d.id = ?
            """,
            (report_id,),
        )
        if not report:
            raise ValueError("日報が見つかりません")
        return report

    if method == "POST" and path == "/api/invoice-runs":
        return generate_invoice(conn, int(payload["client_id"]), payload["period"], actor)

    if method == "GET" and path == "/api/invoice-runs":
        return rows(
            conn,
            """
            SELECT i.*, c.name AS client_name FROM invoice_runs i
            JOIN clients c ON c.id = i.client_id
            ORDER BY i.id DESC
            """,
        )

    if method == "GET" and path.startswith("/api/invoice-runs/"):
        return detail_invoice(conn, int(path.rsplit("/", 1)[1]))

    if method == "POST" and path == "/api/invoice-adjustments":
        conn.execute(
            "INSERT INTO invoice_adjustments(invoice_run_id, label, amount, memo) VALUES(?, ?, ?, ?)",
            (int(payload["invoice_run_id"]), payload["label"].strip(), float(payload["amount"]), payload.get("memo")),
        )
        invoice_id = int(payload["invoice_run_id"])
        total = one(conn, "SELECT COALESCE(SUM(amount), 0) AS total FROM invoice_lines WHERE invoice_run_id = ?", (invoice_id,))[
            "total"
        ] + one(conn, "SELECT COALESCE(SUM(amount), 0) AS total FROM invoice_adjustments WHERE invoice_run_id = ?", (invoice_id,))[
            "total"
        ]
        conn.execute("UPDATE invoice_runs SET total_amount = ? WHERE id = ?", (round(total, 2), invoice_id))
        audit(conn, "adjust", "invoice_runs", invoice_id, after=payload, actor=actor)
        return detail_invoice(conn, invoice_id)

    if method == "GET" and path == "/api/errors":
        return rows(conn, "SELECT * FROM raw_import_rows WHERE error IS NOT NULL ORDER BY id DESC LIMIT 100")

    if method == "GET" and path == "/api/audit-logs":
        return rows(conn, "SELECT * FROM audit_logs ORDER BY id DESC LIMIT 100")

    raise ValueError(f"未対応APIです: {method} {path}")


def run_server() -> None:
    migrate()
    port = int(os.environ.get("PORT", "8000"))
    server = ThreadingHTTPServer(("127.0.0.1", port), ApiHandler)
    print(f"日報・請求MVP: http://127.0.0.1:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "migrate":
        migrate()
        print(f"migrated {DB_PATH}")
    else:
        run_server()
