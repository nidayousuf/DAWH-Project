# Pharma Cold-Chain Data Warehouse – Automated DWH + BI Pipeline

Data Analytics and Warehousing (Fall 2026). We built a data warehouse for a pharmaceutical cold-chain company, step by step in four phases.
Everything runs automatically with **Apache Airflow** in Docker, and the results are shown in **Power BI** (for managers) and **Grafana** (for the data engineering team).

## Group members

| Name | ERP ID |
|---|---|
| Nida Yousuf | 31986 |
| Sobia Rizwan | 33904 |
| Hasan Jan Siddiqui | 33901 |

## The four phases at a glance

| Phase | Data mart | Question it answers | Deliverables |
|---|---|---|---|
| 1 | **SDI** – Sales & Demand Intelligence | Are sales growing, and do hospitals get the medicines they ask for? | [phase 1(a)](phase%201(a)%20deliverables/), [phase 1(b)](phase%201(b)%20deliverables/) |
| 2 | **INV** – Inventory & Supply | How much stock is where, what is about to expire, are deliveries on time? | [phase-2-deliverables](phase-2-deliverables/) |
| 3 | **TRC** – Traceability & Cold Chain | Where did the temperature go out of range, which carrier is reliable, which batches need a check? | [phase-3-deliverables](phase-3-deliverables/) |
| 4 | **ENT** – Enterprise Fact Constellation (bonus) | All marts together: supply, demand, stock and cold-chain risk on one screen, running 24/7 | [phase-4-deliverables](phase-4-deliverables/) |

All marts share the same Medicine, Date, Warehouse, Carrier and Batch dimensions, so their numbers match each other.

## Phase 3 + Phase 4 (final submission)

