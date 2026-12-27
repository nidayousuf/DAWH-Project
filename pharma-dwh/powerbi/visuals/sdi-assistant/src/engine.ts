/*
 * Rule-based question engine for the DWH Assistant visual.
 * No AI service and no internet: it reads the rows Power BI hands to the visual
 * (already filtered by the page slicers) and answers in plain words.
 */

export type Kind = "medicine" | "class" | "disease" | "region" | "state" | "city" | "channel" | "month" | "quarter" | "year" | "other";

export interface Column { name: string; kind: Kind; isMeasure: boolean; money: boolean; pct: boolean; }
export interface Table { columns: Column[]; rows: (string | number | Date | null)[][]; }

export interface Reply {
    text: string;                    // the answer in simple words
    table?: { headers: string[]; rows: string[][]; numeric: boolean[] };
    bars?: { label: string; value: number; display: string }[];
    chips?: string[];                // suggested next questions
    note?: string;                   // small grey line (what was understood)
}

interface Rec { cat: Partial<Record<Kind, string>>; month: number | null; vals: number[]; }
interface Period { from: number; to: number; label: string; }
const inP = (p: Period) => /^(this|last|the last|all data)/.test(p.label) ? (p.label.startsWith("all data") ? "in " + p.label : p.label) : "in " + p.label;  // month index = year*12 + month0, inclusive

const KIND_WORDS: [Kind, RegExp][] = [
    ["disease", /\b(diseases?|disease categor(y|ies)|conditions?)\b/],
    ["class", /\b(class(es)?|medicine class(es)?|categor(y|ies)|therap(y|ies))\b/],
    ["medicine", /\b(medicines?|drugs?|products?|items?|brands?|dawai|dawaiyan)\b/],
    ["region", /\b(regions?|zones?|areas?)\b/],
    ["state", /\b(states?|provinces?)\b/],
    ["city", /\b(city|cities|shehar|towns?)\b/],
    ["channel", /\b(channels?|retail vs|online vs|e-?commerce vs)\b/],
    ["month", /\b(months?|monthly|mahina|mahinay|trend|over time)\b/],
    ["quarter", /\b(quarters?|quarterly|qtrs?)\b/],
    ["year", /\b(years?|yearly|annual|annually|saal)\b/],
];

const GLOSSARY: [RegExp, string, string][] = [
    [/net sales|revenue/, "Net sales", "Net sales is the money actually earned after discounts and returns: gross sales minus discount. It is shown in US dollars."],
    [/gross sales/, "Gross sales", "Gross sales is the list price times packs sold, before any discount is taken off."],
    [/gross margin %|margin %|margin percent/, "Gross margin %", "Gross margin % is gross margin divided by net sales. It tells how many cents of every sales dollar are left after the cost of the medicine."],
    [/gross margin|margin|profit/, "Gross margin", "Gross margin is net sales minus the cost of the medicines sold. It is the profit before running costs."],
    [/packs? sold|quantity|units/, "Packs sold", "Packs sold is the number of medicine packs sold to patients and pharmacies (one pack = one box or bottle)."],
    [/transactions?/, "Transactions", "A transaction is one sales line in the warehouse, for example one pharmacy selling one medicine on one day."],
    [/avg ticket|average ticket|basket/, "Average ticket", "Average ticket is net sales divided by the number of transactions: how much one sale is worth on average."],
    [/return rate|returns?/, "Return rate %", "Return rate % is packs returned divided by packs sold. A high value can point to quality or expiry problems."],
    [/discount/, "Discount rate %", "Discount rate % is discount given divided by gross sales."],
    [/channel share|share/, "Channel share %", "Channel share % is a channel's net sales as a part of all net sales, so the channels always add up to 100%."],
    [/channel/, "Sales channel", "There are three channel groups: Retail (normal pharmacies), Hospital (hospital pharmacies) and E-commerce (online orders)."],
    [/yoy|year over year|last year|\bly\b/, "YoY (year over year)", "YoY compares a period with the same period one year earlier. We use it because Q1 is peak season every year, so a quarter is compared with the same quarter last year, not with the quarter before."],
    [/forecast accuracy/, "Forecast accuracy %", "Forecast accuracy % is 1 minus the forecast error divided by what was actually consumed. 100% means the hospital forecast was exactly right."],
    [/actual to forecast/, "Actual to forecast", "Actual to forecast is consumed packs divided by forecast packs. Above 1 means hospitals used more than they planned."],
    [/forecast/, "Forecast", "Forecast is the number of packs each hospital expected to need for the month."],
    [/fill rate/, "Fill rate %", "Fill rate % is packs received divided by packs requested by hospitals. The target is 95%: below that, hospitals are not getting what they ask for."],
    [/unfulfilled value/, "Unfulfilled value $", "Unfulfilled value $ is the dollar value of the packs hospitals asked for but did not receive."],
    [/unfulfilled|shortage|short/, "Unfulfilled packs", "Unfulfilled packs are packs a hospital requested but did not receive (requested minus received)."],
    [/stockout|stock-out|stock out/, "Stockout days", "Stockout days count the days a hospital had zero stock of a medicine. Every stockout day is a day patients could not get that medicine there."],
    [/wastage|waste|expired/, "Wastage %", "Wastage % is packs thrown away (mostly expired) divided by packs received."],
    [/velocity|fast|slow mover|slow-moving|fast-moving/, "Medicine velocity", "Velocity ranks medicines by packs sold each quarter: the top 20% are fast movers and the bottom 20% are slow movers. Slow movers risk expiring on the shelf."],
    [/data through|as of|latest data|up to date|fresh/, "Data through", "Data through is the newest date loaded into the warehouse. Every number on the dashboard is up to that date."],
    [/cold chain|cold-chain/, "Cold chain", "Cold-chain medicines (like insulin and vaccines) must be kept at 2-8 C from the factory to the patient."],
    [/otif/, "OTIF %", "OTIF means On Time In Full: the share of deliveries that arrived on time and with the full quantity."],
    [/excursion/, "Excursion", "An excursion is a time when temperature or humidity went outside the allowed range for the medicines stored there."],
    [/months? of cover|cover/, "Months of cover", "Months of cover is month-end stock divided by the average packs used per month: how long the stock would last."],
    [/understock|under-stock|overstock|over-stock/, "Under / overstock", "A medicine at a warehouse is understocked when its month-end stock is below the safety level, and overstocked when it is far above what will be used before expiry."],
    [/expiry value|value at risk|expir/, "Expiry value at risk", "Expiry value at risk is the value of stock that will expire before it is likely to be used."],
    [/over budget|excursion budget|lots over/, "Lots over budget", "A lot is over budget when it spent more than 24 hours in total outside its allowed temperature range in transit and storage. These lots need a quality review."],
    [/released|release/, "Packs released", "Packs released are packs that passed quality release at the manufacturing plant and can be shipped."],
    [/delivered|delivery lines/, "Packs delivered", "Packs delivered are packs that arrived at a warehouse; a delivery line is one medicine batch on one shipment."],
    [/\bmkt\b|mean kinetic/, "MKT (mean kinetic temperature)", "MKT is one temperature that has the same effect on a medicine as the real, changing temperatures over a period. Short hot spikes push MKT up more than a simple average would."],
    [/time in range/, "Time in range %", "Time in range % is the share of monitored minutes when the temperature and humidity stayed inside the allowed limits of the medicines stored or carried there."],
    [/critical/, "Critical excursion", "An excursion is critical when the temperature is 3 C or more outside the range, humidity is 5 or more points over the limit, or a shock is 3.5 G or more."],
    [/shock/, "Shock readings", "A shock reading is a logger reading above 2.5 G in transit: a drop or hard knock that can damage the packs."],
    [/freight/, "Freight cost", "Freight cost is what the carrier charged for the delivery. Freight per pack = freight cost / packs shipped."],
    [/hospital demand|demand/, "Hospital demand", "Hospital demand is what hospitals requested, received and consumed each month, compared with their forecast."],
    [/sdi/, "SDI mart", "SDI is the Sales and Demand Intelligence mart: pharmacy sales plus hospital demand, by medicine, place and month."],
];

