"use strict";

import powerbi from "powerbi-visuals-api";
import "./../style/visual.less";
import { Engine, Column, Reply, guessKind, fmtNum } from "./engine";

import VisualConstructorOptions = powerbi.extensibility.visual.VisualConstructorOptions;
import VisualUpdateOptions = powerbi.extensibility.visual.VisualUpdateOptions;
import IVisual = powerbi.extensibility.visual.IVisual;
import IVisualHost = powerbi.extensibility.visual.IVisualHost;

const API = "http://localhost:8010";

function el<K extends keyof HTMLElementTagNameMap>(tag: K, cls?: string, text?: string): HTMLElementTagNameMap[K] {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
}

interface ApiReply { answer: string; columns?: string[]; rows?: (string | number | null)[][]; money?: boolean[];
    chart?: { labels: string[]; values: number[]; money: boolean } | null; source?: string; model?: string; examples?: string[]; }

/** "Ask me" chat assistant. Small box = launcher button that opens a chat panel; big box = chat always open. */
export class Visual implements IVisual {
    private host: IVisualHost;
    private engine = new Engine();
    private root: HTMLElement;
    private panel: HTMLElement;
    private launcher: HTMLButtonElement;
    private closeBtn: HTMLButtonElement;
    private log: HTMLElement;
    private input: HTMLInputElement;
    private status: HTMLElement;
    private greeted = false;
    private open = false;
    private compact = true;
    private lastChips: HTMLElement | null = null;
    private api: { up: boolean; ai: boolean; model?: string } = { up: false, ai: false };

    constructor(options: VisualConstructorOptions) {
        this.host = options.host;
        this.root = el("div", "sa-root");

        // launcher ("Ask me" bubble in the corner)
        this.launcher = el("button", "sa-launcher");
        this.launcher.type = "button";
        this.launcher.append(el("span", "sa-launcher-icon", "?"), el("span", "sa-launcher-text", "Ask me"));
        this.launcher.title = "Ask me a question about this dashboard";
        this.launcher.onclick = () => this.setOpen(true);

        // chat panel
        this.panel = el("div", "sa-panel");
        const head = el("div", "sa-head");
        const titles = el("div", "sa-titles");
        titles.appendChild(el("div", "sa-title", "Ask me"));
        this.status = el("div", "sa-status", "Offline mode · answers from this report's data");
        titles.appendChild(this.status);
        const clear = el("button", "sa-clear", "New chat");
        clear.type = "button";
        clear.onclick = () => { this.log.textContent = ""; this.greeted = false; this.greet(); };
        this.closeBtn = el("button", "sa-close", "×");
        this.closeBtn.type = "button";
        this.closeBtn.title = "Close";
        this.closeBtn.onclick = () => this.setOpen(false);
        head.append(el("div", "sa-avatar", "?"), titles, clear, this.closeBtn);

        this.log = el("div", "sa-log");
        // no <form>: Power BI runs visuals in a sandboxed frame without "allow-forms", where a form submit never fires
        const bar = el("div", "sa-bar");
        this.input = el("input", "sa-input");
        this.input.type = "text";
        this.input.placeholder = "Ask me anything about the data...";
        this.input.setAttribute("aria-label", "Ask me");
        this.input.addEventListener("keydown", (e) => {
            e.stopPropagation();
            if (e.key === "Enter") { e.preventDefault(); this.ask(this.input.value); }
        });
        const send = el("button", "sa-send", "Send");
        send.type = "button";
        send.onclick = () => this.ask(this.input.value);
        bar.append(this.input, send);
        this.panel.append(head, this.log, bar);

        this.root.append(this.panel, this.launcher);
        options.element.appendChild(this.root);
        this.checkApi();
    }

    public update(options: VisualUpdateOptions): void {
        const vp = options.viewport;
        const compact = vp.width < 700;
        if (compact !== this.compact || !this.root.dataset.init) {
            this.compact = compact; this.root.dataset.init = "1";
            this.setOpen(!compact);
        }
        const dv = options.dataViews && options.dataViews[0];
        const table = dv && dv.table;
        if (table && table.columns) {
            const columns: Column[] = table.columns.map(c => {
                const isMeasure = !!(c.roles && c.roles["measure"]);
                const fmt = (c.format || "").toString();
                const name = (c.displayName || "").toString();
                return {
                    name, isMeasure,
                    kind: isMeasure ? "other" : (c.type && c.type.dateTime ? "month" : guessKind(name + " " + (c.queryName || ""))),
                    money: isMeasure && (/\$/.test(fmt) || /\$|sales|revenue|margin|value|usd/i.test(name)) && !/pack|qty|count|transaction/i.test(name),
                    pct: isMeasure && (/%/.test(fmt) || /%/.test(name)),
                };
            });
            this.engine.load({ columns, rows: table.rows as (string | number | Date | null)[][] });
            if (dv.metadata && dv.metadata.segment) this.host.fetchMoreData(true);
        }
        this.greet();
    }

    private setOpen(open: boolean): void {
        this.open = open;
        this.root.classList.toggle("is-open", open);
        this.root.classList.toggle("is-compact", this.compact);
        if (open) { this.scroll(); window.setTimeout(() => this.input.focus(), 50); }
    }

