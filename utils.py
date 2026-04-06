"""Funções compartilhadas: distâncias e matriz a partir de coordenadas."""

from __future__ import annotations

import numpy as np


def euclidean(a: np.ndarray, b: np.ndarray) -> float:
    return float(np.linalg.norm(np.asarray(a) - np.asarray(b)))


def distance_matrix_from_points(points: np.ndarray, scale: float = 1000.0) -> list[list[int]]:
    """Matriz de custos inteiros a partir de coordenadas planas (ex.: demo x,y)."""
    n = len(points)
    mat = [[0] * n for _ in range(n)]
    for i in range(n):
        for j in range(n):
            if i != j:
                mat[i][j] = int(round(euclidean(points[i], points[j]) * scale))
    return mat


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Distância em metros entre dois pontos (graus)."""
    r = 6371000.0
    p1 = np.radians(lat1)
    p2 = np.radians(lat2)
    dphi = np.radians(lat2 - lat1)
    dl = np.radians(lon2 - lon1)
    a = np.sin(dphi / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return float(2 * r * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0))))


def distance_matrix_latlon(points_lat_lon: np.ndarray) -> list[list[int]]:
    """Matriz em metros (inteiro) para OR-Tools; cada linha é [lat, lon] em graus."""
    n = len(points_lat_lon)
    mat = [[0] * n for _ in range(n)]
    for i in range(n):
        for j in range(n):
            if i != j:
                lat_i, lon_i = points_lat_lon[i]
                lat_j, lon_j = points_lat_lon[j]
                mat[i][j] = int(round(haversine_meters(lat_i, lon_i, lat_j, lon_j)))
    return mat


def tour_length_haversine_meters(points_lat_lon: np.ndarray, visit_order: list[int]) -> float:
    """Comprimento do ciclo (volta ao primeiro) em metros; visit_order sem repetir o índice inicial no fim."""
    if len(visit_order) < 2:
        return 0.0
    total = 0.0
    for k in range(len(visit_order) - 1):
        i, j = visit_order[k], visit_order[k + 1]
        la, lo = points_lat_lon[i]
        lb, ob = points_lat_lon[j]
        total += haversine_meters(float(la), float(lo), float(lb), float(ob))
    la, lo = points_lat_lon[visit_order[-1]]
    lb, ob = points_lat_lon[visit_order[0]]
    total += haversine_meters(float(la), float(lo), float(lb), float(ob))
    return total


def route_length(points: np.ndarray, order: list[int], closed: bool = True) -> float:
    """Comprimento da rota dada uma permutação de índices (sem repetir o primeiro no meio)."""
    if len(order) < 2:
        return 0.0
    total = 0.0
    for k in range(len(order) - 1):
        total += euclidean(points[order[k]], points[order[k + 1]])
    if closed and order[0] != order[-1]:
        total += euclidean(points[order[-1]], points[order[0]])
    return total
