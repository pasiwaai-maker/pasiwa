"""OSM (compact JSON from the browser fetch) -> 1 m voxel city, written as 1 km chunk files for the viewer.

python3 scripts/voxelize.py            # from the kaohsiung-voxel folder; ~5–10 min, < 3 GB RAM

Outputs (docs/kaohsiung-voxel/data/):
  meta.json          grid, palettes, labels, light-rail lines, chunk list, stats
  net.txt            road/footpath graph for the traffic simulation (gzip + base64 JSON)
  c_<ci>_<cj>.txt    one per 1024 m chunk (gzip + base64): JSON header (trees, water tanks, signs, tile index) + tiles

Tile (256 x 256 cells) binary layout, little endian:
  ground u8[65536] | column index u16[65536] (0 = no building) | n u16 | n x column
  column = u8 k, then k runs of (z0 u16, z1 u16, wall u8, roof u8, style u8), sorted by z0. A run is solid [z0, z1) m.
  Identical columns (a lot of generated row houses share one) are stored once per tile.
Chunk instances after the tiles (int16, positions in dm from the chunk corner):
  trees (x, y, kind) | water tanks (x, y, z m, colour) | signs (x, y, base dm, depth dm, height m, thickness dm,
  angle mrad, colour)

What is OSM and what is generated (the viewer says the same):
  * buildings with an outline in OSM are drawn from it (height tag > levels x 3.2 m > estimate by type);
  * streets without mapped buildings get generated row houses (透天) along the frontage: 5 m lots, 2–15 floors,
    騎樓 arcades, 鐵皮 roof add-ons, water tanks and shop signs. They are a plausible texture, not the real buildings;
  * street trees along major roads, park trees, road markings at crossings are generated too.
"""
import base64
import gzip
import json
import math
import os
import struct
import sys
import time
from collections import Counter, defaultdict

import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import distance_transform_edt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from aoi import D, LAT0, LON0, THETA, TILE, U0, V0, W, local_to_grid  # noqa: E402

RAW = 'data/raw/osm_compact_big.json'
OUTDIR = '../docs/kaohsiung-voxel/data'
CH, MG = 1024, 64          # chunk size and processing margin (m)

GROUND = ['urban', 'road', 'sidewalk', 'grass', 'water', 'rail', 'parking', 'pitch', 'forest', 'construction', 'pier',
          'cycleway', 'sand', 'track', 'plaza', 'tramlawn', 'zebra', 'yellowline', 'whiteline', 'industrial']
G = {n: k for k, n in enumerate(GROUND)}

CAR = {'motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'unclassified', 'residential', 'living_street', 'service',
       'motorway_link', 'trunk_link', 'primary_link', 'secondary_link', 'tertiary_link'}
MAJOR = {'motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'motorway_link', 'trunk_link', 'primary_link',
         'secondary_link'}
PED = {'footway', 'path', 'pedestrian', 'steps', 'cycleway', 'living_street', 'residential', 'service', 'unclassified',
       'tertiary', 'track', 'corridor'}
ROAD_W = {'motorway': 30, 'trunk': 30, 'primary': 26, 'secondary': 20, 'tertiary': 14, 'residential': 7,
          'unclassified': 8, 'living_street': 5, 'service': 4.5, 'pedestrian': 6, 'footway': 2.5, 'path': 2,
          'cycleway': 2.5, 'steps': 2.5, 'primary_link': 9, 'secondary_link': 9, 'tertiary_link': 8, 'trunk_link': 10,
          'motorway_link': 10, 'track': 3, 'corridor': 2}
PATH_G = {'pedestrian': 'plaza', 'footway': 'sidewalk', 'path': 'sidewalk', 'steps': 'sidewalk', 'cycleway': 'cycleway',
          'track': 'sand', 'corridor': 'sidewalk'}

NAMED = {'white': '#f2f2ee', 'grey': '#9a9a98', 'gray': '#9a9a98', 'lightgrey': '#c8c8c4', 'lightgray': '#c8c8c4',
         'darkgrey': '#5c5f62', 'darkgray': '#5c5f62', 'silver': '#c0c4c6', 'black': '#45484b', 'red': '#a84a3c',
         'brown': '#7b5a44', 'beige': '#d9cdb0', 'tan': '#c8ad85', 'yellow': '#e0c766', 'blue': '#4f7ea6',
         'lightblue': '#9cc0d6', 'green': '#5f8f5a', 'orange': '#d58b4a', 'pink': '#d9a5a0', 'cream': '#ece3c8'}
WALLS = {
    'apartments': ['#ddd7ca', '#cbc5b7', '#e8e3d8', '#bdb8ad', '#d0c4ab', '#c9cdcf'],
    'residential': ['#ddd7ca', '#cbc5b7', '#e8e3d8', '#d0c4ab'],
    'house': ['#dacfb9', '#e5dfcd', '#c6b79d', '#d4c8c1', '#c2c6c4'],
    'commercial': ['#93a7b1', '#aab8bf', '#74899a', '#c9cdca', '#b8b2a6'],
    'office': ['#8ea4b0', '#a3b4bd', '#6d8597'],
    'retail': ['#cdc6b8', '#bfc4c4', '#d8d0c0'],
    'industrial': ['#bcc0bd', '#a3abac', '#c9c4b6', '#8b979c'],
    'warehouse': ['#bcc0bd', '#a3abac', '#9aa6ad'],
    'storage_tank': ['#dfe1dd'], 'roof': ['#8d979c'],
    'school': ['#e2d3b0', '#d8c7a3', '#e8dcc4'], 'kindergarten': ['#e9d7a8'],
    'hotel': ['#c9c0ae', '#9fb0ba'], 'public': ['#d6d6d0'],
}
WALLS['terrace'] = WALLS['house']
ROOFS = {'industrial': ['#7f9bad', '#9aa6ad', '#8aa0a8', '#b3b8b6'], 'warehouse': ['#7f9bad', '#9aa6ad', '#b3b8b6'],
         'roof': ['#7d8a91', '#8f9a9f'], 'storage_tank': ['#d0d3cf']}
ROOF_DEFAULT = ['#a9a59c', '#b4afa4', '#9d9a93', '#b8b6ae', '#8f9693']
FILL_WALLS = ['#d9d2c3', '#e5e0d4', '#c9bfae', '#bfc3c0', '#d8c9b0', '#cdb9a8', '#e0d8c8', '#c3c9c6', '#d6cbbd',
              '#ccc3b2', '#e2d2bf', '#bfb8ab', '#d3d8d4', '#c7b9a3']
FILL_ROOFS = ['#a9a59c', '#b4afa4', '#9d9a93', '#b8b6ae', '#a39f98']
METAL = ['#8fa3b3', '#b9b9b3', '#a56b4f', '#7e98ad', '#c4c6c2', '#6f8fa8']
TANKS = ['#c7ccd0', '#3a6fa8', '#d6c48a', '#c7ccd0', '#e9e9e4']
SIGNS = ['#d6403a', '#f2c641', '#2f6fc0', '#f4f4f0', '#3a9a5b', '#ef7d2d', '#c43b6e', '#1d1f22']
HEIGHT_DEFAULT = {'house': 12, 'terrace': 12, 'apartments': 24, 'residential': 18, 'commercial': 16, 'office': 20,
                  'retail': 9, 'industrial': 11, 'warehouse': 10, 'storage_tank': 14, 'roof': 5, 'school': 14,
                  'kindergarten': 8, 'hotel': 30, 'public': 12, 'transportation': 8, 'yes': 10, 'garage': 4,
                  'garages': 4, 'shed': 4, 'hut': 3, 'temple': 9, 'church': 14, 'hospital': 30, 'university': 18,
                  'train_station': 14, 'parking': 15, 'dormitory': 24, 'government': 20, 'civic': 15}
