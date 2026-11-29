# Pharma Cold-Chain DWH – Phase 1(a): Sales & Demand Intelligence (SDI) Data Mart

Data Analytics and Warehousing (Fall 2026) – an automated DWH + BI pipeline for a pharmaceutical cold-chain supply chain, orchestrated with Apache Airflow.

## Group members

| Name | ERP ID |
|---|---|
| Nida Yousuf | [31986] |
| Sobia Rizwan | [33904] |
| Hasan Jan Siddiqui | [33901] |

## Phase 1(b) – BI Layer (Milestone 2)

▶️ **[Watch the Phase 1(b) BI demo video](https://drive.google.com/file/d/1Cwe5zKsSaPXG9guyvbHXLkQrbyWY-axf/view?usp=sharing)** – shows the data mart and dashboard refreshed twice (historical → Refresh 1 → Refresh 2).

| Deliverable | File |
|---|---|
| BI project report | [`Phase.1.BI.Report.pdf`](phase%201(b)%20deliverables/Phase.1.BI.Report.pdf) |
| SDI Excel BI | [`SDI.Excel.BI.xlsx`](phase%201(b)%20deliverables/SDI.Excel.BI.xlsx) |
| Power BI dashboard (PBIP) | [`pharma-dwh/powerbi/`](pharma-dwh/powerbi/) |
| Dashboard screenshots | [`screenshots/`](phase%201(b)%20deliverables/screenshots/) |

**Dashboard pages and the SDI question each answers**

| Page | Question |
|---|---|
| SDI Overview | How are sales and demand trending, and is the warehouse up to date? |
| Hospital Demand | Does hospital forecast match actual consumption, and where is demand unfulfilled? |
| Channel Performance | How do revenue and gross margin compare across Retail, Hospital and E-commerce? |
| Medicine Velocity | Which cold-chain medicines are fast-moving vs slow-moving? |

**Refresh results shown in the demo**

| Load | Sales rows | Demand rows | Data through |
|---|---|---|---|
| Historical (refresh 0) | 500,000 | 27,216 | 31-Dec-2025 |
| Refresh 1 | 618,986 | 29,484 | 31-Mar-2026 |
| Refresh 2 | 640,057 | 31,752 | 30-Jun-2026 |

## Phase 1(a) (Milestone 1)

## Demo video

▶️ **[Watch the Phase 1(a) demo video](https://drive.google.com/file/d/1WUAO9YsNblkinA-0MGRtf_X5U6U59g2U/view?usp=sharing)**

## Deliverables

| Deliverable | File |
|---|---|
| Project report | [`deliverables/Phase.1.Report.pdf`](deliverables/Phase.1.Report.pdf) |
| SDI Excel (DWH design) | [`deliverables/SDI.Excel.xlsx`](deliverables/SDI.Excel.xlsx) |
| Pipeline diagram | [`deliverables/SDI_Pipeline.png`](deliverables/SDI_Pipeline.png) |
| All code (Airflow etc.) | [`pharma-dwh/`](pharma-dwh/) |

## The problem we solve

Medicines are sold through retail pharmacies, hospital pharmacies and online, and hospitals order medicines every month. The data sits in 7 separate files, so it is hard to answer: Are sales going up? Which pharmacy and medicine sell the most? Do hospitals get the medicines they ask for?

We built the **SDI data mart**: a fact constellation with **2 facts** (FactSales, FactDemand) and **5 dimensions** (Date, Medicine, Hospital, Pharmacy, Location), loaded and refreshed automatically.

## Pipeline
<img width="526" height="318" alt="image" src="https://github.com/user-attachments/assets/d103d69f-a8fd-49c8-98fc-83c25109cf97" />

Data sources → File-watcher + FastAPI ingestion (batch and stream, with validation) → PostgreSQL staging → DuckDB star schema → published to PostgreSQL `sdi` schema. Grafana monitors ingestion, streaming, storage and queries. Apache Airflow runs every step (DAGs `sdi_00` to `sdi_05`).

## How to run

1. Install **Docker Desktop**.
2. In the `pharma-dwh` folder run: `docker compose up -d --build`
3. Open Airflow at http://localhost:8080 (admin / admin) and trigger `sdi_00_master_pipeline` with **refresh = 0** (historical load), then **refresh = 1** and **refresh = 2** (new data).
4. Open Grafana at http://localhost:3000 (admin / admin) to see the data engineering dashboards.

To start again from zero: `docker compose exec airflow-scheduler python -m scripts.reset`
