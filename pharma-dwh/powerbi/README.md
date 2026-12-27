# Power BI – SDI Business Dashboard (Phase 1b, BI Layer)

Power BI Desktop project (**PBIP** format) for the **Sales & Demand Intelligence (SDI)**
module of the Pharma Cold-Chain DWH. It reads the published star schema in Postgres
(`sdi` schema) that the Airflow pipeline refreshes.

## 1. How to open
1. Start the stack: `docker compose up -d` (from `pharma-dwh/`).
2. Load data via Airflow (`http://localhost:8080`, admin/admin): trigger
   `sdi_00_master_pipeline` with `{"refresh": 0}` (historical), then `{"refresh": 1}`, `{"refresh": 2}`.
3. Open **`SDI_Dashboard.pbip`** in Power BI Desktop → **Home → Refresh**.
   - Connection: PostgreSQL, Server **`localhost:5434`**, Database **`pharma_dwh`**, user/password `postgres`/`postgres`, Import mode.
   - If asked about encryption, click **OK** to connect unencrypted (local Docker Postgres).

> The data cache (`.pbi/cache.abf`) is not committed – the first Refresh loads the data.

## 2. Data model (star schema)
| Table | Type | Grain / notes |
|---|---|---|
| `fact_sales` | Fact | One row per pharmacy sales transaction (12 columns imported) |
| `fact_demand` | Fact | Hospital × medicine × month |
| `dim_date` | Dimension | Marked as date table (`full_date`) |
| `dim_medicine` | Dimension | **SCD Type 2** (e.g. MED037 Rx→OTC, MED055 pack 20→24) |
| `dim_location`, `dim_hospital`, `dim_pharmacy` | Dimensions | |
| `agg_medicine_velocity` | Aggregate | Medicine × quarter ranking (Fast / Medium / Slow), no relationships |

All relationships are many-to-one, single direction, on surrogate keys.
Calculated columns: `fact_sales[Channel Group]` (Retail / Hospital / E-commerce),
`dim_date[Year Qtr]` and `dim_date[Year Qtr No]` (sort key).
All measures are in the `_Measures` table – see `measures.dax`.

## 3. Report pages
| Page | SDI question answered | Key visuals |
|---|---|---|
| **SDI Overview** | How are sales and demand trending? Is the DWH up to date? | Quarterly sales vs same quarter last year, sales by year & channel, channel share, region, forecast vs consumed |
| **Hospital Demand** | Does hospital forecast match actual consumption? Where is demand unfulfilled? | Forecast vs consumption trend, fill-rate gauge (95% target), unfulfilled packs by hospital, accuracy vs fill-rate bubble chart, hospital→medicine scorecard |
| **Channel Performance** | How do revenue and margin differ across Retail, Hospital and E-commerce? | Channel ribbon (rank per quarter), sales & margin with margin % line, channel mix by region, YoY % by channel, channel × year matrix |
| **Medicine Velocity** | Which medicines are fast- vs slow-moving? | Velocity treemap, volume trend by class, fast-moving and slow-moving lists, detail table |

Every page has header slicers, KPI cards, left-side page navigation (Ctrl+Click in Desktop),
a description panel, and a **Data Warehouse Status** box (Data Through, Sales Rows, Demand Rows)
that changes after every Airflow refresh.

## 4. Design decisions
- **Year-on-year, not quarter-on-quarter:** sales are strongly seasonal (Q1 peak every year),
  so quarters are compared with the same quarter last year (`Net Sales LY`, `Latest Qtr YoY %`).
- **Region and channel slicers do not filter hospital demand** – the demand source has no
  location or pharmacy key. Year, hospital type and cold-chain do.
- Gross margin is ~23% in every channel, so channel comparison focuses on volume and growth.

## 5. Refresh results (demo)
| Load | Sales rows | Demand rows | Data through |
|---|---|---|---|
| Historical (refresh 0) | 500,000 | 27,216 | 31-Dec-2025 |
| Refresh 1 | 618,986 | 29,484 | 31-Mar-2026 |
| Refresh 2 | 640,057 | 31,752 | 30-Jun-2026 |

## 6. Files
- `SDI_Dashboard.pbip` – open this file
- `SDI_Dashboard.Report/` – report pages, visuals and custom theme (PBIR format)
- `SDI_Dashboard.SemanticModel/` – tables, relationships, measures
- `measures.dax` – all DAX measures and calculated columns


---

# Power BI – Traceability & Cold Chain Dashboard (Phase 3)

**`TRC_Dashboard.pbip`** uses the same theme, page size, header, KPI tiles with sparklines, summary line and filter pane
as `INV_Dashboard.pbip`. It reads the `trc` schema (plus the conformed `inv` / `sdi` dimensions) in Postgres.

1. Load data with Airflow: `trc_00_master_pipeline` with `{"refresh": 0}`, then `1`, then `2`.
2. Open `TRC_Dashboard.pbip` → **Home → Refresh** (PostgreSQL `localhost:5434`, database `pharma_dwh`, `postgres`/`postgres`, Import).

| Page | Question answered | Key visuals |
|---|---|---|
| **Cold chain excursions** | Where and when do temperature / humidity / shock breaches happen, and how much stock is exposed? | Heatmap location × quarter (hours out of range), hour-of-day heatmap, excursion trend, excursion type × severity, sensors with most critical alerts |
| **Carrier OTIF and freight** | Which carrier delivers on time and in full at the lowest cost, and who causes shocks? | OTIF vs freight per pack scatter, OTIF by vehicle type, OTIF by quarter per carrier, carrier scorecard, shocks per carrier, freight treemap |
| **Batch traceability** | Which lots went over the 24-hour excursion budget and what route did they take? | Decomposition of over-budget lots, integrity by warehouse, budget gauge (95% target), end-to-end lot table, over-budget trend |

Model: `agg_thermal_daily`, `agg_thermal_hourly`, `fact_excursion_event`, `fact_shipment_coldchain`, `fact_batch_trace`
with `dim_device`, `dim_vehicle`, `dim_hour` and the conformed `dim_date`, `dim_medicine`, `dim_warehouse`,
`dim_storage_zone`, `dim_carrier`, `dim_batch`, `dim_plant`. All measures are in `trc_measures.dax`.


---

# Power BI – 360-Degree Inventory Intelligence (Phase 4)

**`ENT_Dashboard.pbip`** (same theme and layout as INV / TRC) reads the enterprise layer `ent` built by
`ent_01_enterprise_layer`: `agg_medicine_month` (sales + hospital demand + releases + deliveries + month-end stock +
cold-chain lots per medicine and month) and `agg_warehouse_month` (stock value, inbound OTIF, storage excursions per warehouse
and month), with `dim_date` (months), `dim_medicine` (one row per medicine), `dim_warehouse` and `mart_freshness`.

| Page | Question answered |
|---|---|
| **360 overview** | Is supply keeping up with demand, where do demand, stock and cold-chain risk meet, which medicines to act on first |
| **Warehouse 360** | Which warehouses combine stock risk with storage risk, inbound OTIF, lots over budget, is every mart up to date |

Stock and expiry measures are month-end levels (one month = that month, a range = its latest month). All measures: `ent_measures.dax`.
