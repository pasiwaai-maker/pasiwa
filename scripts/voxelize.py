"""OSM (compact JSON from the browser fetch) -> 1 m voxel city for the viewer.

Output data/city.bin.gz (and the same as base64 in docs/data/city.txt for the viewer): gzip of
  u32 header length, header JSON (utf-8), then
  G      W*D u8   ground class per cell (see GROUND)
  NRUN   W*D u8   number of building runs in each column
  RUNS   N*6 bytes, column-major order of cells (row j, then i): u16 z0, u16 z1, u8 wall colour, u8 roof colour

A run is a solid vertical stretch of building voxels [z0, z1) in metres. Columns can hold several runs, so the gap
between the 85 Sky Tower's two legs (70-145 m) stays open.
Run:  python3 scripts/voxelize.py   (from the project folder)
"""
import gzip
import json
import math
import struct
import sys
import zlib
from collections import Counter, defaultdict

import numpy as np
from PIL import Image, ImageDraw
from scipy.ndimage import distance_transform_edt

sys.path.insert(0, __file__.rsplit('/', 1)[0])
from aoi import D, THETA, W, grid_to_local, local_to_grid  # noqa: E402

RAW = 'data/raw/osm_compact.json'
OUT = 'data/city.bin.gz'

GROUND = ['urban', 'road', 'sidewalk', 'grass', 'water', 'rail', 'parking', 'pitch', 'forest', 'construction',
          'pier', 'cycleway', 'sand', 'track', 'plaza', 'tramlawn']
G = {n: k for k, n in enumerate(GROUND)}

ROAD_W = {'motorway': 28, 'trunk': 28, 'primary': 22, 'secondary': 18, 'tertiary': 13, 'residential': 8,
          'unclassified': 8, 'living_street': 6, 'service': 5, 'pedestrian': 6, 'footway': 3, 'path': 2,
          'cycleway': 3, 'steps': 3, 'primary_link': 10, 'secondary_link': 9, 'tertiary_link': 8, 'track': 4}
ROAD_G = {'pedestrian': 'plaza', 'footway': 'sidewalk', 'path': 'sidewalk', 'steps': 'sidewalk', 'cycleway': 'cycleway'}

NAMED = {'white': '#f2f2ee', 'grey': '#9a9a98', 'gray': '#9a9a98', 'lightgrey': '#c8c8c4', 'lightgray': '#c8c8c4',
         'darkgrey': '#5c5f62', 'darkgray': '#5c5f62', 'silver': '#c0c4c6', 'black': '#2a2c2e', 'red': '#a84a3c',
         'brown': '#7b5a44', 'beige': '#d9cdb0', 'tan': '#c8ad85', 'yellow': '#e0c766', 'blue': '#4f7ea6',
         'lightblue': '#9cc0d6', 'green': '#5f8f5a', 'orange': '#d58b4a', 'pink': '#d9a5a0', 'cream': '#ece3c8'}

# Default facade and roof colours by OSM building type (Kaohsiung: tiled concrete, glass towers, metal sheds)
WALLS = {
    'apartments': ['#ddd7ca', '#cbc5b7', '#e8e3d8', '#bdb8ad', '#d0c4ab', '#c9cdcf'],
    'residential': ['#ddd7ca', '#cbc5b7', '#e8e3d8', '#d0c4ab'],
    'house': ['#dacfb9', '#e5dfcd', '#c6b79d', '#d4c8c1', '#c2c6c4'],
    'terrace': ['#dacfb9', '#e5dfcd', '#c6b79d', '#d4c8c1', '#b9b1a3'],
    'commercial': ['#93a7b1', '#aab8bf', '#74899a', '#c9cdca', '#b8b2a6'],
    'office': ['#8ea4b0', '#a3b4bd', '#6d8597'],
    'retail': ['#cdc6b8', '#bfc4c4', '#d8d0c0'],
    'industrial': ['#bcc0bd', '#a3abac', '#c9c4b6', '#8b979c'],
    'warehouse': ['#bcc0bd', '#a3abac', '#9aa6ad'],
    'storage_tank': ['#dfe1dd'],
    'roof': ['#8d979c'],
    'school': ['#e2d3b0', '#d8c7a3'],
    'kindergarten': ['#e9d7a8'],
    'hotel': ['#c9c0ae', '#9fb0ba'],
    'public': ['#d6d6d0'],
}
ROOFS = {
    'industrial': ['#7f9bad', '#9aa6ad', '#8aa0a8', '#b3b8b6'],
    'warehouse': ['#7f9bad', '#9aa6ad', '#b3b8b6'],
    'roof': ['#7d8a91', '#8f9a9f'],
    'storage_tank': ['#d0d3cf'],
}
ROOF_DEFAULT = ['#a9a59c', '#b4afa4', '#9d9a93', '#b8b6ae', '#8f9693']
HEIGHT_DEFAULT = {'house': 12, 'terrace': 12, 'apartments': 24, 'residential': 18, 'commercial': 16, 'office': 20,
                  'retail': 9, 'industrial': 11, 'warehouse': 10, 'storage_tank': 14, 'roof': 5, 'school': 14,
                  'kindergarten': 8, 'hotel': 30, 'public': 12, 'transportation': 8, 'transporation': 8,
                  'yes': 10}
