"""
Lê paradas de CSV ou Excel, geocodifica, resolve TSP (OR-Tools) e opcionalmente gera mapa Folium.

Dois formatos de entrada (por linha: prioriza `endereco` se preenchido):

1) Texto livre — coluna `endereco` (uma linha completa por parada).
2) Estruturado — colunas: logradouro, cidade, uf (obrigatórias) + numero, complemento,
   bairro, cep, pais (opcionais).

Colunas opcionais em qualquer modo: nome, rotulo, codigo (mapa e lista no terminal).
Coluna opcional `ordem`: ordem de cadastro. A sequência **otimizada** grava-se com `--export` ou
`--export-ordenado`: `.csv`, `.xlsx` (Excel formatado) ou `.html` (relatório com tabela).
"""

from __future__ import annotations

import argparse
import html
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from geocode import geocode_address
from ortools_tsp import solve_tsp
from utils import distance_matrix_latlon, tour_length_haversine_meters


@dataclass(frozen=True)
class Stop:
    """Texto enviado ao geocodificador e rótulo para mapa / relatório."""

    query: str
    label: str


def _cell(row: pd.Series, col: str) -> str | None:
    if col not in row.index:
        return None
    v = row[col]
    if pd.isna(v):
        return None
    if isinstance(v, float) and v.is_integer():
        s = str(int(v))
    else:
        s = str(v).strip()
    return s if s else None


def _compose_structured(row: pd.Series) -> str | None:
    log = _cell(row, "logradouro")
    cidade = _cell(row, "cidade")
    uf = _cell(row, "uf")
    if not (log and cidade and uf):
        return None
    parts: list[str] = [log]
    num = _cell(row, "numero")
    if num:
        parts.append(f", {num}")
    comp = _cell(row, "complemento")
    if comp:
        parts.append(f" - {comp}")
    bairro = _cell(row, "bairro")
    if bairro:
        parts.append(f" - {bairro}")
    parts.append(f", {cidade} - {uf}")
    cep = _cell(row, "cep")
    if cep:
        parts.append(f", {cep}")
    pais = _cell(row, "pais") or "Brasil"
    parts.append(f", {pais}")
    return "".join(parts)


def _row_label(row: pd.Series, query: str) -> str:
    codigo = _cell(row, "codigo")
    nome = _cell(row, "nome")
    rotulo = _cell(row, "rotulo")
    if codigo and nome:
        return f"{codigo} · {nome}"
    if nome:
        return nome
    if rotulo:
        return rotulo
    if codigo:
        return codigo
    return query


def _normalize_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out.columns = [str(c).strip().lower() for c in out.columns]
    return out


def _row_to_export_dict(row: pd.Series) -> dict:
    d: dict[str, object] = {}
    for k, v in row.items():
        if pd.isna(v):
            d[str(k)] = ""
        elif isinstance(v, float) and v.is_integer():
            d[str(k)] = int(v)
        else:
            d[str(k)] = v
    return d


def load_stops_table(path: Path, sheet: str | int = 0) -> tuple[list[Stop], list[dict]]:
    suf = path.suffix.lower()
    if suf == ".csv":
        df = pd.read_csv(path, encoding="utf-8-sig")
    elif suf in (".xlsx", ".xls"):
        df = pd.read_excel(path, sheet_name=sheet)
    else:
        raise ValueError(f"Formato não suportado: {suf}. Use .csv, .xlsx ou .xls")

    df = _normalize_dataframe(df)
    cols = set(df.columns)

    has_endereco = "endereco" in cols
    has_struct = {"logradouro", "cidade", "uf"}.issubset(cols)
    if not has_endereco and not has_struct:
        raise ValueError(
            "Planilha precisa de uma destas opções:\n"
            "  • coluna 'endereco' (texto completo), ou\n"
            "  • colunas 'logradouro', 'cidade' e 'uf' (modo estruturado).\n"
            f"Colunas encontradas: {sorted(cols)}"
        )

    stops: list[Stop] = []
    records: list[dict] = []
    for _, row in df.iterrows():
        query: str | None = None
        if has_endereco:
            query = _cell(row, "endereco")
        if not query and has_struct:
            query = _compose_structured(row)
        if not query:
            continue
        stops.append(Stop(query=query, label=_row_label(row, query)))
        records.append(_row_to_export_dict(row))

    if len(stops) < 2:
        raise ValueError("É necessário pelo menos 2 paradas com endereço válido na planilha.")
    return stops, records


