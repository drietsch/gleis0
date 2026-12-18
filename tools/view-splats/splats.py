#!/usr/bin/env python3
"""Gleis Null · View: Gaussian splats of the Stieglbahn corridor from open data.

Turns the Land Salzburg 1 m surface model (DOM), terrain model (DGM) and the
basemap.at orthophoto into a 3D Tiles 1.1 tileset of Gaussian splats
(glTF KHR_gaussian_splatting + KHR_gaussian_splatting_compression_spz_2) that
CesiumJS 1.148 streams with level of detail.

  python splats.py prep      --dom dom_50101.tif --dgm dgm_50101.tif --work WORKDIR
  python splats.py prep-fine --work WORKDIR        # 0.25 m colour near the track and stations
  python splats.py build     --work WORKDIR --out ../../view/data/splats

Needs: numpy, pyproj, tifffile, imagecodecs, pillow.
Data: DOM/DGM © Land Salzburg (CC BY 4.0); orthophoto © basemap.at (CC BY 4.0).
"""
import argparse, gzip, io, json, math, os, struct, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor

import numpy as np

# ── Region ──────────────────────────────────────────────────────────────────
# MGI / Austria GK M31 (EPSG:31258). The source rasters are 1 m cells whose
# upper-left cell centre is (422500.25, 302499.75).
SRC_X0, SRC_Y0 = 422500.25, 302499.75
# Region: the track's bounding box plus ~1.4 km, as whole source cells.
R_COL0, R_ROW0 = 2495, 4880             # upper-left cell of the region
R_W, R_H = 2816, 3200                   # metres = cells (8 tiles of 352 x 400)
LEVELS = 4                              # spacing 8, 4, 2, 1 m; level 4 adds photo detail
TILE_W, TILE_H = 352, 400               # cells per tile at levels 0-2
SW, SH = 88, 100                        # the 1 m level and photo detail use small tiles, so that
                                        # Cesium judges their distance per 88 x 100 m, not per 352 x 400 m
DETAIL = 170                            # full 1 m detail only within this distance of the track
FINE = 150                              # photo detail (0.25 m colour, level 4) within this distance
STOP_FINE = 260                         # … and within this distance of each station's look-at point
FINE_Z = 19                             # orthophoto zoom for it (~0.2 m pixels here)
SUB = 4                                 # fine colour samples per metre
FINE_RANGE = 0.15                       # a disc covers an area (plus its tail) whose colour range is below this
FAR_TRACK = 200                         # beyond this, flat areas merge even when their colour varies

def cell_x(col): return SRC_X0 + col    # GK easting of a source cell centre
def cell_y(row): return SRC_Y0 - row    # GK northing

# ── Geodesy ─────────────────────────────────────────────────────────────────
_tf = None
def gk_to_lonlat(x, y):
    """GK M31 → WGS84 lon/lat (deg), MGI→WGS84 (3) Helmert, ~1.5 m."""
    global _tf
    if _tf is None:
        from pyproj.transformer import TransformerGroup
        _tf = TransformerGroup('EPSG:31258', 'EPSG:4326', always_xy=True).transformers[0]
    return _tf.transform(x, y)

A_WGS, F_WGS = 6378137.0, 1 / 298.257223563
E2 = F_WGS * (2 - F_WGS)

def lonlat_to_ecef(lon, lat, h):
    lon, lat = np.radians(lon), np.radians(lat)
    sl, cl = np.sin(lat), np.cos(lat)
    n = A_WGS / np.sqrt(1 - E2 * sl * sl)
    return ((n + h) * cl * np.cos(lon), (n + h) * cl * np.sin(lon), (n * (1 - E2) + h) * sl)

def enu_frame(lon0, lat0, h0):
    """Origin (ECEF) and rotation rows (east, north, up) of a local ENU frame."""
    o = np.array(lonlat_to_ecef(lon0, lat0, h0), dtype=np.float64)
    lo, la = math.radians(lon0), math.radians(lat0)
    e = np.array([-math.sin(lo), math.cos(lo), 0.0])
    n = np.array([-math.sin(la) * math.cos(lo), -math.sin(la) * math.sin(lo), math.cos(la)])
    u = np.array([math.cos(la) * math.cos(lo), math.cos(la) * math.sin(lo), math.sin(la)])
    return o, np.stack([e, n, u])

# ── prep: crop rasters, fetch + resample the orthophoto ─────────────────────
ORTHO_URL = 'https://mapsneu.wien.gv.at/basemap/bmaporthofoto30cm/normal/google3857/{z}/{y}/{x}.jpeg'
ORTHO_Z = 18

def merc_px(lon, lat, z):
    n = 256 * 2 ** z
    x = (np.asarray(lon) + 180.0) / 360.0 * n
    s = np.sin(np.radians(lat))
    y = (0.5 - np.log((1 + s) / (1 - s)) / (4 * np.pi)) * n
    return x, y

def fetch_tile(args):
    z, x, y, path = args
    if os.path.exists(path):
        return path, True
    req = urllib.request.Request(ORTHO_URL.format(z=z, x=x, y=y), headers={'User-Agent': 'gleis0-view-splat-builder/1.0'})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read()
            with open(path, 'wb') as f:
                f.write(data)
            return path, True
        except Exception:
            time.sleep(1.5 * (attempt + 1))
    return path, False