LEVEL_M = 3.2


def rng(seed):
    return (seed * 2654435761) & 0xffffffff


def pick(lst, seed):
    return lst[rng(seed) % len(lst)]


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


def load():
    d = json.load(open(RAW))
    ways = {}
    for wid, tags, c in d['w']:
        xs, ys, x, y = [], [], 0, 0
        for k in range(0, len(c), 2):
            x += c[k]
            y += c[k + 1]
            xs.append(x / 10)
            ys.append(y / 10)
        gi, gj = local_to_grid(np.array(xs), np.array(ys))
        ways[wid] = (tags or {}, list(zip(gi.tolist(), gj.tolist())))
    return d, ways


def rings(members, ways):
    """Join a multipolygon's member ways into closed rings, by role."""
    out = {'outer': [], 'inner': []}
    for role in out:
        segs = [list(ways[r][1]) for r, ro in members if (ro or 'outer') == role and r in ways]
        while segs:
            ring = segs.pop()
            changed = True
            while ring[0] != ring[-1] and changed:
                changed = False
                for k, s in enumerate(segs):
                    if s[0] == ring[-1]:
                        ring += s[1:]
                    elif s[-1] == ring[-1]:
                        ring += s[::-1][1:]
                    elif s[-1] == ring[0]:
                        ring = s + ring[1:]
                    elif s[0] == ring[0]:
                        ring = s[::-1] + ring[1:]
                    else:
                        continue
                    segs.pop(k)
                    changed = True
                    break
            if len(ring) >= 4:
                out[role].append(ring)
    return out


def area_class(t):
    if t.get('natural') == 'water' or t.get('water') or t.get('leisure') == 'swimming_pool' or t.get('waterway') in ('riverbank', 'dock'):
        return 'water'
    if t.get('man_made') == 'pier':
        return 'pier'
    if t.get('leisure') in ('park', 'garden') or t.get('landuse') in ('grass', 'village_green', 'recreation_ground', 'greenfield', 'meadow') or t.get('natural') in ('grassland', 'scrub'):
        return 'grass'
    if t.get('landuse') == 'forest' or t.get('natural') == 'wood':
        return 'forest'
    if t.get('leisure') == 'pitch':
        return 'pitch'
    if t.get('leisure') == 'track':
        return 'track'
    if t.get('landuse') in ('construction', 'brownfield'):
        return 'construction'
    if t.get('amenity') in ('parking', 'motorcycle_parking', 'bicycle_parking') or t.get('parking'):
        return 'parking'
    if t.get('highway') == 'pedestrian' or (t.get('area') == 'yes' and t.get('highway')):
        return 'plaza'
    return None


AREA_ORDER = ['grass', 'construction', 'forest', 'parking', 'plaza', 'pitch', 'track', 'water', 'pier']


