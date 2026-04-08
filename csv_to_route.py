"""
Read stops from CSV or Excel, geocode them, solve TSP/VRP and optionally export map/report files.

Arquitetura de dados (rota real):
  OpenStreetMap (via Nominatim p/ endereços + tiles no mapa)
    → OSRM local em Docker (matriz e geometria por ruas; padrao http://127.0.0.1:5000)
    → Google OR-Tools (TSP/VRP sobre a matriz de distancias)

Input formats per row:
1) free text via `endereco`
2) structured address via `logradouro`, `cidade`, `uf` plus optional fields
"""

from __future__ import annotations

import argparse
import html
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd

from geocode import geocode_address
from ortools_tsp import solve_tsp
from ortools_vrp import solve_vrp
from utils import (
    distance_matrix_latlon,
    haversine_meters,
    tour_length_haversine_meters,
)

# Backend esperado: container `osrm-routed` expondo a API HTTP (ex.: docker-compose.yml).
DEFAULT_OSRM_BASE_URL = "http://127.0.0.1:5000"
ORS_API_BASE = "https://api.openrouteservice.org"

VEHICLE_LINE_COLORS = ("#1d4ed8", "#dc2626", "#16a34a", "#ca8a04", "#9333ea", "#ea580c", "#0891b2")


@dataclass(frozen=True)
class Stop:
    """Text sent to the geocoder plus label for map/report output."""

    query: str
    label: str


@dataclass(frozen=True)
class RouteMetrics:
    """Optimization costs and summary metadata used across outputs."""

    distance_matrix: list[list[int]]
    closed_route_distance_m: float
    distance_label: str
    path_points: list[list[float]] | None = None
    num_vehicles: int = 1
    vehicle_path_points: list[list[list[float]]] | None = None


def _cell(row: pd.Series, col: str) -> str | None:
    if col not in row.index:
        return None
    value = row[col]
    if pd.isna(value):
        return None
    if isinstance(value, float) and value.is_integer():
        text = str(int(value))
    else:
        text = str(value).strip()
    return text if text else None


def _compose_structured(row: pd.Series) -> str | None:
    logradouro = _cell(row, "logradouro")
    cidade = _cell(row, "cidade")
    uf = _cell(row, "uf")
    if not (logradouro and cidade and uf):
        return None

    parts: list[str] = [logradouro]
    numero = _cell(row, "numero")
    if numero:
        parts.append(f", {numero}")
    complemento = _cell(row, "complemento")
    if complemento:
        parts.append(f" - {complemento}")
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
        return f"{codigo} - {nome}"
    if nome:
        return nome
    if rotulo:
        return rotulo
    if codigo:
        return codigo
    return query


def _normalize_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out.columns = [str(column).strip().lower() for column in out.columns]
    return out


def _row_to_export_dict(row: pd.Series) -> dict:
    item: dict[str, object] = {}
    for key, value in row.items():
        if pd.isna(value):
            item[str(key)] = ""
        elif isinstance(value, float) and value.is_integer():
            item[str(key)] = int(value)
        else:
            item[str(key)] = value
    return item


def load_stops_table(path: Path, sheet: str | int = 0) -> tuple[list[Stop], list[dict]]:
    suffix = path.suffix.lower()
    if suffix == ".csv":
        df = pd.read_csv(path, encoding="utf-8-sig")
    elif suffix in (".xlsx", ".xls"):
        df = pd.read_excel(path, sheet_name=sheet)
    else:
        raise ValueError(f"Formato nao suportado: {suffix}. Use .csv, .xlsx ou .xls")

    df = _normalize_dataframe(df)
    columns = set(df.columns)

    has_endereco = "endereco" in columns
    has_structured = {"logradouro", "cidade", "uf"}.issubset(columns)
    if not has_endereco and not has_structured:
        raise ValueError(
            "Planilha precisa de uma destas opcoes:\n"
            "  - coluna 'endereco' (texto completo), ou\n"
            "  - colunas 'logradouro', 'cidade' e 'uf' (modo estruturado).\n"
            f"Colunas encontradas: {sorted(columns)}"
        )

    stops: list[Stop] = []
    records: list[dict] = []
    for _, row in df.iterrows():
        query: str | None = None
        if has_endereco:
            query = _cell(row, "endereco")
        if not query and has_structured:
            query = _compose_structured(row)
        if not query:
            continue
        stops.append(Stop(query=query, label=_row_label(row, query)))
        records.append(_row_to_export_dict(row))

    if len(stops) < 2:
        raise ValueError("E necessario pelo menos 2 paradas com endereco valido na planilha.")
    return stops, records


def geocode_stops(
    stops: list[Stop], row_records: list[dict]
) -> tuple[np.ndarray, list[str], list[str], list[dict]]:
    """Coordinates, labels, geocoding text and only rows that geocoded successfully."""

    coords: list[tuple[float, float]] = []
    labels: list[str] = []
    queries: list[str] = []
    kept_rows: list[dict] = []
    for stop, row in zip(stops, row_records):
        try:
            lat, lon = geocode_address(stop.query)
            coords.append((lat, lon))
            labels.append(stop.label)
            queries.append(stop.query)
            kept_rows.append(row)
        except Exception as exc:
            print(f"Aviso: ignorando [{stop.label}]: {exc}", file=sys.stderr)
    if len(coords) < 2:
        raise RuntimeError("Precisa de pelo menos 2 paradas geocodificadas com sucesso.")
    return np.array(coords, dtype=float), labels, queries, kept_rows


def _build_osrm_coordinates(points: np.ndarray, order: list[int] | None = None) -> str:
    indices = order if order is not None else list(range(len(points)))
    return ";".join(f"{float(points[i][1]):.6f},{float(points[i][0]):.6f}" for i in indices)


def _fetch_json(url: str, *, timeout: float = 60.0) -> dict:
    try:
        with urlopen(url, timeout=timeout) as response:
            payload = response.read().decode("utf-8")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"falha HTTP {exc.code} ao consultar roteamento: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"falha de rede ao consultar roteamento: {exc.reason}") from exc

    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise RuntimeError("resposta invalida do servico de roteamento") from exc

    code = data.get("code")
    if code not in (None, "Ok"):
        message = data.get("message") or data.get("code") or "erro desconhecido"
        raise RuntimeError(f"servico de roteamento respondeu com erro: {message}")
    return data


