"""KML export helpers."""

from __future__ import annotations

import numpy as np
import pandas as pd


def _safe_float(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number):
        return None
    return number


def write_track_kml(df: pd.DataFrame, output_path: str, alt_source: str = "geo_msl") -> None:
    """Write a track KML with per-point ExtendedData."""
    try:
        import simplekml
    except ImportError as exc:
        raise RuntimeError("simplekml is required for --kml output") from exc

    alt_col = "geo_msl_ft" if alt_source == "geo_msl" else "press_msl_ft"

    kml = simplekml.Kml()
    track = kml.newlinestring(name="Track")
    track.altitudemode = simplekml.AltitudeMode.absolute
    track_coords: list[tuple[float, float, float]] = []

    for _, row in df.iterrows():
        lat = _safe_float(row.get("Latitude"))
        lon = _safe_float(row.get("Longitude"))
        if lat is None or lon is None:
            continue

        alt = _safe_float(row.get(alt_col))
        alt_for_geom = alt if alt is not None else 0.0
        track_coords.append((lon, lat, alt_for_geom))

        point = kml.newpoint(coords=[(lon, lat, alt_for_geom)])
        point.altitudemode = simplekml.AltitudeMode.absolute
        point.style.iconstyle.scale = 0.5

        extended = point.extendeddata
        extended.newdata("Time", str(row.get("Time", "")))
        extended.newdata("Lat", f"{lat:.8f}")
        extended.newdata("Lon", f"{lon:.8f}")
        extended.newdata("geo_msl_ft", str(row.get("geo_msl_ft", "")))
        extended.newdata("press_msl_ft", str(row.get("press_msl_ft", "")))
        extended.newdata("terrain_elev_ft_mean", str(row.get("terrain_elev_ft_mean", "")))
        extended.newdata("geo_agl_ft", str(row.get("geo_agl_ft", "")))
        extended.newdata("press_agl_ft", str(row.get("press_agl_ft", "")))

    track.coords = track_coords
    kml.save(output_path)
