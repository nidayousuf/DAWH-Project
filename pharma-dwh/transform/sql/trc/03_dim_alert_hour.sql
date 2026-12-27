-- DimAlert (junk dimension): every combination of the small reading flags, generated once (Type 0).
-- The breach flags and the severity are the ones our dynamic range validation calculates.
CREATE TABLE IF NOT EXISTS trc.dim_alert (
    alert_key INTEGER, temp_breach VARCHAR, humidity_breach VARCHAR, shock_breach VARCHAR, door_open VARCHAR,
    severity VARCHAR, reading_quality VARCHAR, late_arrival VARCHAR, breach_type VARCHAR, is_excursion VARCHAR);

INSERT INTO trc.dim_alert
SELECT row_number() OVER (ORDER BY t, h, s, d, sev_order, q, l), t, h, s, d, sev, q, l,
       CASE WHEN t = 'N' AND h = 'N' AND s = 'N' THEN 'No breach'
            ELSE concat_ws(' + ', CASE WHEN t = 'Y' THEN 'Temperature' END, CASE WHEN h = 'Y' THEN 'Humidity' END,
                                  CASE WHEN s = 'Y' THEN 'Shock' END) END,
       CASE WHEN t = 'Y' OR h = 'Y' OR s = 'Y' THEN 'Y' ELSE 'N' END
FROM (VALUES ('Y'), ('N')) a(t), (VALUES ('Y'), ('N')) b(h), (VALUES ('Y'), ('N')) c(s), (VALUES ('Y'), ('N')) e(d),
     (VALUES ('Normal', 1), ('Warning', 2), ('Critical', 3)) f(sev, sev_order), (VALUES ('Valid'), ('Suspect')) g(q),
     (VALUES ('Y'), ('N')) i(l)
WHERE NOT EXISTS (SELECT 1 FROM trc.dim_alert);

-- DimHour: hour of the day, for the hour-of-day heatmaps (Type 0).
CREATE TABLE IF NOT EXISTS trc.dim_hour AS
SELECT h AS hour_key, lpad(CAST(h AS VARCHAR), 2, '0') || ':00' AS hour_label,
       CASE WHEN h < 6 THEN 'Night (00-06)' WHEN h < 12 THEN 'Morning (06-12)'
            WHEN h < 18 THEN 'Afternoon (12-18)' ELSE 'Evening (18-24)' END AS day_part
FROM range(0, 24) t(h);