def _fetch_json_post(
    url: str,
    body: dict,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = 60.0,
) -> dict:
    raw = json.dumps(body).encode("utf-8")
    req = Request(url, data=raw, method="POST")
    req.add_header("Content-Type", "application/json")
    if headers:
        for key, value in headers.items():
            req.add_header(key, value)
    try:
        with urlopen(req, timeout=timeout) as response:
            payload = response.read().decode("utf-8")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"falha HTTP {exc.code} ao consultar roteamento: {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"falha de rede ao consultar roteamento: {exc.reason}") from exc
    try:
        data = json.loads(payload)
    except json.JSONDecodeError as exc:
        raise RuntimeError("resposta invalida do servico de roteamento") from exc
    if isinstance(data, dict):
        err = data.get("error")
        if err is not None:
            if isinstance(err, dict):
                msg = err.get("message") or err.get("code") or json.dumps(err)
            else:
                msg = str(err)
            raise RuntimeError(f"OpenRouteService: {msg}")
    return data


def _osrm_api_profile(routing_profile: str) -> str:
    """OSRM usa `foot`, nao `walking`."""
    if routing_profile == "walking":
        return "foot"
    return routing_profile


def _osrm_mirror_base_urls(routing_profile: str) -> list[str]:
    p = _osrm_api_profile(routing_profile)
    if p == "driving":
        return ["https://routing.openstreetmap.de/routed-car"]
    if p == "cycling":
        return ["https://routing.openstreetmap.de/routed-bike"]
    return ["https://routing.openstreetmap.de/routed-foot"]


def _osrm_base_url_candidates(
    user_base_url: str, routing_profile: str, *, include_public_mirrors: bool
) -> list[str]:
    user = user_base_url.rstrip("/")
    if not include_public_mirrors:
        return [user]
    seen: set[str] = {user}
    out: list[str] = [user]
    for base in _osrm_mirror_base_urls(routing_profile):
        if base not in seen:
            seen.add(base)
            out.append(base)
    return out


def _routing_profile_to_ors(routing_profile: str) -> str:
    return {
        "driving": "driving-car",
        "cycling": "cycling-regular",
        "walking": "foot-walking",
    }[routing_profile]


def _ors_geojson_path_distance(payload: dict) -> tuple[list[list[float]], float]:
    if payload.get("type") == "Feature" and payload.get("geometry"):
        features = [payload]
    else:
        features = payload.get("features") or []
    if not features:
        raise RuntimeError("OpenRouteService nao retornou geometria da rota")
    geom = features[0].get("geometry") or {}
    coords = geom.get("coordinates") or []
    path = [[float(lat), float(lon)] for lon, lat in coords]
    props = features[0].get("properties") or {}
    summary = props.get("summary") or {}
    dist_m = float(summary.get("distance") or 0.0)
    if dist_m <= 0.0 and isinstance(props.get("segments"), list):
        dist_m = sum(float(s.get("distance") or 0.0) for s in props["segments"])
    return path, dist_m


def fetch_ors_route_polyline(
    points: np.ndarray,
    order_indices: list[int],
    *,
    routing_profile: str,
    api_key: str,
    timeout: float = 60.0,
) -> tuple[list[list[float]], float]:
    ors_prof = _routing_profile_to_ors(routing_profile)
    coordinates = [[float(points[i][1]), float(points[i][0])] for i in order_indices]
    url = f"{ORS_API_BASE}/v2/directions/{ors_prof}/geojson"
    body = {"coordinates": coordinates}
    headers = {"Authorization": f"Bearer {api_key}"}
    payload = _fetch_json_post(url, body, headers=headers, timeout=timeout)
    return _ors_geojson_path_distance(payload)


def fetch_ors_polyline_leg_by_leg(
    points: np.ndarray,
    order_indices: list[int],
    *,
    routing_profile: str,
    api_key: str,
    timeout: float = 60.0,
) -> tuple[list[list[float]], float]:
    merged: list[list[float]] = []
    total_m = 0.0
    for i in range(len(order_indices) - 1):
        a, b = order_indices[i], order_indices[i + 1]
        try:
            path, dm = fetch_ors_route_polyline(
                points,
                [a, b],
                routing_profile=routing_profile,
                api_key=api_key,
                timeout=timeout,
            )
            total_m += dm
            if not merged:
                merged.extend(path)
            elif path:
                merged.extend(path[1:])
        except Exception:
            la, lo = float(points[a][0]), float(points[a][1])
            lb, ob = float(points[b][0]), float(points[b][1])
            total_m += haversine_meters(la, lo, lb, ob)
            if not merged:
                merged = [[la, lo], [lb, ob]]
            else:
                merged.append([lb, ob])
    return merged, total_m


def fetch_ors_polyline_with_fallback(
    points: np.ndarray,
    order_indices: list[int],
    *,
    routing_profile: str,
    api_key: str,
    timeout: float = 60.0,
) -> tuple[list[list[float]], float]:
    if len(order_indices) < 2:
        return [], 0.0
    try:
        return fetch_ors_route_polyline(
            points,
            order_indices,
            routing_profile=routing_profile,
            api_key=api_key,
            timeout=timeout,
        )
    except Exception:
        return fetch_ors_polyline_leg_by_leg(
            points,
            order_indices,
            routing_profile=routing_profile,
            api_key=api_key,
            timeout=timeout,
        )


