"""Source-file contracts for the 7 OLTP extracts.

Each entry says how a file is recognised, which staging table it lands in, its primary key,
the column types, and the validation rules applied before a row is allowed into staging.
The same contract is used by the ingestion API, the data generator and the report.
"""
import re
import pandas as pd


def snake(name: str) -> str:
    """SalesTransactionID -> sales_transaction_id, ICD10Category -> icd10_category."""
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name.strip())
    s = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1_\2", s)
    return s.lower()


SOURCES = {
    "master": dict(
        pattern="01_master", table="master_data", pk=["medicine_id", "effective_from_date"],
        dates=["effective_from_date"], timestamps=[],
        ints=["pack_size", "storage_min_temp_c", "storage_max_temp_c", "max_humidity_pct",
              "shelf_life_months", "minimum_remaining_shelf_life_days",
              "manufacturing_lead_time_days", "standard_batch_size_packs", "safety_stock_days",
              "reorder_review_cycle_days"],
        floats=["unit_manufacturing_cost_usd", "wholesale_price_usd",
                "recommended_retail_price_usd"],
        required=["medicine_id", "generic_name", "therapeutic_class"],
    ),
    "manufacturing": dict(
        pattern="02_manufacturing", table="manufacturing", pk=["manufacturing_order_id"],
        dates=["order_date", "planned_start_date", "planned_completion_date", "actual_start_date",
               "actual_completion_date", "quality_sample_date", "batch_release_date",
               "expiry_date"],
        timestamps=["record_created_timestamp_utc"],
        ints=["planned_quantity_packs", "actual_quantity_packs", "rejected_quantity_packs",
              "released_quantity_packs", "standard_batch_size_packs",
              "manufacturing_lead_time_days", "delay_days"],
        floats=["yield_pct", "setup_hours", "run_hours", "downtime_hours", "labor_cost_usd",
                "material_cost_usd", "overhead_cost_usd", "total_manufacturing_cost_usd",
                "cost_per_released_pack_usd"],
        required=["manufacturing_order_id", "production_batch_id", "medicine_id", "order_date"],
    ),
    "delivery": dict(
        pattern="03_manufacturer_delivery", table="manufacturer_delivery",
        pk=["shipment_id", "shipment_line_number"],
        dates=["dispatch_date", "promised_delivery_date", "actual_delivery_date"], timestamps=[],
        ints=["shipment_line_number", "shipped_quantity_packs", "received_quantity_packs",
              "damaged_quantity_packs", "short_quantity_packs", "distance_miles",
              "transit_hours"],
        floats=["freight_cost_usd", "freight_cost_per_pack_usd"],
        required=["shipment_id", "medicine_id", "dispatch_date"],
    ),
    "warehouse": dict(
        pattern="04_warehouse", table="warehouse_snapshot", pk=["inventory_snapshot_id"],
        dates=["snapshot_date", "batch_expiry_date"], timestamps=[],
        ints=["inbound_shipment_line_number", "days_to_expiry", "opening_quantity_packs",
              "received_quantity_packs", "putaway_quantity_packs", "quarantine_quantity_packs",
              "available_quantity_packs", "reserved_quantity_packs", "picked_quantity_packs",
              "shipped_quantity_packs", "transfer_in_quantity_packs",
              "transfer_out_quantity_packs", "damaged_quantity_packs",
              "expired_quantity_packs", "adjustment_quantity_packs", "closing_quantity_packs",
              "cycle_count_variance_packs", "allocated_bin_capacity_packs",
              "warehouse_total_capacity_packs"],
        floats=["dock_to_stock_hours", "order_picking_accuracy_pct"],
        required=["inventory_snapshot_id", "snapshot_date", "medicine_id", "warehouse_id"],
    ),
    "sales": dict(
        pattern="05_pharmacy_sales", table="pharmacy_sales", pk=["sales_transaction_id"],
        dates=["sales_date", "pharmacy_delivery_date", "batch_expiry_date"],
        timestamps=["sales_timestamp_utc"],
        ints=["delivery_quantity_packs", "days_to_expiry_at_sale", "quantity_sold_packs",
              "returned_quantity_packs"],
        floats=["unit_retail_price_usd", "gross_sales_amount_usd", "discount_amount_usd",
                "net_sales_amount_usd", "sales_tax_usd", "cost_of_goods_sold_usd",
                "gross_margin_usd"],
        required=["sales_transaction_id", "sales_date", "medicine_id", "pharmacy_id"],
    ),
    "demand": dict(
        pattern="06_hospital_demand", table="hospital_demand", pk=["hospital_demand_record_id"],
        dates=["demand_month"], timestamps=[],
        ints=["licensed_beds", "icu_beds", "average_occupancy_rate_pct", "catchment_population",
              "estimated_disease_cases", "disease_related_admissions", "outpatient_encounters",
              "forecast_demand_packs", "requested_quantity_packs", "approved_quantity_packs",
              "received_quantity_packs", "emergency_request_quantity_packs",
              "opening_stock_packs", "dispensed_quantity_packs", "consumed_quantity_packs",
              "wastage_quantity_packs", "closing_stock_packs", "unfulfilled_demand_packs",
              "stockout_days", "average_lead_time_days"],
        floats=["service_level_pct", "demand_trend_index"],
        required=["hospital_demand_record_id", "demand_month", "hospital_id", "medicine_id"],
    ),
    "iot": dict(
        pattern="07_iot_streaming", table="iot_readings", pk=["sensor_reading_id"],
        dates=[], timestamps=["event_timestamp_utc", "ingestion_timestamp_utc"],
        ints=["event_sequence_number", "signal_strength_dbm", "storage_min_temp_c",
              "storage_max_temp_c", "max_humidity_pct", "data_latency_seconds"],
        floats=["temperature_c", "relative_humidity_pct", "latitude", "longitude", "shock_g",
                "battery_level_pct"],
        required=["sensor_reading_id", "device_id", "event_timestamp_utc"],
    ),
}