def main():
    d, ways = load()
    rels = d['r']

    # ---------------- ground ----------------
    img = Image.new('L', (W, D), G['urban'])
    dr = ImageDraw.Draw(img)
    areas = defaultdict(list)  # class -> list of (outer rings, inner rings)
    for wid, (t, p) in ways.items():
        if not t or len(p) < 4 or p[0] != p[-1] or 'building' in t or 'building:part' in t:
            continue
        if t.get('highway') and t.get('area') != 'yes' and t.get('highway') != 'pedestrian':
            continue
        c = area_class(t)
        if c:
            areas[c].append(([p], []))
    for rid, t, mem in rels:
        if t.get('type') != 'multipolygon' or 'building' in t:
            continue
        c = area_class(t)
        if c:
            r = rings(mem, ways)
            areas[c].append((r['outer'], r['inner']))
    for c in AREA_ORDER:
        for outer, inner in areas[c]:
            for ring in outer:
                dr.polygon(ring, fill=G[c])
            for ring in inner:
                dr.polygon(ring, fill=G['urban'])

    # roads: sidewalk band first, then carriageway, then paths, then the light rail lawn
    roads = []
    for wid, (t, p) in ways.items():
        hw = t.get('highway')
        if not hw or hw not in ROAD_W or t.get('area') == 'yes' or t.get('tunnel') in ('yes', 'building_passage'):
            continue
        if num(t.get('layer')) is not None and num(t.get('layer')) < 0:
            continue
        w = num(t.get('width')) or (num(t.get('lanes')) * 3.4 + 2 if num(t.get('lanes')) else ROAD_W[hw])
        roads.append((hw, w, p))
    major = [r for r in roads if r[0] not in ROAD_G and r[0] != 'service']
    for hw, w, p in major:
        dr.line(p, fill=G['sidewalk'], width=int(round(w + 6)), joint='curve')
    for hw, w, p in roads:
        if hw not in ROAD_G:
            dr.line(p, fill=G['road'], width=max(1, int(round(w))), joint='curve')
    for hw, w, p in roads:
        if hw in ROAD_G:
            dr.line(p, fill=G[ROAD_G[hw]], width=max(1, int(round(w))), joint='curve')
    rails = []
    for wid, (t, p) in ways.items():
        if t.get('railway') in ('light_rail', 'tram') and t.get('tunnel') != 'yes' and (num(t.get('layer')) or 0) >= 0:
            dr.line(p, fill=G['tramlawn'], width=7, joint='curve')
            rails.append([[round(a, 1), round(b, 1)] for a, b in p])
        elif t.get('railway') == 'platform' and len(p) >= 4 and p[0] == p[-1]:
            dr.polygon(p, fill=G['plaza'])
    ground = np.array(img, dtype=np.uint8)

    # ---------------- buildings ----------------
    palette = ['#000000']
    pal_ix = {}

    def ci(hexc):
        if hexc not in pal_ix:
            pal_ix[hexc] = len(palette)
            palette.append(hexc)
        return pal_ix[hexc]

    shapes = []  # (id, tags, outer rings, inner rings, is_part)
    for wid, (t, p) in ways.items():
        if ('building' in t or 'building:part' in t) and len(p) >= 4 and p[0] == p[-1]:
            if t.get('building') in ('no',):
                continue
            shapes.append((wid, t, [p], [], 'building:part' in t))
    for rid, t, mem in rels:
        if t.get('type') == 'multipolygon' and ('building' in t or 'building:part' in t):
            r = rings(mem, ways)
            shapes.append((rid, t, r['outer'], r['inner'], 'building:part' in t))

    def mask_of(outer, inner):
        pts = [q for ring in outer for q in ring]
        i0 = max(0, int(math.floor(min(a for a, b in pts))) - 1)
        j0 = max(0, int(math.floor(min(b for a, b in pts))) - 1)
        i1 = min(W, int(math.ceil(max(a for a, b in pts))) + 2)
        j1 = min(D, int(math.ceil(max(b for a, b in pts))) + 2)
        if i1 <= i0 or j1 <= j0:
            return None
        m = Image.new('1', (i1 - i0, j1 - j0), 0)
        md = ImageDraw.Draw(m)
        for ring in outer:
            md.polygon([(a - i0, b - j0) for a, b in ring], fill=1, outline=1)
        for ring in inner:
            md.polygon([(a - i0, b - j0) for a, b in ring], fill=0, outline=0)
        return i0, j0, np.array(m, dtype=bool)

    partmask = np.zeros((D, W), bool)
    masks = {}
    for s in shapes:
        mk = mask_of(s[2], s[3])
        masks[s[0]] = mk
        if mk and s[4]:
            i0, j0, m = mk
            partmask[j0:j0 + m.shape[0], i0:i0 + m.shape[1]] |= m

    columns = defaultdict(list)  # cell index -> list of (z0, z1, wall, roof, order)
    stats = Counter()
    labels = []
    for order, (sid, t, outer, inner, is_part) in enumerate(shapes):
        mk = masks[sid]
        if not mk:
            continue
        i0, j0, m = mk
        m = m.copy()
        if not is_part:
            m &= ~partmask[j0:j0 + m.shape[0], i0:i0 + m.shape[1]]
        if not m.any():
            continue
        btype = t.get('building') if t.get('building') not in (None, 'yes') else ('yes' if not is_part else 'yes')
        h = num(t.get('height'))
        lv = num(t.get('building:levels'))
        mn = num(t.get('min_height'))
        if mn is None and num(t.get('building:min_level')) is not None:
            mn = num(t.get('building:min_level')) * LEVEL_M
        mn = mn or 0.0
        roof_h = num(t.get('roof:height'))
        if roof_h is None and num(t.get('roof:levels')):
            roof_h = num(t.get('roof:levels')) * LEVEL_M
        if h is not None:
            stats['height tag'] += 1
        elif lv is not None:
            h = lv * LEVEL_M + (roof_h or 0)
            stats['levels tag'] += 1
        else:
            base = HEIGHT_DEFAULT.get(btype, 10)
            h = base + LEVEL_M * ((rng(sid) % 3) - 1) if base >= 10 else base
            stats['estimated'] += 1
        h = max(h, mn + 1)
        shape = t.get('roof:shape', 'flat')
        if shape in ('pyramidal', 'hipped', 'gabled', 'dome', 'round', 'onion', 'cone') and not roof_h:
            roof_h = min(h - mn, max(2.0, (h - mn) * 0.25))
        if shape in ('flat', None) or not roof_h:
            roof_h = 0
        wall = colour(t.get('building:colour')) or pick(WALLS.get(btype, WALLS['apartments']), sid)
        roof = colour(t.get('roof:colour')) or (pick(ROOFS[btype], sid + 7) if btype in ROOFS else pick(ROOF_DEFAULT, sid + 3))
        wc, rc = ci(wall), ci(roof)
        top = np.full(m.shape, h - roof_h, dtype=np.float32)
        if roof_h > 0:
            e = distance_transform_edt(np.pad(m, 1))[1:-1, 1:-1]
            top = top + roof_h * np.clip(e / max(1.0, e.max()), 0, 1)
        jj, ii = np.nonzero(m)
        z0 = int(round(mn))
        for j, i, zt in zip((jj + j0).tolist(), (ii + i0).tolist(), top[jj, ii].tolist()):
            z1 = max(z0 + 1, int(round(zt)))
            columns[j * W + i].append((z0, z1, wc, rc, order))
        name = t.get('name')
        if name:
            cx, cy = float(ii.mean() + i0 + .5), float(jj.mean() + j0 + .5)
            labels.append({'name': name, 'i': round(cx, 1), 'j': round(cy, 1), 'h': round(h, 1), 'area': int(m.sum()),
                           'kind': t.get('amenity') or t.get('shop') or btype})

    nrun = np.zeros(W * D, np.uint8)
    runs = bytearray()
    for cell in sorted(columns):
        rs = sorted(columns[cell], key=lambda r: (r[0], -r[4]))
        merged = []
        for z0, z1, wc, rc, o in rs:
            if merged and z0 < merged[-1][1]:
                if z1 <= merged[-1][1]:
                    continue
                z0 = merged[-1][1]
            if merged and z0 == merged[-1][1] and merged[-1][2] == wc:
                merged[-1][1] = z1
                merged[-1][3] = rc
            else:
                merged.append([z0, z1, wc, rc])
        nrun[cell] = len(merged)
        for z0, z1, wc, rc in merged:
            runs += struct.pack('<HHBB', z0, z1, wc, rc)
    building_cells = nrun > 0
    # a label sits on the tallest point of its building (the named 85 Sky Tower outline is only the 50 m podium)
    top = np.zeros(W * D, np.float32)
    for cell, rs in columns.items():
        top[cell] = max(r[1] for r in rs)
    top = top.reshape(D, W)
    for l in labels:
        r = int(max(2, min(60, math.sqrt(l['area']) / 2)))
        ci_, cj_ = int(l['i']), int(l['j'])
        win = top[max(0, cj_ - r):cj_ + r + 1, max(0, ci_ - r):ci_ + r + 1]
        if win.size:
            l['h'] = float(max(l['h'], win.max()))
    stats['building columns'] = int(building_cells.sum())
    stats['runs'] = len(runs) // 6

    # ---------------- trees ----------------
    occupied = building_cells.reshape(D, W)
    trees = []

    def add_tree(i, j, kind):
        ii, jj = int(i), int(j)
        if 0 <= ii < W and 0 <= jj < D and not occupied[jj, ii] and ground[jj, ii] not in (G['water'], G['road'], G['tramlawn']):
            trees.append([round(i, 1), round(j, 1), kind])
            occupied[max(0, jj - 2):jj + 3, max(0, ii - 2):ii + 3] = True

    for x, y, t in d['n']:
        if t.get('natural') == 'tree':
            gi, gj = local_to_grid(x / 10, y / 10)
            add_tree(float(gi), float(gj), 0)
    for wid, (t, p) in ways.items():
        if t.get('natural') == 'tree_row':
            for (a, b), (c2, e2) in zip(p, p[1:]):
                L = math.hypot(c2 - a, e2 - b)
                for k in range(int(L // 7) + 1):
                    f = k * 7 / max(L, 1e-6)
                    add_tree(a + (c2 - a) * f, b + (e2 - b) * f, 1)
    green = np.isin(ground, [G['grass'], G['forest']])
    step = 8
    for j in range(2, D - 2, step):
        for i in range(2, W - 2, step):
            s = rng(i * 7919 + j)
            ii, jj = i + (s % 5) - 2, j + ((s >> 8) % 5) - 2
            if green[jj, ii] and (ground[jj, ii] == G['forest'] or (s >> 16) % 3 != 0):
                add_tree(ii + .5, jj + .5, 2 if ground[jj, ii] == G['forest'] else 1)
    stats['trees'] = len(trees)

    # ---------------- stations ----------------
    for x, y, t in d['n']:
        if t.get('name') and (t.get('railway') in ('station', 'halt', 'tram_stop') or t.get('public_transport') == 'station'):
            gi, gj = local_to_grid(x / 10, y / 10)
            if 0 <= gi < W and 0 <= gj < D:
                labels.append({'name': t['name'], 'i': round(float(gi), 1), 'j': round(float(gj), 1), 'h': 4, 'area': 0,
                               'kind': 'station'})
    labels = [l for l in labels if 0 <= l['i'] < W and 0 <= l['j'] < D]

    header = {
        'W': W, 'D': D, 'theta_deg': math.degrees(THETA), 'ground': GROUND, 'palette': palette,
        'labels': labels, 'trees': trees, 'rails': rails, 'nruns': len(runs) // 6,
        'centre': {'lat': 22.605156, 'lon': 120.300962},
        'stats': dict(stats),
    }
    hb = json.dumps(header, ensure_ascii=False, separators=(',', ':')).encode()
    blob = struct.pack('<I', len(hb)) + hb + ground.tobytes() + nrun.tobytes() + bytes(runs)
    import os
    os.makedirs('docs/data', exist_ok=True)
    with open(OUT, 'wb') as f:
        f.write(gzip.compress(blob, 9))
    import base64
    with open('docs/data/city.txt', 'w') as f:  # the artifact host serves text, not .bin
        f.write(base64.b64encode(open(OUT, 'rb').read()).decode())
    print(json.dumps(dict(stats), ensure_ascii=False))
    print('palette', len(palette), 'labels', len(labels), 'rails', len(rails), 'raw', len(blob), 'gz', os.path.getsize(OUT))
    # debug preview: top-down map
    pal = np.array([[201, 194, 178], [93, 95, 99], [184, 176, 163], [127, 163, 90], [61, 127, 166], [107, 93, 82],
                    [138, 138, 136], [95, 158, 90], [93, 138, 69], [179, 154, 119], [155, 143, 128], [140, 90, 80],
                    [194, 176, 138], [181, 85, 63], [210, 201, 184], [110, 158, 78]], np.uint8)
    rgb = pal[ground]
    hmax = np.zeros(W * D, np.float32)
    off = 0
    for cell in np.nonzero(nrun)[0]:
        for k in range(nrun[cell]):
            z1 = struct.unpack_from('<H', runs, off + 2)[0]
            hmax[cell] = max(hmax[cell], z1)
            off += 6
    hm = hmax.reshape(D, W)
    shade = np.clip(hm / 120, 0, 1)[..., None]
    rgb = np.where(hm[..., None] > 0, (np.array([240, 120, 60]) * (0.35 + 0.65 * shade)).astype(np.uint8), rgb)
    for tr in trees:
        rgb[int(tr[1]), int(tr[0])] = [40, 100, 40]
    os.makedirs('data/debug', exist_ok=True)
    Image.fromarray(rgb).save('data/debug/topdown.png')


if __name__ == '__main__':
    main()
