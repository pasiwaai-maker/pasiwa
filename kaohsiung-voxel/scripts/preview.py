"""Decode the chunk files back into a top-down map (checks the format; writes data/debug/preview.png)."""
import base64, gzip, json, struct, sys
import numpy as np
from PIL import Image
D_ = '../docs/kaohsiung-voxel/data/'
meta = json.load(open(D_ + 'meta.json'))
W, D, T = meta['W'], meta['D'], meta['TILE']
S = int(sys.argv[1]) if len(sys.argv) > 1 else 4          # metres per output pixel
gpal = {'urban': (205, 198, 182), 'road': (85, 88, 92), 'sidewalk': (189, 179, 163), 'grass': (134, 169, 92),
        'water': (47, 122, 160), 'tramlawn': (109, 162, 76), 'forest': (90, 135, 66), 'zebra': (240, 240, 240),
        'yellowline': (230, 190, 40), 'whiteline': (235, 235, 235), 'industrial': (170, 168, 160)}
gp = np.array([gpal.get(g, (180, 170, 150)) for g in meta['ground']], np.uint8)
pal = np.array([tuple(int(c[k:k + 2], 16) for k in (1, 3, 5)) for c in meta['palette']], np.uint8)
img = np.zeros((D // S, W // S, 3), np.uint8)
for ci, cj, name, _ in meta['chunks']:
    raw = gzip.decompress(base64.b64decode(open(D_ + name).read()))
    hl = struct.unpack('<I', raw[:4])[0]; hdr = json.loads(raw[4:4 + hl]); body = raw[4 + hl:]
    for ti, tj, off, ln in hdr['tiles']:
        b = body[off:off + ln]
        g = np.frombuffer(b[:65536], np.uint8).reshape(T, T)
        idx = np.frombuffer(b[65536:196608], '<u2').reshape(T, T)
        n = struct.unpack('<H', b[196608:196610])[0]; p = 196610
        top = np.zeros(n + 1); col = np.zeros((n + 1, 3), np.uint8)
        for k in range(n):
            m = b[p]; p += 1
            for r in range(m):
                z0, z1, wc, rc, st = struct.unpack('<HHBBB', b[p:p + 7]); p += 7
                if z1 >= top[k + 1]:
                    top[k + 1] = z1; col[k + 1] = pal[rc]
        rgb = gp[g].astype(np.float32)
        hm = top[idx]
        shade = (0.55 + 0.45 * np.clip(hm / 60, 0, 1))[..., None]
        rgb = np.where(idx[..., None] > 0, col[idx] * shade, rgb)
        img[tj * T // S:(tj + 1) * T // S, ti * T // S:(ti + 1) * T // S] = rgb[::S, ::S].astype(np.uint8)
Image.fromarray(img).save('data/debug/preview.png')
print(img.shape)