def build_route_metrics_from_openrouteservice(
    points: np.ndarray,
    unique_order: list[int] | None = None,
    *,
    routing_profile: str,
    api_key: str,
    timeout: float = 60.0,
) -> RouteMetrics:
    ors_prof = _routing_profile_to_ors(routing_profile)
    locations = [[float(points[i][1]), float(points[i][0])] for i in range(len(points))]
    url = f"{ORS_API_BASE}/v2/matrix/{ors_prof}"
    body = {"locations": locations, "metrics": ["distance"], "units": "m"}
    headers = {"Authorization": f"Bearer {api_key}"}
    payload = _fetch_json_post(url, body, headers=headers, timeout=timeout)
    distances = payload.get("distances")
    if not isinstance(distances, list) or len(distances) != len(points):
        raise RuntimeError("matriz ORS invalida")

    matrix: list[list[int]] = []
    for i, row in enumerate(distances):
        if not isinstance(row, list) or len(row) != len(points):
            raise RuntimeError("matriz ORS com dimensoes invalidas")
        matrix_row: list[int] = []
        for j, value in enumerate(row):
            if i == j:
                matrix_row.append(0)
                continue
            if value is None:
                raise RuntimeError("ORS nao calculou rota entre algumas paradas")
            matrix_row.append(int(round(float(value))))
        matrix.append(matrix_row)

    closed_route_distance_m = 0.0
    path_points: list[list[float]] | None = None
    if unique_order and len(unique_order) >= 2:
        route_indices = unique_order + [unique_order[0]]
        path_points, closed_route_distance_m = fetch_ors_polyline_with_fallback(
            points,
            route_indices,
            routing_profile=routing_profile,
            api_key=api_key,
            timeout=timeout,
        )

    return RouteMetrics(
        distance_matrix=matrix,
        closed_route_distance_m=closed_route_distance_m,
        distance_label="Distancia estimada por ruas (OpenRouteService)",
        path_points=path_points,
        num_vehicles=1,
        vehicle_path_points=None,
    )


def build_route_metrics_from_roads(
    points: np.ndarray,
    unique_order: list[int] | None = None,
    *,
    profile: str,
    osrm_base_url: str,
    osrm_timeout: float = 60.0,
) -> RouteMetrics:
    coordinates = _build_osrm_coordinates(points)
    table_params = urlencode({"annotations": "distance"})
    api_profile = _osrm_api_profile(profile)
    table_url = f"{osrm_base_url.rstrip('/')}/table/v1/{api_profile}/{coordinates}?{table_params}"
    payload = _fetch_json(table_url, timeout=osrm_timeout)
    distances = payload.get("distances")

    if not isinstance(distances, list) or len(distances) != len(points):
        raise RuntimeError("matriz de distancias invalida retornada pelo servico de roteamento")

    matrix: list[list[int]] = []
    for i, row in enumerate(distances):
        if not isinstance(row, list) or len(row) != len(points):
            raise RuntimeError("matriz de distancias com dimensoes invalidas")
        matrix_row: list[int] = []
        for j, value in enumerate(row):
            if i == j:
                matrix_row.append(0)
                continue
            if value is None:
                raise RuntimeError("nao foi possivel calcular rota viaria entre todas as paradas")
            matrix_row.append(int(round(float(value))))
        matrix.append(matrix_row)

    closed_route_distance_m = 0.0
    path_points: list[list[float]] | None = None
    if unique_order and len(unique_order) >= 2:
        route_indices = unique_order + [unique_order[0]]
        path_points, closed_route_distance_m = fetch_osrm_polyline_with_fallback(
            points,
            route_indices,
            profile=profile,
            osrm_base_url=osrm_base_url,
            osrm_timeout=osrm_timeout,
        )

    return RouteMetrics(
        distance_matrix=matrix,
        closed_route_distance_m=closed_route_distance_m,
        distance_label="Distancia estimada por ruas",
        path_points=path_points,
        num_vehicles=1,
        vehicle_path_points=None,
    )


def _haversine_route_metrics(
    points: np.ndarray, unique_order: list[int] | None, *, label: str
) -> RouteMetrics:
    fallback_order = unique_order or list(range(len(points)))
    return RouteMetrics(
        distance_matrix=distance_matrix_latlon(points),
        closed_route_distance_m=tour_length_haversine_meters(points, fallback_order),
        distance_label=label,
        path_points=None,
        num_vehicles=1,
        vehicle_path_points=None,
    )


