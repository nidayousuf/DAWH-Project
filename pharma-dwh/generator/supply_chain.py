"""Oversampling for the supply-chain files (02 manufacturing, 03 delivery, 04 warehouse).

The three files describe one chain: order -> shipment line -> warehouse lot -> daily snapshots.
They are therefore generated together, never by sampling single rows:

  * New orders  - every order of the same quarter one year earlier is copied with its delivery
    lines (+9.1% extra copies for growth). All IDs in a chain move by the same offset.
  * New lots    - a copied delivery line brings the daily history of its original lot, from the
    arrival date onwards.
  * Open lots   - lots still holding stock at the end of the history, and shipments that were
    still on the way, are simulated day by day until they are depleted or expire.

Everything is deterministic: a later refresh rebuilds the earlier chains exactly, so every lot
continues where the previous file stopped. Days-to-expiry is always derived from the dates.
Like the history, an order's later events (e.g. delivery) may fall after the quarter ends.
"""
import re

import numpy as np
import pandas as pd

NEAR_EXPIRY_DAYS = 180                  # same threshold as the history
QUARANTINE_DAYS = [1, 2, 3]             # released after 1-3 days, about equally often
ISO = "%Y-%m-%d"
MFG_DATES = ["OrderDate", "PlannedStartDate", "PlannedCompletionDate", "ActualStartDate",
             "ActualCompletionDate", "QualitySampleDate", "BatchReleaseDate", "ExpiryDate"]
DLV_DATES = ["DispatchDate", "PromisedDeliveryDate", "ActualDeliveryDate"]
LINE = ["ShipmentID", "ShipmentLineNumber"]
LOT_LINE = ["InboundShipmentID", "InboundShipmentLineNumber"]


def _offset_id(value: str, offset: int, year: int = None) -> str:
    """'WHLOT-0000658' + 100000 -> 'WHLOT-0100658'; batches also get the new year (B25 -> B26)."""
    m = re.match(r"^(.*?)(\d+)$", value)
    if not m:
        return value
    prefix, number = m.groups()
    if year:
        prefix = re.sub(r"^B\d\d", f"B{year % 100:02d}", prefix)
    return f"{prefix}{int(number) + offset:0{len(number)}d}"


def _shift(df: pd.DataFrame, cols, years: int):
    for col in cols:
        s = pd.to_datetime(df[col], format=ISO, errors="coerce")
        df[col] = (s + pd.DateOffset(years=years)).dt.strftime(ISO).where(s.notna(), df[col])


def _chains(mfg, dlv, cfg, quarter: int, growth: float, seed: int):
    """Orders and delivery lines created in one future quarter, plus the template line of each."""
    ordered = pd.to_datetime(mfg.OrderDate, format=ISO)
    first = pd.Timestamp(cfg["start"]).month
    base = mfg[(ordered.dt.year == cfg["base_year"])
               & ordered.dt.month.between(first, first + cfg["months"] - 1)]
    rng = np.random.default_rng([seed, quarter])
    extra = rng.choice(base.index.values, size=int(round(len(base) * (growth - 1))), replace=False)
    year = pd.Timestamp(cfg["start"]).year

    orders, lines = [], []
    for rows, off in ((base, 100000 * quarter), (base.loc[sorted(extra)], 100000 * quarter + 50000)):
        o = rows.copy()
        d = dlv[dlv.ProductionBatchID.isin(o.ProductionBatchID)].copy()
        mo_map = {mo: _offset_id(mo.replace(str(cfg["base_year"]), str(year)), off)
                  for mo in o.ManufacturingOrderID}
        for frame in (o, d):
            frame["ManufacturingOrderID"] = frame.ManufacturingOrderID.map(mo_map)
            frame["ProductionBatchID"] = [_offset_id(v, off, year) for v in frame.ProductionBatchID]
        d["_template"] = list(zip(d.ShipmentID, d.ShipmentLineNumber))
        d["_offset"] = off
        d["ShipmentID"] = [_offset_id(v, off) for v in d.ShipmentID]
        d["SSCC18"] = [_offset_id(v, off * 10) for v in d.SSCC18]
        d["SealNumber"] = [_offset_id(v, off) for v in d.SealNumber]
        _shift(o, MFG_DATES, cfg["shift_years"])
        _shift(d, DLV_DATES, cfg["shift_years"])
        o["RecordCreatedTimestampUTC"] = (
            pd.to_datetime(o.RecordCreatedTimestampUTC, utc=True)
            + pd.DateOffset(years=cfg["shift_years"])).dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        orders.append(o)
        lines.append(d)
    return pd.concat(orders, ignore_index=True), pd.concat(lines, ignore_index=True)