const SDI_PAGES: [RegExp, string][] = [
    [/overview|home|first page|main page/, "SDI Overview shows the big picture: net sales by quarter against the same quarter last year, sales by year and channel, sales by region, a medicine class x year heat map, sales by disease and the top medicines."],
    [/channel/, "Channel Performance compares Retail, Hospital and E-commerce: the trend of each channel, the channel mix in each region, a channel scorecard (margin, discounts, returns, growth) and where the money comes from."],
    [/velocity|fast|slow/, "Medicine Velocity shows which medicines sell fastest and slowest each quarter: packs by velocity class, the trend of each class, the fastest medicines, and which classes are fast or slow."],
    [/hospital|demand/, "Hospital Demand shows whether hospitals get what they need: forecast vs consumption, fill rate against the 95% target, the hospitals that are short, forecast accuracy vs fill rate, and a hospital x medicine scorecard."],
    [/ask/, "Ask me is this chat on a full page. The same chat also opens from the Ask me button on every page."],
];
const ENT_PAGES: [RegExp, string][] = [
    [/360|overview|home|first page|main page/, "360 overview brings all three marts together by medicine and month: supply (packs released and delivered, OTIF), demand (pharmacy sales and hospital demand), month-end stock (cover, under and overstock, expiry value at risk) and cold-chain risk (lots over the excursion budget)."],
    [/warehouse/, "Warehouse 360 compares the warehouses: stock value, inbound deliveries and OTIF, and storage conditions (hours out of range, excursion events, lots over budget)."],
    [/ask/, "Ask me is this chat on a full page. The same chat also opens from the Ask me button on every page."],
];

const TRC_PAGES: [RegExp, string][] = [
    [/excursion|cold chain|temperature|first page|main page/, "Cold chain excursions shows where and when temperature or humidity went outside the allowed range: hours out of range by location and quarter, the worst locations, the trend, the hour of day, the type and severity of excursions, and the sensors with the most critical alerts."],
    [/carrier|otif|freight/, "Carrier OTIF and freight compares carriers and vehicle types: on time in full, freight cost per pack and per mile, transit time, shocks in transit and where the freight money goes."],
    [/batch|trace|lot/, "Batch traceability follows each warehouse lot from plant to carrier to storage zone: lots inside or over the 24-hour excursion budget, which need a quality review, and a lot-by-lot trace table."],
    [/ask/, "Ask me is this chat on a full page. The same chat also opens from the Ask me button on every page."],
];

