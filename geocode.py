"""
Passo 3 — Endereços reais → coordenadas (Nominatim / OpenStreetMap).
Respeite a política de uso: user_agent único e cache/rate limit em produção.
"""

from __future__ import annotations

from geopy.geocoders import Nominatim


def geocode_address(address: str, user_agent: str = "tsp_routes_curriculum/1.0") -> tuple[float, float]:
    geolocator = Nominatim(user_agent=user_agent)
    location = geolocator.geocode(address, timeout=15)
    if location is None:
        raise ValueError(f"Endereço não encontrado: {address}")
    return float(location.latitude), float(location.longitude)


def main() -> None:
    lat, lon = geocode_address("Rio de Janeiro, Brasil")
    print("Rio de Janeiro:", lat, lon)


if __name__ == "__main__":
    main()
