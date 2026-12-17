"use client";

import { useLayoutEffect, useRef, useState } from "react";
import { currency, money } from "./session";

type Cell = string | number | boolean | null;
type Metric = "revenue_cents" | "expense_cents" | "net_cents" | "cash_flow_cents";
export type Month = { month: string } & Record<Metric, number | null>;
export type CellEdit = { sheet: string; address: string; value: string };
export type Workbook = { version: number; version_id: string; monthly: Month[]; tabs: { name: string; rows: Cell[][]; computed: Record<string, number> }[] };

function columnName(column: number) {
  let name = "";
  for (let index = column; index > 0; index = Math.floor((index - 1) / 26)) {
    name = String.fromCharCode(65 + (index - 1) % 26) + name;
  }
  return name;
}

export function WorkbookGrid({ workbook, preview, onSave }: {
  workbook?: Workbook;
  preview?: boolean;
  onSave?: (versionId: string, cells: CellEdit[]) => Promise<void>;
}) {
  const [tab, setTab] = useState(0);
  const [selected, setSelected] = useState("");
  const [filter, setFilter] = useState("");
  const [zoom, setZoom] = useState(100);
  const [expanded, setExpanded] = useState(false);
  const [editVersion, setEditVersion] = useState<string>();
  const [edits, setEdits] = useState<Record<string, CellEdit>>({});
  const [active, setActive] = useState("");
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [saved, setSaved] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const scrollPosition = useRef({ left: 0, top: 0 });

  useLayoutEffect(() => {
    if (expanded) dialog.current?.showModal();
    scroll.current?.scrollTo(scrollPosition.current);
  }, [expanded]);

  function expand(next: boolean) {
    const area = scroll.current;
    if (area) scrollPosition.current = { left: area.scrollLeft, top: area.scrollTop };
    setExpanded(next);
  }

  function cancelEdits() {
    setEditVersion(undefined);
    setEdits({});
    setActive("");
    setSaveError("");
  }

  function changeCell(key: string, edit: CellEdit, original: string) {
    setEdits((previous) => {
      const next = { ...previous };
      if (edit.value === original) delete next[key];
      else next[key] = edit;
      return next;
    });
  }

  const changes = Object.values(edits);
  async function saveEdits() {
    if (!onSave || !editVersion || !changes.length || changes.length > 500) return;
    setSaving(true);
    setSaveError("");
    try {
      await onSave(editVersion, changes);
      cancelEdits();
      setSaved(true);
    } catch (problem) {
      setSaveError((problem as Error).message);
    } finally {
      setSaving(false);
    }
  }

  const sheet = workbook?.tabs[tab];
  const columns = sheet?.rows[0] ?? ["Income Statement", "Aug-25", "Sep-25", "Oct-25", "Nov-25", "Dec-25", "Jan-26", "Feb-26", "Mar-26", "Apr-26", "May-26", "Jun-26", "Jul-26", "Aug-26", "Sep-26", "Oct-26", "Nov-26", "Dec-26", "Jan-27", "Feb-27", "Mar-27", "Apr-27", "May-27", "Cumulative"];
  const placeholders = ["Revenue", "Merchandise Sales", "Student Dues", "Fundraising Revenue", "Total Revenue", "Expenses", "Tournament Fees", "Total Expenses", "Net Income"];
  const rows = sheet?.rows.slice(1) ?? placeholders.map((label) => [label, ...columns.slice(1).map(() => null)]);
  const visible = rows
    .map((row, index) => ({ row, rowNumber: index + 2 }))
    .filter(({ row }) => row[0] && String(row[0]).toLowerCase().includes(filter.trim().toLowerCase()));
  const grid = (
    <div className="workbook">
      {workbook && (
        <div className="sheet-tools">
          <div className="tabs" aria-label="Workbook tabs">
            {workbook.tabs.map((item, index) => (
              <button key={item.name} aria-pressed={index === tab} onClick={() => { setTab(index); setSelected(""); setActive(""); setFilter(""); }}>{item.name}</button>
            ))}
          </div>
          {!preview && <input aria-label="Filter workbook rows" placeholder="Filter rows" value={filter} onChange={(event) => setFilter(event.target.value)} />}
          <div className="workbook-actions" aria-label="Spreadsheet controls" role="group">
            <button type="button" className="button" aria-label="Zoom out" disabled={zoom <= 60} onClick={() => setZoom(zoom - 10)}>−</button>
            <button type="button" className="button" aria-label={`Zoom ${zoom} percent. Reset zoom`} onClick={() => setZoom(100)}>{zoom}%</button>
            <button type="button" className="button" aria-label="Zoom in" disabled={zoom >= 160} onClick={() => setZoom(zoom + 10)}>+</button>
            <button type="button" className="button" onClick={() => expand(!expanded)}>{expanded ? "Exit full screen" : "Full screen"}</button>
            {onSave && (editVersion ? <>
              <button type="button" className="button" disabled={saving} onClick={cancelEdits}>Cancel</button>
              <button type="button" className="button primary" disabled={saving || !changes.length || changes.length > 500} onClick={() => void saveEdits()}>{saving ? "Saving…" : "Save changes"}</button>
            </> : <button type="button" className="button" onClick={() => {
              setSelected("");
              setSaved(false);
              setEditVersion(workbook.version_id);
            }}>Edit cells</button>)}
          </div>
        </div>
      )}
      {editVersion && <p className="formula" role="status">
        {changes.length > 500 ? "Save up to 500 edits at a time. Revert some cells before saving." :
          changes.length ? `${changes.length} unsaved ${changes.length === 1 ? "cell" : "cells"}` : "Select a cell to edit. Start formulas with =."}
      </p>}
      {saved && <p className="formula" role="status">Workbook changes saved.</p>}
      {saveError && <p className="notice error" role="alert">{saveError}</p>}
      {selected && !editVersion && <p className="formula" role="status">{selected}</p>}
      <div ref={scroll} className="table-scroll" tabIndex={0} aria-label={sheet?.name ?? "Statement layout preview"}>
        <table className="sheet" style={{ zoom: zoom / 100 }}>
          <thead><tr>{columns.map((cell, index) => <th key={index} scope="col">{String(cell ?? "")}</th>)}</tr></thead>
          <tbody>
            {visible.map(({ row, rowNumber }) => (
              <tr key={rowNumber} className={/^(Total |Net |Cumulative )/.test(String(row[0])) ? "total" : ""}>
                <th scope="row">{String(row[0])}</th>
                {row.slice(1).map((cell, index) => {
                  const address = columnName(index + 2) + rowNumber;
                  const value = sheet?.computed[address];
                  const key = `${sheet?.name}!${address}`;
                  const original = String(cell ?? "");
                  const label = `${row[0]}, ${columns[index + 1] ?? address}`;
                  if (editVersion && sheet) {
                    return (
                      <td key={index} className={edits[key] ? "edited-cell" : undefined}>
                        {active === key ? <input
                          className="cell-editor"
                          aria-label={`Edit ${label}`}
                          maxLength={1024}
                          value={edits[key]?.value ?? original}
                          autoFocus
                          onFocus={(event) => event.target.select()}
                          disabled={saving}
                          onChange={(event) => changeCell(key, { sheet: sheet.name, address, value: event.target.value }, original)}
                          onKeyDown={(event) => {
                            if (event.key === "Enter") {
                              event.preventDefault();
                              setActive("");
                            }
                          }}
                        /> : <button type="button" className="cell-edit-button" disabled={saving} aria-label={`Edit ${label}`} onClick={() => setActive(key)}>
                          {edits[key]?.value ?? (typeof cell === "number" ? currency.format(cell) : value === undefined ? original : money(value))}
                        </button>}
                      </td>
                    );
                  }
                  return (
                  <td key={index}>
                    {typeof cell === "number" ? currency.format(cell) : typeof cell === "string" && cell.startsWith("=") ?
                      <button className="formula-button" aria-label={`Formula for ${row[0]}, ${columns[index + 1]}`} onClick={() => setSelected(`${row[0]} · ${columns[index + 1]} · ${cell}${value === undefined ? " · Result unavailable in JagBooks" : ""}`)}>{value === undefined ? "ƒx" : money(value)}</button> : String(cell ?? "")}
                  </td>
                  );
                })}
              </tr>
            ))}
            {!visible.length && <tr><td colSpan={columns.length}>No matching rows.</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
  return expanded ? <dialog ref={dialog} className="workbook-dialog" aria-label="Spreadsheet full screen" onCancel={(event) => {
    event.preventDefault();
    expand(false);
  }}>{grid}</dialog> : grid;
}

const metrics: { key: Metric; label: string }[] = [
  { key: "revenue_cents", label: "Revenue" }, { key: "expense_cents", label: "Expenses" },
  { key: "net_cents", label: "Net income" }, { key: "cash_flow_cents", label: "Net cash flow" },
];
const monthLabel = (value: string) => new Intl.DateTimeFormat("en-US", {
  month: "short", year: "2-digit", timeZone: "UTC",
}).format(new Date(value + "-01T00:00:00Z"));

export function Charts({ months }: { months: Month[] }) {
  const [metric, setMetric] = useState<Metric>("net_cents");
  const [month, setMonth] = useState("");
  const selected = months.find((item) => item.month === month);
  const values = months.map((item) => item[metric] ?? 0);
  const high = Math.max(0, ...values);
  const low = Math.min(0, ...values);
  const span = high - low || 1;
  const zero = high === low ? 50 : (high / span) * 100;
  const totals = metrics.slice(0, 3).map(({ key, label }) => ({
    label, value: months.reduce((total, item) => total + (item[key] ?? 0), 0),
  }));
  const label = metrics.find((item) => item.key === metric)?.label;
  return (
    <section className="section chart-section" aria-labelledby="chart-heading">
      <div className="section-head"><h2 id="chart-heading">Monthly performance</h2></div>
      <dl className="totals" aria-label="Fiscal year operating totals">
        {totals.map(({ label, value }) => <div key={label}><dt>{label}</dt><dd>{money(value)}</dd></div>)}
      </dl>
      <div className="chart">
        <div className="tabs" aria-label="Chart metric">
          {metrics.map(({ key, label }) => <button key={key} aria-pressed={metric === key} onClick={() => setMetric(key)}>{label}</button>)}
        </div>
        <div className="plot-scroll" tabIndex={0} aria-label="Monthly chart">
          <div className="plot">
            <div className="axis" aria-hidden="true"><span>{money(high)}</span>{low < 0 && <span>{money(low)}</span>}</div>
            <div className="bars">
              <i aria-hidden="true" className="zero" style={{ top: `calc((100% - 30px) * ${zero / 100})` }} />
              {months.map((item) => {
                const value = item[metric];
                const height = Math.abs(value ?? 0) / span * 100;
                const top = value !== null && value > 0 ? zero - height : zero;
                const formatted = value === null ? "Unavailable" : money(value);
                return <button key={item.month} aria-pressed={selected?.month === item.month} aria-label={`${monthLabel(item.month)}: ${formatted}`} title={formatted} onClick={() => setMonth(item.month)}>
                  <span className="bar-space"><i className={value === null ? "missing" : ""} style={{ height: `${height}%`, top: `${top}%` }} /></span>
                  <span>{monthLabel(item.month)}</span>
                </button>;
              })}
            </div>
          </div>
        </div>
        <p className="chart-caption" aria-live="polite">{selected ? `${monthLabel(selected.month)} · ${label} · ${selected[metric] === null ? "Unavailable" : money(selected[metric])}` : "Select a month for its exact amount."}</p>
        {metric === "cash_flow_cents" && <p className="chart-caption">Uses the workbook’s net cash flow row. Some formulas may require Excel.</p>}
      </div>
    </section>
  );
}