const HOW_TO: [RegExp, string][] = [
    [/reset|clear|remove filter|undo/, "Click the Reset button in the Filters pane on the right, under the slicers, to clear all filters."],
    [/filter|slicer|select|choose|only show/, "Use the slicers in the Filters pane on the right (date range and the drop-downs) to filter every chart on the page. You can also click a bar or point in any chart to filter the others. My built-in answers follow these slicers too."],
    [/drill|detail|deeper|break ?down|expand/, "In a table or treemap click + or right-click and choose Drill down to go one level deeper. Hover over any point to see the exact numbers."],
    [/export|download|excel|copy data/, "Hover over a chart, click the three dots (...) and choose Export data to download the numbers behind it to Excel."],
    [/page|navigate|move|switch|go to/, "Use the page tabs at the bottom to move between pages. The Ask me page has this chat on a full screen."],
];

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
const MONTH_FULL = ["january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"];

function norm(s: string): string {
    return s.toLowerCase().replace(/[’']/g, "").replace(/[^a-z0-9%$&+./ -]+/g, " ").replace(/\s+/g, " ").trim();
}

function lev(a: string, b: string): number {
    const m = a.length, n = b.length; if (!m) return n; if (!n) return m;
    let prev = Array.from({ length: n + 1 }, (_, j) => j);
    for (let i = 1; i <= m; i++) {
        const cur = [i];
        for (let j = 1; j <= n; j++) cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
        prev = cur;
    }
    return prev[n];
}
const similar = (a: string, b: string) => 1 - lev(a, b) / Math.max(a.length, b.length);

export function fmtNum(v: number, money: boolean, pct = false): string {
    if (pct) return (v * 100).toFixed(1) + "%";
    const abs = Math.abs(v);
    const s = abs >= 100 ? Math.round(abs).toLocaleString("en-US") : abs.toLocaleString("en-US", { maximumFractionDigits: 1 });
    return (v < 0 ? "-" : "") + (money ? "$" : "") + s;
}

const monthLabel = (mi: number) => MONTH_FULL[mi % 12][0].toUpperCase() + MONTH_FULL[mi % 12].slice(1, 3) + " " + Math.floor(mi / 12);
const qLabel = (mi: number) => `Q${Math.floor((mi % 12) / 3) + 1} ${Math.floor(mi / 12)}`;
function rangeLabel(p: Period): string {
    if (p.from === p.to) return monthLabel(p.from);
    return `${monthLabel(p.from)} - ${monthLabel(p.to)}`;
}

/** Guess what a bound column is from its name. */
export function guessKind(name: string): Kind {
    const n = name.toLowerCase();
    if (/med_class|medicine class|class/.test(n)) return "class";
    if (/disease/.test(n)) return "disease";
    if (/med|drug|product/.test(n)) return "medicine";
    if (/region/.test(n)) return "region";
    if (/state/.test(n)) return "state";
    if (/city/.test(n)) return "city";
    if (/channel/.test(n)) return "channel";
    if (/qtr|quarter/.test(n)) return "quarter";
    if (/month|date|day/.test(n)) return "month";
    if (/year/.test(n)) return "year";
    return "other";
}

export class Engine {
    private cols: Column[] = [];
    private measures: number[] = [];      // column indexes
    private recs: Rec[] = [];
    private values: Partial<Record<Kind, string[]>> = {};
    private lastMonth: number | null = null;
    private firstMonth: number | null = null;
    private missing: Kind | null = null;
    private ent = false;
    private trc = false;

    load(t: Table): void {
        this.cols = t.columns;
        this.measures = t.columns.map((c, i) => (c.isMeasure && !c.pct ? i : -1)).filter(i => i >= 0);
        const catIdx = t.columns.map((c, i) => (!c.isMeasure ? i : -1)).filter(i => i >= 0);
        const sets: Partial<Record<Kind, Set<string>>> = {};
        this.recs = [];
        let lo = Infinity, hi = -Infinity;
        for (const r of t.rows) {
            const rec: Rec = { cat: {}, month: null, vals: this.measures.map(i => Number(r[i]) || 0) };
            for (const i of catIdx) {
                const k = t.columns[i].kind, v = r[i];
                if (v === null || v === undefined || v === "") continue;
                if (k === "month") {
                    const d = v instanceof Date ? v : new Date(String(v));
                    if (!isNaN(d.getTime())) rec.month = d.getUTCFullYear() * 12 + d.getUTCMonth();
                    // dates from Power BI come at local midnight; use local parts when UTC slips a day back
                    if (v instanceof Date && d.getUTCDate() > 27 && d.getHours() === 0) rec.month = d.getFullYear() * 12 + d.getMonth();
                } else if (k !== "other") {
                    rec.cat[k] = String(v);
                    (sets[k] = sets[k] || new Set()).add(String(v));
                }
            }
            if (rec.month !== null) { lo = Math.min(lo, rec.month); hi = Math.max(hi, rec.month); }
            this.recs.push(rec);
        }
        this.values = {};
        for (const k of Object.keys(sets) as Kind[]) this.values[k] = Array.from(sets[k]!).sort();
        this.ent = t.columns.some(c => c.isMeasure && /released|delivered|demand/i.test(c.name)) && !t.columns.some(c => /channel/i.test(c.name));
        this.trc = t.columns.some(c => c.isMeasure && /excursion|freight|shock/i.test(c.name));
        this.firstMonth = isFinite(lo) ? lo : null;
        this.lastMonth = isFinite(hi) ? hi : null;
    }

    get ready(): boolean { return this.recs.length > 0 && this.measures.length > 0; }

    examples(): string[] {
        if (this.trc) {
            const m = this.pickExample("medicine", 2);
            return ["Excursion events by month this year", "Top 5 medicines by critical excursions", "Freight cost by medicine class last quarter",
                    m ? `Shock readings of ${m} in 2026` : "Shock readings by medicine class", "What is an excursion?", "What is MKT?"];
        }
        const med = this.pickExample("medicine", 0), med2 = this.pickExample("medicine", 3);
        const out: string[] = [];
        if (med) out.push(`Sales of ${med} this quarter`);
        if (this.values.medicine) out.push("Top 5 medicines this year");
        if (this.values.region) out.push("Sales by region last quarter");
        if (med) out.push(`${med} sales by month this year`);
        if (med && med2) out.push(`Compare ${med} and ${med2}`);
        if (this.values.channel) out.push("Which channel sells the most?");
        if (this.ent) { out.splice(2, 0, "Hospital demand by month this year"); out.push("Which medicines have the most expiry value at risk?"); }
        out.push("What is fill rate?");
        return out.slice(0, 6);
    }

    private pickExample(k: Kind, i: number): string | null {
        const v = this.values[k]; if (!v || !v.length) return null;
        const pref = ["Metformin", "Atorvastatin", "Insulin Glargine", "Amoxicillin", "Sitagliptin"];
        const hits = pref.filter(p => v.indexOf(p) >= 0);
        return hits.length > Math.min(i, 1) ? hits[Math.min(i, hits.length - 1)] : v[Math.min(i, v.length - 1)];
    }

    // ------------------------------------------------------------------ parsing helpers
    private measureFor(q: string): number[] {
        const names = this.measures.map(i => this.cols[i].name.toLowerCase());
        const find = (re: RegExp) => names.findIndex(n => re.test(n));
        const picks: number[] = [];
        const add = (i: number) => { if (i >= 0 && picks.indexOf(i) < 0) picks.push(i); };
        // a measure named in the question wins
        names.forEach((n, i) => { if (q.indexOf(n) >= 0) add(i); });
        if (/\b(margin|profit|munafa)\b/.test(q)) add(find(/margin/));
        if (/\b(transactions?|orders?|invoices?)\b/.test(q)) add(find(/transaction|order|count/));
        if (/\b(returns?|returned)\b/.test(q)) add(find(/return/));
        if (/\b(discounts?)\b/.test(q)) add(find(/discount/));
        if (/\b(forecast)\b/.test(q)) add(find(/forecast/));
        if (/\bcritical\b/.test(q)) add(find(/critical/));
        if (/\b(excursions?|breach(es)?|alerts?)\b/.test(q) && !/\bcritical\b/.test(q)) add(find(/excursion/));
        if (/\b(freight|shipping cost|transport cost|cost)\b/.test(q)) add(find(/freight/));
        if (/\b(shocks?|drops?|knocks?)\b/.test(q)) add(find(/shock/));
        if (/\b(damaged?|damages)\b/.test(q)) add(find(/damag/));
        if (/\b(deliver(y|ies|ed)|shipments?|lines)\b/.test(q)) add(find(/delivery|delivered/));
        if (/\b(unfulfilled|shortage|short)\b/.test(q)) add(find(/unfulfilled/));
        if (/\b(packs?|units?|quantity|qty|volume|how many|kitne|kitni packs)\b/.test(q)) add(find(/pack|qty|quantity|unit/));
        if (/\b(sales?|revenue|sold|earn(ed|ings)?|income|money|worth|dollars?|\$|kitni sale|bikri)\b/.test(q) || /\$/.test(q)) {
            const moneyOnly = /\b(revenue|money|dollars?|earn(ed|ings)?|income|worth)\b|\$/.test(q);
            if (!picks.length || moneyOnly || /\bsales?\b/.test(q)) add(find(/net sales|sales|revenue/));
            if (!moneyOnly && /\b(sales?|sold|bikri)\b/.test(q) && picks.length === 1) add(find(/pack|qty|quantity|unit/));
        }
        if (!picks.length) { add(find(/net sales|sales|revenue/)); add(find(/pack|qty/)); }
        if (!picks.length) add(0);
        return picks.map(i => this.measures[i]);
    }

    private filtersFor(q: string): { filters: Partial<Record<Kind, string[]>>; unknownWord: string | null } {
        const filters: Partial<Record<Kind, string[]>> = {};
        const taken: string[] = [];
        const kinds: Kind[] = ["medicine", "class", "disease", "city", "state", "region", "channel"];
        for (const k of kinds) {
            const vals = this.values[k]; if (!vals) continue;
            // longest names first so "insulin glargine" beats "insulin"
            const sorted = vals.slice().sort((a, b) => b.length - a.length);
            for (const v of sorted) {
                const nv = norm(v); if (nv.length < 3) continue;
                if (taken.some(t => t.indexOf(nv) >= 0)) continue;
                const re = new RegExp(`(^|[^a-z0-9])${nv.replace(/[.*+?^${}()|[\]\\/]/g, "\\$&")}s?($|[^a-z0-9])`);
                if (re.test(q)) { (filters[k] = filters[k] || []).push(v); taken.push(nv); }
            }
            if (k === "channel" && !filters.channel) {
                const map: [RegExp, RegExp][] = [[/\b(online|e-?commerce|internet|web)\b/, /e-?commerce|online/i], [/\b(retail|shops?|stores?)\b/, /retail|physical/i], [/\bhospitals?\b/, /hospital/i]];
                for (const [qre, vre] of map) if (qre.test(q)) { const hit = vals.filter(v => vre.test(v)); if (hit.length && !/\b(hospital demand)\b/.test(q)) (filters.channel = filters.channel || []).push(...hit); }
            }
        }
        // a single word that matches part of medicine names ("insulin") or is a typo ("metformn")
        const words = q.split(/[^a-z0-9/-]+/).filter(w => w.length >= 4 && !STOP.has(w));
        let unknownWord: string | null = null;
        const meds = this.values.medicine || [];
        for (const w of words) {
            if (taken.some(t => t.split(" ").indexOf(w) >= 0 || t.indexOf(w) >= 0)) continue;
            const part = meds.filter(m => norm(m).split(/[ /-]/).indexOf(w) >= 0);
            if (part.length) { (filters.medicine = filters.medicine || []).push(...part.filter(p => (filters.medicine || []).indexOf(p) < 0)); taken.push(w); continue; }
            let best = "", score = 0;
            for (const m of meds) for (const tok of [norm(m), ...norm(m).split(/[ /-]/)]) {
                const s = similar(w, tok); if (s > score) { score = s; best = m; }
            }
            if (score >= 0.8 && w.length >= 5) { (filters.medicine = filters.medicine || []).push(best); taken.push(w); continue; }
            if (!unknownWord && /^[a-z]+$/.test(w) && w.length >= 6 && !KNOWN.has(w)) unknownWord = w;
        }
        return { filters, unknownWord };
    }

    private periodFor(q: string): Period | null {
        const last = this.lastMonth; if (last === null) return null;
        const y = Math.floor(last / 12), m = last % 12;
        const qStart = (mi: number) => mi - (mi % 12) % 3;
        let mt: RegExpMatchArray | null;
        if ((mt = q.match(/\bq([1-4])\s*(?:of\s*)?(20\d\d)?\b/))) {
            const yr = mt[2] ? +mt[2] : y; const s = yr * 12 + (+mt[1] - 1) * 3;
            return { from: s, to: s + 2, label: `Q${mt[1]} ${yr}` };
        }
        if ((mt = q.match(/\b(?:last|past|previous|pichl[ae]y?)\s+(\d{1,2})\s+months?\b/))) {
            const n = +mt[1]; return { from: last - n + 1, to: last, label: `the last ${n} months (${monthLabel(last - n + 1)} - ${monthLabel(last)})` };
        }
        if (/\b(this|current|is)\s+quarter\b|\bqtd\b/.test(q)) { const s = qStart(last); return { from: s, to: s + 2, label: `this quarter (${qLabel(s)})` }; }
        if (/\b(last|previous|pichl[ae]y?)\s+quarter\b/.test(q)) { const s = qStart(last) - 3; return { from: s, to: s + 2, label: `last quarter (${qLabel(s)})` }; }
        if (/\b(this|current|is)\s+month\b/.test(q)) return { from: last, to: last, label: `this month (${monthLabel(last)})` };
        if (/\b(last|previous|pichl[ae]y?)\s+month\b/.test(q)) return { from: last - 1, to: last - 1, label: `last month (${monthLabel(last - 1)})` };
        if (/\b(this|current|is)\s+(year|saal)\b|\bytd\b|\byear to date\b/.test(q)) return { from: y * 12, to: last, label: `this year (${y} to date)` };
        if (/\b(last|previous|pichl[ae]y?)\s+(year|saal)\b/.test(q)) return { from: (y - 1) * 12, to: (y - 1) * 12 + 11, label: `last year (${y - 1})` };
        for (let i = 0; i < 12; i++) {
            const re = new RegExp(`\\b(${MONTH_FULL[i]}|${MONTHS[i]})\\b(?:\\s*(20\\d\\d))?`);
            if ((mt = q.match(re)) && !(i === 4 && !mt[2] && /\bmay\b/.test(q) && !/\bin may\b/.test(q))) {
                const yr = mt[2] ? +mt[2] : (i <= m ? y : y - 1); const mi = yr * 12 + i;
                return { from: mi, to: mi, label: monthLabel(mi) };
            }
        }
        if ((mt = q.match(/\b(20\d\d)\b/))) { const yr = +mt[1]; return { from: yr * 12, to: Math.min(yr * 12 + 11, last), label: `${yr}` + (yr === y ? " (to date)" : "") }; }
        return null;
    }

    private groupFor(q: string, filters: Partial<Record<Kind, string[]>>): Kind | null {
        const has = (k: Kind) => !!this.values[k] || (k === "month" || k === "quarter" || k === "year") && this.lastMonth !== null;
        const trigger = /\b(by|per|each|every|which|what|top|bottom|best|worst|highest|lowest|most|least|rank|ranking|split|breakdown|wise|compare|vs|versus|trend|monthly|quarterly|yearly|over time|sab se)\b/.test(q);
        if (!trigger) return null;
        // "by X" is the strongest hint
        let mt = q.match(/\b(?:by|per|each|every|which|what)\s+([a-z-]+(?:\s[a-z]+)?)/);
        const ordered = mt ? [mt[1], q] : [q];
        for (const part of ordered) for (const [k, re] of KIND_WORDS) if (re.test(part)) {
            if (k === "channel" && /\b(online|retail)\b/.test(part) && filters.channel) continue;
            if (!has(k)) { this.missing = k; return null; }
            return k;
        }
        // "compare Metformin and Sitagliptin"
        for (const k of ["medicine", "class", "region", "city", "channel"] as Kind[]) if ((filters[k] || []).length > 1) return k;
        if (/\b(top|bottom|best|worst|highest|lowest|most|least)\b/.test(q) && has("medicine") && !(filters.medicine && filters.medicine.length === 1)) return "medicine";
        return null;
    }

    // ------------------------------------------------------------------ main entry
    ask(raw: string): Reply {
        const q = " " + norm(raw) + " ";
        const qt = q.trim();
        if (!qt) return { text: "Type a question, for example one of these:", chips: this.examples() };

        if (/^(hi|hello|hey|salam|assalam|aoa|asalam|good (morning|evening|afternoon))\b/.test(qt))
            return { text: "Hi! Ask me and I will tell you. I answer sales questions in plain words and explain any term on this dashboard.", chips: this.examples() };
        if (/\b(thank|thanks|shukriya|jazak)\b/.test(qt)) return { text: "You're welcome! Ask me anything else about sales or the dashboard." };
        if (/^(help|\?|what can you do|how (do|can) i use (you|this assistant)|menu)\b/.test(qt) || /\bwhat can you (do|answer)\b/.test(qt))
            return {
                text: "I can do three things: (1) answer sales questions, like a medicine's sales this quarter, the top medicines, or sales by region or month; (2) explain any term on the dashboard, like fill rate or YoY; (3) tell you how to use the dashboard, like filtering or exporting. My answers follow the slicers on this page.",
                chips: this.examples()
            };

        // how-to questions about the dashboard
        if (/\b(how (do|can|to) i|how to|kaise|kese|where (do|can) i)\b/.test(q)) {
            for (const [re, a] of HOW_TO) if (re.test(q)) return { text: a, chips: ["How do I export data?", "How do I reset filters?", "What does this page show?"] };
        }
        // what does a page show
        if (/\b(page|dashboard|screen|report|chart)\b/.test(q) && /\b(show|about|mean|explain|purpose|for)\b/.test(q)) {
            const PAGES = this.trc ? TRC_PAGES : this.ent ? ENT_PAGES : SDI_PAGES;
            for (const [re, a] of PAGES) if (re.test(q)) return { text: a, chips: this.ent ? ["What does the Warehouse 360 page show?", "What is OTIF?"] : ["What does the Channel page show?", "What does the Hospital Demand page show?", "What does the Velocity page show?"] };
            return { text: `This dashboard has ${PAGES.length} pages. ` + PAGES.map(p => p[1].split(/ shows| brings| compares| is /)[0]).join(", ") + ". Ask me about any one of them.", chips: this.ent ? ["What does the 360 overview page show?"] : ["What does the Overview page show?", "What does the Velocity page show?"] };
        }
        // what is <term>
        const defn = /\b(what is|whats|what are|what does|meaning|mean|means|define|definition|explain|kya hai|kia hai|matlab)\b/.test(q);
        if (defn) {
            for (const [re, term, a] of GLOSSARY) if (re.test(q)) return { text: a, chips: ["What is fill rate?", "What is YoY?", "What is velocity?", "What is gross margin?"].filter(c => c.toLowerCase().indexOf(term.toLowerCase().replace(/ %| \$|\(.*\)/g, "").trim()) < 0).slice(0, 3) };
        }

        if (!this.ready)
            return { text: "I don't have any data yet. Add medicine, month and the sales measures to this visual's fields so I can answer sales questions." };

        this.missing = null;
        const { filters, unknownWord } = this.filtersFor(q);
        const period = this.periodFor(q);
        const measures = this.measureFor(q);
        const group = this.groupFor(q, filters);
        const growth = /\b(growth|grow|grew|change|changed|increase|increased|decrease|decreased|up or down|compared to|vs last|versus last|better|worse|barhi|kam hui)\b/.test(q);
        const share = /\b(share|percent(age)? of|% of|contribution)\b/.test(q);
        const ascending = /\b(bottom|worst|lowest|least|slowest|weakest|sab se kam|minimum)\b/.test(q);
        let topN = 0; const tm = q.match(/\b(?:top|bottom|best|worst|highest|lowest)\s+(\d{1,2})\b/);
        if (tm) topN = +tm[1]; else if (/\b(top|bottom|best|worst|highest|lowest|most|least|sab se)\b/.test(q)) topN = group && /\b(which|what)\b/.test(q) && !/\btop\b/.test(q) ? 1 : 5;
        if (/\b(which|what)\b/.test(q) && /\b(most|highest|best|least|lowest|worst|sab se)\b/.test(q) && !tm) topN = 1;

        if (this.missing) {
            const can = (["medicine", "class", "disease", "region", "state", "city", "channel"] as Kind[]).filter(k => this.values[k]).map(k => plural(k, 1));
            if (this.lastMonth !== null) can.push("month", "quarter", "year");
            return { text: `This visual doesn't have ${plural(this.missing, 2)} in its data, so I can't split sales that way. I can split sales by ${joinAnd(can)}.`, chips: this.examples() };
        }
        const anyFilter = Object.keys(filters).length > 0;
        const dataWords = /\b(sales?|sold|revenue|packs?|units|margin|profit|transactions?|how much|how many|kitni|kitna|kitne|top|best|worst|growth|trend|compare|by|per|excursions?|critical|freight|cost|shocks?|damaged?|deliver(y|ies|ed)|shipments?|demand|released)\b/.test(q);
        if (!anyFilter && !period && !group && !dataWords) {
            if (unknownWord && !KNOWN.has(unknownWord))
                return { text: `Sorry, I couldn't find "${unknownWord}" in the medicines or places on this dashboard. Check the spelling, or try one of these:`, chips: this.examples() };
            return { text: "Sorry, I didn't understand that. I answer questions about medicine sales and explain terms on this dashboard. Try one of these:", chips: this.examples() };
        }
        if (unknownWord && !anyFilter && !group)
            return { text: `Sorry, I couldn't find "${unknownWord}" in the medicines, classes or places on this dashboard. Check the spelling, or try one of these:`, chips: this.examples() };

        const p: Period = period || { from: this.firstMonth ?? 0, to: this.lastMonth ?? 0, label: this.firstMonth !== null ? `all data (${monthLabel(this.firstMonth)} - ${monthLabel(this.lastMonth!)})` : "all data" };
        const match = (r: Rec, per: Period) => {
            if (r.month !== null && (r.month < per.from || r.month > per.to)) return false;
            for (const k of Object.keys(filters) as Kind[]) if (filters[k]!.indexOf(r.cat[k] || "") < 0) return false;
            return true;
        };
        const mIdx = measures.map(ci => this.measures.indexOf(ci));
        const mNames = measures.map(ci => this.cols[ci].name.replace(/\s*\$$/, ""));
        const mMoney = measures.map(ci => this.cols[ci].money);
        const sum = (per: Period) => { const t = mIdx.map(() => 0); let n = 0; for (const r of this.recs) if (match(r, per)) { n++; mIdx.forEach((mi, j) => t[j] += r.vals[mi]); } return { t, n }; };

        const who = this.describeFilters(filters);
        const understood = `Understood: ${mNames.join(" + ")} | ${who || "all medicines"} | ${p.label}${group ? " | by " + group : ""}`;

        if (!group) {
            const { t, n } = sum(p);
            if (!n) return { text: `I found no sales for ${who || "that selection"} ${inP(p)}. ${this.lastMonth !== null ? "The data on this page runs up to " + monthLabel(this.lastMonth) + "." : ""} Try a different period, or check the slicers on this page.`, note: understood };
            const parts = t.map((v, j) => `${fmtNum(v, mMoney[j])} ${mMoney[j] ? "in " : ""}${mNames[j].toLowerCase()}`);
            let text = `${cap(who || "All medicines")} ${n ? "had" : ""} ${joinAnd(parts)} ${inP(p)}.`;
            if (growth || /\b(this|last) (quarter|month|year)\b|\bq[1-4]\b/.test(q)) {
                const len = p.to - p.from + 1;
                const isYear = len >= 10 || /\byear\b/.test(q);
                const prev: Period = isYear ? { from: p.from - 12, to: p.to - 12, label: "" } : { from: p.from - len, to: p.from - 1, label: "" };
                prev.label = isYear ? `the same period last year (${rangeLabel(prev)})` : `the previous ${len === 1 ? "month" : len === 3 ? "quarter" : len + " months"} (${rangeLabel(prev)})`;
                const before = sum(prev);
                if (before.n && before.t[0]) {
                    const ch = (t[0] - before.t[0]) / Math.abs(before.t[0]);
                    text += ` That is ${Math.abs(ch * 100).toFixed(1)}% ${ch >= 0 ? "more" : "less"} than ${prev.label}, when it was ${fmtNum(before.t[0], mMoney[0])}.`;
                } else if (growth) text += ` There is no data for ${prev.label} to compare with.`;
            }
            if (share && anyFilter) {
                const all = this.recs.reduce((a, r) => a + (r.month === null || (r.month >= p.from && r.month <= p.to) ? r.vals[mIdx[0]] : 0), 0);
                if (all) text += ` That is ${(t[0] / all * 100).toFixed(1)}% of all ${mNames[0].toLowerCase()} in this period.`;
            }
            return { text, note: understood, chips: this.followUps(filters, p, null) };
        }

        // grouped answer
        const keyOf = (r: Rec): string | null => {
            if (group === "month") return r.month === null ? null : String(r.month);
            if (group === "quarter") return r.month === null ? null : String(r.month - (r.month % 12) % 3);
            if (group === "year") return r.month === null ? null : String(Math.floor(r.month / 12) * 12);
            return r.cat[group] ?? null;
        };
        const label = (k: string) => group === "month" ? monthLabel(+k) : group === "quarter" ? qLabel(+k) : group === "year" ? String(Math.floor(+k / 12)) : k;
        const acc = new Map<string, number[]>();
        for (const r of this.recs) if (match(r, p)) {
            const k = keyOf(r); if (k === null) continue;
            const a = acc.get(k) || mIdx.map(() => 0); mIdx.forEach((mi, j) => a[j] += r.vals[mi]); acc.set(k, a);
        }
        if (!acc.size) return { text: `I found no sales for ${who || "that selection"} ${inP(p)}. Try a different period, or check the slicers on this page.`, note: understood };
        let entries = Array.from(acc.entries());
        const timeGroup = group === "month" || group === "quarter" || group === "year";
        if (timeGroup && !topN) entries.sort((a, b) => +a[0] - +b[0]);
        else entries.sort((a, b) => ascending ? a[1][0] - b[1][0] : b[1][0] - a[1][0]);
        const total = entries.reduce((s, e) => s + e[1][0], 0);
        const all = entries.length;
        if (topN) entries = entries.slice(0, topN);
        const gname = plural(group, all);
        const head = entries[0], m0 = mNames[0].toLowerCase();
        let text: string;
        if (timeGroup && !topN) {
            const best = entries.reduce((a, b) => (b[1][0] > a[1][0] ? b : a));
            const low = entries.reduce((a, b) => (b[1][0] < a[1][0] ? b : a));
            const first = entries[0][1][0], lastV = entries[entries.length - 1][1][0];
            const trend = first ? (lastV - first) / Math.abs(first) : 0;
            text = `${cap(m0)} for ${who || "all medicines"} by ${group} ${inP(p)}: the highest ${group} was ${label(best[0])} (${fmtNum(best[1][0], mMoney[0])}) and the lowest was ${label(low[0])} (${fmtNum(low[1][0], mMoney[0])}).` +
                (entries.length > 2 && first ? ` From the first to the last ${group} it went ${trend >= 0 ? "up" : "down"} ${Math.abs(trend * 100).toFixed(0)}%.` : "");
        } else if (all === 1) {
            text = `${label(head[0])} is the only ${plural(group, 1)} with ${m0} for ${who || "all medicines"} ${inP(p)}: ${fmtNum(head[1][0], mMoney[0])}.`;
        } else if (topN === 1) {
            text = `${label(head[0])} has the ${ascending ? "lowest" : "highest"} ${m0} for ${who || "all medicines"} ${inP(p)}: ${fmtNum(head[1][0], mMoney[0])}` +
                (total ? `, which is ${(head[1][0] / total * 100).toFixed(1)}% of the total.` : ".");
        } else {
            const rest = entries.slice(1, 3).map(e => `${label(e[0])} (${fmtNum(e[1][0], mMoney[0])})`);
            text = `${topN ? (ascending ? "Bottom " : "Top ") + entries.length + " " + plural(group, entries.length) : cap(gname)} by ${m0} for ${who || "all medicines"} ${inP(p)}: ` +
                `${label(head[0])} ${ascending ? "is lowest" : "leads"} with ${fmtNum(head[1][0], mMoney[0])}` + (rest.length ? `, followed by ${joinAnd(rest)}.` : ".") +
                (topN && all > entries.length ? ` (${all} ${gname} in total.)` : "");
            if (share || (filters[group] || []).length > 1) text += " Shares: " + entries.map(e => `${label(e[0])} ${(e[1][0] / total * 100).toFixed(0)}%`).join(", ") + ".";
        }
        const shown = entries.slice(0, 15);
        return {
            text, note: understood,
            bars: shown.map(e => ({ label: label(e[0]), value: e[1][0], display: fmtNum(e[1][0], mMoney[0]) })),
            table: { headers: [cap(group), ...mNames, ...(timeGroup ? [] : ["Share"])], numeric: [false, ...mNames.map(() => true), ...(timeGroup ? [] : [true])],
                rows: shown.map(e => [label(e[0]), ...e[1].map((v, j) => fmtNum(v, mMoney[j])), ...(timeGroup ? [] : [total ? (e[1][0] / total * 100).toFixed(1) + "%" : "-"])]) },
            chips: this.followUps(filters, p, group),
        };
    }

    private describeFilters(f: Partial<Record<Kind, string[]>>): string {
        const parts: string[] = [];
        const lst = (v: string[]) => v.length > 3 ? `${v.slice(0, 3).join(", ")} and ${v.length - 3} more` : joinAnd(v);
        if (f.medicine) parts.push(lst(f.medicine));
        if (f.class) parts.push(lst(f.class) + " medicines");
        if (f.disease) parts.push(lst(f.disease) + " medicines");
        if (!parts.length && (f.city || f.state || f.region || f.channel)) parts.push("all medicines");
        const where = [...(f.city || []), ...(f.state || []), ...(f.region || [])];
        if (where.length) parts.push("in " + joinAnd(where));
        if (f.channel) parts.push("through " + joinAnd(f.channel));
        return parts.join(" ");
    }

    private followUps(f: Partial<Record<Kind, string[]>>, p: Period, group: Kind | null): string[] {
        const out: string[] = [];
        const med = f.medicine && f.medicine.length === 1 ? f.medicine[0] : null;
        if (med) { if (group !== "month") out.push(`${med} sales by month`); if (this.values.region && group !== "region") out.push(`${med} sales by region`); out.push(`${med} growth this quarter`); }
        else { if (group !== "medicine" && this.values.medicine) out.push("Top 5 medicines this year"); if (group !== "region" && this.values.region) out.push("Sales by region this year"); if (group !== "quarter") out.push("Sales by quarter"); }
        if (this.values.channel && group !== "channel") out.push("Sales by channel last quarter");
        return out.slice(0, 3);
    }
}

const STOP = new Set(("what which show tell give sales sale sold much many have with from this that last month months year years quarter quarters " +
    "compare between versus top bottom best worst highest lowest most least total units packs revenue growth trend each every region regions city cities " +
    "channel channels class classes medicine medicines drug drugs product products pharmacy pharmacies hospital hospitals online retail ecommerce " +
    "please could would about during over time monthly quarterly yearly current previous kitni kitna hain hai mein their there were does doing " +
    "margin profit transactions orders money dollars value demand forecast performance perform performing selling sell sells overall amount number " +
    "change changed increase decrease breakdown split rank ranking state states category categories disease diseases " +
    "excursion excursions critical freight shock shocks damaged damage delivery deliveries delivered shipment shipments readings events cost costs").split(" "));
const KNOWN = new Set("weather cricket football hello thanks thank please".split(" "));

function cap(s: string): string { return s ? s[0].toUpperCase() + s.slice(1) : s; }
function joinAnd(a: string[]): string { return a.length <= 1 ? (a[0] || "") : a.slice(0, -1).join(", ") + " and " + a[a.length - 1]; }
function plural(k: Kind, n: number): string {
    const w: Record<Kind, [string, string]> = { medicine: ["medicine", "medicines"], class: ["medicine class", "medicine classes"], disease: ["disease category", "disease categories"],
        region: ["region", "regions"], state: ["state", "states"], city: ["city", "cities"], channel: ["channel", "channels"], month: ["month", "months"],
        quarter: ["quarter", "quarters"], year: ["year", "years"], other: ["item", "items"] };
    return w[k][n === 1 ? 0 : 1];
}