LEVEL_M = 3.2
# styles: 2 std windows, 3 shopfront, 4 glass curtain wall, 5 residential (balconies, AC units), 6 blank, 7 sheet metal;
# +8 marks generated (not in OSM). Tank and sign colours | 256 mark generated ones too.
EXCL_LANDUSE = {'industrial', 'port', 'railway', 'military', 'cemetery', 'construction', 'brownfield', 'greenfield',
                'harbour', 'religious', 'farmland', 'grass', 'meadow', 'recreation_ground', 'village_green', 'forest',
                'orchard', 'flowerbed', 'landfill', 'depot', 'quarry'}
EXCL_AMENITY = {'school', 'university', 'college', 'kindergarten', 'hospital', 'parking', 'grave_yard', 'prison',
                'fire_station', 'police', 'townhall', 'courthouse', 'marketplace', 'bus_station', 'place_of_worship',
                'arts_centre', 'theatre', 'library', 'community_centre', 'fuel', 'motorcycle_parking'}


def h32(*vals):
    """Deterministic hash of ints or int arrays -> uint32 (vectorised)."""
    x = np.uint64(2166136261)
    for v in vals:
        v = np.asarray(v).astype(np.int64).astype(np.uint64)
        x = (x ^ v) * np.uint64(16777619) & np.uint64(0xffffffff)
        x = x ^ (x >> np.uint64(13))
        x = (x * np.uint64(0x5bd1e995)) & np.uint64(0xffffffff)
    return x ^ (x >> np.uint64(15))


def hi(*vals):
    return int(h32(*vals))


def num(v):
    if v is None:
        return None
    try:
        return float(str(v).replace('m', '').replace(',', '.').split(';')[0].strip())
    except ValueError:
        return None


def colour(v):
    if not v:
        return None
    v = v.strip().lower()
    if v.startswith('#') and len(v) in (4, 7):
        if len(v) == 4:
            v = '#' + ''.join(c * 2 for c in v[1:])
        return '#45484b' if v == '#000000' else v
    return NAMED.get(v.replace(' ', '').replace('_', ''))


class Palette:
    def __init__(self):
        self.cols, self.ix = ['#000000'], {}

    def __call__(self, c):
        if c not in self.ix:
            self.ix[c] = len(self.cols)
            self.cols.append(c)
        if len(self.cols) > 255:
            raise RuntimeError('palette overflow')
        return self.ix[c]


PAL = Palette()


# ---------------------------------------------------------------- load
def load():
    d = json.load(open(RAW))
    ways = {}
    for wid, t, c in d['w']:
        if len(c) < 4:
            continue
        raw = np.cumsum(np.array(c, dtype=np.int64).reshape(-1, 2), axis=0)
        gi, gj = local_to_grid(raw[:, 0] / 10, raw[:, 1] / 10)
        ways[wid] = (t or {}, np.stack([gi, gj], 1), raw)
    return d, ways


def rings(members, ways):
    out = {'outer': [], 'inner': []}
    for role in out:
        segs = [(ways[r][1], ways[r][2]) for r, ro in members if (ro or 'outer') == role and r in ways]
        segs = [(p.tolist(), [tuple(k) for k in raw.tolist()]) for p, raw in segs]
        while segs:
            p, k = segs.pop()
            grew = True
            while k[0] != k[-1] and grew:
                grew = False
                for n, (q, kq) in enumerate(segs):
                    if kq[0] == k[-1]:
                        p, k = p + q[1:], k + kq[1:]
                    elif kq[-1] == k[-1]:
                        p, k = p + q[::-1][1:], k + kq[::-1][1:]
                    elif kq[-1] == k[0]:
                        p, k = q + p[1:], kq + k[1:]
                    elif kq[0] == k[0]:
                        p, k = q[::-1] + p[1:], kq[::-1] + k[1:]
                    else:
                        continue
                    segs.pop(n)
                    grew = True
                    break
            if len(p) >= 4:
                out[role].append(np.array(p))
    return out


def bbox_of(rs, pad=0.0):
    a = np.concatenate(rs)
    return (a[:, 0].min() - pad, a[:, 1].min() - pad, a[:, 0].max() + pad, a[:, 1].max() + pad)


def area_class(t):
    if t.get('natural') == 'water' or t.get('water') or t.get('leisure') in ('swimming_pool',) or t.get('waterway') in ('riverbank', 'dock'):
        return 'water'
    if t.get('man_made') == 'pier':
        return 'pier'
    if t.get('leisure') in ('park', 'garden', 'golf_course') or t.get('landuse') in ('grass', 'village_green', 'recreation_ground', 'greenfield', 'meadow', 'flowerbed', 'cemetery') or t.get('natural') in ('grassland', 'scrub', 'heath'):
        return 'grass'
    if t.get('landuse') in ('forest', 'orchard') or t.get('natural') == 'wood':
        return 'forest'
    if t.get('leisure') == 'pitch':
        return 'pitch'
    if t.get('leisure') == 'track':
        return 'track'
    if t.get('landuse') in ('construction', 'brownfield', 'landfill'):
        return 'construction'
    if t.get('amenity') in ('parking', 'motorcycle_parking', 'bicycle_parking') or t.get('parking'):
        return 'parking'
    if t.get('highway') == 'pedestrian' or (t.get('area') == 'yes' and t.get('highway')) or t.get('leisure') == 'common' or t.get('amenity') in ('school', 'university', 'college', 'kindergarten', 'marketplace') or t.get('leisure') in ('playground', 'sports_centre', 'stadium'):
        return 'plaza'
    if t.get('landuse') in ('industrial', 'port', 'railway', 'depot', 'harbour') or t.get('man_made') in ('works', 'wastewater_plant'):
        return 'industrial'
    return None


def underground(t):
    # MRT stations and malls under the street are mapped as buildings with a negative layer / level
    return ((num(t.get('layer')) or 0) < 0 or t.get('location') in ('underground', 'subway')
            or t.get('tunnel') in ('yes', 'building_passage') and 'building:part' not in t
            or ((num(str(t.get('level', '')).split(';')[0]) or 0) < 0 and t.get('building') in ('transportation', 'train_station', 'yes', None)))


def excluded(t):
    return (t.get('landuse') in EXCL_LANDUSE or t.get('amenity') in EXCL_AMENITY or bool(t.get('leisure'))
            or t.get('tourism') in ('zoo', 'theme_park', 'attraction', 'museum') or bool(t.get('natural'))
            or t.get('man_made') in ('pier', 'works', 'wastewater_plant') or t.get('power') in ('substation', 'plant')
            or (t.get('highway') == 'pedestrian') or bool(t.get('aeroway')) or t.get('historic') in ('memorial', 'monument'))


AREA_ORDER = ['industrial', 'grass', 'construction', 'forest', 'parking', 'plaza', 'pitch', 'track', 'water', 'pier']