ORDER = ["master", "manufacturing", "delivery", "warehouse", "sales", "demand", "iot"]

MIN_DATE = pd.Timestamp("2023-01-01")
MAX_DATE = pd.Timestamp("2030-12-31")


def detect_source(filename: str):
    low = filename.lower()
    for key, spec in SOURCES.items():
        if spec["pattern"] in low:
            return key
    return None


def _parse_dates(series: pd.Series) -> pd.Series:
    s = series.astype("string").str.strip().replace("", pd.NA)
    iso = pd.to_datetime(s, format="%Y-%m-%d", errors="coerce")
    us = pd.to_datetime(s, format="%m/%d/%Y", errors="coerce")
    return iso.fillna(us)


def coerce_types(df: pd.DataFrame, key: str):
    """Returns (typed_df, bad_mask, reason_series). Unparseable values become NULL and the
    row is flagged as malformed."""
    spec = SOURCES[key]
    df = df.copy()
    df.columns = [snake(c) for c in df.columns]
    reasons = pd.Series("", index=df.index, dtype="object")

    def flag(mask, text):
        nonlocal reasons
        reasons = reasons.where(~mask, reasons + text + "; ")

    for c in spec["dates"]:
        if c in df:
            raw = df[c].astype("string").str.strip().replace("", pd.NA)
            parsed = _parse_dates(df[c])
            flag(raw.notna() & parsed.isna(), f"invalid date in {c}")
            df[c] = parsed.dt.date
    for c in spec["timestamps"]:
        if c in df:
            raw = df[c].astype("string").str.strip().replace("", pd.NA)
            parsed = pd.to_datetime(raw, errors="coerce", utc=True)
            flag(raw.notna() & parsed.isna(), f"invalid timestamp in {c}")
            df[c] = parsed.dt.tz_convert(None)
    for c in spec["ints"] + spec["floats"]:
        if c in df:
            raw = df[c].astype("string").str.strip().replace("", pd.NA)
            num = pd.to_numeric(raw, errors="coerce")
            flag(raw.notna() & num.isna(), f"non-numeric {c}")
            if c in spec["ints"]:
                frac = num.notna() & (num % 1 != 0)
                flag(frac, f"non-integer {c}")
                num = num.round().astype("Int64")
            df[c] = num
    text_cols = [c for c in df.columns
                 if c not in spec["dates"] + spec["timestamps"] + spec["ints"] + spec["floats"]]
    for c in text_cols:
        df[c] = df[c].astype("string").str.strip().replace("", pd.NA)

    for c in spec["required"]:
        if c not in df:
            raise ValueError(f"{key}: required column {c} missing from file")
        flag(df[c].isna(), f"null {c}")
    return df, reasons


def business_rules(df: pd.DataFrame, key: str, reasons: pd.Series) -> pd.Series:
    """Domain validation (spec: price > 0, valid dates, non-null SKU IDs, ...)."""
    def flag(mask, text):
        nonlocal reasons
        mask = mask.fillna(False)
        reasons = reasons.where(~mask, reasons + text + "; ")

    if key == "master":
        flag(~df.medicine_id.str.match(r"^MED\d{3}$"), "bad MedicineID format")
        flag(df.wholesale_price_usd <= 0, "wholesale price <= 0")
        flag(df.recommended_retail_price_usd <= 0, "retail price <= 0")
        flag(df.wholesale_price_usd > df.recommended_retail_price_usd, "wholesale > retail")
        flag(~df.cold_chain_flag.isin(["Y", "N"]), "ColdChainFlag not Y/N")
    elif key == "sales":
        d = pd.to_datetime(df.sales_date)
        flag((d < MIN_DATE) | (d > MAX_DATE), "sales_date out of range")
        flag(df.quantity_sold_packs <= 0, "quantity <= 0")
        flag(df.unit_retail_price_usd <= 0, "price <= 0")
        flag(df.net_sales_amount_usd < 0, "negative net sales")
        flag((df.gross_sales_amount_usd - df.discount_amount_usd
              - df.net_sales_amount_usd).abs() > 0.02, "net != gross - discount")
        flag(~df.medicine_id.str.match(r"^MED\d{3}$"), "bad MedicineID format")
    elif key == "demand":
        d = pd.to_datetime(df.demand_month)
        flag((d < MIN_DATE) | (d > MAX_DATE), "demand_month out of range")
        flag(d.dt.day != 1, "demand_month not first of month")
        for c in ["forecast_demand_packs", "requested_quantity_packs", "received_quantity_packs",
                  "consumed_quantity_packs"]:
            flag(df[c] < 0, f"negative {c}")
    elif key == "iot":
        flag((df.temperature_c < -40) | (df.temperature_c > 60), "temperature out of sensor range")
        flag((df.relative_humidity_pct < 0) | (df.relative_humidity_pct > 100), "humidity out of range")
    elif key in ("manufacturing", "delivery", "warehouse"):
        qty = [c for c in SOURCES[key]["ints"] if c.endswith("_packs")
               and "adjustment" not in c and "variance" not in c]
        for c in qty:
            if c in df:
                flag(df[c] < 0, f"negative {c}")

    pk = SOURCES[key]["pk"]
    flag(df.duplicated(subset=pk, keep="first"), "duplicate primary key in file")
    return reasons
