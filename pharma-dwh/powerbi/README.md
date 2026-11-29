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