def geocode_stops(
    stops: list[Stop], row_records: list[dict]
) -> tuple[np.ndarray, list[str], list[str], list[dict]]:
    """Coordenadas, rótulos, texto de geocoding e linhas da planilha (só geocodificadas com sucesso)."""
    coords: list[tuple[float, float]] = []
    labels: list[str] = []
    queries: list[str] = []
    kept_rows: list[dict] = []
    for s, rec in zip(stops, row_records):
        try:
            lat, lon = geocode_address(s.query)
            coords.append((lat, lon))
            labels.append(s.label)
            queries.append(s.query)
            kept_rows.append(rec)
        except Exception as e:
            print(f"Aviso: ignorando [{s.label}]: {e}", file=sys.stderr)
    if len(coords) < 2:
        raise RuntimeError("Precisa de pelo menos 2 paradas geocodificadas com sucesso.")
    return np.array(coords, dtype=float), labels, queries, kept_rows


_HEADER_PT: dict[str, str] = {
    "sequencia_rota": "Seq. na rota",
    "ordem": "Ordem (cadastro)",
    "codigo": "Código",
    "nome": "Nome / descrição",
    "logradouro": "Logradouro",
    "numero": "Número",
    "complemento": "Complemento",
    "bairro": "Bairro",
    "cidade": "Cidade",
    "uf": "UF",
    "cep": "CEP",
    "pais": "País",
    "endereco": "Endereço completo",
    "endereco_geocode": "Texto usado na geocodificação",
}


def _header_label(key: str) -> str:
    return _HEADER_PT.get(key, key.replace("_", " ").title())


def build_optimized_rows(row_records: list[dict], unique_order: list[int]) -> tuple[list[dict], list[str]]:
    ordered: list[dict] = []
    for step, idx in enumerate(unique_order, start=1):
        r = dict(row_records[idx])
        r["sequencia_rota"] = step
        ordered.append(r)
    cols = ["sequencia_rota"] + [c for c in ordered[0] if c != "sequencia_rota"]
    return ordered, cols


def write_optimized_csv(row_records: list[dict], unique_order: list[int], path: Path) -> None:
    """Grava CSV com coluna `sequencia_rota` (1, 2, 3…) e linhas na ordem otimizada."""
    ordered, cols = build_optimized_rows(row_records, unique_order)
    df = pd.DataFrame([{k: r.get(k, "") for k in cols} for r in ordered])
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, encoding="utf-8-sig")
    print("CSV (rota otimizada):", path.resolve())


