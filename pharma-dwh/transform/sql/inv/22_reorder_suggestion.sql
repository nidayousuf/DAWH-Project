-- I2 Suggested order: for each warehouse and medicine, how many packs to order now.
-- Stock position = available packs + packs in transit to the warehouse. When the position covers fewer days of
-- shipments than safety stock + manufacturing lead time, order up to the order-up-to level
--   average daily shipments x (safety stock + lead time + review cycle days) - position.
-- Pairs that are Not active or Overstock get no suggestion. Open production orders have no destination warehouse yet,
-- so they are not subtracted. Suggestion only: it is not rounded to batch sizes.
UPDATE inv.agg_stock_daily a
SET qty_suggestedorder = CAST(ceil(a.avgdaily_shipped * (m.safety_stockdays + m.mfg_leadtimedays + m.reorder_cycledays)
                                   - (a.qty_available + a.qty_intransit)) AS INTEGER)
FROM inv.dim_medicine m
WHERE a.med_key = m.med_key
  AND a.stock_status NOT IN ('Not active', 'Overstock')
  AND a.avgdaily_shipped > 0
  AND (a.qty_available + a.qty_intransit) / a.avgdaily_shipped < m.safety_stockdays + m.mfg_leadtimedays
  AND ceil(a.avgdaily_shipped * (m.safety_stockdays + m.mfg_leadtimedays + m.reorder_cycledays) - (a.qty_available + a.qty_intransit)) > 0;
