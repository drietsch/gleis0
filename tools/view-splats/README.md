# view-splats

Builds the Gaussian-splat model of the Stieglbahn corridor that `view/` flies over
(`view/data/splats/`). No photogrammetry or training: every splat comes straight from open data.

- **Shape:** Land Salzburg 1 m surface model (DOM) and terrain model (DGM), City of Salzburg (Gemeinde 50101).
- **Colour:** basemap.at orthophoto. Zoom 18 (about 0.4 m per pixel) everywhere, and zoom 19 (about 0.2 m) in the photo-detail zone.

## Output

3D Tiles 1.1. Each tile is a glTF using `KHR_gaussian_splatting` with
`KHR_gaussian_splatting_compression_spz_2` (SPZ v2), which CesiumJS 1.148 streams with level of detail.

| Level | Spacing | Coverage | Tiles |
|---|---|---|---|
| 0 | 8 m | the whole region (2.8 × 3.2 km) | 352 × 400 cells |
| 1 | 4 m | the whole region | 352 × 400 cells |
| 2 | 2 m | the whole region | 352 × 400 cells |
| 3 | 1 m | within about 170 m of the track; tiles reuse the 2 m splats further out | 88 × 100 m |
| 4 | photo detail, down to 0.25 m | within 150 m of the track and 260 m of each station | 88 × 100 m |

The 1 m and photo-detail tiles are small on purpose. Cesium decides whether to load a tile's children from its distance to the tile's box. With large tiles, a box would reach under the flying camera and pull in detail hundreds of metres ahead. With these tiles, the detail loads within about 200 m of the camera: close-ups and the nearest part of the flight. `--ge-fine` sets that distance.

What the splats are made of:
- **Ground and roofs:** flat discs on the surface.
  - Evenly coloured areas are merged into 2 m and 4 m discs.
  - In the photo-detail zone, every 1 m cell becomes one disc, four 0.5 m discs or sixteen 0.25 m discs, depending on how much the photo varies there.
  - A disc is only as large as the patch of one colour around it, its Gaussian tail included. This keeps edges such as paths, roof edges and markings as sharp as the photo.
- **Small bumps:** anything under 1.1 m (roof fittings, panel rows, cars) lies flat. The 1 m surface model only blurs it, and the photo already shows it.
- **Walls:** filled where the surface drops sharply. They face along the real edge, taken from the smoothed surface, so diagonal edges do not turn into grid staircases. Building walls get a smoothed, plaster-like colour.
- **Trees:** rounder canopy splats with a darker layer underneath.
- **Region edge:** a 90 m band fades out into the page's flat aerial-photo globe, which stays underneath.

`corridor.json` holds:
- the rail height every 2 m along `view/data/route.geojson`;
- the region outline, for an optional globe cut-out (`cutGlobe` in `view/config.js`);
- `H0`, the height offset that puts the splat ground on Cesium's ellipsoid.

## Rebuild

```sh
python3 -m venv venv && venv/bin/pip install numpy pyproj tifffile imagecodecs pillow
# unzip 50101_DOM_tif.zip and 50101_DGM_tif.zip somewhere first
venv/bin/python splats.py prep      --dom dom_50101.tif --dgm dgm_50101.tif --work WORK
venv/bin/python splats.py prep-fine --work WORK
venv/bin/python splats.py build     --work WORK --out ../../view/data/splats
```

- **prep** crops the rasters and downloads about 950 orthophoto tiles at zoom 18, then resamples them onto the 1 m grid.
- **prep-fine** downloads about 720 tiles at zoom 19 for the photo-detail zone, then resamples them onto a 0.25 m grid (`rgb4.npy`, 430 MB).
- Both steps cache their results in `WORK`.
- **build** takes one to a few minutes. It prints the number of splats per level and kind.
- **Size:** about 14 million splats in 954 files, 124 MB. A full flight on a desktop loads about 95 MB of it; close-ups load the rest of the area they show.
- **Datum:** MGI → WGS84 uses the Austria-wide 7-parameter transformation (about 1.5 m). The measured offset between orthophoto and surface model is under 1 m, so no correction is applied.

## Limits

- **Heights** are 1 m data. Roof structures smaller than that, balconies and eaves come out as soft blobs or not at all.
- **Facades:** the data shows nothing of them. Walls are inferred from height jumps and coloured plaster-like, with no windows.
- **Trees** are canopy blobs on a darker core.

## Credits

- Höhenmodell © Land Salzburg (CC BY 4.0)
- Luftbild © basemap.at (CC BY 4.0)
- Trasse © OpenStreetMap-Mitwirkende (ODbL)
