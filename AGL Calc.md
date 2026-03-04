# Project: terrain_agl_from_csv

Build a small CLI tool that ingests a CSV of time-stamped points (lat/lon + WGS84 ellipsoid altitude + pressure altitude + altimeter setting), computes:
1) Average terrain elevation near each point (from a local DEM GeoTIFF), and
2) AGL using:
   - geometric altitude converted from WGS84 ellipsoid height to MSL via geoid separation
   - pressure altitude corrected to local altimeter setting (inHg)

Outputs an enriched CSV (and optionally KML).

---

## 1. Input CSV Template (Required Columns)

The input CSV will contain at least these columns (exact names):

- `Time` (string) — e.g. `06:52.0` (not required for computations, preserve it)
- `Latitude` (float, decimal degrees)
- `Longitude` (float, decimal degrees)
- `GeoAltitude` (float, FEET) — **WGS84 ellipsoid height**, not MSL
- `PressureAlt` (float, FEET) — pressure altitude referenced to 29.92
- `altimeter inhg` (float, inHg) — local altimeter setting used for correction

Optional columns (preserve if present):
- `temp °F` (int/float)

Encoding note:
- Input may be ISO-8859-1 / latin-1; handle robustly.

---

## 2. Outputs

### 2.1 Output CSV Columns (Add These)
Add these columns to the output CSV:

Terrain:
- `terrain_elev_ft_mean` — mean terrain elevation in feet MSL for each row (averaged neighborhood)
- `terrain_elev_ft_min` — min within neighborhood
- `terrain_elev_ft_max` — max within neighborhood
- `terrain_samples_n` — number of valid DEM samples used

Geoid / altitude conversions:
- `geoid_sep_m` — geoid separation N in meters at the point (EGM96 or EGM2008)
- `geoid_sep_ft` — same in feet
- `geo_msl_ft` — geometric altitude converted to MSL: `GeoAltitude - geoid_sep_ft`

Pressure correction:
- `press_msl_ft` — pressure altitude corrected to MSL:
  `PressureAlt + (altimeter_inhg - 29.92) * 1000`

AGL:
- `geo_agl_ft` = `geo_msl_ft - terrain_elev_ft_mean`
- `press_agl_ft` = `press_msl_ft - terrain_elev_ft_mean`

Quality / diagnostics:
- `terrain_status` — enum: `ok`, `outside_dem`, `nodata`, `partial`
- `notes` — freeform warnings (e.g., “geoid grid missing; cannot compute”)

Preserve all original columns in-place.

### 2.2 Optional Output KML
If `--kml output.kml` is provided:
- Create a KML LineString of the track
- For each point, include ExtendedData fields:
  - Time, Lat, Lon, geo_msl_ft, press_msl_ft, terrain_elev_ft_mean, geo_agl_ft, press_agl_ft
- Altitude mode:
  - Default: `absolute` using `geo_msl_ft`
  - Optional flag: `--kml-alt-source {geo_msl, press_msl}`

---

## 3. Required Local Data Files

### 3.1 DEM GeoTIFF
User supplies a DEM file via `--dem path/to/dem.tif`.
Must support:
- Any projected CRS or geographic CRS
- NODATA handling
- Sampling at lat/lon points via CRS transform

### 3.2 Geoid Grid
User supplies a geoid grid file via `--geoid path/to/geoid.tif|.gtx|.grd` OR tool can use PROJ geoid grids if installed locally.

Goal:
- Compute geoid separation N (meters) at each lat/lon.

If geoid grid is not available:
- Fail with a clear error unless user passes `--allow-no-geoid` (then skip geo_msl_ft and geo_agl_ft and mark status accordingly)

Recommended default geoid: EGM96 (acceptable). If EGM2008 available, even better.

---

## 4. Terrain Averaging Requirement (“Average elevation for each row”)

Compute a neighborhood mean around each coordinate.

Provide flags:
- `--avg-mode {point, window}`
  - `point`: bilinear sample at the point only
  - `window`: sample a grid around the point and compute mean/min/max

- `--window-size` (odd integer, default 3)
  - For `window` mode, sample a NxN window in DEM pixel space centered on the target pixel.
  - Example: window-size=3 → 3x3 samples

Sampling method:
- Default bilinear for `point` mode
- For `window` mode, use nearest for each pixel cell read (fast + deterministic)