▶️ **[Watch the Phase 3 + 4 demo video](https://drive.google.com/file/d/1jlmwRlXOGU4y6ZkTCiWt7-u_TT8HEc1l/view?usp=sharing)** – live dashboards changing as new data arrives, the master workflow, the 24/7 generator and the "Ask me" chatbot.

### Phase 3 – Traceability & Cold Chain mart

| Deliverable | File |
|---|---|
| Report | [`Phase.3.Report.pdf`](phase-3-deliverables/Phase.3.Report.pdf) |
| DWH design (Excel) | [`Phase.3.DWH.Excel.xlsx`](phase-3-deliverables/Phase.3.DWH.Excel.xlsx) |
| BI design (Excel) | [`Phase.3.BI.Excel.xlsx`](phase-3-deliverables/Phase.3.BI.Excel.xlsx) |
| Star schema | [`TRC_star_schema.png`](phase-3-deliverables/TRC_star_schema.png) |
| Dashboard screenshots | [`dashboard-screenshots/`](phase-3-deliverables/dashboard-screenshots/) |

- Sensor readings from warehouses and trucks are checked against the allowed temperature of the medicines stored there (the limit changes by place and day).
- A micro-batch DAG (`trc_03`) streams 6,000 readings every 3 minutes and raises Critical/Warning alerts.
- Power BI `TRC_Dashboard`: Cold chain excursions, Carrier OTIF and freight, Batch traceability. Grafana 7 and 8 watch it live.

### Phase 4 – Enterprise Fact Constellation, running 24/7

| Deliverable | File |
|---|---|
| Report | [`Phase.4.Report.pdf`](phase-4-deliverables/Phase.4.Report.pdf) |
| Enterprise design (Excel) | [`Phase.4.Enterprise.Excel.xlsx`](phase-4-deliverables/Phase.4.Enterprise.Excel.xlsx) |
| Constellation diagram | [`ENT_constellation.png`](phase-4-deliverables/ENT_constellation.png) |
| Drill-across SQL | [`enterprise_drill_across.sql`](phase-4-deliverables/enterprise_drill_across.sql) |
| Dashboard screenshots | [`dashboard-screenshots/`](phase-4-deliverables/dashboard-screenshots/) |

- `ent_00_enterprise_master` runs every 15 minutes: it starts the SDI, INV and TRC DAGs and waits for each with sensors. Every step has an SLA and 3 retries.
- `ent_02_realtime_simulation`: a 5-thread generator (manufacturing, shipments, warehouse, sales + demand, IoT) on one simulated clock.
- `ent` layer: monthly drill-across tables and 13 checks that prove the marts agree.
- Power BI `ENT_Dashboard`: 360-degree inventory intelligence and Warehouse 360. Grafana 9: health of the whole pipeline.

### Extra: "Ask me" chatbot

A chat assistant inside the SDI, TRC and ENT Power BI dashboards. Click the red **Ask me** button and type a question such as
*"Metformin sales this quarter"* or *"What is fill rate?"*.
- Common questions are answered inside Power BI, even offline.
- Harder questions go to our API (`localhost:8010`). If an AI model is set up (Gemini online or Ollama offline, see
  [`pharma-dwh/assistant_ai.env.example`](pharma-dwh/assistant_ai.env.example)), it writes one read-only SQL query on the warehouse.
- Source code: [`pharma-dwh/powerbi/visuals/sdi-assistant/`](pharma-dwh/powerbi/visuals/sdi-assistant/).

The Phase 1 SDI dashboard was also redesigned in the same layout as Phases 2–4.

## Phase 2 – Inventory & Supply mart

| Deliverable | File |
|---|---|
| Report | [`Phase.2.Report.pdf`](phase-2-deliverables/Phase.2.Report.pdf) |
| Data generation report | [`Phase.2.Data.Generation.Report.pdf`](phase-2-deliverables/Phase.2.Data.Generation.Report.pdf) |
| DWH design (Excel) | [`Phase.2.DWH.Excel.xlsx`](phase-2-deliverables/Phase.2.DWH.Excel.xlsx) |
| BI design (Excel) | [`Phase.2.BI.Excel.xlsx`](phase-2-deliverables/Phase.2.BI.Excel.xlsx) |
| Star schema | [`INV_star_schema.drawio.png`](phase-2-deliverables/INV_star_schema.drawio.png) |

## Phase 1(b) – SDI BI layer

▶️ **[Watch the Phase 1(b) BI demo video](https://drive.google.com/file/d/1Cwe5zKsSaPXG9guyvbHXLkQrbyWY-axf/view?usp=sharing)**

| Deliverable | File |
|---|---|
| BI report | [`Phase.1.BI.Report.pdf`](phase%201(b)%20deliverables/Phase.1.BI.Report.pdf) |
| SDI Excel BI | [`SDI.Excel.BI.xlsx`](phase%201(b)%20deliverables/SDI.Excel.BI.xlsx) |
| Screenshots | [`screenshots/`](phase%201(b)%20deliverables/screenshots/) |

## Phase 1(a) – SDI data mart

▶️ **[Watch the Phase 1(a) demo video](https://drive.google.com/file/d/1WUAO9YsNblkinA-0MGRtf_X5U6U59g2U/view?usp=sharing)**

| Deliverable | File |
|---|---|
| Report | [`Phase.1.Report (a).pdf`](phase%201(a)%20deliverables/Phase.1.Report%20(a).pdf) |
| Data generation report | [`Data_Generation_Report.pdf`](phase%201(a)%20deliverables/Data_Generation_Report.pdf) |
| SDI Excel (DWH design) | [`SDI.Excel.xlsx`](phase%201(a)%20deliverables/SDI.Excel.xlsx) |

## How the pipeline works

Data generator → file-watcher and FastAPI ingestion (batch files and streaming, with validation) → PostgreSQL staging → DuckDB star schemas →
quality checks → published to PostgreSQL (`sdi`, `inv`, `trc`, `ent`) → Power BI and Grafana. Airflow runs every step.

## How to run

1. Install **Docker Desktop**.
2. In the `pharma-dwh` folder run: `docker compose up -d --build`
3. Open Airflow at http://localhost:8080 (admin / admin).
   - Phases 1–3: trigger `sdi_00_master_pipeline`, `inv_00_master_pipeline` and `trc_00_master_pipeline` with **refresh = 0**, then **1** and **2**.
   - Phase 4: trigger `ent_02_realtime_simulation` (24/7 data), then `ent_00_enterprise_master` with **refresh = 3** (or unpause it to run every 15 minutes).
4. Open Grafana at http://localhost:3000 (admin / admin) for the data engineering dashboards (0–9).
5. Open the Power BI projects in [`pharma-dwh/powerbi/`](pharma-dwh/powerbi/) and click **Refresh**.

To start again from zero: `docker compose exec airflow-scheduler python -m scripts.reset`