def cmd_prep(a):
    import tifffile
    from PIL import Image
    os.makedirs(a.work, exist_ok=True)
    win = (slice(R_ROW0, R_ROW0 + R_H), slice(R_COL0, R_COL0 + R_W))
    for name, src in (('dom', a.dom), ('dgm', a.dgm)):
        out = os.path.join(a.work, name + '.npy')
        if not os.path.exists(out):
            print('crop', name, '…', flush=True)
            np.save(out, np.ascontiguousarray(tifffile.imread(src)[win]).astype(np.float32))
    # Orthophoto tiles covering the region (+ margin).
    xs = np.array([cell_x(R_COL0) - 20, cell_x(R_COL0 + R_W) + 20])
    ys = np.array([cell_y(R_ROW0) + 20, cell_y(R_ROW0 + R_H) - 20])
    gx, gy = np.meshgrid(xs, ys)
    lon, lat = gk_to_lonlat(gx.ravel(), gy.ravel())
    px, py = merc_px(lon, lat, ORTHO_Z)
    tx0, tx1 = int(px.min() // 256), int(px.max() // 256)
    ty0, ty1 = int(py.min() // 256), int(py.max() // 256)
    tdir = os.path.join(a.work, f'ortho{ORTHO_Z}')
    os.makedirs(tdir, exist_ok=True)
    jobs = [(ORTHO_Z, x, y, os.path.join(tdir, f'{x}_{y}.jpg')) for y in range(ty0, ty1 + 1) for x in range(tx0, tx1 + 1)]
    print(f'orthophoto: {len(jobs)} tiles z{ORTHO_Z}', flush=True)
    with ThreadPoolExecutor(6) as ex:
        bad = [p for p, ok in ex.map(fetch_tile, jobs) if not ok]
    if bad:
        sys.exit(f'{len(bad)} tiles failed, rerun prep')
    mosaic = np.zeros(((ty1 - ty0 + 1) * 256, (tx1 - tx0 + 1) * 256, 3), np.uint8)
    for z, x, y, p in jobs:
        mosaic[(y - ty0) * 256:(y - ty0 + 1) * 256, (x - tx0) * 256:(x - tx0 + 1) * 256] = np.asarray(Image.open(p).convert('RGB'))
    # Resample into the region grid: 2x2 samples per 1 m cell, averaged.
    # dx/dy: measured residual shift (m) between DOM and orthophoto.
    rgb = np.zeros((R_H, R_W, 3), np.float32)
    cols = np.arange(R_W)
    for r0 in range(0, R_H, 200):
        rows = np.arange(r0, min(R_H, r0 + 200))
        acc = np.zeros((len(rows), R_W, 3), np.float32)
        for ox in (-0.25, 0.25):
            for oy in (-0.25, 0.25):
                X = cell_x(R_COL0 + cols)[None, :] + ox + a.dx
                Y = cell_y(R_ROW0 + rows)[:, None] + oy + a.dy
                X, Y = np.broadcast_arrays(X, Y)
                lon, lat = gk_to_lonlat(X.ravel(), Y.ravel())
                px, py = merc_px(lon, lat, ORTHO_Z)
                px = px - tx0 * 256 - 0.5; py = py - ty0 * 256 - 0.5
                acc += bilinear(mosaic, px, py).reshape(len(rows), R_W, 3)
        rgb[rows] = acc / 4
    np.save(os.path.join(a.work, 'rgb.npy'), np.clip(rgb, 0, 255).astype(np.uint8))
    Image.fromarray(np.clip(rgb[::4, ::4], 0, 255).astype(np.uint8)).save(os.path.join(a.work, 'rgb_preview.jpg'))
    print('prep done', flush=True)

def cmd_prep_fine(a):
    """0.25 m colour from zoom-19 orthophoto tiles, for the 8 m blocks within
    FINE of the track: work/rgb4.npy (zeros elsewhere) and work/fine8.npy."""
    from PIL import Image
    x_left, y_top = cell_x(R_COL0) - 0.5, cell_y(R_ROW0) + 0.5
    m8 = fine_distance(x_left, y_top) <= a.fine + 12
    br, bc = np.nonzero(m8)
    # corners of every block (top-left, top-right, bottom-left, bottom-right) in z19 pixels;
    # inside an 8 m block the projection is affine to well below a millimetre
    cx = np.concatenate([bc * 8, bc * 8 + 8, bc * 8, bc * 8 + 8]).astype(float)
    cy = np.concatenate([br * 8, br * 8, br * 8 + 8, br * 8 + 8]).astype(float)
    lon, lat = gk_to_lonlat(x_left + cx, y_top - cy)
    px, py = merc_px(np.asarray(lon), np.asarray(lat), FINE_Z)
    px = px.reshape(4, -1).T; py = py.reshape(4, -1).T          # (blocks, corner)
    need = set()
    for x0, x1, y0, y1 in zip((px.min(1) - 2) // 256, (px.max(1) + 2) // 256, (py.min(1) - 2) // 256, (py.max(1) + 2) // 256):
        for ty in range(int(y0), int(y1) + 1):
            for tx in range(int(x0), int(x1) + 1):
                need.add((tx, ty))
    tdir = os.path.join(a.work, f'ortho{FINE_Z}')
    os.makedirs(tdir, exist_ok=True)
    jobs = [(FINE_Z, x, y, os.path.join(tdir, f'{x}_{y}.jpg')) for x, y in sorted(need)]
    print(f'orthophoto: {len(jobs)} tiles z{FINE_Z} for {len(br)} blocks', flush=True)
    with ThreadPoolExecutor(6) as ex:
        bad = [p for p, ok in ex.map(fetch_tile, jobs) if not ok]
    if bad:
        sys.exit(f'{len(bad)} tiles failed, rerun prep-fine')
    tx0 = min(t[0] for t in need); ty0 = min(t[1] for t in need)
    tx1 = max(t[0] for t in need); ty1 = max(t[1] for t in need)
    mosaic = np.zeros(((ty1 - ty0 + 1) * 256, (tx1 - tx0 + 1) * 256, 3), np.uint8)
    for z, x, y, p in jobs:
        mosaic[(y - ty0) * 256:(y - ty0 + 1) * 256, (x - tx0) * 256:(x - tx0 + 1) * 256] = np.asarray(Image.open(p).convert('RGB'))
    px -= tx0 * 256 + 0.5; py -= ty0 * 256 + 0.5
    out = np.lib.format.open_memmap(os.path.join(a.work, 'rgb4.npy'), 'w+', np.uint8, (R_H * SUB, R_W * SUB, 3))
    n = 8 * SUB
    acc = np.zeros((n, n, 3), np.float32)
    u = (np.arange(n) + 0.5) / n
    offs = [(ox / n, oy / n) for ox in (-0.25, 0.25) for oy in (-0.25, 0.25)]
    for i in range(0, len(br), 512):
        sl = slice(i, i + 512)
        res = np.zeros((len(br[sl]), n, n, 3), np.float32)
        for ox, oy in offs:
            U = (u + ox)[None, None, :]; V = (u + oy)[None, :, None]
            def lerp(c):
                c = c[sl][:, :, None, None]
                top = c[:, 0] + (c[:, 1] - c[:, 0]) * U
                bot = c[:, 2] + (c[:, 3] - c[:, 2]) * U
                return top + (bot - top) * V
            X, Y = lerp(px), lerp(py)
            res += bilinear_u8(mosaic, X.ravel(), Y.ravel()).reshape(res.shape)
        res = np.clip(res / len(offs) + 0.5, 0, 255).astype(np.uint8)
        for j, (r_, c_) in enumerate(zip(br[sl], bc[sl])):
            out[r_ * n:(r_ + 1) * n, c_ * n:(c_ + 1) * n] = res[j]
    out.flush()
    np.save(os.path.join(a.work, 'fine8.npy'), m8)
    print('prep-fine done', flush=True)

def bilinear_u8(img, px, py):
    """Bilinear lookup without converting the whole image to float."""
    h, w = img.shape[:2]
    x0 = np.clip(np.floor(px).astype(np.int64), 0, w - 2); y0 = np.clip(np.floor(py).astype(np.int64), 0, h - 2)
    fx = np.clip(px - x0, 0, 1)[:, None].astype(np.float32); fy = np.clip(py - y0, 0, 1)[:, None].astype(np.float32)
    g = lambda yy, xx: img[yy, xx].astype(np.float32)
    return (g(y0, x0) * (1 - fx) * (1 - fy) + g(y0, x0 + 1) * fx * (1 - fy)
            + g(y0 + 1, x0) * (1 - fx) * fy + g(y0 + 1, x0 + 1) * fx * fy)

def bilinear(img, px, py):
    h, w = img.shape[:2]
    x0 = np.clip(np.floor(px).astype(int), 0, w - 2); y0 = np.clip(np.floor(py).astype(int), 0, h - 2)
    fx = np.clip(px - x0, 0, 1)[:, None]; fy = np.clip(py - y0, 0, 1)[:, None]
    i = img.astype(np.float32)
    return (i[y0, x0] * (1 - fx) * (1 - fy) + i[y0, x0 + 1] * fx * (1 - fy)
            + i[y0 + 1, x0] * (1 - fx) * fy + i[y0 + 1, x0 + 1] * fx * fy)

# ── build: splats per level and tile ────────────────────────────────────────
SUN = np.array([0.34, -0.94, 0.0])          # horizontal direction towards the midday sun (SSW)
PLASTER = np.array([0.80, 0.77, 0.71])      # typical Salzburg facade

def block(a, k, fn='mean'):
    if k == 1:
        return a
    h, w = a.shape[:2]
    b = a[:h - h % k, :w - w % k].reshape(h // k, k, w // k, k, *a.shape[2:])
    return getattr(b, fn)(axis=(1, 3))

def box3(a):
    p = np.pad(a, 1, mode='edge')
    return sum(p[i:i + a.shape[0], j:j + a.shape[1]] for i in range(3) for j in range(3)) / 9.0

def quat_from_basis(c0, c1, c2):
    """Rotation matrices with columns c0, c1, c2 (N x 3 each) → unit quaternions (x, y, z, w)."""
    m = np.stack([c0, c1, c2], axis=2)          # m[:, i, j]: component i of column j
    m00, m11, m22 = m[:, 0, 0], m[:, 1, 1], m[:, 2, 2]
    tr = m00 + m11 + m22
    case = np.argmax(np.stack([tr, m00, m11, m22], 1), axis=1)
    q = np.zeros((len(m), 4))
    def sel(c, s, w, x, y, z):
        k = case == c
        q[k, 0], q[k, 1], q[k, 2], q[k, 3] = x[k] / s[k], y[k] / s[k], z[k] / s[k], w[k] / s[k]
    s0 = np.sqrt(np.maximum(1e-12, 1 + tr)) * 2
    s1 = np.sqrt(np.maximum(1e-12, 1 + m00 - m11 - m22)) * 2
    s2 = np.sqrt(np.maximum(1e-12, 1 + m11 - m00 - m22)) * 2
    s3 = np.sqrt(np.maximum(1e-12, 1 + m22 - m00 - m11)) * 2
    g = lambda i, j: m[:, i, j]
    sel(0, s0, s0 * s0 / 4, g(2, 1) - g(1, 2), g(0, 2) - g(2, 0), g(1, 0) - g(0, 1))
    sel(1, s1, g(2, 1) - g(1, 2), s1 * s1 / 4, g(0, 1) + g(1, 0), g(0, 2) + g(2, 0))
    sel(2, s2, g(0, 2) - g(2, 0), g(0, 1) + g(1, 0), s2 * s2 / 4, g(1, 2) + g(2, 1))
    sel(3, s3, g(1, 0) - g(0, 1), g(0, 2) + g(2, 0), g(1, 2) + g(2, 1), s3 * s3 / 4)
    return q / np.linalg.norm(q, axis=1, keepdims=True)

COUNTS, TAGLEVEL = {}, [0]                   # splat counts per (level, kind), for the build report

class Splats:
    def __init__(self):
        self.p, self.c, self.s, self.q, self.a = [], [], [], [], []
    def add(self, pos, col, scl, quat, alpha, tag='?'):
        COUNTS[(TAGLEVEL[0], tag)] = COUNTS.get((TAGLEVEL[0], tag), 0) + len(pos)
        self.p.append(pos); self.c.append(col); self.s.append(scl); self.q.append(quat); self.a.append(alpha)
    def cat(self):
        return [np.concatenate(v) for v in (self.p, self.c, self.s, self.q, self.a)]

def level_rasters(dom, dgm, rgb, k):
    """Rasters at spacing k metres; a block with any no-data cell is no-data."""
    bad = block(((dom < -1000) | (dgm < -1000)).astype(np.uint8), k, 'max') > 0
    D = block(dom, k); G = block(dgm, k, 'min'); C = block(rgb.astype(np.float32) / 255.0, k)
    D[bad] = -9999; G[bad] = -9999
    return D, G, C

def classify(D, G, C, d):
    """Vegetation mask: raised and rough over an area (canopies), not just
    along a line (roof edges). Green canopies need moderate roughness; grey or
    shaded ones strong roughness, and never bluish (solar-panel roofs)."""
    nd = D - G
    r, g, b = C[..., 0], C[..., 1], C[..., 2]
    green = (g > r * 1.03) & (g >= b * 0.97)
    dev = np.abs(D - box3(D)); u = max(1.0, d / 2)
    area_s = box3(box3((dev > 0.3 * u).astype(np.float32)))     # share of rough cells around (5x5)
    area_l = box3(box3((dev > 0.7 * u).astype(np.float32)))
    grey = (area_l > 0.5) & (g >= r * 0.95) & (b < g * 1.02) & (nd > 2.5)
    veg = (nd > 1.5) & ((green & (area_s > 0.42)) | grey)
    veg = box3(veg.astype(np.float32)) > 0.45          # tidy speckle
    return veg & (nd > 1.2), nd

def maxfilt(a, r):
    """Max over a (2r+1) square window (separable)."""
    out = a.copy()
    for ax in (0, 1):
        p = np.pad(out, [(r, r) if i == ax else (0, 0) for i in range(a.ndim)], mode='edge')
        n = a.shape[ax]
        out = np.max(np.stack([np.take(p, range(i, i + n), axis=ax) for i in range(2 * r + 1)]), axis=0)
    return out

def box3c(a):
    return np.stack([box3(a[..., i]) for i in range(a.shape[-1])], -1)

def splats_for_tile(k, r0, c0, th, tw, R, dist8, edge_fade, rgb4=None, fine8=None):
    """Splats of one tile of th x tw cells at spacing k m, from cell (r0, c0):
    surface discs (flat, even areas merged into larger ones), walls and tree
    volume. With rgb4 (k = 1), cells near the track take their colour from the
    0.25 m orthophoto and split into 0.5 m / 0.25 m discs where it has detail."""
    D, G, C, veg, nd = R
    TILE_H, TILE_W = th, tw
    # one-cell halo for gradients and neighbours
    rs, cs = slice(max(0, r0 - 1), min(D.shape[0], r0 + TILE_H + 1)), slice(max(0, c0 - 1), min(D.shape[1], c0 + TILE_W + 1))
    hr, hc = r0 - rs.start, c0 - cs.start
    Dt, Gt, Ct, Vt = D[rs, cs], G[rs, cs], C[rs, cs], veg[rs, cs]
    inner = (slice(hr, hr + TILE_H), slice(hc, hc + TILE_W))
    rows, cols = np.mgrid[0:TILE_H, 0:TILE_W]
    # region-local metric coordinates of cell centres (grid east, grid north)
    ex = (c0 + cols + 0.5) * k; ny = -(r0 + rows + 0.5) * k
    h = Dt[inner]; v = Vt[inner]; col = Ct[inner]
    valid = h > -1000
    out = Splats()

    # surface normal from a smoothed surface; discontinuities get flat discs
    Ds = box3(Dt)
    gx = (np.roll(Ds, -1, 1) - np.roll(Ds, 1, 1)) / (2 * k)
    gy = -(np.roll(Ds, -1, 0) - np.roll(Ds, 1, 0)) / (2 * k)
    gx, gy = gx[inner], gy[inner]
    pad = np.pad(Dt, 1, mode='edge')
    P = (slice(hr + 1, hr + 1 + TILE_H), slice(hc + 1, hc + 1 + TILE_W))
    neigh = {  # neighbour heights: east, west, north, south
        'e': pad[P[0], P[1].start + 1:P[1].stop + 1], 'w': pad[P[0], P[1].start - 1:P[1].stop - 1],
        'n': pad[P[0].start - 1:P[0].stop - 1, P[1]], 's': pad[P[0].start + 1:P[0].stop + 1, P[1]]}
    drop = np.max(np.stack([h - neigh[s_] for s_ in 'ewns']), axis=0)
    edge = drop > max(1.0 * k, 1.2)
    n = np.stack([-gx, -gy, np.ones_like(gx)], -1)
    n[edge] = (0, 0, 1)
    n /= np.linalg.norm(n, axis=-1, keepdims=True)
    slope_cos = n[..., 2]
    # distance to the track (8 m raster) at each cell centre
    di = dist8[np.clip(((r0 + rows + 0.5) * k / 8).astype(int), 0, dist8.shape[0] - 1),
               np.clip(((c0 + cols + 0.5) * k / 8).astype(int), 0, dist8.shape[1] - 1)]
    wall_side = np.zeros_like(valid)
    for s_ in 'ewns':
        wall_side |= np.abs(h - neigh[s_]) > max(1.0 * k, 1.2)
    plain = valid & ~wall_side & ~v
    # small bumps (roof fittings, panel rows, cars) lie flat: the 1 m surface
    # model only blurs them, and the photo already shows them
    hs = Ds[inner]
    hf = np.where((np.abs(h - hs) < 1.1) & ~wall_side & ~v, hs, h)

    def blocks(a, b):
        return a.reshape(TILE_H // b, b, TILE_W // b, b, *a.shape[2:])

    # fine colour: 0.25 m pixels of this tile, and their local contrast
    fz = np.zeros_like(valid)
    if rgb4 is not None:
        Fh = np.asarray(rgb4[rs.start * SUB:rs.stop * SUB, cs.start * SUB:cs.stop * SUB], dtype=np.float32) / 255.0
        fi = (slice(hr * SUB, (hr + TILE_H) * SUB), slice(hc * SUB, (hc + TILE_W) * SUB))
        # colour range around each 0.25 m pixel, over 0.25 / 0.5 / 1 m: a disc is
        # only as large as the area around it that has one colour, its tail included
        rg = {r_: (maxfilt(Fh, r_) + maxfilt(-Fh, r_)).max(-1)[fi] for r_ in (1, 2, 4)}
        F = Fh[fi]
        has = F.reshape(TILE_H, SUB, TILE_W, SUB, 3).min(axis=(1, 3)).sum(-1) > 0
        f8 = fine8[np.clip(((r0 + rows + 0.5) / 8).astype(int), 0, fine8.shape[0] - 1),
                   np.clip(((c0 + cols + 0.5) / 8).astype(int), 0, fine8.shape[1] - 1)]
        fz = valid & has & f8

        def even(rn, ax):
            return rn.max(axis=ax) < FINE_RANGE

    taken = np.zeros_like(valid)
    for b in (4, 2):
        hb = blocks(h, b); cb = blocks(col, b)
        ok = blocks(plain & ~taken, b).all(axis=(1, 3))
        hr_ = hb.max(axis=(1, 3)) - hb.min(axis=(1, 3))
        cr_ = (cb.max(axis=(1, 3)) - cb.min(axis=(1, 3))).max(-1)
        far = blocks(di, b).min(axis=(1, 3)) > FAR_TRACK
        coarse_ok = (cr_ < (0.10 if b == 2 else 0.12)) | far
        cc_all = cb.mean(axis=(1, 3))
        sig = np.full(ok.shape, 0.7 * k * b)
        if rgb4 is not None:
            fzb = blocks(fz, b)
            Fb = F.reshape(TILE_H // b, SUB * b, TILE_W // b, SUB * b, 3)
            fine_ok = even(rg[4].reshape(TILE_H // b, SUB * b, TILE_W // b, SUB * b), (1, 3))
            all_f, any_f = fzb.all(axis=(1, 3)), fzb.any(axis=(1, 3))
            coarse_ok = np.where(all_f, fine_ok, coarse_ok & ~any_f)
            cc_all = np.where(all_f[..., None], Fb.mean(axis=(1, 3)), cc_all)
            sig = np.where(all_f, 0.5 * k * b, sig)
        ok &= (hr_ < 0.15 * k * b) & coarse_ok
        if not ok.any():
            continue
        nb_ = blocks(n, b).mean(axis=(1, 3))[ok]
        nb_ /= np.linalg.norm(nb_, axis=1, keepdims=True)
        pos = np.stack([blocks(ex, b).mean(axis=(1, 3))[ok], blocks(ny, b).mean(axis=(1, 3))[ok], hb.mean(axis=(1, 3))[ok]], 1)
        cc = cc_all[ok]
        t1, t2 = tangents(nb_)
        cnt = len(pos)
        scl = np.stack([sig[ok], sig[ok], np.full(cnt, 0.09 * k * b)], 1)
        out.add(pos, cc, scl, (t1, t2, nb_), edge_fade(pos), f'merged{b}')
        taken |= np.repeat(np.repeat(ok, b, 0), b, 1)

    if rgb4 is not None and fz.any():
        # surface plane of each cell: z = h + sx * east + sy * north
        sx, sy = -n[..., 0] / n[..., 2], -n[..., 1] / n[..., 2]

        def emit(r, c, ox, oy, cc, sg, shape):
            N = n[r, c]
            t1, t2 = tangents(N)
            pos = np.stack([ex[r, c] + ox * k, ny[r, c] + oy * k, hf[r, c] + (sx[r, c] * ox + sy[r, c] * oy) * k], 1)
            cnt = len(pos)
            if shape == 'veg':
                scl = np.stack([np.full(cnt, sg), np.full(cnt, sg), np.full(cnt, sg * 0.75)], 1)
            else:
                scl = np.stack([np.full(cnt, sg), sg / np.clip(slope_cos[r, c], 0.35, 1), np.full(cnt, max(0.02, 0.15 * sg))], 1)
            out.add(pos, cc, scl, (t1, t2, N), edge_fade(pos), f'{shape}{sg:.2f}')

        F5 = F.reshape(TILE_H, SUB, TILE_W, SUB, 3)
        F6 = F.reshape(TILE_H, 2, 2, TILE_W, 2, 2, 3)                 # cell, 0.5 m quadrant, 0.25 m pixel
        q_col = F6.mean(axis=(2, 5))                                   # (th, 2, tw, 2, 3)
        q_off = (np.arange(2) + 0.5) / 2 - 0.5
        surf = fz & ~taken & ~v
        # 1 m: the cell is even
        e1 = even(rg[2].reshape(TILE_H, SUB, TILE_W, SUB), (1, 3)) & ~wall_side    # crisp roof edges
        r, c = np.nonzero(surf & e1)
        emit(r, c, np.zeros(len(r)), np.zeros(len(r)), F5.mean(axis=(1, 3))[r, c], 0.55 * k, 'surf')
        # 0.5 m quadrants that are even; 0.25 m pixels elsewhere
        e2 = even(rg[1].reshape(TILE_H, 2, 2, TILE_W, 2, 2), (2, 5))   # (th, 2, tw, 2)
        split = (surf & ~e1)[:, None, :, None]
        r, qi, c, qj = np.nonzero(split & e2)
        emit(r, c, q_off[qj], -q_off[qi], q_col[r, qi, c, qj], 0.31 * k, 'surf')
        px_ = np.repeat(np.repeat((split & ~e2).reshape(TILE_H * 2, TILE_W * 2), 2, 0), 2, 1)
        fr, fc = np.nonzero(px_)
        p_off = (np.arange(SUB) + 0.5) / SUB - 0.5
        emit(fr // SUB, fc // SUB, p_off[fc % SUB], -p_off[fr % SUB], F[fr, fc], 0.155 * k, 'surf')
        # canopies: 0.5 m quadrants, rounder
        vz = fz & ~taken & v
        r, qi, c, qj = np.nonzero(np.broadcast_to(vz[:, None, :, None], (TILE_H, 2, TILE_W, 2)))
        emit(r, c, q_off[qj], -q_off[qi], q_col[r, qi, c, qj], 0.38 * k, 'veg')
        taken |= fz
        col = np.where(fz[..., None], F5.mean(axis=(1, 3)), col)     # walls and tree volume below

    m = (valid & ~taken).ravel()
    N = n.reshape(-1, 3)[m]
    t1, t2 = tangents(N)
    sig_t = 0.62 * k
    vflat = v.ravel()[m]
    scl = np.stack([np.full(len(N), sig_t), sig_t / np.clip(slope_cos.ravel()[m], 0.35, 1), np.full(len(N), 0.09 * k)], 1)
    scl[vflat] = (0.72 * k, 0.72 * k, 0.42 * k)          # rounder canopy
    pos = np.stack([ex.ravel()[m], ny.ravel()[m], hf.ravel()[m]], 1)
    cc = col.reshape(-1, 3)[m]
    out.add(pos, cc, scl, (t1, t2, N), edge_fade(pos), 'cell')

    # walls on building / embankment edges, facing along the real edge (from the
    # smoothed surface) rather than a grid side, so diagonal edges stay straight
    fine_walls = rgb4 is not None
    sp = (1.3 if fine_walls else 2.6) * k
    near_tree = v | (box3(Vt.astype(np.float32)) > 0.5)[inner]   # canopies and their edges get no walls
    col_s = np.stack([box3(box3(col[..., i])) for i in range(3)], -1)      # smoothed, for facades
    nb = np.stack([neigh[s_] for s_ in 'ewns'])
    low = np.where(nb > -1000, nb, np.inf).min(0)
    w_ = valid & (h - low > max(1.0 * k, 1.2)) & ~near_tree
    if w_.any():
        fill = float(Dt[Dt > -1000].min())
        D2 = box3(box3(np.where(Dt > -1000, Dt, fill)))
        wx = -(np.roll(D2, -1, 1) - np.roll(D2, 1, 1))[inner][w_]
        wy = (np.roll(D2, -1, 0) - np.roll(D2, 1, 0))[inner][w_]          # downhill, grid east / north
        dirs = np.array([(1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)])
        steep = dirs[np.argmax(np.where(nb > -1000, h[None] - nb, -np.inf), axis=0)[w_]]
        L_ = np.hypot(wx, wy)
        nx_, ny_ = np.where(L_ > 1e-3, wx / np.maximum(L_, 1e-9), steep[:, 0]), np.where(L_ > 1e-3, wy / np.maximum(L_, 1e-9), steep[:, 1])
        back = nx_ * steep[:, 0] + ny_ * steep[:, 1] < 0.2                # must face a lower neighbour
        nx_[back], ny_[back] = steep[back, 0], steep[back, 1]
        top_, bot_ = h[w_], low[w_]
        cnt = np.maximum(1, np.ceil((top_ - bot_) / sp).astype(int))
        tot = cnt.sum()
        idx = np.repeat(np.arange(len(cnt)), cnt)
        kk = np.arange(tot) - np.repeat(np.cumsum(cnt) - cnt, cnt)
        frac = (kk + 0.5) / np.repeat(cnt, cnt)
        top, bot = top_[idx], bot_[idx]
        z = bot + (top - bot) * frac
        nxx, nyy = nx_[idx], ny_[idx]
        pos = np.stack([ex[w_][idx] + nxx * 0.5 * k, ny[w_][idx] + nyy * 0.5 * k, z], 1)
        nn = np.stack([nxx, nyy, np.zeros(tot)], 1)
        along = np.stack([-nyy, nxx, np.zeros(tot)], 1)
        up = np.tile(np.array([0.0, 0.0, 1.0]), (tot, 1))
        seg = (top - bot) / np.repeat(cnt, cnt)
        roof = col_s[w_][idx]
        building = nd_tile_mask(R, inner, rs, cs)[w_][idx]
        base = np.where(building[:, None], roof * 0.3 + PLASTER * 0.7, col[w_][idx] * 0.85)
        shade = 0.7 + 0.24 * np.maximum(0.0, nxx * SUN[0] + nyy * SUN[1])
        ao = 0.86 + 0.14 * np.clip((z - bot) / 6.0, 0, 1)        # darker only near the ground
        cc = np.clip(base * (shade * ao)[:, None], 0, 1)
        if fine_walls:       # tighter vertically, so roof lines stay crisp
            scl = np.stack([np.full(tot, 0.62 * k), 0.45 * seg, np.full(tot, 0.05 * k)], 1)
        else:
            scl = np.stack([np.full(tot, 0.75 * k), 0.8 * seg, np.full(tot, 0.08 * k)], 1)
        out.add(pos, cc, scl, (along, up, nn), edge_fade(pos), 'wall')

    # tree volume: darker splats under the canopy
    tv = valid & v & (h - Gt[inner] > 3.0)
    if tv.any():
        for depth, dark in ((2.2, 0.55),):
            dz = max(depth * k, depth)
            keep = tv & (h - dz > Gt[inner] + 1.0)
            if not keep.any():
                continue
            pos = np.stack([ex[keep], ny[keep], h[keep] - dz], 1)
            cnt = len(pos)
            scl = np.full((cnt, 3), 1.0 * k)
            ident = (np.tile([1.0, 0, 0], (cnt, 1)), np.tile([0, 1.0, 0], (cnt, 1)), np.tile([0, 0, 1.0], (cnt, 1)))
            out.add(pos, col[keep] * dark, scl, ident, edge_fade(pos), 'treevol')

    P_, C_, S_, B_, A_ = out.cat_basis()
    return P_, C_, S_, B_, A_

def tangents(N):
    """t1 horizontal across the slope (t2 runs down it); on near-flat ground
    t1 follows grid east instead, which keeps rotations smooth (smaller files)."""
    t1 = np.cross(np.array([0.0, 0.0, 1.0]), N)
    flat = np.linalg.norm(t1, axis=1) < 0.25
    t1[flat] = np.array([1.0, 0.0, 0.0]) - N[flat] * N[flat, :1]
    t1 /= np.linalg.norm(t1, axis=1, keepdims=True)
    return t1, np.cross(N, t1)

def track_distance(route, x_left, y_top, cell=8.0):
    """Distance (m) from each cell of an 8 m region raster to the track."""
    seg = []
    for a_, b_ in zip(route[:-1], route[1:]):
        t = np.linspace(0, 1, max(2, int(np.hypot(*(b_ - a_)) / 4)))
        seg.append(a_ + (b_ - a_) * t[:, None])
    p = np.concatenate(seg)
    px = p[:, 0] - x_left; py = y_top - p[:, 1]
    H, W = int(R_H / cell), int(R_W / cell)
    yy = (np.arange(H) + 0.5) * cell; xx = (np.arange(W) + 0.5) * cell
    out = np.empty((H, W), np.float32)
    for r in range(H):
        out[r] = np.sqrt(((xx[:, None] - px[None, :]) ** 2 + (yy[r] - py[None, :]) ** 2).min(1))
    return out

def nd_tile_mask(R, inner, rs, cs):
    D, G, C, veg, nd = R
    return (nd[rs, cs] > 2.0)[inner]

def _cat_basis(self):
    P = np.concatenate(self.p); Cc = np.concatenate(self.c); S = np.concatenate(self.s); A = np.concatenate(self.a)
    B = [np.concatenate([b[i] for b in self.q]) for i in range(3)]
    return P, Cc, S, B, A
Splats.cat_basis = _cat_basis

# ── SPZ (legacy v2, gzip) + glb ─────────────────────────────────────────────
FRAC_BITS = 10

def spz_v2(pos, rgb, scale, quat, alpha):
    n = len(pos)
    fixed = np.round(pos * (1 << FRAC_BITS)).astype(np.int64)
    assert np.abs(fixed).max() < (1 << 23), 'position out of SPZ range'
    f = (fixed & 0xFFFFFF).astype(np.uint32)
    pb = np.stack([f & 0xFF, (f >> 8) & 0xFF, (f >> 16) & 0xFF], -1).astype(np.uint8).reshape(-1)
    al = np.clip(np.round(alpha * 255), 0, 255).astype(np.uint8)
    # spz-loader decodes colour = 0.282 * dc + 0.5, dc = (byte/255 - 0.5) / 0.15
    cb = np.clip(np.round(((rgb - 0.5) / 0.282 * 0.15 + 0.5) * 255), 0, 255).astype(np.uint8).reshape(-1)
    sb = np.clip(np.round((np.log(np.maximum(scale, 1e-4)) + 10) * 16), 0, 255).astype(np.uint8).reshape(-1)
    q = quat * np.where(quat[:, 3:4] < 0, -1, 1)
    rb = np.clip(np.round(q[:, :3] * 127.5 + 127.5), 0, 255).astype(np.uint8).reshape(-1)
    head = struct.pack('<IIIBBBB', 0x5053474e, 2, n, 0, FRAC_BITS, 0, 0)
    return gzip.compress(head + pb.tobytes() + al.tobytes() + cb.tobytes() + sb.tobytes() + rb.tobytes(), 9)

def glb(spz, n, pmin, pmax):
    pad = (-len(spz)) % 4
    binb = spz + b'\0' * pad
    ext = ['KHR_gaussian_splatting', 'KHR_gaussian_splatting_compression_spz_2']
    j = {
        'asset': {'version': '2.0', 'generator': 'gleis0 view splat builder'},
        'extensionsUsed': ext, 'extensionsRequired': ext,
        'buffers': [{'byteLength': len(binb)}],
        'bufferViews': [{'buffer': 0, 'byteOffset': 0, 'byteLength': len(spz)}],
        'accessors': [
            {'componentType': 5126, 'count': n, 'type': 'VEC3', 'min': list(map(float, pmin)), 'max': list(map(float, pmax))},
            {'componentType': 5121, 'normalized': True, 'count': n, 'type': 'VEC4'},
            {'componentType': 5126, 'count': n, 'type': 'VEC3'},
            {'componentType': 5126, 'count': n, 'type': 'VEC4'},
        ],
        'meshes': [{'primitives': [{
            'mode': 0,
            'attributes': {'POSITION': 0, 'COLOR_0': 1, 'KHR_gaussian_splatting:SCALE': 2, 'KHR_gaussian_splatting:ROTATION': 3},
            'extensions': {'KHR_gaussian_splatting': {
                'kernel': 'ellipse', 'colorSpace': 'srgb_rec709_display',
                'extensions': {'KHR_gaussian_splatting_compression_spz_2': {'bufferView': 0}}}},
        }]}],
        'nodes': [{'mesh': 0}], 'scenes': [{'nodes': [0]}], 'scene': 0,
    }
    js = json.dumps(j, separators=(',', ':')).encode()
    js += b' ' * ((-len(js)) % 4)
    total = 12 + 8 + len(js) + 8 + len(binb)
    return (struct.pack('<III', 0x46546C67, 2, total) + struct.pack('<II', len(js), 0x4E4F534A) + js
            + struct.pack('<II', len(binb), 0x004E4942) + binb)

# ── tileset ─────────────────────────────────────────────────────────────────
def route_gk():
    here = os.path.dirname(os.path.abspath(__file__))
    gj = json.load(open(os.path.join(here, '..', '..', 'view', 'data', 'route.geojson')))
    c = np.array(gj['features'][0]['geometry']['coordinates'])[:, :2]
    from pyproj.transformer import TransformerGroup
    inv = TransformerGroup('EPSG:4326', 'EPSG:31258', always_xy=True).transformers[0]
    x, y = inv.transform(c[:, 0], c[:, 1])
    return np.stack([x, y], 1)

def stops_gk():
    here = os.path.dirname(os.path.abspath(__file__))
    st = json.load(open(os.path.join(here, '..', '..', 'view', 'data', 'stops.json')))['stops']
    ll = np.array([s_['look'] for s_ in st if s_.get('kind') == 'station'])
    from pyproj.transformer import TransformerGroup
    inv = TransformerGroup('EPSG:4326', 'EPSG:31258', always_xy=True).transformers[0]
    x, y = inv.transform(ll[:, 0], ll[:, 1])
    return np.stack([x, y], 1)

def fine_distance(x_left, y_top):
    """8 m raster; the photo-detail zone is where it is <= FINE: near the
    track, and in a wider circle around each station."""
    d = track_distance(route_gk(), x_left, y_top)
    st = stops_gk()
    yy = (np.arange(d.shape[0]) + 0.5) * 8; xx = (np.arange(d.shape[1]) + 0.5) * 8
    for x, y in st:
        ds = np.hypot(xx[None, :] - (x - x_left), yy[:, None] - (y_top - y))
        d = np.minimum(d, ds - (STOP_FINE - FINE))
    return d

def dist_rect_polyline(rect, pts):
    """Distance (m) from an axis-aligned rectangle to a polyline (sampled)."""
    x0, y0, x1, y1 = rect
    seg = []
    for a_, b_ in zip(pts[:-1], pts[1:]):
        t = np.linspace(0, 1, max(2, int(np.hypot(*(b_ - a_)) / 5)))
        seg.append(a_ + (b_ - a_) * t[:, None])
    p = np.concatenate(seg)
    dx = np.maximum(0, np.maximum(x0 - p[:, 0], p[:, 0] - x1))
    dy = np.maximum(0, np.maximum(y0 - p[:, 1], p[:, 1] - y1))
    return float(np.hypot(dx, dy).min())

def running(v, win, fn):
    h = win // 2
    p = np.pad(v, h, mode='edge')
    return np.array([fn(p[i:i + win]) for i in range(len(v))])

def write_corridor(a, dom, dgm, route, H0, x_left, y_top, step=2.0):
    """corridor.json: rail height every `step` m along the route, and the
    region minus its fade band (optional cut-out for Cesium's globe)."""
    seg = np.hypot(*np.diff(route, axis=0).T)
    cum = np.concatenate([[0], np.cumsum(seg)])
    s = np.arange(0, cum[-1] + 1e-6, step)
    x = np.interp(s, cum, route[:, 0]); y = np.interp(s, cum, route[:, 1])
    c = np.clip(np.round(x - x_left - 0.5).astype(int), 0, R_W - 1)
    r = np.clip(np.round(y_top - y - 0.5).astype(int), 0, R_H - 1)
    # rail bed = lower envelope of the surface model (ignores trees and road
    # bridges over the line), capped just above the terrain median (keeps
    # the line on its own bridges instead of dropping into the creek)
    win = int(50 / step) | 1
    env = running(dom[r, c], win, lambda w: np.percentile(w, 20))
    cap = running(dgm[r, c], win, np.median) + 1.5
    h = running(np.minimum(env, cap), int(30 / step) | 1, np.mean)
    m = a.fade + 10
    ring = np.array([[x_left + m, y_top - m], [x_left + R_W - m, y_top - m],
                     [x_left + R_W - m, y_top - R_H + m], [x_left + m, y_top - R_H + m]])
    lon, lat = gk_to_lonlat(ring[:, 0], ring[:, 1])
    out = {'step': step, 'H0': round(H0, 2), 'h': [round(float(v), 2) for v in h],
           'hole': [[round(float(o), 7), round(float(t), 7)] for o, t in zip(lon, lat)]}
    with open(os.path.join(a.out, 'corridor.json'), 'w') as f:
        json.dump(out, f, separators=(',', ':'))
    print(f'corridor: {len(h)} heights, {h.min():.1f}..{h.max():.1f} m above H0={H0:.2f}', flush=True)

def cmd_build(a):
    dom = np.load(os.path.join(a.work, 'dom.npy')); dgm = np.load(os.path.join(a.work, 'dgm.npy'))
    rgb = np.load(os.path.join(a.work, 'rgb.npy'))
    dom[dom < -1000] = np.nan; dgm[dgm < -1000] = np.nan
    # Heights relative to H0 so the splat ground sits on Cesium's ellipsoid
    # (where the aerial-photo globe is drawn) near the region's edges.
    band = np.zeros(dgm.shape, bool); band[:60] = band[-60:] = True; band[:, :60] = band[:, -60:] = True
    H0 = float(np.nanpercentile(dgm[band], 2)) - 0.3
    dom = np.where(np.isnan(dom), -9999, dom - H0).astype(np.float32)
    dgm = np.where(np.isnan(dgm), -9999, dgm - H0).astype(np.float32)
    # Region frame: GK → WGS84 at the centre; ENU tangent frame there.
    xc, yc = cell_x(R_COL0) - 0.5 + R_W / 2, cell_y(R_ROW0) + 0.5 - R_H / 2
    lon0, lat0 = gk_to_lonlat(xc, yc)
    origin, rot = enu_frame(lon0, lat0, 0.0)
    x_left, y_top = cell_x(R_COL0) - 0.5, cell_y(R_ROW0) + 0.5

    def to_local(P):
        """Region metric (grid east from left edge, grid north from top edge, height) → ENU (m)."""
        lon, lat = gk_to_lonlat(x_left + P[:, 0], y_top + P[:, 1])
        X, Y, Z = lonlat_to_ecef(np.asarray(lon), np.asarray(lat), P[:, 2])
        d = np.stack([X, Y, Z], 1) - origin
        return d @ rot.T

    def edge_fade(P):
        dx = np.minimum(P[:, 0], R_W - P[:, 0]); dy = np.minimum(-P[:, 1], R_H + P[:, 1])
        return np.clip(np.minimum(dx, dy) / a.fade, 0.0, 1.0) if a.fade > 0 else np.ones(len(P))

    route = route_gk()
    rgb4 = fine8 = None
    if a.fine and os.path.exists(os.path.join(a.work, 'rgb4.npy')):
        rgb4 = np.load(os.path.join(a.work, 'rgb4.npy'), mmap_mode='r')
        fine8 = np.load(os.path.join(a.work, 'fine8.npy')) & (fine_distance(x_left, y_top) <= FINE)
    os.makedirs(os.path.join(a.out, 't'), exist_ok=True)
    write_corridor(a, dom, dgm, route, H0, x_left, y_top)
    stats = {'splats': 0, 'bytes': 0, 'tiles': 0}
    # 3x3 rotation from grid axes to ENU (meridian convergence) for orientations
    p0 = to_local(np.array([[R_W / 2, -R_H / 2, 0.0]]))[0]
    pe = to_local(np.array([[R_W / 2 + 100, -R_H / 2, 0.0]]))[0] - p0
    pn = to_local(np.array([[R_W / 2, -R_H / 2 + 100, 0.0]]))[0] - p0
    ge = pe / np.linalg.norm(pe); gn = pn - ge * np.dot(pn, ge); gn /= np.linalg.norm(gn); gu = np.cross(ge, gn)
    G2E = np.stack([ge, gn, gu], 1)           # columns: grid axes in ENU
    TO_GLTF = np.array([[1, 0, 0], [0, 0, 1], [0, -1, 0]], float)   # ENU → glTF (x=E, y=U, z=-N)

    def build_level(L):
        k = 2 ** (LEVELS - 1 - L)
        D, G, C = level_rasters(dom, dgm, rgb, k)
        veg, nd = classify(D, G, C, k)
        return (D, G, C, veg, nd)

    dist8 = track_distance(route, x_left, y_top)
    parent_splats = {}

    def dist_at(P):
        r = np.clip((-P[:, 1] / 8).astype(int), 0, dist8.shape[0] - 1)
        c = np.clip((P[:, 0] / 8).astype(int), 0, dist8.shape[1] - 1)
        return dist8[r, c]

    def subset(sp_, m):
        P, Cc, S, B, A = sp_
        return P[m], Cc[m], S[m], [b[m] for b in B], A[m]

    def write_tile(L, tx, ty, R):
        TAGLEVEL[0] = L
        if L >= LEVELS - 1:  # 1 m, or photo detail on the same footprint
            sp_ = splats_for_tile(1, ty * SH, tx * SW, SH, SW, R, dist8, edge_fade,
                                  rgb4 if L == LEVELS else None, fine8)
        else:
            k = 2 ** (LEVELS - 1 - L)
            sp_ = splats_for_tile(k, ty * TILE_H, tx * TILE_W, TILE_H, TILE_W, R, dist8, edge_fade)
        if L == LEVELS - 2:
            parent_splats[(tx, ty)] = sp_
        if L == LEVELS - 1:
            # 1 m detail near the track, the parent's 2 m splats elsewhere
            near = subset(sp_, dist_at(sp_[0]) <= DETAIL)
            par = parent_splats[(tx * SW // (2 * TILE_W), ty * SH // (2 * TILE_H))]
            pp = par[0]
            inside = ((pp[:, 0] >= tx * SW) & (pp[:, 0] < (tx + 1) * SW)
                      & (-pp[:, 1] >= ty * SH) & (-pp[:, 1] < (ty + 1) * SH))
            far = subset(par, inside & (dist_at(pp) > DETAIL))
            sp_ = (np.concatenate([near[0], far[0]]), np.concatenate([near[1], far[1]]), np.concatenate([near[2], far[2]]),
                   [np.concatenate([a_, b_]) for a_, b_ in zip(near[3], far[3])], np.concatenate([near[4], far[4]]))
        P, Cc, S, B, A = sp_
        keep = A > 0.02
        P, Cc, S, A = P[keep], Cc[keep], S[keep], A[keep]
        B = [b[keep] for b in B]
        enu = to_local(P)
        g = enu @ TO_GLTF.T
        M = TO_GLTF @ G2E
        q = quat_from_basis(B[0] @ M.T, B[1] @ M.T, B[2] @ M.T)
        data = glb(spz_v2(g, Cc, S, q, A), len(g), g.min(0), g.max(0))
        name = f't/{L}_{tx}_{ty}.glb'
        with open(os.path.join(a.out, name), 'wb') as f:
            f.write(data)
        stats['splats'] += len(g); stats['bytes'] += len(data); stats['tiles'] += 1
        lo, hi = enu.min(0), enu.max(0)
        return name, lo, hi

    def box(lo, hi):
        c = (lo + hi) / 2; e = (hi - lo) / 2 + 0.5
        return [float(c[0]), float(c[1]), float(c[2]), float(e[0]), 0, 0, 0, float(e[1]), 0, 0, 0, float(e[2])]

    levels = {}
    def tile_node(L, tx, ty):
        if L not in levels:
            print(f'level {L} …', flush=True)
            levels[L] = levels[LEVELS - 1] if L == LEVELS else build_level(L)
        name, lo, hi = write_tile(L, tx, ty, levels[L])
        k = 2 ** (LEVELS - 1 - L) if L < LEVELS else 0.25
        node = {'content': {'uri': name}, 'geometricError': 0.0, 'refine': 'REPLACE'}
        if L == LEVELS - 1 and rgb4 is not None and LEVELS < a.levels:
            # photo detail where the track is near; loaded only up close
            if fine8[ty * SH // 8:-(-(ty + 1) * SH // 8), tx * SW // 8:-(-(tx + 1) * SW // 8)].any():
                node['children'] = [tile_node(LEVELS, tx, ty)]
                node['geometricError'] = a.ge_fine
                for ch in node['children']:
                    b = ch['boundingVolume']['box']
                    lo = np.minimum(lo, np.array(b[:3]) - np.array([b[3], b[7], b[11]]))
                    hi = np.maximum(hi, np.array(b[:3]) + np.array([b[3], b[7], b[11]]))
        if L + 1 < min(LEVELS, a.levels):
            kids = [(L + 1, 2 * tx + i, 2 * ty + j) for j in (0, 1) for i in (0, 1)]
            if L + 1 == LEVELS - 1:
                # 1 m level only near the track; all its small tiles or none (REPLACE)
                n_ = 2 * TILE_W // SW
                kids = [(L + 1, n_ * tx + i, n_ * ty + j) for j in range(n_) for i in range(n_)]
                def near(c):
                    _, cx, cy = c
                    x0 = x_left + cx * SW; x1 = x0 + SW
                    y1 = y_top - cy * SH; y0 = y1 - SH
                    return dist_rect_polyline((x0, y0, x1, y1), route) < DETAIL
                if not any(near(c) for c in kids):
                    kids = []
            if kids:
                node['children'] = [tile_node(*c) for c in kids]
                node['geometricError'] = a.ge * k
                for ch in node['children']:
                    b = ch['boundingVolume']['box']
                    lo = np.minimum(lo, np.array(b[:3]) - np.array([b[3], b[7], b[11]]))
                    hi = np.maximum(hi, np.array(b[:3]) + np.array([b[3], b[7], b[11]]))
        node['boundingVolume'] = {'box': box(lo, hi)}
        return node

    root = tile_node(0, 0, 0)
    T = np.eye(4); T[:3, :3] = rot.T; T[:3, 3] = origin
    root['transform'] = [float(v) for v in T.T.ravel()]
    ts = {
        'asset': {'version': '1.1', 'generator': 'gleis0 view splat builder'},
        'extensionsUsed': ['3DTILES_content_gltf'],
        'extensions': {'3DTILES_content_gltf': {
            'extensionsUsed': ['KHR_gaussian_splatting', 'KHR_gaussian_splatting_compression_spz_2'],
            'extensionsRequired': ['KHR_gaussian_splatting', 'KHR_gaussian_splatting_compression_spz_2']}},
        'geometricError': a.ge * 16,
        'root': root,
        'properties': {},
    }
    meta = {'H0': H0, 'lon0': lon0, 'lat0': lat0, **stats}
    ts['asset']['extras'] = {'gleis0': meta, 'credits': 'Höhenmodell © Land Salzburg (CC BY 4.0) · Luftbild © basemap.at (CC BY 4.0)'}
    with open(os.path.join(a.out, 'tileset.json'), 'w') as f:
        json.dump(ts, f, separators=(',', ':'))
    for key in sorted(COUNTS):
        print(f'  L{key[0]} {key[1]:<10} {COUNTS[key]:>9,}')
    print(json.dumps(meta), flush=True)

def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('prep'); p.add_argument('--dom', required=True); p.add_argument('--dgm', required=True)
    p.add_argument('--work', required=True); p.add_argument('--dx', type=float, default=0.0); p.add_argument('--dy', type=float, default=0.0)
    f = sub.add_parser('prep-fine'); f.add_argument('--work', required=True); f.add_argument('--fine', type=float, default=FINE)
    b = sub.add_parser('build'); b.add_argument('--work', required=True); b.add_argument('--out', required=True)
    b.add_argument('--ge', type=float, default=5.0, help='geometric error per metre of spacing')
    b.add_argument('--fade', type=float, default=90.0, help='fade-out band at the region edge (m)')
    b.add_argument('--levels', type=int, default=LEVELS + 1, help='build only the coarsest N levels (testing)')
    b.add_argument('--fine', type=int, default=1, help='0: skip the photo-detail level')
    b.add_argument('--ge-fine', type=float, default=0.75, help='geometric error of the 1 m level above photo detail')
    a = ap.parse_args()
    {'prep': cmd_prep, 'prep-fine': cmd_prep_fine, 'build': cmd_build}[a.cmd](a)

if __name__ == '__main__':
    main()