def build_route_metrics(
    points: np.ndarray,
    unique_order: list[int] | None = None,
    *,
    mode: str,
    profile: str,
    osrm_base_url: str,
    osrm_timeout: float = 60.0,
    routing_provider: str = "osrm",
    ors_api_key: str | None = None,
    routing_session: dict | None = None,
) -> RouteMetrics:
    if mode == "straight":
        return _haversine_route_metrics(
            points, unique_order, label="Distancia estimada em linha reta"
        )

    sess = routing_session
    if sess is not None:
        eng = sess.get("engine")
        if eng == "osrm" and sess.get("osrm_base"):
            return build_route_metrics_from_roads(
                points,
                unique_order,
                profile=profile,
                osrm_base_url=str(sess["osrm_base"]),
                osrm_timeout=osrm_timeout,
            )
        if eng == "ors" and sess.get("ors_key"):
            return build_route_metrics_from_openrouteservice(
                points,
                unique_order,
                routing_profile=profile,
                api_key=str(sess["ors_key"]),
                timeout=osrm_timeout,
            )
        if eng == "haversine":
            return _haversine_route_metrics(
                points,
                unique_order,
                label="Distancia estimada em linha reta (fallback)",
            )

    def remember_osrm(base: str, metrics: RouteMetrics) -> RouteMetrics:
        if sess is not None:
            sess["engine"] = "osrm"
            sess["osrm_base"] = base
        return metrics

    def remember_ors(metrics: RouteMetrics) -> RouteMetrics:
        if sess is not None and ors_api_key:
            sess["engine"] = "ors"
            sess["ors_key"] = ors_api_key
        return metrics

    def remember_fail() -> RouteMetrics:
        if sess is not None:
            sess["engine"] = "haversine"
        print(
            "Aviso: roteamento por ruas indisponivel. Esperado: OSRM local (Docker, ver docker-compose.yml). "
            "Alternativas: --routing-provider auto com OPENROUTESERVICE_API_KEY, ou --routing-provider cloud. "
            "Usando linha reta como fallback.",
            file=sys.stderr,
        )
        return _haversine_route_metrics(
            points,
            unique_order,
            label="Distancia estimada em linha reta (fallback)",
        )

    if routing_provider == "ors":
        if not ors_api_key:
            return remember_fail()
        try:
            return remember_ors(
                build_route_metrics_from_openrouteservice(
                    points,
                    unique_order,
                    routing_profile=profile,
                    api_key=ors_api_key,
                    timeout=osrm_timeout,
                )
            )
        except Exception as exc:
            print(f"Aviso: OpenRouteService falhou ({exc}).", file=sys.stderr)
            return remember_fail()

    if routing_provider == "osrm":
        try:
            return remember_osrm(
                osrm_base_url.rstrip("/"),
                build_route_metrics_from_roads(
                    points,
                    unique_order,
                    profile=profile,
                    osrm_base_url=osrm_base_url,
                    osrm_timeout=osrm_timeout,
                ),
            )
        except Exception as exc:
            print(f"Aviso: OSRM ({osrm_base_url}) falhou ({exc}).", file=sys.stderr)
            return remember_fail()

    def try_osrm_bases(include_public_mirrors: bool) -> tuple[RouteMetrics | None, str | None]:
        last_err: str | None = None
        for base in _osrm_base_url_candidates(
            osrm_base_url, profile, include_public_mirrors=include_public_mirrors
        ):
            try:
                m = build_route_metrics_from_roads(
                    points,
                    unique_order,
                    profile=profile,
                    osrm_base_url=base,
                    osrm_timeout=osrm_timeout,
                )
                return remember_osrm(base, m), None
            except Exception as exc:
                last_err = str(exc)
                continue
        return None, last_err

    if routing_provider == "cloud":
        metrics, last_err = try_osrm_bases(include_public_mirrors=True)
        if metrics is not None:
            return metrics
        if ors_api_key:
            try:
                return remember_ors(
                    build_route_metrics_from_openrouteservice(
                        points,
                        unique_order,
                        routing_profile=profile,
                        api_key=ors_api_key,
                        timeout=osrm_timeout,
                    )
                )
            except Exception as exc:
                last_err = str(exc)
                print(f"Aviso: OpenRouteService falhou ({exc}).", file=sys.stderr)
        if last_err:
            print(f"Aviso: ultimo erro de roteamento: {last_err}", file=sys.stderr)
        return remember_fail()

    # auto: so --osrm-base-url (tipicamente local), depois OpenRouteService se houver chave
    metrics, last_err = try_osrm_bases(include_public_mirrors=False)
    if metrics is not None:
        return metrics

    if ors_api_key:
        try:
            return remember_ors(
                build_route_metrics_from_openrouteservice(
                    points,
                    unique_order,
                    routing_profile=profile,
                    api_key=ors_api_key,
                    timeout=osrm_timeout,
                )
            )
        except Exception as exc:
            last_err = str(exc)
            print(f"Aviso: OpenRouteService falhou ({exc}).", file=sys.stderr)

    if last_err:
        print(f"Aviso: ultimo erro de roteamento: {last_err}", file=sys.stderr)
    return remember_fail()


def demands_from_row_records(rows: list[dict]) -> list[int] | None:
    """Lê coluna `demanda` ou `demand` (inteiros). Depósito (linha 0) força demanda 0."""
    if not rows:
        return None
    col = None
    for candidate in ("demanda", "demand"):
        for key in rows[0]:
            if str(key).lower() == candidate:
                col = key
                break
        if col is not None:
            break
    if col is None:
        return None
    out: list[int] = []
    for rec in rows:
        raw = rec.get(col, 0)
        try:
            if raw in ("", None):
                out.append(0)
            else:
                out.append(int(round(float(raw))))
        except (TypeError, ValueError):
            out.append(0)
    if len(out) != len(rows):
        return None
    out[0] = 0
    return out


def fetch_osrm_route_polyline(
    points: np.ndarray,
    order_indices: list[int],
    *,
    profile: str,
    osrm_base_url: str,
    osrm_timeout: float = 60.0,
) -> tuple[list[list[float]], float]:
    coords = _build_osrm_coordinates(points, order_indices)
    route_params = urlencode({"overview": "full", "geometries": "geojson"})
    api_profile = _osrm_api_profile(profile)
    route_url = f"{osrm_base_url.rstrip('/')}/route/v1/{api_profile}/{coords}?{route_params}"
    payload = _fetch_json(route_url, timeout=osrm_timeout)
    routes = payload.get("routes") or []
    if not routes:
        raise RuntimeError("OSRM nao retornou geometria da rota")
    best = routes[0]
    dist_m = float(best.get("distance") or 0.0)
    geometry = (best.get("geometry") or {}).get("coordinates") or []
    path = [[float(lat), float(lon)] for lon, lat in geometry]
    return path, dist_m


def fetch_osrm_route_polyline_leg_by_leg(
    points: np.ndarray,
    order_indices: list[int],
    *,
    profile: str,
    osrm_base_url: str,
    osrm_timeout: float = 60.0,
) -> tuple[list[list[float]], float]:
    """
    Junta vários trechos OSRM (par a par). Usado quando a API recusa muitos waypoints de uma vez.
    """
    merged: list[list[float]] = []
    total_m = 0.0
    for i in range(len(order_indices) - 1):
        a, b = order_indices[i], order_indices[i + 1]
        try:
            path, dm = fetch_osrm_route_polyline(
                points,
                [a, b],
                profile=profile,
                osrm_base_url=osrm_base_url,
                osrm_timeout=osrm_timeout,
            )
            total_m += dm
            if not merged:
                merged.extend(path)
            elif path:
                merged.extend(path[1:])
        except Exception:
            la, lo = float(points[a][0]), float(points[a][1])
            lb, ob = float(points[b][0]), float(points[b][1])
            total_m += haversine_meters(la, lo, lb, ob)
            if not merged:
                merged = [[la, lo], [lb, ob]]
            else:
                merged.append([lb, ob])
    return merged, total_m


