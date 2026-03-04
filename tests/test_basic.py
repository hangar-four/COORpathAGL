from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
import rasterio
from rasterio.transform import from_origin

from terrain_agl import FT_PER_M, enrich_dataframe


def _write_raster(path, array: np.ndarray, nodata: float = -9999.0) -> None:
    transform = from_origin(-120.0, 40.0, 0.01, 0.01)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=array.shape[1],
        height=array.shape[0],
        count=1,
        dtype="float32",
        crs="EPSG:4326",
        transform=transform,
        nodata=nodata,
    ) as dataset:
        dataset.write(array.astype("float32"), 1)


def _center_lat_lon(row: int, col: int) -> tuple[float, float]:
    lat = 40.0 - (row + 0.5) * 0.01
    lon = -120.0 + (col + 0.5) * 0.01
    return lat, lon


def test_basic_processing_behaviors(tmp_path):
    dem = np.array(
        [
            [100, 101, 102, 103, 104],
            [110, 111, 112, 113, 114],
            [120, 121, -9999, 123, 124],
            [130, 131, 132, 133, 134],
            [140, 141, 142, 143, 144],
        ],
        dtype=np.float32,
    )
    geoid = np.full((5, 5), 10.0, dtype=np.float32)
    dem_path = tmp_path / "dem.tif"
    geoid_path = tmp_path / "geoid.tif"
    _write_raster(dem_path, dem)
    _write_raster(geoid_path, geoid)

    lat_ok, lon_ok = _center_lat_lon(1, 1)
    lat_nodata, lon_nodata = _center_lat_lon(2, 2)
    lat_press, lon_press = _center_lat_lon(3, 3)

    df = pd.DataFrame(
        [
            {
                "Time": "06:52.0",
                "Latitude": lat_ok,
                "Longitude": lon_ok,
                "GeoAltitude": 5000.0,
                "PressureAlt": 4800.0,
                "altimeter inhg": 30.12,
            },
            {
                "Time": "06:52.1",
                "Latitude": 38.0,
                "Longitude": -121.0,
                "GeoAltitude": 5100.0,
                "PressureAlt": 5000.0,
                "altimeter inhg": 29.92,
            },
            {
                "Time": "06:52.2",
                "Latitude": lat_nodata,
                "Longitude": lon_nodata,
                "GeoAltitude": 5200.0,
                "PressureAlt": 5100.0,
                "altimeter inhg": 29.92,
            },
            {
                "Time": "06:52.3",
                "Latitude": lat_press,
                "Longitude": lon_press,
                "GeoAltitude": 5300.0,
                "PressureAlt": 4500.0,
                "altimeter inhg": 29.42,
            },
        ]
    )

    with rasterio.open(dem_path) as dem_ds, rasterio.open(geoid_path) as geoid_ds:
        out = enrich_dataframe(
            df=df,
            dem_dataset=dem_ds,
            geoid_dataset=geoid_ds,
            avg_mode="point",
            window_size=3,
            allow_no_geoid=False,
            progress_every=0,
        )

    # outside-dem points are flagged
    assert out.loc[1, "terrain_status"] == "outside_dem"

    # nodata handling
    assert out.loc[2, "terrain_status"] == "nodata"
    assert out.loc[2, "terrain_samples_n"] == 0

    # geoid subtraction sign is correct: geo_msl = GeoAltitude - geoid_sep_ft
    expected_geo_msl = 5000.0 - (10.0 * FT_PER_M)
    assert out.loc[0, "geoid_sep_m"] == pytest.approx(10.0, rel=1e-6)
    assert out.loc[0, "geo_msl_ft"] == pytest.approx(expected_geo_msl, rel=1e-6)

    # pressure correction formula
    expected_press_msl = 4500.0 + (29.42 - 29.92) * 1000.0
    assert out.loc[3, "press_msl_ft"] == pytest.approx(expected_press_msl, rel=1e-6)


def test_constant_geoid_fallback(tmp_path):
    dem = np.array(
        [
            [100, 101, 102],
            [110, 111, 112],
            [120, 121, 122],
        ],
        dtype=np.float32,
    )
    dem_path = tmp_path / "dem.tif"
    _write_raster(dem_path, dem)

    lat_ok, lon_ok = _center_lat_lon(1, 1)
    df = pd.DataFrame(
        [
            {
                "Time": "07:00.0",
                "Latitude": lat_ok,
                "Longitude": lon_ok,
                "GeoAltitude": 6000.0,
                "PressureAlt": 5800.0,
                "altimeter inhg": 29.92,
            }
        ]
    )

    with rasterio.open(dem_path) as dem_ds:
        out = enrich_dataframe(
            df=df,
            dem_dataset=dem_ds,
            geoid_dataset=None,
            geoid_constant_ft=77.1,
            avg_mode="point",
            window_size=3,
            allow_no_geoid=False,
            progress_every=0,
        )

    assert out.loc[0, "geoid_sep_ft"] == pytest.approx(77.1, rel=1e-9)
    assert out.loc[0, "geoid_sep_m"] == pytest.approx(77.1 / FT_PER_M, rel=1e-9)
    assert out.loc[0, "geo_msl_ft"] == pytest.approx(6000.0 - 77.1, rel=1e-9)
    assert "geoid grid missing" not in str(out.loc[0, "notes"])


def test_dem_unit_conversion_to_feet(tmp_path):
    dem = np.array(
        [
            [10, 20, 30],
            [40, 50, 60],
            [70, 80, 90],
        ],
        dtype=np.float32,
    )
    dem_path = tmp_path / "dem.tif"
    _write_raster(dem_path, dem)
    lat_ok, lon_ok = _center_lat_lon(1, 1)

    df = pd.DataFrame(
        [
            {
                "Time": "07:10.0",
                "Latitude": lat_ok,
                "Longitude": lon_ok,
                "GeoAltitude": 6000.0,
                "PressureAlt": 6000.0,
                "altimeter inhg": 29.92,
            }
        ]
    )

    with rasterio.open(dem_path) as dem_ds:
        out_m = enrich_dataframe(
            df=df,
            dem_dataset=dem_ds,
            geoid_dataset=None,
            dem_elev_unit="m",
            geoid_constant_ft=77.1,
            avg_mode="window",
            window_size=1,
            allow_no_geoid=False,
            progress_every=0,
        )

    with rasterio.open(dem_path) as dem_ds:
        out_ft = enrich_dataframe(
            df=df,
            dem_dataset=dem_ds,
            geoid_dataset=None,
            dem_elev_unit="ft",
            geoid_constant_ft=77.1,
            avg_mode="window",
            window_size=1,
            allow_no_geoid=False,
            progress_every=0,
        )

    assert out_m.loc[0, "terrain_elev_ft_mean"] == pytest.approx(50.0 * FT_PER_M, rel=1e-9)
    assert out_ft.loc[0, "terrain_elev_ft_mean"] == pytest.approx(50.0, rel=1e-9)
