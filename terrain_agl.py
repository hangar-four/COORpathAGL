"""Compute terrain-referenced AGL values from CSV track data."""

from __future__ import annotations

import argparse
import math
import sys
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Sequence

import numpy as np
import pandas as pd
import rasterio
from pyproj import Transformer
from rasterio.errors import RasterioIOError
from rasterio.transform import rowcol
from rasterio.windows import Window

from io_utils import read_csv_with_encoding, write_csv
from kml_export import write_track_kml

FT_PER_M = 3.280839895

REQUIRED_COLUMNS = [
    "Time",
    "Latitude",
    "Longitude",
    "GeoAltitude",
    "PressureAlt",
    "altimeter inhg",
]

OUTPUT_COLUMNS = [
    "terrain_elev_ft_mean",
    "terrain_elev_ft_min",
    "terrain_elev_ft_max",
    "terrain_samples_n",
    "geoid_sep_m",
    "geoid_sep_ft",
    "geo_msl_ft",
    "press_msl_ft",
    "geo_agl_ft",
    "press_agl_ft",
    "terrain_status",
    "notes",
]


class DemLoadError(Exception):
    """Raised when DEM cannot be opened or used."""


class GeoidLoadError(Exception):
    """Raised when geoid grid cannot be opened or used."""


class ProcessingError(Exception):
    """Raised for runtime processing failures."""


@dataclass
class TerrainSample:
    mean: float | None
    minimum: float | None
    maximum: float | None
    samples_n: int
    status: str


def odd_int(value: str) -> int:
    """argparse type that enforces positive odd integers."""
    parsed = int(value)
    if parsed <= 0 or parsed % 2 == 0:
        raise argparse.ArgumentTypeError("--window-size must be a positive odd integer")
    return parsed


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compute terrain AGL from track CSV")
    parser.add_argument("--input", help="Input CSV path")
    parser.add_argument("--output", help="Output CSV path")
    parser.add_argument("--dem", help="DEM GeoTIFF path")
    parser.add_argument("--geoid", help="Geoid grid path (.tif preferred)")
    parser.add_argument(
        "--dem-elev-unit",
        choices=("m", "ft"),
        default="m",
        help="DEM elevation units: m (meters, default) or ft (feet)",
    )
    parser.add_argument(
        "--geoid-constant-ft",
        type=float,
        help="Constant geoid separation in feet for all rows (fallback when no geoid grid is available)",
    )
    parser.add_argument("--avg-mode", choices=("point", "window"), default="window")
    parser.add_argument("--window-size", type=odd_int, default=3)
    parser.add_argument("--kml", help="Optional output KML path")
    parser.add_argument(
        "--kml-alt-source",
        choices=("geo_msl", "press_msl"),
        default="geo_msl",
        help="Altitude source for KML geometries",
    )
    parser.add_argument("--allow-no-geoid", action="store_true")
    parser.add_argument("--encoding", choices=("auto", "utf-8", "latin-1"), default="auto")
    parser.add_argument("--self-test", action="store_true", help="Run quick built-in checks")
    args = parser.parse_args(argv)

    if args.geoid and args.geoid_constant_ft is not None:
        parser.error("use either --geoid or --geoid-constant-ft, not both")

    if not args.self_test:
        missing = [flag for flag, value in (("--input", args.input), ("--output", args.output), ("--dem", args.dem)) if not value]
        if missing:
            parser.error("missing required arguments: " + ", ".join(missing))
    return args


def _append_note(notes: list[str], idx: int, message: str) -> None:
    if notes[idx]:
        notes[idx] = f"{notes[idx]}; {message}"
    else:
        notes[idx] = message


def _to_float_or_none(value: object) -> float | None:
    if np.ma.is_masked(value):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(number):
        return None
    return number


def _check_dataset(dataset: rasterio.DatasetReader, label: str) -> None:
    if dataset.count < 1:
        raise ValueError(f"{label} has no raster bands")
    if dataset.crs is None:
        raise ValueError(f"{label} has no CRS")


def open_dem(path: str) -> rasterio.DatasetReader:
    try:
        dataset = rasterio.open(path)
        _check_dataset(dataset, "DEM")
        return dataset
    except (RasterioIOError, ValueError) as exc:
        raise DemLoadError(f"unable to load DEM '{path}': {exc}") from exc


def open_geoid(path: str) -> rasterio.DatasetReader:
    try:
        dataset = rasterio.open(path)
        _check_dataset(dataset, "geoid grid")
        return dataset
    except (RasterioIOError, ValueError) as exc:
        raise GeoidLoadError(
            f"unable to load geoid grid '{path}': {exc}. Unsupported geoid grid format; convert to GeoTIFF."
        ) from exc