def fetch_osrm_polyline_with_fallback(
    points: np.ndarray,
    order_indices: list[int],
    *,
    profile: str,
    osrm_base_url: str,
    osrm_timeout: float = 60.0,
) -> tuple[list[list[float]], float]:
    """Tenta rota completa; se falhar, trecho a trecho (ainda por ruas entre cada par)."""
    if len(order_indices) < 2:
        return [], 0.0
    try:
        return fetch_osrm_route_polyline(
            points,
            order_indices,
            profile=profile,
            osrm_base_url=osrm_base_url,
            osrm_timeout=osrm_timeout,
        )
    except Exception:
        return fetch_osrm_route_polyline_leg_by_leg(
            points,
            order_indices,
            profile=profile,
            osrm_base_url=osrm_base_url,
            osrm_timeout=osrm_timeout,
        )


def finalize_vrp_metrics(
    points: np.ndarray,
    vehicle_routes: list[list[int]],
    distance_matrix: list[list[int]],
    *,
    mode: str,
    profile: str,
    osrm_base_url: str,
    osrm_timeout: float = 60.0,
    routing_session: dict | None = None,
) -> RouteMetrics:
    total_matrix_m = 0.0
    for route in vehicle_routes:
        for a, b in zip(route[:-1], route[1:]):
            total_matrix_m += float(distance_matrix[a][b])

    n_veh = len(vehicle_routes)
    if mode == "straight":
        polylines = [[[float(points[i][0]), float(points[i][1])] for i in r] for r in vehicle_routes]
        return RouteMetrics(
            distance_matrix=distance_matrix,
            closed_route_distance_m=total_matrix_m,
            distance_label="Distancia total (linha reta entre paradas, todos os veiculos)",
            path_points=None,
            num_vehicles=n_veh,
            vehicle_path_points=polylines,
        )

    sess = routing_session or {}
    engine = sess.get("engine")
    polylines: list[list[list[float]]] = []
    total_roads = 0.0

    def append_polyline_for_route(route: list[int]) -> None:
        nonlocal total_roads
        if len(route) < 2:
            polylines.append([])
            return
        if engine == "ors" and sess.get("ors_key"):
            path, dm = fetch_ors_polyline_with_fallback(
                points,
                route,
                routing_profile=profile,
                api_key=str(sess["ors_key"]),
                timeout=osrm_timeout,
            )
        elif engine == "osrm" and sess.get("osrm_base"):
            path, dm = fetch_osrm_polyline_with_fallback(
                points,
                route,
                profile=profile,
                osrm_base_url=str(sess["osrm_base"]),
                osrm_timeout=osrm_timeout,
            )
        elif engine == "haversine":
            path = [[float(points[i][0]), float(points[i][1])] for i in route]
            dm = sum(
                float(distance_matrix[route[i]][route[i + 1]])
                for i in range(len(route) - 1)
            )
        else:
            path, dm = fetch_osrm_polyline_with_fallback(
                points,
                route,
                profile=profile,
                osrm_base_url=osrm_base_url,
                osrm_timeout=osrm_timeout,
            )
        polylines.append(path)
        total_roads += dm

    for route in vehicle_routes:
        append_polyline_for_route(route)

    if engine == "haversine":
        label = "Distancia total (fallback linha reta; mapa com segmentos retos, todos os veiculos)"
    elif engine == "ors":
        label = "Distancia estimada por ruas — OpenRouteService (todos os veiculos)"
    else:
        label = "Distancia estimada por ruas (todos os veiculos)"
    return RouteMetrics(
        distance_matrix=distance_matrix,
        closed_route_distance_m=total_roads,
        distance_label=label,
        path_points=None,
        num_vehicles=n_veh,
        vehicle_path_points=polylines,
    )


_HEADER_PT: dict[str, str] = {
    "sequencia_rota": "Seq. na rota",
    "ordem": "Ordem (cadastro)",
    "codigo": "Codigo",
    "nome": "Nome / descricao",
    "logradouro": "Logradouro",
    "numero": "Numero",
    "complemento": "Complemento",
    "bairro": "Bairro",
    "cidade": "Cidade",
    "uf": "UF",
    "cep": "CEP",
    "pais": "Pais",
    "endereco": "Endereco completo",
    "endereco_geocode": "Texto usado na geocodificacao",
    "veiculo": "Veiculo",
    "sequencia_no_veiculo": "Seq. no veiculo",
}


def _header_label(key: str) -> str:
    return _HEADER_PT.get(key, key.replace("_", " ").title())


def build_optimized_rows(row_records: list[dict], unique_order: list[int]) -> tuple[list[dict], list[str]]:
    ordered: list[dict] = []
    for step, idx in enumerate(unique_order, start=1):
        row = dict(row_records[idx])
        row["sequencia_rota"] = step
        ordered.append(row)
    columns = ["sequencia_rota"] + [col for col in ordered[0] if col != "sequencia_rota"]
    return ordered, columns


def build_export_rows(
    row_records: list[dict],
    unique_order: list[int] | None,
    vehicle_routes: list[list[int]] | None,
) -> tuple[list[dict], list[str], list[int]]:
    """
    Monta linhas de exportacao e indices de no (para texto de geocode no HTML).
    """
    if vehicle_routes is not None:
        ordered: list[dict] = []
        node_indices: list[int] = []
        seq_global = 1
        for vid, route in enumerate(vehicle_routes):
            step_v = 1
            for k in range(1, len(route) - 1):
                idx = route[k]
                row = dict(row_records[idx])
                row["sequencia_rota"] = seq_global
                row["veiculo"] = vid + 1
                row["sequencia_no_veiculo"] = step_v
                ordered.append(row)
                node_indices.append(idx)
                seq_global += 1
                step_v += 1
        if not ordered:
            raise RuntimeError("VRP sem visitas a clientes (verifique numero de veiculos).")
        extra = [k for k in ordered[0] if k not in ("sequencia_rota", "veiculo", "sequencia_no_veiculo")]
        columns = ["sequencia_rota", "veiculo", "sequencia_no_veiculo"] + extra
        return ordered, columns, node_indices

    assert unique_order is not None
    o, c = build_optimized_rows(row_records, unique_order)
    return o, c, list(unique_order)