def write_professional_xlsx(
    row_records: list[dict],
    unique_order: list[int],
    path: Path,
    *,
    distancia_km: float,
) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    ordered, cols = build_optimized_rows(row_records, unique_order)
    wb = Workbook()
    ws = wb.active
    ws.title = "Rota otimizada"

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(cols))
    title = ws.cell(1, 1, "Rota otimizada — ordem de visitas")
    title.font = Font(size=16, bold=True, color="1e3a5f")
    title.alignment = Alignment(horizontal="center", vertical="center")

    sub = ws.cell(2, 1, f"Distância estimada (perímetro do ciclo): {distancia_km:.2f} km  •  Paradas: {len(ordered)}")
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(cols))
    sub.font = Font(size=11, color="475569")
    sub.alignment = Alignment(horizontal="center", vertical="center")

    header_row = 4
    fill_h = PatternFill("solid", fgColor="1D4ED8")
    font_h = Font(bold=True, color="FFFFFF", size=11)
    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    zebra = PatternFill("solid", fgColor="F1F5F9")

    for ci, key in enumerate(cols, 1):
        cell = ws.cell(header_row, ci, _header_label(key))
        cell.fill = fill_h
        cell.font = font_h
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border

    for ri, row in enumerate(ordered, header_row + 1):
        for ci, key in enumerate(cols, 1):
            val = row.get(key, "")
            cell = ws.cell(ri, ci, val)
            cell.border = border
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if (ri - header_row) % 2 == 0:
                cell.fill = zebra

    for ci, key in enumerate(cols, 1):
        sample = [len(str(_header_label(key)))] + [len(str(r.get(key, ""))) for r in ordered]
        w = min(48, max(10, max(sample) + 2))
        ws.column_dimensions[get_column_letter(ci)].width = w

    ws.freeze_panes = ws.cell(header_row + 1, 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    print("Excel formatado:", path.resolve())


def write_professional_html(
    row_records: list[dict],
    unique_order: list[int],
    path: Path,
    *,
    distancia_km: float,
    ordered_queries: list[str],
) -> None:
    ordered, cols = build_optimized_rows(row_records, unique_order)
    display_cols = cols + ["endereco_geocode"]
    from datetime import datetime

    now = datetime.now().strftime("%d/%m/%Y %H:%M")

    rows_html: list[str] = []
    for i, r in enumerate(ordered):
        q = ordered_queries[i] if i < len(ordered_queries) else ""
        tds = []
        for key in cols:
            tds.append(f"<td>{html.escape(str(r.get(key, '')))}</td>")
        tds.append(f"<td class='mono'>{html.escape(q)}</td>")
        cls = "even" if i % 2 else "odd"
        rows_html.append(f"<tr class='{cls}'>" + "".join(tds) + "</tr>")

    ths = "".join(f"<th>{html.escape(_header_label(k))}</th>" for k in display_cols)

    doc = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Rota otimizada</title>
<style>
  :root {{
    --bg: #f8fafc;
    --card: #ffffff;
    --text: #0f172a;
    --muted: #64748b;
    --accent: #1d4ed8;
    --border: #e2e8f0;
  }}
  body {{
    font-family: 'Segoe UI', system-ui, -apple-system, sans-serif;
    background: var(--bg);
    color: var(--text);
    margin: 0;
    padding: 2rem 1.5rem;
    line-height: 1.5;
  }}
  .wrap {{
    max-width: 1200px;
    margin: 0 auto;
    background: var(--card);
    border-radius: 12px;
    box-shadow: 0 4px 24px rgba(15, 23, 42, 0.08);
    overflow: hidden;
    border: 1px solid var(--border);
  }}
  header {{
    background: linear-gradient(135deg, #1e40af 0%, #1d4ed8 100%);
    color: #fff;
    padding: 1.75rem 2rem;
  }}
  header h1 {{ margin: 0 0 0.35rem 0; font-size: 1.5rem; font-weight: 700; }}
  header p {{ margin: 0; opacity: 0.92; font-size: 0.95rem; }}
  .meta {{
    padding: 1rem 2rem;
    background: #f1f5f9;
    color: var(--muted);
    font-size: 0.875rem;
    border-bottom: 1px solid var(--border);
  }}
  .table-scroll {{ overflow-x: auto; }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 0.9rem;
  }}
  th {{
    background: #1d4ed8;
    color: #fff;
    text-align: left;
    padding: 0.75rem 1rem;
    font-weight: 600;
    white-space: nowrap;
  }}
  td {{
    padding: 0.65rem 1rem;
    border-bottom: 1px solid var(--border);
    vertical-align: top;
  }}
  tr.odd td {{ background: #fff; }}
  tr.even td {{ background: #f8fafc; }}
  td.mono {{ font-size: 0.82rem; color: var(--muted); max-width: 320px; }}
  @media print {{
    body {{ padding: 0; background: #fff; }}
    .wrap {{ box-shadow: none; border: none; }}
  }}
</style>
</head>
<body>
  <div class="wrap">
    <header>
      <h1>Rota otimizada</h1>
      <p>Ordem de visitas sugerida pelo modelo (TSP) — {len(ordered)} paradas</p>
    </header>
    <div class="meta">
      Distância estimada do ciclo: <strong>{distancia_km:.2f} km</strong> (Haversine, linha reta entre pontos)<br>
      Gerado em: {html.escape(now)}
    </div>
    <div class="table-scroll">
      <table>
        <thead><tr>{ths}</tr></thead>
        <tbody>
          {''.join(rows_html)}
        </tbody>
      </table>
    </div>
  </div>
</body>
</html>
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(doc, encoding="utf-8")
    print("Relatório HTML:", path.resolve())


def dispatch_export(
    path: Path,
    row_records: list[dict],
    unique_order: list[int],
    points: np.ndarray,
    queries: list[str],
) -> None:
    suf = path.suffix.lower()
    dist_m = tour_length_haversine_meters(points, unique_order)
    dist_km = dist_m / 1000.0
    ordered_queries = [queries[i] for i in unique_order]

    if suf == ".csv":
        write_optimized_csv(row_records, unique_order, path)
    elif suf == ".xlsx":
        write_professional_xlsx(row_records, unique_order, path, distancia_km=dist_km)
    elif suf in (".html", ".htm"):
        write_professional_html(
            row_records,
            unique_order,
            path,
            distancia_km=dist_km,
            ordered_queries=ordered_queries,
        )
    else:
        raise SystemExit(
            f"Extensão não suportada em --export: {path.suffix!r}. Use .csv, .xlsx ou .html"
        )


def _visit_badge_icon(step: int) -> "folium.DivIcon":
    import folium

    return folium.DivIcon(
        html=(
            f'<div style="background-color:#1d4ed8;color:#fff;border-radius:50%;'
            f"width:28px;height:28px;display:flex;align-items:center;justify-content:center;"
            f"font-weight:700;font-size:14px;font-family:system-ui,sans-serif;"
            f"border:2px solid #fff;box-shadow:0 2px 6px rgba(0,0,0,0.35);"
            f'">{step}</div>'
        ),
        icon_size=(28, 28),
        icon_anchor=(14, 14),
    )


def build_folium_map(
    points: np.ndarray,
    route: list[int],
    labels: list[str],
    out_html: Path,
    *,
    detail_lines: list[str] | None = None,
    visit_rank: list[int] | None = None,
) -> None:
    import folium

    center = points.mean(axis=0)
    _carto_tiles = "https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png"
    _carto_attr = (
        '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> '
        '&copy; <a href="https://carto.com/attributions">CARTO</a>'
    )
    m = folium.Map(
        location=[center[0], center[1]],
        zoom_start=12,
        tiles=_carto_tiles,
        attr=_carto_attr,
        subdomains="abcd",
        max_zoom=20,
    )
    path_latlon = [[points[i][0], points[i][1]] for i in route if i < len(points)]
    folium.PolyLine(path_latlon, color="blue", weight=4, opacity=0.8).add_to(m)

    for i in range(len(points)):
        step = visit_rank[i] if visit_rank and i < len(visit_rank) and visit_rank[i] > 0 else None
        popup_html = labels[i] if i < len(labels) else str(i)
        if detail_lines and i < len(detail_lines):
            head = html.escape(labels[i])
            addr = html.escape(detail_lines[i])
            if step is not None:
                popup_html = f"<b>Visita {step}</b><br>{head}<br><small>{addr}</small>"
            else:
                popup_html = f"<b>{head}</b><br><small>{addr}</small>"
        elif step is not None:
            popup_html = f"<b>Visita {step}</b><br>{html.escape(labels[i]) if i < len(labels) else str(i)}"

        tt = labels[i] if i < len(labels) else str(i)
        if step is not None:
            tt = f"{step}º · {tt}"

        kw: dict = {
            "location": [points[i][0], points[i][1]],
            "popup": folium.Popup(popup_html, max_width=280),
            "tooltip": tt,
        }
        if step is not None:
            kw["icon"] = _visit_badge_icon(step)
        folium.Marker(**kw).add_to(m)
    m.save(str(out_html))
    print("Mapa salvo em:", out_html.resolve())


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Planilha (CSV/Excel) → geocode → TSP → mapa opcional",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Formatos: coluna 'endereco' OU colunas logradouro+cidade+uf. "
            "Opcionais: nome, codigo, rotulo, numero, bairro, cep, pais."
        ),
    )
    parser.add_argument("planilha", type=Path, help="Arquivo .csv, .xlsx ou .xls")
    parser.add_argument("--map", type=Path, default=None, help="Salvar mapa Folium em HTML")
    parser.add_argument(
        "--sheet",
        default=0,
        help="Aba do Excel (nome ou índice; padrão: primeira aba)",
    )
    parser.add_argument(
        "--export-ordenado",
        type=Path,
        default=None,
        metavar="ARQUIVO.csv",
        help="(Retrocompat) Igual a --export com ficheiro .csv",
    )
    parser.add_argument(
        "--export",
        action="append",
        dest="exports",
        type=Path,
        default=None,
        metavar="FICHEIRO",
        help="Grava rota otimizada: .csv, .xlsx (Excel formatado) ou .html (relatório). Pode repetir.",
    )
    args = parser.parse_args()

    stops, row_records = load_stops_table(args.planilha, sheet=args.sheet)
    points, labels, queries, rows_ok = geocode_stops(stops, row_records)
    dm = distance_matrix_latlon(points)
    route = solve_tsp(dm, depot=0)
    unique_order: list[int] = []
    seen: set[int] = set()
    for idx in route:
        if idx not in seen and idx < len(points):
            unique_order.append(idx)
            seen.add(idx)

    print("Ordem de visita (índices):", route)
    print("Rota otimizada (sequência de visitas):")
    for step, idx in enumerate(unique_order, start=1):
        print(f"  {step}. {labels[idx]}")

    if args.map is not None:
        visit_rank = [0] * len(points)
        for step, idx in enumerate(unique_order, start=1):
            visit_rank[idx] = step
        closed = unique_order + [unique_order[0]]
        build_folium_map(
            points,
            closed,
            labels,
            args.map,
            detail_lines=queries,
            visit_rank=visit_rank,
        )

    export_paths: list[Path] = []
    if args.exports:
        export_paths.extend(args.exports)
    if args.export_ordenado is not None:
        export_paths.append(args.export_ordenado)
    for dest in export_paths:
        dispatch_export(dest, rows_ok, unique_order, points, queries)


if __name__ == "__main__":
    main()