def _set_expiry_fields(row: dict, day: pd.Timestamp, expiry: pd.Timestamp):
    """DaysToExpiry, near-expiry flag and status always agree with the two dates."""
    days = max((expiry - day).days, 0)
    near = 0 < days <= NEAR_EXPIRY_DAYS and int(row["ClosingQuantityPacks"]) > 0
    row["DaysToExpiry"] = str(days)
    row["NearExpiryFlag"] = "Y" if near else "N"
    if row["InventoryStatus"] in ("Available", "Near expiry"):
        row["InventoryStatus"] = "Near expiry" if near else "Available"


def _clone_lot(template: pd.DataFrame, line, shift_years: int, year: int) -> list:
    t = template.copy()
    _shift(t, ["SnapshotDate", "BatchExpiryDate"], shift_years)
    t["WarehouseLotID"] = [_offset_id(v, line["_offset"]) for v in t.WarehouseLotID]
    t["InboundShipmentID"] = line["ShipmentID"]
    t["ProductionBatchID"] = line["ProductionBatchID"]
    rows = t.to_dict("records")
    for row in rows:
        _set_expiry_fields(row, pd.Timestamp(row["SnapshotDate"]),
                           pd.Timestamp(row["BatchExpiryDate"]))
    return rows


def _simulate(lot: dict, start: pd.Timestamp, end: pd.Timestamp, donors: pd.DataFrame,
              stockout_flags, rng, received: int = None) -> list:
    """Daily snapshots of one lot from `start` to `end`. `received` marks a newly arriving lot;
    otherwise `lot` is the last historical row. Daily activity (picking, damage, counts, ...) is
    borrowed from a random historical day; the stock balance is recalculated."""
    expiry = pd.Timestamp(lot["BatchExpiryDate"])
    stock = 0 if received is not None else int(lot["ClosingQuantityPacks"])
    if received is not None:
        quarantine_left = int(rng.choice(QUARANTINE_DAYS))
    else:   # a lot can still be in quarantine at the year end
        quarantine_left = 1 if lot["InventoryStatus"] == "Quarantined" else 0
    rows = []
    for day in pd.date_range(start, end):
        donor = donors.iloc[int(rng.integers(len(donors)))]
        opening, arrived, putaway, damaged, shipped, picked, expired, adjust = (
            stock, 0, 0, 0, 0, 0, 0, 0)
        dock, accuracy, fefo, counted, variance = "", "", "Y", "N", "0"
        if received is not None and day == start:
            arrived = received
            damaged = min(int(rng.integers(0, max(2, received // 400))), arrived)
            putaway = arrived - damaged
            stock = putaway
            dock = str(round(float(rng.uniform(3, 12)), 1))
            status, activity = "Quarantined", "Receive and putaway"
        elif day >= expiry:
            expired, stock = stock, 0
            status, activity = "Expired", "Expiry disposal pending"
        elif quarantine_left > 0:
            quarantine_left -= 1
            status, activity = "Quarantined", "Storage monitoring"
        else:
            damaged = min(int(donor.DamagedQuantityPacks), stock)
            adjust = max(int(donor.AdjustmentQuantityPacks), damaged - stock)
            shipped = min(int(donor.ShippedQuantityPacks), stock - damaged + adjust)
            stock = stock - damaged + adjust - shipped
            picked = min(int(donor.PickedQuantityPacks), stock)
            accuracy, fefo = donor.OrderPickingAccuracyPct, donor.FEFOComplianceFlag
            counted, variance = donor.CycleCountPerformedFlag, donor.CycleCountVariancePacks
            status = "Available" if stock else "Depleted"
            activity = "Pick and dispatch"
        quarantined = stock if status == "Quarantined" else 0
        reserved = 0
        if status == "Available" and int(donor.ClosingQuantityPacks):
            share = int(donor.ReservedQuantityPacks) / int(donor.ClosingQuantityPacks)
            reserved = min(int(round(stock * share)), stock)
        row = dict(lot)
        row.update({
            "SnapshotDate": day.strftime(ISO), "InventoryStatus": status,
            "OpeningQuantityPacks": opening, "ReceivedQuantityPacks": arrived,
            "PutawayQuantityPacks": putaway, "QuarantineQuantityPacks": quarantined,
            "AvailableQuantityPacks": stock - quarantined - reserved,
            "ReservedQuantityPacks": reserved, "PickedQuantityPacks": picked,
            "ShippedQuantityPacks": shipped, "TransferInQuantityPacks": 0,
            "TransferOutQuantityPacks": 0, "DamagedQuantityPacks": damaged,
            "ExpiredQuantityPacks": expired, "AdjustmentQuantityPacks": adjust,
            "ClosingQuantityPacks": stock,
            "StockoutFlag": str(rng.choice(stockout_flags)) if status == "Depleted" else "N",
            "FEFOComplianceFlag": fefo, "CycleCountPerformedFlag": counted,
            "CycleCountVariancePacks": variance, "DockToStockHours": dock,
            "OrderPickingAccuracyPct": accuracy, "WarehouseActivityStatus": activity,
        })
        row = {k: str(v) for k, v in row.items()}
        _set_expiry_fields(row, day, expiry)
        rows.append(row)
        if stock == 0 and status in ("Depleted", "Expired"):
            break
    return rows


def generate_supply_chain(mfg, dlv, wh, refreshes: dict, refresh: int, growth: float,
                          seed: int = 42):
    """Returns (new_manufacturing, new_delivery, new_warehouse, lots) for one refresh. The
    warehouse frame has no final InventorySnapshotID yet; the caller numbers the rows. `lots`
    lists every lot known so far (for linking sales rows to the stock they came from)."""
    cfg = refreshes[refresh]
    start = pd.Timestamp(cfg["start"])
    end = start + pd.DateOffset(months=cfg["months"]) - pd.Timedelta(days=1)
    history_end = pd.Timestamp(wh.SnapshotDate.max())
    future_start = history_end + pd.Timedelta(days=1)
    wh = wh.sort_values(["WarehouseLotID", "SnapshotDate"])
    lots = {key: frame for key, frame in wh.groupby(LOT_LINE, sort=False)}
    active = wh[(wh.WarehouseActivityStatus == "Pick and dispatch")
                & (wh.InventoryStatus != "Depleted")]
    donors_by_med = {k: f for k, f in active.groupby(["MedicineID", "WarehouseID"])}
    donors_any_wh = {k: f for k, f in active.groupby("MedicineID")}
    stockout_flags = wh.StockoutFlag[wh.InventoryStatus == "Depleted"].to_numpy()

    def donors(med, warehouse):
        found = donors_by_med.get((med, warehouse))
        return found if found is not None else donors_any_wh.get(med, active)

    rows = []
    # 1. lots that still hold stock at the end of the history
    last = wh.groupby("WarehouseLotID", sort=True).tail(1)
    last = last[(last.SnapshotDate == history_end.strftime(ISO))
                & (last.ClosingQuantityPacks.astype(int) > 0)]
    for lot in last.to_dict("records"):
        rng = np.random.default_rng([seed, int(lot["WarehouseLotID"].split("-")[1])])
        own = active[active.WarehouseLotID == lot["WarehouseLotID"]]
        pool = own if len(own) >= 10 else donors(lot["MedicineID"], lot["WarehouseID"])
        rows += _simulate(lot, future_start, end, pool, stockout_flags, rng)

    # 2. shipments that were still on the way at the end of the history
    has_lot = pd.MultiIndex.from_frame(dlv[LINE]).isin(list(lots))
    arrival = pd.to_datetime(dlv.ActualDeliveryDate, format=ISO, errors="coerce")
    pending = dlv[~has_lot & (arrival > history_end)].sort_values(["ActualDeliveryDate", *LINE])
    next_lot = int(wh.WarehouseLotID.str.split("-").str[1].astype(int).max()) + 1
    orders_by_batch = mfg.set_index("ProductionBatchID")
    for i, line in enumerate(pending.to_dict("records")):
        arrived = pd.Timestamp(line["ActualDeliveryDate"])
        if arrived > end:
            continue
        med, warehouse = line["MedicineID"], line["DestinationWarehouseID"]
        order = orders_by_batch.loc[line["ProductionBatchID"]]
        like_med = wh[wh.MedicineID == med]
        like_both = like_med[like_med.WarehouseID == warehouse]
        sample = like_both if len(like_both) else like_med
        lot = sample.iloc[-1].to_dict()       # storage condition and bin size of the medicine
        site = wh[wh.WarehouseID == warehouse].iloc[-1]
        if not len(like_both):
            lot["StorageZoneID"] = site.StorageZoneID
        for col in ["WarehouseID", "WarehouseGLN", "WarehouseName",
                    "WarehouseTotalCapacityPacks"]:
            lot[col] = site[col]
        lot.update({
            "WarehouseLotID": f"WHLOT-{next_lot + i:07d}", "MedicineID": med,
            "InboundShipmentID": line["ShipmentID"],
            "InboundShipmentLineNumber": line["ShipmentLineNumber"],
            "ProductionBatchID": line["ProductionBatchID"], "GTIN14": line["GTIN14"],
            "BatchExpiryDate": order.ExpiryDate,
            "AllocatedBinCapacityPacks": str(max(int(lot["AllocatedBinCapacityPacks"]),
                                                 int(line["ReceivedQuantityPacks"]))),
        })
        rng = np.random.default_rng([seed, next_lot + i])
        rows += _simulate(lot, arrived, end, donors(med, warehouse), stockout_flags, rng,
                          received=int(line["ReceivedQuantityPacks"]))

    # 3. lots created by the orders of this and earlier refreshes
    new_mfg = new_dlv = None
    for quarter in range(1, refresh + 1):
        q = refreshes[quarter]
        orders, lines = _chains(mfg, dlv, q, quarter, growth, seed)
        for line in lines.to_dict("records"):
            template = lots.get(line["_template"])
            if template is not None:
                rows += _clone_lot(template, line, q["shift_years"],
                                   pd.Timestamp(q["start"]).year)
        if quarter == refresh:
            new_mfg = orders
            new_dlv = lines.drop(columns=["_template", "_offset"])

    new_wh = pd.DataFrame(rows, columns=wh.columns)
    catalogue = (pd.concat([wh, new_wh], ignore_index=True)
                 .groupby("WarehouseLotID", as_index=False)
                 .agg(ProductionBatchID=("ProductionBatchID", "first"),
                      MedicineID=("MedicineID", "first"), WarehouseID=("WarehouseID", "first"),
                      BatchExpiryDate=("BatchExpiryDate", "first"),
                      arrived=("SnapshotDate", "min"), last_seen=("SnapshotDate", "max")))
    new_wh = new_wh[new_wh.SnapshotDate.between(start.strftime(ISO), end.strftime(ISO))]
    new_wh = new_wh.sort_values(["SnapshotDate", "WarehouseLotID"]).reset_index(drop=True)
    return new_mfg, new_dlv, new_wh, catalogue


def link_sales_to_lots(sales: pd.DataFrame, lots: pd.DataFrame) -> pd.DataFrame:
    """Points every pharmacy delivery at an existing lot, as in the history: same medicine,
    received into the pharmacy while the lot was in stock, and not expired when sold. The source
    warehouse is kept if it has such a lot, and the most recently arrived lot wins. If no lot
    was in stock on the copied delivery date, the delivery date moves into the life of a lot
    that fits the sale. Uses no random numbers; only lot and delivery columns change."""
    lots = lots.copy()
    for col in ("arrived", "last_seen", "BatchExpiryDate"):
        lots[col] = pd.to_datetime(lots[col], format=ISO)
    lots = lots.sort_values(["arrived", "WarehouseLotID"])
    by_med = {med: frame for med, frame in lots.groupby("MedicineID")}
    keys = ["PharmacyDeliveryID", "MedicineID", "SourceWarehouseID", "PharmacyDeliveryDate"]
    sold = pd.to_datetime(sales.SalesDate, format="%m/%d/%Y")
    span = sold.groupby([sales[k] for k in keys]).agg(["min", "max"])

    def us(d):                              # the sales file uses M/D/YYYY
        return f"{d.month}/{d.day}/{d.year}"

    chosen = []
    for key, first_sale, last_sale in span.itertuples():
        _, med, warehouse, delivered_text = key
        delivered = pd.to_datetime(delivered_text, format="%m/%d/%Y")
        fits = by_med[med]
        fits = fits[fits.BatchExpiryDate > last_sale]
        in_stock = fits[(fits.arrived <= delivered) & (fits.last_seen >= delivered)]
        if len(in_stock):
            pool = in_stock
        else:
            pool = fits[fits.arrived <= first_sale]
        if pool.empty:
            raise ValueError(f"No warehouse lot of {med} can supply sales on {us(first_sale)}")
        same_site = pool[pool.WarehouseID == warehouse]
        lot = (same_site if len(same_site) else pool).iloc[-1]
        if not len(in_stock):
            delivered = min(lot.arrived + pd.Timedelta(days=6), lot.last_seen, first_sale)
        chosen.append((*key, lot.WarehouseLotID, lot.ProductionBatchID, lot.WarehouseID,
                       us(delivered), us(lot.BatchExpiryDate), lot.BatchExpiryDate))

    new_cols = ["WarehouseLotID", "ProductionBatchID", "SourceWarehouseID",
                "PharmacyDeliveryDate", "BatchExpiryDate"]
    found = pd.DataFrame(chosen, columns=keys + ["_" + c for c in new_cols] + ["_expiry"])
    out = sales.merge(found, on=keys, how="left")      # a left merge keeps the row order
    for col in new_cols:
        out[col] = out["_" + col]
    out["DaysToExpiryAtSale"] = (out["_expiry"] - sold.reset_index(drop=True)).dt.days.astype(str)
    return out[sales.columns]