def write_optimized_csv(
    row_records: list[dict],
    path: Path,
    *,
    unique_order: list[int] | None = None,
    vehicle_routes: list[list[int]] | None = None,
) -> None:
    ordered, columns, _ = build_export_rows(row_records, unique_order, vehicle_routes)
    df = pd.DataFrame([{col: row.get(col, "") for col in columns} for row in ordered])
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, encoding="utf-8-sig")
    print("CSV (rota otimizada):", path.resolve())


def write_professional_xlsx(
    row_records: list[dict],
    path: Path,
    *,
    unique_order: list[int] | None = None,
    vehicle_routes: list[list[int]] | None = None,
    distancia_km: float,
    distancia_label: str,
    num_vehicles: int = 1,
) -> None:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    ordered, columns, _ = build_export_rows(row_records, unique_order, vehicle_routes)
    wb = Workbook()
    ws = wb.active
    ws.title = "Rota otimizada"

    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(columns))
    title_text = "VRP - ordem de visitas" if num_vehicles > 1 else "Rota otimizada - ordem de visitas"
    title = ws.cell(1, 1, title_text)
    title.font = Font(size=16, bold=True, color="1E3A5F")
    title.alignment = Alignment(horizontal="center", vertical="center")

    veh_part = f"  |  Veiculos: {num_vehicles}" if num_vehicles > 1 else ""
    subtitle_text = f"{distancia_label}: {distancia_km:.2f} km  |  Paradas: {len(ordered)}{veh_part}"
    ws.cell(2, 1, subtitle_text)
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(columns))
    subtitle = ws.cell(2, 1)
    subtitle.font = Font(size=11, color="475569")
    subtitle.alignment = Alignment(horizontal="center", vertical="center")

    header_row = 4
    fill_header = PatternFill("solid", fgColor="1D4ED8")
    font_header = Font(bold=True, color="FFFFFF", size=11)
    thin = Side(style="thin", color="CBD5E1")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    zebra = PatternFill("solid", fgColor="F1F5F9")

    for col_index, key in enumerate(columns, 1):
        cell = ws.cell(header_row, col_index, _header_label(key))
        cell.fill = fill_header
        cell.font = font_header
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border

    for row_index, row in enumerate(ordered, header_row + 1):
        for col_index, key in enumerate(columns, 1):
            value = row.get(key, "")
            cell = ws.cell(row_index, col_index, value)
            cell.border = border
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            if (row_index - header_row) % 2 == 0:
                cell.fill = zebra

    for col_index, key in enumerate(columns, 1):
        samples = [len(str(_header_label(key)))] + [len(str(row.get(key, ""))) for row in ordered]
        width = min(48, max(10, max(samples) + 2))
        ws.column_dimensions[get_column_letter(col_index)].width = width

    ws.freeze_panes = ws.cell(header_row + 1, 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    print("Excel formatado:", path.resolve())


def write_professional_html(
    row_records: list[dict],
    path: Path,
    *,
    unique_order: list[int] | None = None,
    vehicle_routes: list[list[int]] | None = None,
    distancia_km: float,
    distancia_label: str,
    queries: list[str],
    num_vehicles: int = 1,
) -> None:
    from datetime import datetime

    ordered, columns, node_ix = build_export_rows(row_records, unique_order, vehicle_routes)
    display_columns = columns + ["endereco_geocode"]
    now = datetime.now().strftime("%d/%m/%Y %H:%M")

    rows_html: list[str] = []
    for index, row in enumerate(ordered):
        ni = node_ix[index] if index < len(node_ix) else index
        query = queries[ni] if ni < len(queries) else ""
        cells = [f"<td>{html.escape(str(row.get(key, '')))}</td>" for key in columns]
        cells.append(f"<td class='mono'>{html.escape(query)}</td>")
        css_class = "even" if index % 2 else "odd"
        rows_html.append(f"<tr class='{css_class}'>" + "".join(cells) + "</tr>")

    headers = "".join(f"<th>{html.escape(_header_label(key))}</th>" for key in display_columns)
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
      <h1>{"VRP - rotas" if num_vehicles > 1 else "Rota otimizada"}</h1>
      <p>{"Varios veiculos (OR-Tools)" if num_vehicles > 1 else "TSP (OR-Tools)"} — {len(ordered)} paradas</p>
    </header>
    <div class="meta">
      {html.escape(distancia_label)}: <strong>{distancia_km:.2f} km</strong><br>
      Gerado em: {html.escape(now)}
    </div>
    <div class="table-scroll">
      <table>
        <thead><tr>{headers}</tr></thead>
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
    print("Relatorio HTML:", path.resolve())


def dispatch_export(
    path: Path,
    row_records: list[dict],
    metrics: RouteMetrics,
    queries: list[str],
    *,
    unique_order: list[int] | None = None,
    vehicle_routes: list[list[int]] | None = None,
) -> None:
    suffix = path.suffix.lower()
    distancia_km = metrics.closed_route_distance_m / 1000.0
    num_v = metrics.num_vehicles

    if suffix == ".csv":
        write_optimized_csv(
            row_records,
            path,
            unique_order=unique_order,
            vehicle_routes=vehicle_routes,
        )
    elif suffix == ".xlsx":
        write_professional_xlsx(
            row_records,
            path,
            unique_order=unique_order,
            vehicle_routes=vehicle_routes,
            distancia_km=distancia_km,
            distancia_label=metrics.distance_label,
            num_vehicles=num_v,
        )
    elif suffix in (".html", ".htm"):
        write_professional_html(
            row_records,
            path,
            unique_order=unique_order,
            vehicle_routes=vehicle_routes,
            distancia_km=distancia_km,
            distancia_label=metrics.distance_label,
            queries=queries,
            num_vehicles=num_v,
        )
    else:
        raise SystemExit(
            f"Extensao nao suportada em --export: {path.suffix!r}. Use .csv, .xlsx ou .html"
        )


def _visit_badge_icon(step: int, bg_color: str = "#1d4ed8") -> "folium.DivIcon":
    import folium

    return folium.DivIcon(
        html=(
            f'<div style="background-color:{bg_color};color:#fff;border-radius:50%;'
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
    labels: list[str],
    out_html: Path,
    *,
    tsp_route: list[int] | None = None,
    detail_lines: list[str] | None = None,
    path_points: list[list[float]] | None = None,
    visit_rank: list[int] | None = None,
    vehicle_path_points: list[list[list[float]]] | None = None,
    vehicle_id_per_stop: list[int] | None = None,
    line_colors: tuple[str, ...] = VEHICLE_LINE_COLORS,
) -> None:
    import folium

    center = points.mean(axis=0)
    map_obj = folium.Map(
        location=[center[0], center[1]],
        zoom_start=12,
        tiles="https://{s}.basemaps.cartocdn.com/rastertiles/voyager/{z}/{x}/{y}{r}.png",
        attr=(
            '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> '
            '&copy; <a href="https://carto.com/attributions">CARTO</a>'
        ),
        subdomains="abcd",
        max_zoom=20,
    )

    if vehicle_path_points:
        for vid, poly in enumerate(vehicle_path_points):
            if poly and len(poly) >= 2:
                color = line_colors[vid % len(line_colors)]
                folium.PolyLine(poly, color=color, weight=4, opacity=0.88).add_to(map_obj)
    else:
        polyline_points = path_points
        if polyline_points is None and tsp_route is not None:
            polyline_points = [
                [points[i][0], points[i][1]] for i in tsp_route if i < len(points)
            ]
        if polyline_points and len(polyline_points) >= 2:
            folium.PolyLine(polyline_points, color="#1d4ed8", weight=4, opacity=0.8).add_to(map_obj)

    for index in range(len(points)):
        step = visit_rank[index] if visit_rank and index < len(visit_rank) and visit_rank[index] > 0 else None
        vid = (
            vehicle_id_per_stop[index]
            if vehicle_id_per_stop and index < len(vehicle_id_per_stop)
            else 0
        )
        if index == 0:
            badge_color = "#64748b"
        elif vid > 0:
            badge_color = line_colors[(vid - 1) % len(line_colors)]
        else:
            badge_color = "#1d4ed8"

        popup_html = labels[index] if index < len(labels) else str(index)
        if index == 0:
            popup_html = f"<b>Deposito</b><br>{html.escape(labels[index]) if index < len(labels) else ''}"
        elif detail_lines and index < len(detail_lines):
            head = html.escape(labels[index])
            address = html.escape(detail_lines[index])
            if step is not None:
                vtxt = f" (veiculo {vid})" if vid else ""
                popup_html = f"<b>Visita {step}{vtxt}</b><br>{head}<br><small>{address}</small>"
            else:
                popup_html = f"<b>{head}</b><br><small>{address}</small>"
        elif step is not None:
            vtxt = f" (V{vid})" if vid else ""
            popup_html = f"<b>Visita {step}{vtxt}</b><br>{html.escape(labels[index])}"

        tooltip = labels[index] if index < len(labels) else str(index)
        if index == 0:
            tooltip = "Deposito"
        elif step is not None:
            if vehicle_id_per_stop and vid > 0:
                tooltip = f"{step}\u00ba - V{vid} - {tooltip}"
            else:
                tooltip = f"{step}\u00ba - {tooltip}"

        marker_kwargs: dict[str, object] = {
            "location": [points[index][0], points[index][1]],
            "popup": folium.Popup(popup_html, max_width=280),
            "tooltip": tooltip,
        }
        if step is not None:
            marker_kwargs["icon"] = _visit_badge_icon(step, badge_color)
        folium.Marker(**marker_kwargs).add_to(map_obj)

    map_obj.save(str(out_html))
    print("Mapa salvo em:", out_html.resolve())


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Planilha (CSV/Excel) -> geocode -> TSP ou VRP -> mapa / export opcional",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Formatos: coluna 'endereco' OU colunas logradouro+cidade+uf. "
            "Opcionais: nome, codigo, rotulo, demanda (CVRP), numero, bairro, cep, pais. "
            "Use --vehicles 2 ou mais para VRP (varios veiculos saindo do deposito indice 0)."
        ),
    )
    parser.add_argument("planilha", type=Path, help="Arquivo .csv, .xlsx ou .xls")
    parser.add_argument("--map", type=Path, default=None, help="Salvar mapa Folium em HTML")
    parser.add_argument("--sheet", default=0, help="Aba do Excel (nome ou indice; padrao: primeira aba)")
    parser.add_argument(
        "--export-ordenado",
        type=Path,
        default=None,
        metavar="ARQUIVO.csv",
        help="Retrocompatibilidade: igual a --export com ficheiro .csv",
    )
    parser.add_argument(
        "--export",
        action="append",
        dest="exports",
        type=Path,
        default=None,
        metavar="FICHEIRO",
        help="Grava rota otimizada: .csv, .xlsx ou .html. Pode repetir.",
    )
    parser.add_argument(
        "--vehicles",
        type=int,
        default=1,
        help="Numero de veiculos (VRP). Padrao 1 = um veiculo (TSP).",
    )
    parser.add_argument(
        "--vehicle-capacity",
        type=int,
        default=None,
        help="Capacidade por veiculo (CVRP). Obrigatorio se a coluna demanda existir e soma > 0.",
    )
    parser.add_argument(
        "--routing-mode",
        choices=("real", "straight"),
        default="real",
        help="real: distancias por ruas (OSRM em --osrm-base-url, padrao local Docker). straight: Haversine.",
    )
    parser.add_argument(
        "--routing-profile",
        choices=("driving", "cycling", "walking"),
        default="driving",
        help="Perfil de deslocamento para rota real por ruas.",
    )
    parser.add_argument(
        "--osrm-base-url",
        default=DEFAULT_OSRM_BASE_URL,
        help="URL base da API OSRM (padrao http://127.0.0.1:5000 — ver docker-compose.yml).",
    )
    parser.add_argument(
        "--osrm-timeout",
        type=float,
        default=60.0,
        metavar="SEG",
        help="Timeout em segundos por requisicao ao OSRM (table/route). Aumente se a rede for lenta.",
    )
    parser.add_argument(
        "--routing-provider",
        choices=("osrm", "auto", "cloud", "ors"),
        default="osrm",
        help=(
            "osrm: so --osrm-base-url (arquitetura local Docker). "
            "auto: mesmo URL, depois OpenRouteService se OPENROUTESERVICE_API_KEY. "
            "cloud: URL + espelhos publicos OSRM + ORS opcional (sem Docker). "
            "ors: so OpenRouteService."
        ),
    )
    parser.add_argument(
        "--ors-api-key",
        default=None,
        help="Chave OpenRouteService (gratuita com cadastro em openrouteservice.org). "
        "Ou defina OPENROUTESERVICE_API_KEY.",
    )
    args = parser.parse_args()

    if args.vehicles < 1:
        raise SystemExit("--vehicles deve ser >= 1")

    ors_key_raw = args.ors_api_key or os.environ.get("OPENROUTESERVICE_API_KEY")
    ors_key = ors_key_raw.strip() if ors_key_raw else None
    if args.routing_mode == "real" and args.routing_provider == "ors" and not ors_key:
        raise SystemExit(
            "--routing-provider ors exige --ors-api-key ou a variavel OPENROUTESERVICE_API_KEY"
        )

    routing_session: dict = {}

    stops, row_records = load_stops_table(args.planilha, sheet=args.sheet)
    points, labels, queries, rows_ok = geocode_stops(stops, row_records)
    n = len(points)
    if args.vehicles > n:
        raise SystemExit(f"--vehicles ({args.vehicles}) nao pode exceder o numero de paradas ({n}).")

    demands = demands_from_row_records(rows_ok)
    demand_sum = sum(demands) if demands is not None else 0
    capacities: list[int] | None = None
    if demand_sum > 0:
        if args.vehicle_capacity is None:
            raise SystemExit(
                "Planilha com demanda > 0: informe --vehicle-capacity (capacidade por veiculo)."
            )
        capacities = [int(args.vehicle_capacity)] * args.vehicles
        if demand_sum > sum(capacities):
            raise SystemExit(
                f"Soma das demandas ({demand_sum}) excede capacidade total ({sum(capacities)})."
            )

    initial_metrics = build_route_metrics(
        points,
        unique_order=None,
        mode=args.routing_mode,
        profile=args.routing_profile,
        osrm_base_url=args.osrm_base_url,
        osrm_timeout=args.osrm_timeout,
        routing_provider=args.routing_provider,
        ors_api_key=ors_key,
        routing_session=routing_session,
    )
    dm = initial_metrics.distance_matrix

    vehicle_routes: list[list[int]] | None = None
    unique_order: list[int] | None = None

    if args.vehicles == 1:
        route = solve_tsp(dm, depot=0)
        unique_order = []
        seen: set[int] = set()
        for idx in route:
            if idx not in seen and idx < n:
                unique_order.append(idx)
                seen.add(idx)
        final_metrics = build_route_metrics(
            points,
            unique_order,
            mode=args.routing_mode,
            profile=args.routing_profile,
            osrm_base_url=args.osrm_base_url,
            osrm_timeout=args.osrm_timeout,
            routing_provider=args.routing_provider,
            ors_api_key=ors_key,
            routing_session=routing_session,
        )
        print("Ordem de visita (indices):", route)
        print("Rota otimizada (sequencia de visitas):")
        for step, idx in enumerate(unique_order, start=1):
            print(f"  {step}. {labels[idx]}")
    else:
        vehicle_routes, obj = solve_vrp(
            dm,
            num_vehicles=args.vehicles,
            depot=0,
            demands=demands if demand_sum > 0 else None,
            vehicle_capacities=capacities,
        )
        final_metrics = finalize_vrp_metrics(
            points,
            vehicle_routes,
            dm,
            mode=args.routing_mode,
            profile=args.routing_profile,
            osrm_base_url=args.osrm_base_url,
            osrm_timeout=args.osrm_timeout,
            routing_session=routing_session,
        )
        print(f"VRP com {args.vehicles} veiculos (custo matriz ~ {obj} m). Rotas:")
        for vid, vr in enumerate(vehicle_routes):
            middle = vr[1:-1] if len(vr) > 2 else []
            if not middle:
                print(f"  Veiculo {vid + 1}: (sem clientes — so deposito)")
                continue
            names = " -> ".join(labels[i] for i in middle)
            print(f"  Veiculo {vid + 1}: {names}")

    print(f"{final_metrics.distance_label}: {final_metrics.closed_route_distance_m / 1000.0:.2f} km")

    if args.map is not None:
        visit_rank = [0] * n
        vehicle_id_per_stop = [0] * n
        if vehicle_routes is None:
            assert unique_order is not None
            for step, idx in enumerate(unique_order, start=1):
                visit_rank[idx] = step
            closed_route = unique_order + [unique_order[0]]
            build_folium_map(
                points,
                labels,
                args.map,
                tsp_route=closed_route,
                detail_lines=queries,
                path_points=final_metrics.path_points,
                visit_rank=visit_rank,
            )
        else:
            step_g = 1
            for vid, route_v in enumerate(vehicle_routes):
                for k in range(1, len(route_v) - 1):
                    idx = route_v[k]
                    visit_rank[idx] = step_g
                    vehicle_id_per_stop[idx] = vid + 1
                    step_g += 1
            build_folium_map(
                points,
                labels,
                args.map,
                detail_lines=queries,
                visit_rank=visit_rank,
                vehicle_path_points=final_metrics.vehicle_path_points,
                vehicle_id_per_stop=vehicle_id_per_stop,
            )

    export_paths: list[Path] = []
    if args.exports:
        export_paths.extend(args.exports)
    if args.export_ordenado is not None:
        export_paths.append(args.export_ordenado)
    for destination in export_paths:
        dispatch_export(
            destination,
            rows_ok,
            final_metrics,
            queries,
            unique_order=unique_order,
            vehicle_routes=vehicle_routes,
        )


if __name__ == "__main__":
    main()
