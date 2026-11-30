# ShopCrib for Home Assistant

[![GitHub Release](https://img.shields.io/github/v/release/nmbmaker/ShopCrib-HACS?style=flat-square)](https://github.com/nmbmaker/ShopCrib-HACS/releases)
[![License](https://img.shields.io/github/license/nmbmaker/ShopCrib-HACS?style=flat-square)](LICENSE)
[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg?style=flat-square)](https://github.com/hacs/integration)

**ShopCrib** turns Home Assistant into a fast, local-first parts crib, tool room, and shop operations backend—with zero Docker containers or external servers required. 

Designed for aircraft hangars, automotive bays, machine shops, maker workshops, and warehouses, ShopCrib stores thousands of SKUs, batch lots, calibrated tools, work orders, and invoices inside a dedicated async SQLite WAL database (`aiosqlite`). Your Home Assistant Recorder database stays lean and fast while exposing high-value operational sensors, automatic reorder To-Do lists, and deadline calendars for automations.

---

## ✨ Key Features

* **Recorder-Safe Async Architecture:** Uses a dedicated SQLite WAL database stored in `/config/.storage/`— automatically included in native Home Assistant backups without bloating your state history with thousands of part entities.
* **Parts & Batch Traceability:** Track hierarchical bin locations, barcodes, NFC tags, supplier part numbers, batch/lot numbers, cure/expiration dates (FEFO deduction), and compliance references (`8130-3`, `CoC`, `MTR`, receipts).
* **Tool Crib & Calibration Tracking:** Manage serialized tools, check-in/check-out status (who has what on the shop floor), and recurring calibration intervals.
* **Work Orders & Invoicing Schema:** Link clients, assets (Tail # / VIN / Serial), job squawks/tasks, labor, consumed part lots, and invoices in one unified local database.
* **Multi-Crib Support:** Add multiple isolated ShopCrib instances on a single Home Assistant server (e.g., *Main Hangar*, *Machine Shop*, *Race Trailer*).
* **Idempotent Sync Engine:** Built from the ground up with UUID-stamped transaction ledgers to pair with offline-capable native desktop and mobile clients.

---

## 📦 Installation

### Option 1: HACS / Home Assistant Marketplace (Recommended)
1. Open **HACS** (or the Home Assistant custom repository manager).
2. Click the three-dot menu in the top-right corner and select **Custom repositories**.
3. Paste `https://github.com/nmbmaker/ShopCrib-HACS` and select **Integration** as the category.
4. Click **Download** on **ShopCrib**, then **restart Home Assistant**.

### Option 2: Manual Installation
1. Download the latest release from this repository.
2. Copy the `custom_components/shopcrib` folder into your Home Assistant `/config/custom_components/` directory.
3. Restart Home Assistant.

---

## ⚙️ Configuration

1. Navigate to **Settings → Devices & Services → + Add Integration**.
2. Search for **ShopCrib** and select it.
3. Configure your crib instance:
   * **Crib / Shop Name:** Name for this inventory domain (e.g., `Main Shop` or `KDKB Hangar`).
   * **Shelf-Life Warning Window (Days):** Lead time before expiring consumables trigger alerts (default: `30`).
   * **Tool Calibration Warning Window (Days):** Lead time before tool calibrations trigger alerts (default: `30`).
   * **Currency Code:** Default currency for part pricing and invoices (default: `USD`).
4. *(Optional)* Click **Configure** on the integration card at any time to adjust warning windows or add outbound SMTP settings for invoice delivery.

---

## 📊 Provided Entities

For every configured ShopCrib instance, the integration creates a single service device grouping the following entities:

| Entity | Type | Description |
| :--- | :--- | :--- |
| `sensor.<crib>_total_skus` | Sensor | Total master catalog items tracked in the crib. |
| `sensor.<crib>_low_stock_items` | Sensor | Count of SKUs below `min_qty` (includes top 25 shortages in attributes). |
| `sensor.<crib>_expiring_lots` | Sensor | Count of active stock lots expiring within your warning window. |
| `sensor.<crib>_checked_out_tools` | Sensor | Count of tools currently checked out of the crib (great for end-of-day FOD/shadow checks). |
| `sensor.<crib>_calibrations_due` | Sensor | Count of tools overdue or due for calibration within your warning window. |
| `sensor.<crib>_active_work_orders` | Sensor | Count of `open`, `in_progress`, or `awaiting_parts` work orders. |
| `sensor.<crib>_unpaid_invoices` | Sensor | Count of `sent`/`partial` invoices (with `outstanding_balance` attribute). |
| `todo.<crib>_reorder_list` | To-Do List | Auto-populated shopping list of low-stock SKUs with supplier P/Ns. Checking an item off marks it ordered until restocked. |
| `calendar.<crib>_deadlines` | Calendar | All-day events for batch shelf-life expirations, tool calibrations, and work order target dates. |

---

## 🛠️ Home Assistant Actions (Services)

You can interact with ShopCrib directly via **Developer Tools → Actions**, scripts, NFC tag automations, or voice assistants:

### 1. Create or Update a Catalog Item (`shopcrib.upsert_item`)
```yaml
action: shopcrib.upsert_item
data:
  sku: "AN3-4A"
  name: "Bolt, Machine, Undrilled"
  category: "hardware"
  uom: "ea"
  min_qty: 25
  reorder_qty: 100
  supplier: "Aircraft Spruce"
  supplier_pn: "04-00304"
```

### 2. Receive or Deduct Stock (`shopcrib.adjust_stock`)
```yaml
action: shopcrib.adjust_stock
data:
  sku: "PR-1422-B2"
  delta_qty: 2
  lot_number: "LOT-2611A"
  exp_date: "2027-05-15"
  cert_ref: "CoC #88412"
  location_code: "CHEM-CAB-1"
  user_name: "Nathan"
```

### 3. Register & Check Out Calibrated Tools (`shopcrib.upsert_tool` / `shopcrib.checkout_tool`)
```yaml
action: shopcrib.upsert_tool
data:
  name: "CDI Torque Wrench (30-250 in-lb)"
  serial_num: "SN-847291"
  cal_due_date: "2027-06-01"
  cal_interval_days: 365
```

```yaml
action: shopcrib.checkout_tool
data:
  serial_num: "SN-847291"
  user_name: "Nathan"
```

### 4. Open a Work Order (`shopcrib.create_work_order`)
```yaml
action: shopcrib.create_work_order
data:
  wo_number: "WO-2026-001"
  title: "Annual Condition Inspection"
  asset_identifier: "N596JT"
  client_name: "Shop Internal"
  due_date: "2026-12-15"
```

---

## 🔔 Example Automation: End-of-Shift Tool Shadow Check

Notify your phone at 10:00 PM if any tools are still checked out of the crib:

```yaml
alias: "ShopCrib - Nightly Tool Crib Check"
triggers:
  - trigger: time
    at: "22:00:00"
conditions:
  - condition: numeric_state
    entity_id: sensor.main_shop_checked_out_tools
    above: 0
actions:
  - action: notify.notify
    data:
      title: "🧰 Tools Still Checked Out"
      message: >-
        {{ states('sensor.main_shop_checked_out_tools') }} tool(s) are still out of the crib:
        {{ state_attr('sensor.main_shop_checked_out_tools', 'tools') | map(attribute='name') | join(', ') }}
```

---

## 🗺️ Roadmap

- [x] **Milestone 1:** Async SQLite WAL core engine, full v1 shop/crib schema, HA actions, summary sensors, auto-reorder `todo` entity, and `calendar` deadlines.
- [ ] **Milestone 2:** Authenticated REST sync API (`/api/shopcrib/...`), offline delta batch sync, compliance/cert photo uploads, and async SMTP PDF invoice mailer.
- [ ] **Milestone 3:** Native cross-platform **ShopCrib Client** (Windows, macOS, Linux x64/ARM64, and Android) featuring camera/USB barcode scanning, NFC bin tags, thermal label printing, work order timers, and PDF invoice generation.

---

## 📄 License

Distributed under the MIT License. See [`LICENSE`](LICENSE) for details.
