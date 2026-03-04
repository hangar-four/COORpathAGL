# terrain_agl_from_csv

CLI tool to enrich flight track CSV rows with terrain elevation, geoid-corrected geometric altitude, pressure-corrected altitude, and AGL estimates.

## What It Computes

Input rows include:
- `Latitude`, `Longitude`
- `GeoAltitude` (feet, WGS84 ellipsoid height)
- `PressureAlt` (feet, pressure altitude at 29.92)
- `altimeter inhg` (local altimeter setting)

For each row, the tool computes:
- Terrain elevation summary near the point (`mean/min/max/samples`)
- Geoid separation (`geoid_sep_m`, `geoid_sep_ft`)
- Geometric MSL altitude: `geo_msl_ft = GeoAltitude - geoid_sep_ft`
- Pressure-corrected MSL altitude: `press_msl_ft = PressureAlt + (altimeter_inhg - 29.92) * 1000`
- AGL values (`geo_agl_ft`, `press_agl_ft`)

## Why Ellipsoid vs MSL Matters

`GeoAltitude` is ellipsoid-referenced, not mean sea level. To compare altitude against terrain (MSL), a geoid separation must be applied per coordinate. Skipping this can bias AGL significantly.

## Install

```bash
python -m pip install -r requirements.txt
```

## Example Command

```bash
python terrain_agl.py \
  --input "Copy of correct alt end of flight.csv" \
  --dem "./dem.tif" \
  --geoid "./egm96_geoid.tif" \
  --avg-mode window \
  --window-size 3 \
  --output "./output_enriched.csv" \
  --kml "./track.kml"
```

## CLI Options

Required:
- `--input in.csv`
- `--output out.csv`
- `--dem dem.tif`

Optional:
- `--dem-elev-unit m|ft` (default `m`)
- `--geoid geoid_grid`
- `--geoid-constant-ft 77.1` (constant separation fallback when no geoid grid file is available)
- `--avg-mode point|window` (default `window`)
- `--window-size 3` (default `3`)
- `--kml out.kml`
- `--kml-alt-source geo_msl|press_msl` (default `geo_msl`)
- `--allow-no-geoid` (if set, geoid-derived fields are left blank with notes)
- `--encoding auto|utf-8|latin-1` (default `auto`)
- `--self-test`

Exit codes:
- `0` success
- `2` CLI usage error
- `3` DEM load error
- `4` geoid load error (unless `--allow-no-geoid` or `--geoid-constant-ft` is used)
- `5` processing error

## Terrain Averaging

- `point`: bilinear sample at the point.
- `window`: NxN nearest-cell window around the target pixel.

NODATA handling:
- Uses only valid DEM samples.
- `terrain_status=partial` if valid samples are less than half the window.
- `terrain_status=nodata` if no valid samples.
- `terrain_status=outside_dem` if point is outside raster bounds.

## DEM and Geoid Data Sources

- DEM: local GeoTIFF with terrain elevations in meters or feet is acceptable as long as you know the unit meaning of your source data.
- Geoid: local grid (GeoTIFF recommended) for EGM96 or EGM2008 separation values in meters.

If your geoid file cannot be read by `rasterio`, convert it to GeoTIFF first.
For quick local workflows in a small area, you can use `--geoid-constant-ft` as an approximation.
Set `--dem-elev-unit ft` if your DEM values are already feet; otherwise keep the default `m`.

## Tests

```bash
pytest
```

`tests/test_basic.py` generates small synthetic DEM and geoid rasters and validates:
- outside-dem flagging
- nodata behavior
- geoid subtraction sign
- pressure correction formula