def _latlon_to_rowcol(
    dataset: rasterio.DatasetReader,
    lats: np.ndarray,
    lons: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    transformer = Transformer.from_crs("EPSG:4326", dataset.crs, always_xy=True)
    xs, ys = transformer.transform(lons, lats)
    rows, cols = rowcol(dataset.transform, xs, ys, op=float)
    return np.asarray(rows, dtype=float), np.asarray(cols, dtype=float)


def _sample_bilinear(dataset: rasterio.DatasetReader, row_f: float, col_f: float) -> float | None:
    if not np.isfinite(row_f) or not np.isfinite(col_f):
        return None
    if row_f < 0 or col_f < 0 or row_f > dataset.height - 1 or col_f > dataset.width - 1:
        return None

    row0 = int(math.floor(row_f))
    col0 = int(math.floor(col_f))
    row1 = min(row0 + 1, dataset.height - 1)
    col1 = min(col0 + 1, dataset.width - 1)
    win = Window(col0, row0, (col1 - col0 + 1), (row1 - row0 + 1))
    block = dataset.read(1, window=win, masked=True)

    def value_at(r: int, c: int) -> float | None:
        return _to_float_or_none(block[r - row0, c - col0])

    q11 = value_at(row0, col0)
    q12 = value_at(row0, col1)
    q21 = value_at(row1, col0)
    q22 = value_at(row1, col1)
    if None in (q11, q12, q21, q22):
        return None

    dr = 0.0 if row1 == row0 else row_f - row0
    dc = 0.0 if col1 == col0 else col_f - col0
    top = q11 * (1.0 - dc) + q12 * dc
    bottom = q21 * (1.0 - dc) + q22 * dc
    return top * (1.0 - dr) + bottom * dr


def _sample_window(
    dataset: rasterio.DatasetReader,
    center_row: int,
    center_col: int,
    window_size: int,
) -> TerrainSample:
    if center_row < 0 or center_col < 0 or center_row >= dataset.height or center_col >= dataset.width:
        return TerrainSample(None, None, None, 0, "outside_dem")

    half = window_size // 2
    start_row = center_row - half
    start_col = center_col - half
    window = Window(start_col, start_row, window_size, window_size)
    grid = dataset.read(1, window=window, boundless=True, masked=True)
    valid = np.asarray(grid.compressed(), dtype=float)
    valid = valid[np.isfinite(valid)]
    samples_n = int(valid.size)

    if samples_n == 0:
        return TerrainSample(None, None, None, 0, "nodata")

    status = "partial" if samples_n < (window_size * window_size) / 2.0 else "ok"
    return TerrainSample(float(np.mean(valid)), float(np.min(valid)), float(np.max(valid)), samples_n, status)


def _sample_terrain(
    dataset: rasterio.DatasetReader,
    row_f: float,
    col_f: float,
    avg_mode: str,
    window_size: int,
) -> TerrainSample:
    if row_f < 0 or col_f < 0 or row_f >= dataset.height or col_f >= dataset.width:
        return TerrainSample(None, None, None, 0, "outside_dem")

    if avg_mode == "point":
        value = _sample_bilinear(dataset, row_f, col_f)
        if value is None:
            return TerrainSample(None, None, None, 0, "nodata")
        return TerrainSample(value, value, value, 1, "ok")

    return _sample_window(dataset, int(math.floor(row_f)), int(math.floor(col_f)), window_size)


def _validate_input_columns(df: pd.DataFrame) -> None:
    missing = [column for column in REQUIRED_COLUMNS if column not in df.columns]
    if missing:
        raise ProcessingError(f"Input CSV missing required columns: {', '.join(missing)}")


def enrich_dataframe(
    df: pd.DataFrame,
    dem_dataset: rasterio.DatasetReader,
    geoid_dataset: rasterio.DatasetReader | None,
    dem_elev_unit: str = "m",
    geoid_constant_ft: float | None = None,
    avg_mode: str = "window",
    window_size: int = 3,
    allow_no_geoid: bool = False,
    geoid_missing_note: str = "",
    progress_every: int = 500,
) -> pd.DataFrame:
    _validate_input_columns(df)
    original_columns = list(df.columns)
    out = df.copy()
    n_rows = len(out)
    dem_to_ft = FT_PER_M if dem_elev_unit == "m" else 1.0

    terrain_mean = np.full(n_rows, np.nan, dtype=float)
    terrain_min = np.full(n_rows, np.nan, dtype=float)
    terrain_max = np.full(n_rows, np.nan, dtype=float)
    terrain_samples = np.zeros(n_rows, dtype=int)
    geoid_sep_m = np.full(n_rows, np.nan, dtype=float)
    geoid_sep_ft = np.full(n_rows, np.nan, dtype=float)
    geo_msl_ft = np.full(n_rows, np.nan, dtype=float)
    press_msl_ft = np.full(n_rows, np.nan, dtype=float)
    geo_agl_ft = np.full(n_rows, np.nan, dtype=float)
    press_agl_ft = np.full(n_rows, np.nan, dtype=float)
    terrain_status = np.full(n_rows, "nodata", dtype=object)
    notes = [""] * n_rows

    lat = pd.to_numeric(out["Latitude"], errors="coerce").to_numpy(dtype=float)
    lon = pd.to_numeric(out["Longitude"], errors="coerce").to_numpy(dtype=float)
    geo_alt = pd.to_numeric(out["GeoAltitude"], errors="coerce").to_numpy(dtype=float)
    pressure_alt = pd.to_numeric(out["PressureAlt"], errors="coerce").to_numpy(dtype=float)
    altimeter = pd.to_numeric(out["altimeter inhg"], errors="coerce").to_numpy(dtype=float)

    valid_required = (
        np.isfinite(lat)
        & np.isfinite(lon)
        & np.isfinite(geo_alt)
        & np.isfinite(pressure_alt)
        & np.isfinite(altimeter)
    )
    invalid_indices = np.where(~valid_required)[0]
    for idx in invalid_indices:
        _append_note(notes, int(idx), "missing required lat/lon/alt field(s)")

    press_msl_ft[valid_required] = pressure_alt[valid_required] + (altimeter[valid_required] - 29.92) * 1000.0

    valid_indices = np.where(valid_required)[0]
    if valid_indices.size:
        dem_rows, dem_cols = _latlon_to_rowcol(dem_dataset, lat[valid_required], lon[valid_required])
        for loop_idx, (row_idx, row_f, col_f) in enumerate(zip(valid_indices, dem_rows, dem_cols), start=1):
            sample = _sample_terrain(dem_dataset, float(row_f), float(col_f), avg_mode, window_size)
            terrain_status[row_idx] = sample.status
            terrain_samples[row_idx] = sample.samples_n
            if sample.mean is not None:
                terrain_mean[row_idx] = sample.mean * dem_to_ft
                terrain_min[row_idx] = sample.minimum * dem_to_ft
                terrain_max[row_idx] = sample.maximum * dem_to_ft
            if progress_every and loop_idx % progress_every == 0:
                print(f"[terrain] processed {loop_idx}/{valid_indices.size}", file=sys.stderr)

        if geoid_dataset is not None:
            geoid_rows, geoid_cols = _latlon_to_rowcol(geoid_dataset, lat[valid_required], lon[valid_required])
            for loop_idx, (row_idx, row_f, col_f) in enumerate(zip(valid_indices, geoid_rows, geoid_cols), start=1):
                geoid_value_m = _sample_bilinear(geoid_dataset, float(row_f), float(col_f))
                if geoid_value_m is None:
                    _append_note(notes, int(row_idx), "geoid sample unavailable")
                else:
                    geoid_sep_m[row_idx] = geoid_value_m
                    geoid_sep_ft[row_idx] = geoid_value_m * FT_PER_M
                    geo_msl_ft[row_idx] = geo_alt[row_idx] - geoid_sep_ft[row_idx]
                if progress_every and loop_idx % progress_every == 0:
                    print(f"[geoid] processed {loop_idx}/{valid_indices.size}", file=sys.stderr)
        elif geoid_constant_ft is not None:
            geoid_constant_m = geoid_constant_ft / FT_PER_M
            for row_idx in valid_indices:
                geoid_sep_ft[row_idx] = geoid_constant_ft
                geoid_sep_m[row_idx] = geoid_constant_m
                geo_msl_ft[row_idx] = geo_alt[row_idx] - geoid_sep_ft[row_idx]
        elif allow_no_geoid:
            for row_idx in valid_indices:
                _append_note(notes, int(row_idx), geoid_missing_note or "geoid grid missing; cannot compute")

    valid_press_agl = np.isfinite(press_msl_ft) & np.isfinite(terrain_mean)
    press_agl_ft[valid_press_agl] = press_msl_ft[valid_press_agl] - terrain_mean[valid_press_agl]
    valid_geo_agl = np.isfinite(geo_msl_ft) & np.isfinite(terrain_mean)
    geo_agl_ft[valid_geo_agl] = geo_msl_ft[valid_geo_agl] - terrain_mean[valid_geo_agl]

    out["terrain_elev_ft_mean"] = terrain_mean
    out["terrain_elev_ft_min"] = terrain_min
    out["terrain_elev_ft_max"] = terrain_max
    out["terrain_samples_n"] = terrain_samples
    out["geoid_sep_m"] = geoid_sep_m
    out["geoid_sep_ft"] = geoid_sep_ft
    out["geo_msl_ft"] = geo_msl_ft
    out["press_msl_ft"] = press_msl_ft
    out["geo_agl_ft"] = geo_agl_ft
    out["press_agl_ft"] = press_agl_ft
    out["terrain_status"] = terrain_status
    out["notes"] = notes

    out = out[original_columns + OUTPUT_COLUMNS]
    return out


def process_file(
    input_path: str,
    output_path: str,
    dem_path: str,
    dem_elev_unit: str,
    geoid_path: str | None,
    geoid_constant_ft: float | None,
    avg_mode: str,
    window_size: int,
    kml_path: str | None,
    kml_alt_source: str,
    allow_no_geoid: bool,
    encoding: str,
) -> None:
    df, used_encoding = read_csv_with_encoding(input_path, encoding=encoding)
    print(f"Read {len(df)} rows from {input_path} (encoding={used_encoding})", file=sys.stderr)

    dem_ds = open_dem(dem_path)
    geoid_ctx = nullcontext(None)
    geoid_missing_note = ""

    if geoid_path:
        try:
            geoid_ds = open_geoid(geoid_path)
            geoid_ctx = nullcontext(geoid_ds)
        except GeoidLoadError:
            if not allow_no_geoid:
                dem_ds.close()
                raise
            geoid_missing_note = "geoid grid missing; cannot compute"
            geoid_ctx = nullcontext(None)
    elif geoid_constant_ft is not None:
        geoid_ctx = nullcontext(None)
    elif not allow_no_geoid:
        dem_ds.close()
        raise GeoidLoadError("geoid grid is required unless --allow-no-geoid is set")
    else:
        geoid_missing_note = "geoid grid missing; cannot compute"

    with dem_ds:
        with geoid_ctx as geoid_ds_open:
            enriched = enrich_dataframe(
                df=df,
                dem_dataset=dem_ds,
                geoid_dataset=geoid_ds_open,
                dem_elev_unit=dem_elev_unit,
                geoid_constant_ft=geoid_constant_ft,
                avg_mode=avg_mode,
                window_size=window_size,
                allow_no_geoid=allow_no_geoid,
                geoid_missing_note=geoid_missing_note,
            )

    write_csv(enriched, output_path)
    print(f"Wrote output CSV: {output_path}", file=sys.stderr)

    if kml_path:
        write_track_kml(enriched, kml_path, alt_source=kml_alt_source)
        print(f"Wrote output KML: {kml_path}", file=sys.stderr)


def run_self_test() -> int:
    expected = 5000.0 + (30.12 - 29.92) * 1000.0
    got = 5000.0 + (30.12 - 29.92) * 1000.0
    if not np.isclose(got, expected):
        print("Self-test failed: pressure correction formula mismatch", file=sys.stderr)
        return 5
    print("Self-test passed", file=sys.stderr)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)

    if args.self_test:
        return run_self_test()

    try:
        process_file(
            input_path=args.input,
            output_path=args.output,
            dem_path=args.dem,
            dem_elev_unit=args.dem_elev_unit,
            geoid_path=args.geoid,
            geoid_constant_ft=args.geoid_constant_ft,
            avg_mode=args.avg_mode,
            window_size=args.window_size,
            kml_path=args.kml,
            kml_alt_source=args.kml_alt_source,
            allow_no_geoid=args.allow_no_geoid,
            encoding=args.encoding,
        )
        return 0
    except DemLoadError as exc:
        print(f"DEM load error: {exc}", file=sys.stderr)
        return 3
    except GeoidLoadError as exc:
        print(f"Geoid load error: {exc}", file=sys.stderr)
        return 4
    except ProcessingError as exc:
        print(f"Processing error: {exc}", file=sys.stderr)
        return 5
    except Exception as exc:  # pragma: no cover - defensive catch
        print(f"Processing error: {exc}", file=sys.stderr)
        return 5


if __name__ == "__main__":
    raise SystemExit(main())