If some samples are NODATA:
- Use only valid samples
- If valid sample count < (N*N)/2 → set `terrain_status=partial`
- If 0 valid samples → `terrain_status=nodata`

If point is outside DEM bounds:
- `terrain_status=outside_dem`

---

## 5. Math / Formulas

Units:
- GeoAltitude: feet (ellipsoid)
- PressureAlt: feet
- altimeter: inHg
- geoid separation: meters and feet
- terrain elevation output: feet MSL

Constants:
- `FT_PER_M = 3.280839895`

Geoid conversion:
- `geoid_sep_ft = geoid_sep_m * FT_PER_M`

Ellipsoid → MSL:
- `geo_msl_ft = GeoAltitude - geoid_sep_ft`

Pressure altitude corrected to local altimeter:
- `press_msl_ft = PressureAlt + (altimeter_inhg - 29.92) * 1000.0`

AGL:
- `geo_agl_ft = geo_msl_ft - terrain_elev_ft_mean`
- `press_agl_ft = press_msl_ft - terrain_elev_ft_mean`

---

## 6. CLI Requirements

Create `terrain_agl.py` with argparse:

Required:
- `--input in.csv`
- `--output out.csv`
- `--dem dem.tif`

Optional:
- `--geoid geoid_grid`
- `--avg-mode point|window` (default window)
- `--window-size 3` (default 3)
- `--kml out.kml`
- `--kml-alt-source geo_msl|press_msl` (default geo_msl)
- `--allow-no-geoid` (default false)
- `--encoding auto|utf-8|latin-1` (default auto; detect latin-1 if utf-8 fails)

Exit codes:
- 0 success
- 2 CLI usage error
- 3 DEM file load error
- 4 geoid grid load error (unless allow-no-geoid)
- 5 processing error

---

## 7. Implementation Details (Python)

Language: Python 3.11+

Dependencies (requirements.txt):
- pandas
- numpy
- rasterio
- pyproj
- simplekml (only if KML output enabled)

Terrain sampling:
- Use rasterio to open DEM
- Transform lat/lon (EPSG:4326) → DEM CRS using pyproj Transformer
- Convert x/y → raster index (row/col)
- Window read using rasterio windowing
- Handle NODATA and masked arrays

Geoid sampling:
Option A (preferred): use pyproj with a supplied grid
- If geoid grid is GeoTIFF: treat similarly to DEM, sample N (meters)
Option B: if geoid is .gtx/.grd and PROJ can read it:
- Use pyproj CRS with vertical grid shift if supported OR implement a raster read path if the file is readable by rasterio.

Keep it simple:
- If rasterio can open it, sample it. Otherwise error with “unsupported geoid grid format; convert to GeoTIFF”.

---

## 8. Performance Requirements

- Must handle ~10,000 rows in under ~10 seconds on a normal laptop when DEM and geoid grids are local.
- Use vectorization where possible, but correctness > micro-optimization.
- Progress logging every ~500 rows is fine.

---

## 9. Validation / Tests

Include `tests/test_basic.py` (pytest):
- Load a tiny synthetic DEM and geoid GeoTIFF (generated in test) with known values
- Verify:
  - outside-dem points are flagged
  - nodata handling
  - geoid subtraction sign is correct
  - pressure correction matches formula

Also include a `--self-test` flag to run a quick check.

---

## 10. Repository Layout

terrain_agl_from_csv/
- terrain_agl.py
- kml_export.py (optional helper)
- io_utils.py (encoding detection)
- requirements.txt
- README.md
- tests/
  - test_basic.py

README must include:
- example command
- explanation of ellipsoid vs MSL
- how to obtain DEM and geoid grid files
- how averaging works

---

## 11. Example Command

python terrain_agl.py \
  --input "Copy of correct alt end of flight.csv" \
  --dem "./dem.tif" \
  --geoid "./egm96_geoid.tif" \
  --avg-mode window \
  --window-size 3 \
  --output "./output_enriched.csv" \
  --kml "./track.kml"

---

## 12. Notes / Domain Pitfalls

- Do NOT treat GeoAltitude as MSL. It is ellipsoid height.
- Geoid separation is location-dependent and must be applied per-row.
- Ensure Longitude sign is correct (west negative).
- Preserve the original Time formatting and ordering.
- Log any rows with missing/NaN lat/lon/alt fields and skip them with `terrain_status=nodata` and a note.

END