-- Source of the "Trial of the cold-chain rules" table on the Metric.Rules sheet of Phase.3.DWH.Excel.xlsx.
-- Reads the published trc mart (schema trc) after refresh 2; nothing is written.
-- Run:  docker compose cp ..\phase-3-deliverables\metric_rules_trial.sql postgres:/tmp/t.sql
--       docker compose exec postgres psql -U postgres -d pharma_dwh -P pager=off -f /tmp/t.sql
-- Cut-off dates = the end of each load: historical, refresh 1, refresh 2. Rules are those on Metric.Rules.

\echo == Sensor readings and excursion readings (dynamic range validation)
with cut(d) as (values (date '2025-12-31'), (date '2026-03-31'), (date '2026-06-30'))
select d as cut_off,
       count(*) as readings,
       count(*) filter (where excursion_flag = 'Y') as excursion_readings,
       count(*) filter (where temperature_c < allowed_min_c or temperature_c > allowed_max_c) as temp_breaches,
       count(*) filter (where humidity_pct > allowed_max_hum) as humidity_breaches,
       count(*) filter (where shock_g > 2.5) as shock_breaches,
       round(100.0 * avg((flags_agree = 'Y')::int), 2) as validation_agreement_pct
from cut join trc.fact_telemetry f on f.event_ts < d + 1
group by d order by d;

\echo == Excursion events (gaps and islands) and time in range
with cut(d) as (values (date '2025-12-31'), (date '2026-03-31'), (date '2026-06-30'))
select d as cut_off,
       (select count(*) from trc.fact_excursion_event e where e.start_ts < d + 1) as excursion_events,
       (select count(*) from trc.fact_excursion_event e where e.start_ts < d + 1 and severity = 'Critical') as critical_events,
       (select round((100 * (1 - sum(excursion_minutes) / sum(exposure_minutes)))::numeric, 2)
          from trc.agg_thermal_daily a where a.date_key <= to_char(d, 'YYYYMMDD')::int) as time_in_range_pct,
       (select round((sum(excursion_minutes) / 60)::numeric, 1)
          from trc.agg_thermal_daily a where a.date_key <= to_char(d, 'YYYYMMDD')::int) as hours_out_of_range
from cut order by d;

\echo == Mean Kinetic Temperature by area (dH/R = 10,000 K)
select area_type,
       round((10000 / -ln(avg(exp(-10000 / (temperature_c + 273.15)))) - 273.15)::numeric, 2) as mkt_c,
       round(min(temperature_c)::numeric, 1) as min_c, round(max(temperature_c)::numeric, 1) as max_c
from trc.fact_telemetry group by area_type order by area_type;

\echo == Shipments: OTIF, freight per pack, shocks, compliance gap
with cut(d) as (values (date '2025-12-31'), (date '2026-03-31'), (date '2026-06-30'))
select d as cut_off, count(*) as lines,
       round(100 * avg(is_otif), 2) as otif_pct, round(100 * avg(is_ontime), 2) as ontime_pct, round(100 * avg(is_infull), 2) as infull_pct,
       round(sum(freight_cost_usd) / sum(qty_shipped), 4) as freight_per_pack,
       count(*) filter (where shock_breach_readings > 0) as lines_with_shock,
       count(*) filter (where compliance_gap = 'Y') as compliance_gaps
from cut join trc.fact_shipment_coldchain s on s.delivered_datekey <= to_char(d, 'YYYYMMDD')::int
group by d order by d;

\echo == Lots against the 24-hour excursion budget (after refresh 2)
select integrity_status, quality_action, count(*) as lots, round(sum(value_on_hand_usd)) as value_on_hand_usd
from trc.fact_batch_trace group by rollup ((integrity_status, quality_action)) order by 1 nulls last;
