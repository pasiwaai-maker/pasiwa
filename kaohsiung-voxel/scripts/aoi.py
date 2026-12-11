"""Area of interest shared by all pipeline steps.

南到夢時代、北到高雄市立美術館、東到衛武營，西邊含亞灣與 85 大樓。
Local metric coords: x east, y north, metres from (LAT0, LON0) — the same origin the browser used when it compacted the
OSM data (data/raw/osm_compact_big.json). Equirectangular is fine at this size (< 10 km).

The grid is rotated THETA so the 亞灣 / 苓雅 / 前鎮 street grid falls on voxel faces. Measured over the whole area from
OSM road edges (length-weighted angle histogram mod 90°): the 20° family is the largest single peak; the north (三民、
鼓山) is closer to 0°, so it shows some staircasing there.
Grid coords: i along EU, j along EV (EV points roughly south), cell (i, j) spans [i, i+1) x [j, j+1); 1 cell = 1 m.
"""
import math

import numpy as np

LAT0, LON0 = 22.625, 120.316
KX = math.cos(math.radians(LAT0)) * 111320.0
KY = 110574.0
THETA = math.radians(20.0)
TILE = 256
# rotated-frame extent: u in [U0, U0+W), v in [V0, V0+D); covers 美術館 (v≈-4325), 衛武營 (u≈2462), 夢時代 (v≈2764)
U0, V0 = -2420.0, -4800.0
W, D = 21 * TILE, 31 * TILE          # 5376 x 7936 m

EU = np.array([math.cos(THETA), math.sin(THETA)])
EV = np.array([math.sin(THETA), -math.cos(THETA)])


def to_local(lon, lat):
    return (np.asarray(lon) - LON0) * KX, (np.asarray(lat) - LAT0) * KY


def local_to_grid(x, y):
    x, y = np.asarray(x, dtype=np.float64), np.asarray(y, dtype=np.float64)
    return x * EU[0] + y * EU[1] - U0, x * EV[0] + y * EV[1] - V0


def grid_to_local(i, j):
    u, v = np.asarray(i) + U0, np.asarray(j) + V0
    return u * EU[0] + v * EV[0], u * EU[1] + v * EV[1]


def lonlat_to_grid(lon, lat):
    return local_to_grid(*to_local(lon, lat))