def offset_line(p, d):
    """Parallel polyline at signed distance d (left of travel direction is +)."""
    if len(p) < 2:
        return p
    seg = np.diff(p, axis=0)
    L = np.linalg.norm(seg, axis=1, keepdims=True)
    L[L == 0] = 1
    n = np.stack([-seg[:, 1], seg[:, 0]], 1) / L
    vn = np.zeros_like(p)
    vn[:-1] += n
    vn[1:] += n
    vn /= np.maximum(np.linalg.norm(vn, axis=1, keepdims=True), 1e-6)
    return p + vn * d


def dashes(p, on, off):
    """Split a polyline into dash pieces."""
    out, cur, carry, draw = [], [p[0]], 0.0, True
    for a, b in zip(p[:-1], p[1:]):
        L = float(np.hypot(*(b - a)))
        pos = 0.0
        while L - pos > 1e-6:
            left = (on if draw else off) - carry
            step = min(left, L - pos)
            pos += step
            carry += step
            pt = a + (b - a) * (pos / L)
            if draw:
                cur.append(pt)
            if carry >= (on if draw else off) - 1e-6:
                if draw and len(cur) > 1:
                    out.append(np.array(cur))
                draw, carry, cur = not draw, 0.0, [pt]
    if draw and len(cur) > 1:
        out.append(np.array(cur))
    return out


# ---------------------------------------------------------------- features
def collect(d, ways):
    F = {'areas': [], 'excl': [], 'roads': [], 'paths': [], 'rails': [], 'shapes': [], 'trees': [], 'rows': [],
         'zebra': [], 'labels': [], 'signals': set()}
    for wid, (t, p, raw) in ways.items():
        closed = len(raw) >= 4 and tuple(raw[0]) == tuple(raw[-1])
        if ('building' in t or 'building:part' in t) and closed and t.get('building') != 'no':
            if not underground(t):
                F['shapes'].append([wid, t, [p], [], 'building:part' in t, bbox_of([p])])
            continue
        hw = t.get('highway')
        if closed and not (hw and t.get('area') != 'yes' and hw != 'pedestrian'):
            c = area_class(t)
            if c:
                F['areas'].append((c, [p], [], bbox_of([p])))
            if excluded(t):
                F['excl'].append(([p], [], bbox_of([p])))
            if t.get('name') and (t.get('leisure') in ('park', 'stadium') or t.get('tourism') or t.get('amenity') in ('university', 'arts_centre', 'theatre', 'library', 'marketplace', 'hospital') or t.get('shop') == 'mall'):
                c2 = p.mean(0)
                F['labels'].append({'name': t['name'], 'i': float(c2[0]), 'j': float(c2[1]), 'h': 0, 'area': 0,
                                    'kind': t.get('tourism') or t.get('leisure') or t.get('amenity') or t.get('shop')})
        if hw and t.get('area') != 'yes' and t.get('tunnel') not in ('yes', 'building_passage', 'culvert') and (num(t.get('layer')) or 0) >= 0:
            if hw in CAR or hw in ROAD_W:
                lanes = num(t.get('lanes'))
                oneway = 1 if t.get('oneway') in ('yes', '1', 'true') or t.get('junction') == 'roundabout' else (-1 if t.get('oneway') == '-1' else 0)
                # a one-way major road is usually one half of a dual carriageway
                w = num(t.get('width')) or (lanes * 3.3 + 1.5 if lanes else ROAD_W.get(hw, 6) * (0.55 if oneway and hw in MAJOR else 1))
                rec = {'hw': hw, 'w': w, 'p': p, 'raw': raw, 'bb': bbox_of([p], w + 8), 'id': wid, 'lanes': lanes,
                       'oneway': oneway, 'major': hw in MAJOR, 'crossing': t.get('footway') == 'crossing'}
                (F['roads'] if hw in CAR else F['paths']).append(rec)
        if t.get('railway') in ('light_rail', 'tram') and t.get('tunnel') != 'yes' and (num(t.get('layer')) or 0) >= 0:
            F['rails'].append(p)
        if t.get('railway') == 'rail' and t.get('tunnel') != 'yes' and (num(t.get('layer')) or 0) >= 0:
            F['paths'].append({'hw': 'rail', 'w': 4, 'p': p, 'raw': raw, 'bb': bbox_of([p], 8), 'id': wid, 'oneway': 0,
                               'major': False, 'crossing': False})
        if t.get('natural') == 'tree_row':
            F['rows'].append(p)
    for rid, t, mem in d['r']:
        if t.get('type') not in ('multipolygon', 'building'):
            continue
        if 'building' in t or 'building:part' in t:
            if underground(t):
                continue
            r = rings(mem, ways)
            if r['outer']:
                F['shapes'].append([rid, t, r['outer'], r['inner'], 'building:part' in t, bbox_of(r['outer'])])
            continue
        c = area_class(t)
        ex = excluded(t)
        if c or ex:
            r = rings(mem, ways)
            if r['outer']:
                if c:
                    F['areas'].append((c, r['outer'], r['inner'], bbox_of(r['outer'])))
                if ex:
                    F['excl'].append((r['outer'], r['inner'], bbox_of(r['outer'])))
                if t.get('name') and (t.get('leisure') or t.get('tourism')):
                    c2 = np.concatenate(r['outer']).mean(0)
                    F['labels'].append({'name': t['name'], 'i': float(c2[0]), 'j': float(c2[1]), 'h': 0, 'area': 0,
                                        'kind': t.get('tourism') or t.get('leisure')})
    for x, y, t in d['n']:
        t = t or {}
        gi, gj = local_to_grid(x / 10, y / 10)
        gi, gj = float(gi), float(gj)
        if t.get('natural') == 'tree':
            F['trees'].append((gi, gj, 0))
        if t.get('highway') == 'crossing' or t.get('crossing'):
            F['zebra'].append((gi, gj))
        if t.get('highway') == 'traffic_signals':
            F['signals'].add((x, y))
        if t.get('name') and (t.get('railway') in ('station', 'halt', 'tram_stop') or t.get('public_transport') == 'station' or t.get('station') in ('subway', 'light_rail')):
            F['labels'].append({'name': t['name'], 'i': gi, 'j': gj, 'h': 4, 'area': 0,
                                'kind': 'lrt' if (t.get('station') == 'light_rail' or t.get('railway') == 'tram_stop' or 'light_rail' in str(t)) else 'station'})
        elif t.get('name') and (t.get('tourism') in ('museum', 'attraction', 'gallery', 'viewpoint') or t.get('amenity') in ('arts_centre', 'theatre') or t.get('historic')):
            F['labels'].append({'name': t['name'], 'i': gi, 'j': gj, 'h': 6, 'area': 0, 'kind': t.get('tourism') or t.get('amenity') or 'historic'})
    for n_, s in enumerate(F['shapes']):
        t = s[1]
        if t.get('name'):
            c2 = np.concatenate(s[2]).mean(0)
            F['labels'].append({'name': t['name'], 'i': float(c2[0]), 'j': float(c2[1]), 'h': 0, 'area': 0,
                                'kind': t.get('amenity') or t.get('shop') or t.get('tourism') or t.get('building'), 'bld': n_})
    # junctions: points shared by two or more car roads; road markings are cleared inside
    inc = defaultdict(set); wmax = defaultdict(float)
    for r in F['roads']:
        for kk, q in zip(map(tuple, r['raw'].tolist()), r['p'].tolist()):
            inc[kk].add(r['id']); wmax[kk] = max(wmax[kk], r['w'])
            inc[kk + ('p',)] = q
    F['junctions'] = [(inc[k + ('p',)][0], inc[k + ('p',)][1], wmax[k] / 2 + 1.5) for k in list(wmax) if len(inc[k]) >= 2]
    # bbox arrays for quick selection
    for k in ('shapes',):
        F[k + '_bb'] = np.array([s[5] for s in F[k]])
    F['areas_bb'] = np.array([a[3] for a in F['areas']])
    F['excl_bb'] = np.array([a[2] for a in F['excl']])
    F['roads_bb'] = np.array([r['bb'] for r in F['roads']])
    F['paths_bb'] = np.array([r['bb'] for r in F['paths']])
    return F