    private async checkApi(): Promise<void> {
        try {
            const ctl = new AbortController(); const t = window.setTimeout(() => ctl.abort(), 3000);
            const r = await fetch(API + "/assistant/status", { signal: ctl.signal });
            window.clearTimeout(t);
            const s = await r.json();
            this.api = { up: true, ai: !!s.ai, model: s.model };
        } catch { this.api = { up: false, ai: false }; }
        this.status.textContent = this.api.ai ? `AI on (${this.api.model}) · plus built-in answers`
            : this.api.up ? "Connected to the warehouse · built-in answers" : "Offline mode · answers from this report's data";
        this.root.classList.toggle("ai-on", this.api.ai);
    }

    private greet(): void {
        if (this.greeted) return;
        this.greeted = true;
        this.botSay({ text: "Ask me and I will tell you. I know this dashboard's sales data and every term on it. Try one of these:", chips: this.engine.examples() }, "");
    }

    private ask(raw: string): void {
        const q = (raw || "").trim();
        if (!q) return;
        this.input.value = "";
        if (this.lastChips) { this.lastChips.remove(); this.lastChips = null; }
        const me = el("div", "sa-row sa-me");
        me.appendChild(el("div", "sa-bubble", q));
        this.log.appendChild(me);
        const typing = el("div", "sa-row sa-bot");
        const dots = el("div", "sa-bubble sa-typing");
        dots.append(el("span"), el("span"), el("span"));
        typing.appendChild(dots);
        this.log.appendChild(typing);
        this.scroll();

        let local: Reply;
        try { local = this.engine.ask(q); } catch { local = { text: "Sorry, I could not answer that." }; }
        const confident = !/^(Sorry|This visual doesn't|I found no|I don't have any data|Type a question)/.test(local.text);
        if (confident) { window.setTimeout(() => { typing.remove(); this.botSay(local, "Built-in answer"); }, 400); return; }

        // not sure locally: ask the warehouse API (rules over all data, then the AI model if one is set up)
        this.askApi(q).then(r => {
            typing.remove();
            if (r) this.botSay(this.fromApi(r), r.source === "ai" ? `Answered by AI${r.model ? " (" + r.model + ")" : ""} from the warehouse` : "Answered from the warehouse");
            else this.botSay(local, this.api.up ? "" : "Offline mode: the warehouse API is not reachable");
        });
    }

    private async askApi(q: string): Promise<ApiReply | null> {
        try {
            const ctl = new AbortController(); const t = window.setTimeout(() => ctl.abort(), 60000);
            const r = await fetch(API + "/assistant/ask", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question: q }), signal: ctl.signal });
            window.clearTimeout(t);
            if (!r.ok) return null;
            this.api.up = true;
            const d = await r.json() as ApiReply;
            return d && d.answer ? d : null;
        } catch { this.api.up = false; return null; }
    }

    private fromApi(r: ApiReply): Reply {
        const out: Reply = { text: r.answer };
        if (r.examples) out.chips = r.examples.slice(0, 4);
        if (r.chart && r.chart.values && r.chart.values.length > 1)
            out.bars = r.chart.labels.slice(0, 15).map((l, i) => ({ label: l, value: r.chart!.values[i], display: fmtNum(r.chart!.values[i], r.chart!.money) }));
        if (r.columns && r.rows && r.rows.length > 1) {
            const money = r.money || [];
            out.table = { headers: r.columns, numeric: r.columns.map((_, i) => typeof r.rows![0][i] === "number"),
                rows: r.rows.slice(0, 20).map(row => row.map((v, i) => typeof v === "number" ? fmtNum(v, !!money[i]) : String(v ?? ""))) };
        }
        return out;
    }

    private botSay(r: Reply, source: string): void {
        const row = el("div", "sa-row sa-bot");
        const b = el("div", "sa-bubble");
        b.appendChild(el("div", "sa-text", r.text));
        if (r.bars && r.bars.length > 1) {
            const max = Math.max(...r.bars.map(x => Math.abs(x.value))) || 1;
            const bars = el("div", "sa-bars");
            for (const x of r.bars) {
                const line = el("div", "sa-barline");
                const lab = el("span", "sa-barlab", x.label); lab.title = x.label;
                const track = el("span", "sa-track"); const fill = el("span", "sa-fill");
                fill.style.width = (Math.abs(x.value) / max * 100).toFixed(1) + "%";
                track.appendChild(fill);
                line.append(lab, track, el("span", "sa-barval", x.display));
                bars.appendChild(line);
            }
            b.appendChild(bars);
        }
        if (r.table && r.table.rows.length > 1) {
            const det = el("details", "sa-details");
            det.appendChild(el("summary", undefined, "Show table"));
            const t = el("table", "sa-table");
            const hr = el("tr");
            r.table.headers.forEach((h, i) => hr.appendChild(el("th", r.table!.numeric[i] ? "num" : "", h)));
            t.appendChild(hr);
            for (const rowv of r.table.rows) { const tr = el("tr"); rowv.forEach((v, i) => tr.appendChild(el("td", r.table!.numeric[i] ? "num" : "", v))); t.appendChild(tr); }
            det.appendChild(t); b.appendChild(det);
        }
        const meta = [r.note, source].filter(Boolean).join(" · ");
        if (meta) b.appendChild(el("div", "sa-note", meta));
        row.appendChild(b);
        this.log.appendChild(row);
        if (r.chips && r.chips.length) {
            const chips = el("div", "sa-chips");
            for (const c of r.chips) { const chip = el("button", "sa-chip", c); chip.type = "button"; chip.onclick = () => this.ask(c); chips.appendChild(chip); }
            this.log.appendChild(chips);
            this.lastChips = chips;
        }
        this.scroll();
    }

    private scroll(): void { this.log.scrollTop = this.log.scrollHeight; }
}
