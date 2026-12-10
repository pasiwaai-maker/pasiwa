"""Area of interest shared by all pipeline steps.

Centre: the Google Maps pin, 22.605156 N 120.300962 E (前鎮區, 成功二路 × 復興三路, by the 中鋼總部大樓).
The grid is rotated to the Asia New Bay Area street grid, like the Warsaw original is rotated to the PKiN axes.
THETA was measured from OSM building and road edges in the area (length-weighted histogram of edge angles mod 90°:
peak at 20°, see voxelize.py --angles), so walls and streets fall on voxel faces instead of staircases.

Local metric coords: x east, y north, metres from the centre (equirectangular, fine for under 2 km).
Grid coords: i = column along the street axis at THETA, j = row (grows towards the rotated "south"); cell (i, j) spans
[i, i+1) x [j, j+1). 1 cell = 1 m.
"""
import math

import numpy as np

LAT0, LON0 = 22.605156, 120.300962
KX = math.cos(math.radians(LAT0)) * 111320.0  # metres per degree of longitude
KY = 110574.0                                  # metres per degree of latitude
THETA = math.radians(20.0)
# 1800 x 1800 m. A 1 km square around the pin would miss the 85 Sky Tower (~700 m north) and the exhibition centre
# (~600 m west), so the square is 1.8 km wide to keep both with a margin.
W = D = 1800
I0, J0 = W // 2, D // 2

EU = np.array([math.cos(THETA), math.sin(THETA)])    # grid +i in local metres
EV = np.array([math.sin(THETA), -math.cos(THETA)])   # grid +j in local metres


def to_local(lon, lat):
    return (np.asarray(lon) - LON0) * KX, (np.asarray(lat) - LAT0) * KY


def local_to_grid(x, y):
    x, y = np.asarray(x), np.asarray(y)
    return I0 + x * EU[0] + y * EU[1], J0 + x * EV[0] + y * EV[1]


def grid_to_local(i, j):
    u, v = np.asarray(i) - I0, np.asarray(j) - J0
    return u * EU[0] + v * EV[0], u * EU[1] + v * EV[1]