def sel(bbs, x0, y0, x1, y1):
    if len(bbs) == 0:
        return []
    return np.nonzero((bbs[:, 0] < x1) & (bbs[:, 2] > x0) & (bbs[:, 1] < y1) & (bbs[:, 3] > y0))[0]


def poly(draw, p, o, fill):
    q = (p - o).ravel().tolist()
    if len(q) >= 6:
        draw.polygon(q, fill=fill)


def line(draw, p, o, fill, w):
    q = (p - o).ravel().tolist()
    if len(q) >= 4:
        draw.line(q, fill=fill, width=max(1, int(round(w))), joint='curve')


def mask_in(rings_out, rings_in, o, S):
    """Rasterise polygon rings into a mask cropped to the window [o, o+S). Returns (x0, y0, mask) or None."""
    a = np.concatenate(rings_out)
    x0, y0 = int(max(0, math.floor(a[:, 0].min() - o[0]) - 1)), int(max(0, math.floor(a[:, 1].min() - o[1]) - 1))
    x1, y1 = int(min(S, math.ceil(a[:, 0].max() - o[0]) + 2)), int(min(S, math.ceil(a[:, 1].max() - o[1]) + 2))
    if x1 <= x0 or y1 <= y0:
        return None
    m = Image.new('1', (x1 - x0, y1 - y0), 0)
    md = ImageDraw.Draw(m)
    for r in rings_out:
        q = (r - o - [x0, y0]).ravel().tolist()
        if len(q) >= 6:
            md.polygon(q, fill=1, outline=1)
    for r in rings_in:
        q = (r - o - [x0, y0]).ravel().tolist()
        if len(q) >= 6:
            md.polygon(q, fill=0, outline=0)
    return x0, y0, np.array(m, dtype=bool)


# ---------------------------------------------------------------- one chunk
def chunk(F, ci, cj, stats):
    S = CH + 2 * MG
    ox, oy = ci * CH - MG, cj * CH - MG
    o = np.array([ox, oy], dtype=np.float64)
    X0, Y0, X1, Y1 = ox, oy, ox + S, oy + S
    core = (slice(MG, MG + CH), slice(MG, MG + CH))   # [row j, col i]

    img = Image.new('L', (S, S), G['urban'])
    dr = ImageDraw.Draw(img)
    for k in AREA_ORDER:
        for n in sel(F['areas_bb'], X0, Y0, X1, Y1):
            c, outer, inner, _ = F['areas'][n]
            if c != k:
                continue
            for r in outer:
                poly(dr, r, o, G[c])
            for r in inner:
                poly(dr, r, o, G['urban'])
    ex_img = Image.new('L', (S, S), 0)
    exd = ImageDraw.Draw(ex_img)
    for n in sel(F['excl_bb'], X0, Y0, X1, Y1):
        outer, inner, _ = F['excl'][n]
        for r in outer:
            poly(exd, r, o, 1)
        for r in inner:
            poly(exd, r, o, 0)

    rds = [F['roads'][n] for n in sel(F['roads_bb'], X0, Y0, X1, Y1)]
    pts = [F['paths'][n] for n in sel(F['paths_bb'], X0, Y0, X1, Y1)]
    rc_img = Image.new('L', (S, S), 0)
    rcd = ImageDraw.Draw(rc_img)
    for r in rds:
        if r['major']:
            line(dr, r['p'], o, G['sidewalk'], r['w'] + 7)
    for r in pts:
        if r['hw'] == 'rail':
            line(dr, r['p'], o, G['rail'], 4)
        elif not r['crossing']:
            line(dr, r['p'], o, G[PATH_G.get(r['hw'], 'sidewalk')], r['w'])
    for r in sorted(rds, key=lambda r: r['w']):
        line(dr, r['p'], o, G['road'], r['w'])
        line(rcd, r['p'], o, 2 if r['major'] else 1, r['w'])
    for p in F['rails']:
        if (p[:, 0].max() > X0 and p[:, 0].min() < X1 and p[:, 1].max() > Y0 and p[:, 1].min() < Y1):
            line(dr, p, o, G['tramlawn'], 7)
            line(rcd, p, o, 1, 7)
    # markings: double yellow centre line on two-way major roads, dashed white lane lines
    for r in rds:
        if r['hw'] in ('primary', 'secondary', 'trunk', 'tertiary') and r['w'] >= 9:
            lanes = int(r['lanes'] or 0)
            if r['oneway'] == 0:
                line(dr, r['p'], o, G['yellowline'], 1)
                for k in range(1, lanes // 2):
                    for s_ in (-1, 1):
                        for dpc in dashes(offset_line(r['p'], s_ * k * 3.3), 4, 6):
                            line(dr, dpc, o, G['whiteline'], 1)
            else:
                for k in range(1, lanes):
                    for dpc in dashes(offset_line(r['p'], (k - lanes / 2) * 3.3), 4, 6):
                        line(dr, dpc, o, G['whiteline'], 1)
    jm = Image.new('1', (S, S), 0)
    jd = ImageDraw.Draw(jm)
    for (gi, gj, rr) in F['junctions']:
        if X0 - 20 < gi < X1 + 20 and Y0 - 20 < gj < Y1 + 20:
            jd.ellipse([gi - ox - rr, gj - oy - rr, gi - ox + rr, gj - oy + rr], fill=1)
    ground = np.array(img, dtype=np.uint8)
    jmask = np.array(jm, dtype=bool)
    ground[jmask & np.isin(ground, [G['yellowline'], G['whiteline']])] = G['road']
    roadcls = np.array(rc_img, dtype=np.uint8)
    excl = np.array(ex_img, dtype=bool)

    # zebra crossings: stripes across the road at crossing nodes and along footway=crossing ways
    segs = []
    for r in rds:
        p = r['p']
        for a, b in zip(p[:-1], p[1:]):
            segs.append((a, b, r['w']))
    if segs:
        A = np.array([s[0] for s in segs]); B = np.array([s[1] for s in segs]); WW = np.array([s[2] for s in segs])

        def stripes(c, along, across, half_len, half_w):
            """Paint zebra bars: rectangle centred at c, `across` = walking direction."""
            ext = int(max(half_len, half_w)) + 2
            x0, y0 = int(c[0] - ox) - ext, int(c[1] - oy) - ext
            if x0 < 0 or y0 < 0 or x0 + 2 * ext >= S or y0 + 2 * ext >= S:
                return
            yy, xx = np.mgrid[y0:y0 + 2 * ext, x0:x0 + 2 * ext]
            dx, dy = xx + 0.5 + ox - c[0], yy + 0.5 + oy - c[1]
            pa = dx * across[0] + dy * across[1]
            pl = dx * along[0] + dy * along[1]
            m = (np.abs(pa) <= half_len) & (np.abs(pl) <= half_w) & (np.floor(pa / 0.9).astype(int) % 2 == 0)
            sub = ground[y0:y0 + 2 * ext, x0:x0 + 2 * ext]
            sub[m & np.isin(sub, [G['road'], G['yellowline'], G['whiteline']])] = G['zebra']

        for (gi, gj) in F['zebra']:
            if not (X0 + 8 < gi < X1 - 8 and Y0 + 8 < gj < Y1 - 8):
                continue
            P = np.array([gi, gj])
            ab = B - A
            L2 = np.maximum((ab ** 2).sum(1), 1e-6)
            t = np.clip(((P - A) * ab).sum(1) / L2, 0, 1)
            dd = np.linalg.norm(A + ab * t[:, None] - P, axis=1)
            k = int(np.argmin(dd))
            if dd[k] > 4:
                continue
            dvec = ab[k] / math.sqrt(L2[k])
            stripes(P, dvec, np.array([-dvec[1], dvec[0]]), WW[k] / 2, 2.0)
        for r in pts:
            if r['crossing']:
                p = r['p']
                for a, b in zip(p[:-1], p[1:]):
                    L = float(np.hypot(*(b - a)))
                    if L < 2:
                        continue
                    across = (b - a) / L
                    stripes((a + b) / 2, np.array([-across[1], across[0]]), across, L / 2, 2.0)

    # ------------------------------------------------ mapped buildings
    z0 = np.zeros((S, S), np.uint16); z1 = np.zeros((S, S), np.uint16)
    wc = np.zeros((S, S), np.uint8); rc = np.zeros((S, S), np.uint8); st = np.zeros((S, S), np.uint8)
    ztop = np.zeros((S, S), np.float32)
    bid = np.full((S, S), -1, np.int32)
    extras = defaultdict(list)
    idxs = sel(F['shapes_bb'], X0, Y0, X1, Y1)
    shapes = [F['shapes'][n] for n in idxs]
    partmask = np.zeros((S, S), bool)
    masks = {}
    for n, s in zip(idxs, shapes):
        mk = mask_in(s[2], s[3], o, S)
        masks[n] = mk
        if mk and s[4]:
            x0, y0, m = mk
            partmask[y0:y0 + m.shape[0], x0:x0 + m.shape[1]] |= m
    binfo = {}
    order = sorted(zip(idxs, shapes), key=lambda q: (q[1][4], num(q[1][1].get('min_height')) or 0))
    for n, s in order:
        sid, t, outer, inner, is_part, _ = s
        mk = masks[n]
        if not mk:
            continue
        x0, y0, m = mk
        m = m.copy()
        if not is_part:
            m &= ~partmask[y0:y0 + m.shape[0], x0:x0 + m.shape[1]]
        if not m.any():
            continue
        btype = t.get('building') if t.get('building') not in (None, 'yes') else 'yes'
        h = num(t.get('height')); lv = num(t.get('building:levels'))
        mn = num(t.get('min_height'))
        if mn is None and num(t.get('building:min_level')) is not None:
            mn = num(t.get('building:min_level')) * LEVEL_M
        mn = max(0.0, mn or 0.0)
        roof_h = num(t.get('roof:height'))
        if roof_h is None and num(t.get('roof:levels')):
            roof_h = num(t.get('roof:levels')) * LEVEL_M
        src = 'h' if h is not None else ('l' if lv is not None else 'e')
        if h is None and lv is not None:
            h = lv * LEVEL_M + (roof_h or 0)
        if h is None:
            base = HEIGHT_DEFAULT.get(btype, 10)
            h = base + LEVEL_M * ((hi(sid) % 3) - 1) if base >= 10 else base
        h = max(h, mn + 1)
        shape = t.get('roof:shape', 'flat')
        if shape in ('pyramidal', 'hipped', 'gabled', 'dome', 'round', 'onion', 'cone') and not roof_h:
            roof_h = min(h - mn, max(2.0, (h - mn) * 0.25))
        if shape in ('flat', None) or not roof_h:
            roof_h = 0
        area = int(m.sum())
        wall = colour(t.get('building:colour')) or WALLS.get(btype, WALLS['apartments'])[hi(sid) % len(WALLS.get(btype, WALLS['apartments']))]
        roof = colour(t.get('roof:colour')) or (ROOFS[btype][hi(sid, 7) % len(ROOFS[btype])] if btype in ROOFS else ROOF_DEFAULT[hi(sid, 3) % len(ROOF_DEFAULT)])
        if btype in ('industrial', 'warehouse', 'storage_tank', 'roof', 'garage', 'garages', 'shed', 'hut'):
            style = 6
        elif h >= 45 or (btype in ('office', 'commercial', 'hotel') and h >= 28):
            style = 4
        elif btype in ('retail', 'supermarket') or (btype == 'commercial' and area > 3000):
            style = 3
        elif btype in ('apartments', 'residential', 'house', 'terrace', 'yes', 'dormitory') :
            style = 5
        else:
            style = 2
        wci, rci = PAL(wall), PAL(roof)
        top = np.full(m.shape, h - roof_h, np.float32)
        if roof_h > 0:
            e = distance_transform_edt(np.pad(m, 1))[1:-1, 1:-1]
            top = top + roof_h * np.clip(e / max(1.0, e.max()), 0, 1)
        sl = (slice(y0, y0 + m.shape[0]), slice(x0, x0 + m.shape[1]))
        Z0, Z1, ZT = z0[sl], z1[sl], ztop[sl]
        tz = np.maximum(np.rint(top), mn + 1).astype(np.uint16)
        zmn = int(round(mn))
        empty = m & (Z1 == 0)
        upd = empty | (m & (zmn <= ZT) & (tz > ZT) & (len(extras) == 0 or True))
        if is_part and zmn > 0:
            # parts above something: stack runs per cell (rare: 85 Sky Tower legs, sky bridges)
            jj, ii = np.nonzero(m & ~empty)
            for a, b in zip(jj.tolist(), ii.tolist()):
                cell = (a + y0, b + x0)
                lo = max(zmn, int(ZT[a, b])) if zmn <= ZT[a, b] else zmn
                if tz[a, b] > lo:
                    extras[cell].append((lo, int(tz[a, b]), wci, rci, style))
                    ZT[a, b] = max(ZT[a, b], tz[a, b])
            upd = empty
        Z0[upd & empty] = zmn
        Z1[upd] = np.maximum(Z1[upd], tz[upd])
        ZT[upd] = np.maximum(ZT[upd], tz[upd])
        wc[sl][upd] = wci; rc[sl][upd] = rci; st[sl][upd] = style
        bid[sl][upd] = n
        if n not in binfo:
            binfo[n] = {'area': area, 'style': style, 'h': h, 'type': btype, 'src': src}
            if ci * CH <= s[5][0] + 1 < (ci + 1) * CH and cj * CH <= s[5][1] + 1 < (cj + 1) * CH:
                stats['buildings ' + {'h': 'height tag', 'l': 'levels tag', 'e': 'estimated'}[src]] += 1

    built = z1 > 0
    front = (roadcls > 0) | (ground == G['sidewalk']) | (ground == G['plaza'])
    front &= ~built
    dist_f, (fj, fi) = distance_transform_edt(~front, return_indices=True)
    fcls = roadcls[fj, fi]
    major_front = (fcls == 2) | (ground[fj, fi] == G['sidewalk'])
    JJ, II = np.mgrid[0:S, 0:S]
    GI, GJ = II + ox, JJ + oy

    # ------------------------------------------------ arcades on mapped low/mid-rise buildings
    if binfo:
        bl = np.array(list(binfo.keys()))
        okb = np.array([(v['style'] in (2, 3, 5)) and 8 <= v['h'] <= 60 and v['area'] < 6000 for v in binfo.values()])
        okmap = np.zeros(len(F['shapes']), bool)
        okmap[bl[okb]] = True
        arc = built & (bid >= 0) & okmap[np.maximum(bid, 0)] & (dist_f <= 3.5) & (fcls > 0) & (z0 == 0) & (z1 >= 7)
        pillar = arc & (dist_f <= 1.5) & ((GI % 4 == 0) | (GJ % 4 == 0))
        z0[arc & ~pillar] = 4
        stats['arcade cells (mapped)'] += int((arc & ~pillar)[core].sum())

    # ------------------------------------------------ generated row houses where OSM has no buildings
    dist_b = distance_transform_edt(~built)
    lot = h32(GI[fj, fi] // 5, GJ[fj, fi] // 5, 977).astype(np.int64) if True else None
    lot = np.where(front, -1, lot)
    hv = h32(lot, 3).astype(np.int64) % 1000
    depth = 11 + h32(lot, 5).astype(np.int64) % 9
    cand = (ground == G['urban']) & ~excl & ~built & (dist_b >= 1.0) & (dist_f >= 0.5) & (dist_f <= depth) & (fcls > 0)
    # drop tiny fragments
    ids, inv, cnt = np.unique(np.where(cand, lot, -1), return_inverse=True, return_counts=True)
    small = cnt[inv.reshape(cand.shape)] < 15
    cand &= ~small
    u = hv % 100
    floors_major = np.select([u < 10, u < 30, u < 55, u < 70, u < 80, u < 88, u < 94], [3, 4, 5, 6, 7, 8, 10], 12 + hv % 4)
    floors_minor = np.select([u < 8, u < 35, u < 70, u < 88, u < 95], [2, 3, 4, 5, 6], 7)
    floors = np.where(major_front, floors_major, floors_minor)
    fh = np.rint(floors * 3.3 + 1.2).astype(np.uint16)
    fw = np.array([PAL(c) for c in FILL_WALLS], np.uint8)[h32(lot, 11).astype(np.int64) % len(FILL_WALLS)]
    fr = np.array([PAL(c) for c in FILL_ROOFS], np.uint8)[h32(lot, 13).astype(np.int64) % len(FILL_ROOFS)]
    z0[cand] = 0; z1[cand] = fh[cand]; ztop[cand] = fh[cand]
    wc[cand] = fw[cand]; rc[cand] = fr[cand]; st[cand] = np.where(floors[cand] <= 2, 3, 5) + 8   # +8 = generated
    lotc = np.where(cand, lot, -1)
    stats['generated row-house cells'] += int(cand[core].sum())
    # boundaries between lots (party walls) and arcades
    bnd = np.zeros_like(cand)
    for dy, dx in ((0, 1), (0, -1), (1, 0), (-1, 0)):
        sh = np.roll(np.roll(lotc, dy, 0), dx, 1)
        bnd |= cand & (sh != lotc) & (sh >= 0)
    arc_on = np.where(major_front, h32(lot, 17).astype(np.int64) % 100 < 70, h32(lot, 17).astype(np.int64) % 100 < 35)
    arc = cand & arc_on & (floors >= 3) & (dist_f <= 3.5)
    pillar = arc & (dist_f <= 1.5) & bnd
    z0[arc & ~pillar] = 4
    stats['arcade cells (generated)'] += int((arc & ~pillar)[core].sum())

    # ------------------------------------------------ 鐵皮 roof add-ons
    az0 = np.zeros((S, S), np.uint16); az1 = np.zeros((S, S), np.uint16)
    awc = np.zeros((S, S), np.uint8)
    metal = np.array([PAL(c) for c in METAL], np.uint8)
    add_lot = cand & (h32(lot, 19).astype(np.int64) % 100 < 35) & (floors <= 7) & (dist_f >= 3) & (dist_f <= depth - 1) & ~bnd
    if binfo:
        small_res = np.zeros(len(F['shapes']), bool)
        for k_, v in binfo.items():
            small_res[k_] = v['style'] == 5 and v['area'] < 900 and v['h'] <= 25
        inner = built & (bid >= 0) & small_res[np.maximum(bid, 0)] & (dist_b == 0)
        e_in = distance_transform_edt(built)
        add_map = inner & (e_in >= 2.5) & (h32(np.maximum(bid, 0), 23).astype(np.int64) % 100 < 25) & (z1 == ztop)
    else:
        add_map = np.zeros_like(cand)
    add = add_lot | add_map
    ast = np.where(add_lot, 15, 7).astype(np.uint8)
    az0[add] = z1[add]; az1[add] = z1[add] + 3
    awc[add] = metal[h32(np.where(add_lot, lot, bid), 29).astype(np.int64) % len(metal)][add]
    ztop[add] = az1[add]
    stats['roof add-on cells'] += int(add[core].sum())

    # ------------------------------------------------ instances: water tanks, signs, trees (core only)
    incore = np.zeros((S, S), bool); incore[core] = True
    tanks, signs, trees = [], [], []
    tc = [PAL(c) for c in TANKS]
    # one tank per generated lot (55 %): back-most cell
    lc = cand & incore & (h32(lot, 31).astype(np.int64) % 100 < 55)
    if lc.any():
        jj, ii = np.nonzero(lc)
        order_ = np.lexsort((-dist_f[jj, ii], lot[jj, ii]))
        _, first = np.unique(lot[jj, ii][order_], return_index=True)
        for k_ in order_[first]:
            a, b = jj[k_], ii[k_]
            tanks.append([int(GI[a, b]), int(GJ[a, b]), int(ztop[a, b]), tc[int(h32(lot[a, b], 37)) % len(tc)] | 256])
    # mapped residential: one tank at the building's most interior cell
    if binfo:
        res = np.zeros(len(F['shapes']), bool)
        for k_, v in binfo.items():
            res[k_] = v['style'] == 5 and v['area'] < 3000 and v['h'] <= 40
        mc = built & incore & (bid >= 0) & res[np.maximum(bid, 0)] & (h32(np.maximum(bid, 0), 41).astype(np.int64) % 100 < 60)
        if mc.any():
            e_in = distance_transform_edt(built)
            jj, ii = np.nonzero(mc)
            order_ = np.lexsort((-e_in[jj, ii], bid[jj, ii]))
            _, first = np.unique(bid[jj, ii][order_], return_index=True)
            for k_ in order_[first]:
                a, b = jj[k_], ii[k_]
                tanks.append([int(GI[a, b]), int(GJ[a, b]), int(ztop[a, b]), tc[int(h32(bid[a, b], 43)) % len(tc)]])
    stats['water tanks'] += len(tanks)
    # shop signs on street frontage of residential / shop buildings
    sc = [PAL(c) for c in SIGNS]
    fr_cells = (z1 >= 8) & incore & (dist_f <= 1.5) & np.isin(st & 7, [2, 3, 5]) & (fcls > 0)
    hs = h32(GI, GJ, 47).astype(np.int64)
    vmask = fr_cells & np.where(major_front, hs % 9 == 0, hs % 19 == 0)
    bmask = fr_cells & ~vmask & np.where(major_front, hs % 7 == 0, hs % 15 == 0)
    for mask_, kind in ((vmask, 0), (bmask, 1)):
        jj, ii = np.nonzero(mask_)
        for a, b in zip(jj.tolist(), ii.tolist()):
            nx, ny = fi[a, b] - b, fj[a, b] - a
            L = math.hypot(nx, ny)
            if L < 0.5:
                continue
            nx, ny = nx / L, ny / L
            cx, cy = GI[a, b] + 0.5 + nx * 0.5, GJ[a, b] + 0.5 + ny * 0.5
            hh = int(hs[a, b] >> 8)
            base = 4.4 if z0[a, b] >= 4 or kind == 0 else 3.0
            if kind == 0:
                hgt = 3 + hh % 4
                if base + hgt > z1[a, b] - 0.5:
                    hgt = max(2, int(z1[a, b] - base - 1))
                signs.append([round(cx + nx * 0.6, 2), round(base, 1), round(cy + ny * 0.6, 2), 1.2, hgt, 0.3,
                              round(math.atan2(ny, nx), 3), sc[hh % len(sc)] | (256 if cand[a, b] else 0)])
            else:
                signs.append([round(cx + nx * 0.12, 2), round(base, 1), round(cy + ny * 0.12, 2), 0.25, 1.1, 4.0,
                              round(math.atan2(ny, nx), 3), sc[(hh >> 4) % len(sc)] | (256 if cand[a, b] else 0)])
    stats['signs'] += len(signs)
    # trees: OSM trees, tree rows, park scatter, generated street trees
    occ = built.copy()

    def plant(gi_, gj_, kind):
        a, b = int(gj_) - oy, int(gi_) - ox
        if MG <= a < MG + CH and MG <= b < MG + CH and not occ[a, b] and ground[a, b] not in (G['water'], G['road'], G['tramlawn'], G['zebra'], G['yellowline'], G['whiteline'], G['rail']):
            trees.append([round(gi_, 1), round(gj_, 1), kind])
            occ[max(0, a - 2):a + 3, max(0, b - 2):b + 3] = True

    for (gi_, gj_, k_) in F['trees']:
        if X0 <= gi_ < X1 and Y0 <= gj_ < Y1:
            plant(gi_, gj_, 0)
    for p in F['rows']:
        if p[:, 0].max() < X0 or p[:, 0].min() > X1 or p[:, 1].max() < Y0 or p[:, 1].min() > Y1:
            continue
        for a, b in zip(p[:-1], p[1:]):
            L = float(np.hypot(*(b - a)))
            for k in range(int(L // 7) + 1):
                q = a + (b - a) * (k * 7 / max(L, 1e-6))
                plant(q[0], q[1], 1)
    for r in rds:
        if r['major'] and r['w'] >= 12:
            for s_ in (-1, 1):
                q = offset_line(r['p'], s_ * (r['w'] / 2 + 2.0))
                for a, b in zip(q[:-1], q[1:]):
                    L = float(np.hypot(*(b - a)))
                    for k in range(int(L // 10)):
                        c2 = a + (b - a) * ((k * 10 + 5) / max(L, 1e-6))
                        aa, bb = int(c2[1]) - oy, int(c2[0]) - ox
                        if 0 <= aa < S and 0 <= bb < S and ground[aa, bb] == G['sidewalk']:
                            plant(c2[0], c2[1], 3)
    for r in rds:
        if r['major']:
            for s_ in (-1, 1):
                q = offset_line(r['p'], s_ * (r['w'] / 2 + 0.8))
                for a, b in zip(q[:-1], q[1:]):
                    L = float(np.hypot(*(b - a)))
                    if L < 1:
                        continue
                    for k in range(int(L // 32)):
                        c2 = a + (b - a) * ((k * 32 + 16) / L)
                        aa, bb = int(c2[1]) - oy, int(c2[0]) - ox
                        if MG <= aa < MG + CH and MG <= bb < MG + CH and ground[aa, bb] == G['sidewalk'] and not built[aa, bb]:
                            dvec = (b - a) / L
                            nrm = np.array([-dvec[1], dvec[0]]) * -s_          # arm points to the road
                            ang = int(round((math.atan2(nrm[1], nrm[0]) % (2 * math.pi)) / (2 * math.pi) * 64)) % 64
                            trees.append([round(float(c2[0]), 1), round(float(c2[1]), 1), 1000 + ang])
                            stats['street lamps'] += 1
    green = np.isin(ground, [G['grass'], G['forest']])
    for j in range(MG, MG + CH, 8):
        for i in range(MG, MG + CH, 8):
            s_ = hi(i + ox, j + oy, 53)
            a, b = j + (s_ % 5) - 2, i + ((s_ >> 8) % 5) - 2
            if green[a, b] and (ground[a, b] == G['forest'] or (s_ >> 16) % 3 != 0):
                plant(b + ox + .5, a + oy + .5, 2 if ground[a, b] == G['forest'] else 1)
    stats['trees'] += len(trees)

    # labels: lift to the tallest point of the building
    for l in F['labels']:
        if ci * CH <= l['i'] < (ci + 1) * CH and cj * CH <= l['j'] < (cj + 1) * CH:
            a, b = int(l['j']) - oy, int(l['i']) - ox
            r = int(max(3, min(60, math.sqrt(max(l.get('area', 0), 1)) / 2))) if 'bld' in l else 6
            win = ztop[max(0, a - r):a + r + 1, max(0, b - r):b + r + 1]
            if 'bld' in l and l['bld'] in masks:
                mk = masks.get(l['bld'])
                if mk:
                    l['area'] = int(mk[2].sum())
                    r = int(max(3, min(60, math.sqrt(l['area']) / 2)))
                    win = ztop[max(0, a - r):a + r + 1, max(0, b - r):b + r + 1]
            if win.size:
                l['h'] = float(max(l['h'], win.max()))

    # ------------------------------------------------ tiles
    tiles = []
    for tj in range(CH // TILE):
        for ti in range(CH // TILE):
            gx, gy = ci * CH + ti * TILE, cj * CH + tj * TILE
            if gx >= W or gy >= D:
                continue
            sl = (slice(gy - oy, gy - oy + TILE), slice(gx - ox, gx - ox + TILE))
            cells, cols = [], []
            g = ground[sl]
            p1 = z1[sl] > 0
            k1 = np.flatnonzero(p1)
            cells.append(k1); cols.append(np.stack([z0[sl].ravel()[k1], z1[sl].ravel()[k1], wc[sl].ravel()[k1], rc[sl].ravel()[k1], st[sl].ravel()[k1]], 1))
            pa = az1[sl] > 0
            k2 = np.flatnonzero(pa)
            ta = awc[sl].ravel()[k2]
            cells.append(k2); cols.append(np.stack([az0[sl].ravel()[k2], az1[sl].ravel()[k2], ta, ta, ast[sl].ravel()[k2]], 1))
            ex_c, ex_v = [], []
            for (a, b), runs in extras.items():
                if gy - oy <= a < gy - oy + TILE and gx - ox <= b < gx - ox + TILE:
                    for rr in runs:
                        ex_c.append((a - (gy - oy)) * TILE + (b - (gx - ox)))
                        ex_v.append(rr)
            if ex_c:
                cells.append(np.array(ex_c)); cols.append(np.array(ex_v))
            cc = np.concatenate(cells).astype(np.int64)
            vv = np.concatenate(cols).astype(np.int64) if len(cc) else np.zeros((0, 5), np.int64)
            o2 = np.lexsort((vv[:, 0], cc)) if len(cc) else np.zeros(0, np.int64)
            cc, vv = cc[o2], vv[o2]
            idx = np.zeros(TILE * TILE, np.uint16)
            dic = b''
            if len(cc):
                packed = (vv[:, 0] << 30) | (vv[:, 1] << 20) | (vv[:, 2] << 12) | (vv[:, 3] << 4) | vv[:, 4]
                ucell, first, nper = np.unique(cc, return_index=True, return_counts=True)
                rank = np.arange(len(cc)) - np.repeat(first, nper)
                K = np.zeros((len(ucell), int(nper.max())), np.int64)
                K[np.repeat(np.arange(len(ucell)), nper), rank] = packed + 1
                uk, inv = np.unique(K, axis=0, return_inverse=True)
                if len(uk) > 65535:
                    raise RuntimeError('column dictionary overflow')
                idx[ucell] = inv.ravel() + 1
                parts = [struct.pack('<H', len(uk))]
                for row in uk:
                    row = row[row > 0] - 1
                    parts.append(struct.pack('<B', len(row)))
                    for q in row.tolist():
                        parts.append(struct.pack('<HHBBB', q >> 30, (q >> 20) & 1023, (q >> 12) & 255, (q >> 4) & 255, q & 15))
                dic = b''.join(parts)
            else:
                dic = struct.pack('<H', 0)
            blob = g.astype(np.uint8).tobytes() + idx.astype('<u2').tobytes() + dic
            tiles.append((gx // TILE, gy // TILE, blob))
    return tiles, trees, tanks, signs


# ---------------------------------------------------------------- road graph for the simulation
def network(F):
    recs = [r for r in F['roads'] + F['paths'] if r['hw'] != 'rail']
    cnt = Counter()
    for r in recs:
        for k in map(tuple, r['raw'].tolist()):
            cnt[k] += 1
        cnt[tuple(r['raw'][0])] += 2
        cnt[tuple(r['raw'][-1])] += 2
    nodes, nid, edges = [], {}, []

    def node(k, p):
        if k not in nid:
            nid[k] = len(nodes)
            nodes.append([round(float(p[0]), 1), round(float(p[1]), 1), 1 if k in F['signals'] else 0])
        return nid[k]

    for r in recs:
        raw = [tuple(k) for k in r['raw'].tolist()]
        p = r['p']
        inside = (p[:, 0] > -100) & (p[:, 0] < W + 100) & (p[:, 1] > -100) & (p[:, 1] < D + 100)
        if not inside.any():
            continue
        car = r['hw'] in CAR
        ped = r['hw'] in PED and r['hw'] not in ('motorway', 'motorway_link', 'trunk_link')
        flags = (1 if car else 0) | (2 if ped else 0) | (4 if r['oneway'] else 0) | (8 if r['major'] else 0)
        st_ = 0
        for k in range(1, len(raw)):
            if cnt[raw[k]] >= 2 or k == len(raw) - 1:
                seg = p[st_:k + 1]
                if r['oneway'] == -1:
                    seg = seg[::-1]
                a = node(raw[st_] if r['oneway'] != -1 else raw[k], seg[0])
                b = node(raw[k] if r['oneway'] != -1 else raw[st_], seg[-1])
                q = np.rint(seg * 10).astype(np.int64)
                dq = np.diff(q, axis=0)
                edges.append([a, b, flags, round(r['w'], 1), int(q[0, 0]), int(q[0, 1])] + dq.ravel().tolist())
                st_ = k
    return {'nodes': nodes, 'edges': edges}


def b64gz(data):
    return base64.b64encode(gzip.compress(data, 9)).decode()


def main():
    t0 = time.time()
    d, ways = load()
    F = collect(d, ways)
    print(f'loaded {len(ways)} ways, {len(F["shapes"])} building shapes, {len(F["roads"])} roads in {time.time() - t0:.1f}s', flush=True)
    os.makedirs(OUTDIR, exist_ok=True)
    for f in os.listdir(OUTDIR):
        if f.startswith('c_') or f in ('city.txt',):
            os.remove(os.path.join(OUTDIR, f))
    stats = Counter()
    chunks = []
    NCI, NCJ = math.ceil(W / CH), math.ceil(D / CH)
    for cj in range(NCJ):
        for ci in range(NCI):
            t1 = time.time()
            tiles, trees, tanks, signs = chunk(F, ci, cj, stats)
            hdr = {'tiles': [], 'trees': len(trees), 'tanks': len(tanks), 'signs': len(signs)}
            body = b''
            for ti, tj, blob in tiles:
                hdr['tiles'].append([ti, tj, len(body), len(blob)])
                body += blob
            bx, by = ci * CH, cj * CH
            tr = np.array([[round((a - bx) * 10), round((b - by) * 10), k] for a, b, k in trees], np.int16).reshape(-1, 3)
            tk = np.array([[(a - bx) * 10 + 5, (b - by) * 10 + 5, z, c] for a, b, z, c in tanks], np.int16).reshape(-1, 4)
            sg = np.array([[round((x - bx) * 10), round((y - by) * 10), round(z * 10), round(dp * 10), hg, round(th * 10), round(an * 1000), c]
                           for x, z, y, dp, hg, th, an, c in signs], np.int16).reshape(-1, 8)
            hdr['inst'] = len(body)
            body += tr.astype('<i2').tobytes() + tk.astype('<i2').tobytes() + sg.astype('<i2').tobytes()
            hb = json.dumps(hdr, separators=(',', ':')).encode()
            txt = b64gz(struct.pack('<I', len(hb)) + hb + body)
            name = f'c_{ci}_{cj}.txt'
            open(os.path.join(OUTDIR, name), 'w').write(txt)
            chunks.append([ci, cj, name, len(txt)])
            print(f'chunk {ci},{cj}: {len(tiles)} tiles, {len(txt) / 1024:.0f} KB, {time.time() - t1:.1f}s', flush=True)
    net = network(F)
    open(os.path.join(OUTDIR, 'net.txt'), 'w').write(b64gz(json.dumps(net, separators=(',', ':')).encode()))
    labels = []
    seen = {}
    for l in F['labels']:
        if not (0 <= l['i'] < W and 0 <= l['j'] < D):
            continue
        l = {k: (round(v, 1) if isinstance(v, float) else v) for k, v in l.items() if k != 'bld'}
        key = l['name']
        if key in seen and seen[key]['h'] >= l['h']:
            continue
        seen[key] = l
    labels = list(seen.values())
    rails = [[[round(float(a), 1), round(float(b), 1)] for a, b in p] for p in F['rails']]
    meta = {'W': W, 'D': D, 'TILE': TILE, 'CH': CH, 'theta_deg': math.degrees(THETA), 'U0': U0, 'V0': V0,
            'lat0': LAT0, 'lon0': LON0, 'ground': GROUND, 'palette': PAL.cols, 'labels': labels, 'rails': rails,
            'chunks': chunks, 'stats': dict(stats),
            'net': {'nodes': len(net['nodes']), 'edges': len(net['edges'])}}
    json.dump(meta, open(os.path.join(OUTDIR, 'meta.json'), 'w'), ensure_ascii=False, separators=(',', ':'))
    tot = sum(c[3] for c in chunks)
    print(json.dumps(dict(stats), ensure_ascii=False))
    print(f'palette {len(PAL.cols)}, labels {len(labels)}, net {len(net["nodes"])} nodes / {len(net["edges"])} edges, '
          f'chunks {tot / 1e6:.1f} MB, total {time.time() - t0:.0f}s')


if __name__ == '__main__':
    main()
