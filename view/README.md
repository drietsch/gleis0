# view: flight over the Stieglbahn

**gleis0.com/view** is a cinematic 3D flight along the 3.4 km Stieglbahn in Salzburg, from the Aiglhof junction to the Stiegl brewery. It stops at six stations, each with a German caption from the Gleis Null concept. The main site links to it from the track section ("Strecke abfliegen").

The flight runs over our own Gaussian-splat model of the corridor. It is built from open data: the Land Salzburg height models and the basemap.at aerial photo. See [`tools/view-splats/`](../tools/view-splats/README.md).

## Run locally

The page is static, with no build step. CesiumJS 1.148 loads from jsDelivr, pinned with SRI hashes.

```sh
python3 -m http.server 8000      # in the repository root
# open http://localhost:8000/view/
```

Open the page over HTTP. Loaded as `file://`, it cannot fetch its data.

## Controls

| Control | Action |
|---|---|
| Space or ▶ | play / pause |
| ← / → or ⏮ / ⏭ | previous / next station |
| Timeline | drag to any point; the markers are the stations |
| F or "Freie Kamera" | pause the flight and steer the camera yourself; ▶ or "Zurück zum Flug" resumes it |

URL options:
- `#stop=N`: start at station N (1–6).
- `?t=SEC`: start paused at SEC seconds.
- `?paused`: start paused.
- `?fallback`: skip the 3D model and fly over the flat aerial photo.

With `prefers-reduced-motion`, the page starts paused at the first station.

## Files

| File | Contents |
|---|---|
| `index.html` | Page, styles and overlay UI: title, caption card, timeline, minimap, credits |
| `app.js` | Viewer setup, camera path, stations, controls, layer loading |
| `config.js` | Settings: the splat model, flight parameters, optional Google 3D, extra splat layers |
| `data/route.geojson` | Track centreline, ordered Aiglhof → brewery (from OpenStreetMap) |
| `data/stops.json` | Stations: position along the track, look-at point, camera angle, dwell time, caption |
| `data/splats/` | The splat model as 3D Tiles 1.1 (`tileset.json` + 954 tiles, 124 MB); `corridor.json` holds the rail heights and the height offset |

## How it works

- **Camera:** the route is resampled every few metres and smoothed. The camera flies behind and above the current track point and looks ahead along the track. At each station it eases into the station's view, circles slowly, and the caption fades in. Settings are in `FLIGHT` in `config.js`.
- **Splat model:** loaded with level of detail. Far away, the camera gets 8 m splats; near the track and at the stations, it gets photo detail down to 0.25 m. `SPLAT_WORLD.sse` sets the sharpness: lower is sharper and loads more. Desktops use 6 and touch devices 12.
- **Underneath:** a flat globe with the basemap.at aerial photo fills everything outside the model. Beyond the Austrian border it shows OpenStreetMap.
- **Track line:** the red line is drawn at the rail height from `corridor.json`.

A full flight on a desktop loads about 95 MB of the model and runs at 60 fps on an Apple M3 Max. I haven't tested it on real phones.

## Limits

The model comes from 1 m height data and an aerial photo taken straight down. Ground, roofs and tracks are sharp. Facades are inferred from height jumps and have no windows; trees are soft blobs. Real facades need real captures: see below.

## Adding your own splats

`SPLATS` in `config.js` takes extra splat layers, for example a phone or drone capture of one station. They must be 3D Tiles whose glTF uses `KHR_gaussian_splatting` with SPZ compression. The comment in `config.js` lists the steps: capture, train, tile and georeference, add an entry.

## Google 3D (alternative)

`config.js` can also use Google's Photorealistic 3D Tiles: set `GOOGLE_MAPS_KEY` and remove `SPLAT_WORLD`. Since July 2025 Google refuses these tiles (HTTP 403) to projects billed in the EEA, which includes ours, so the key is empty. `CESIUM_ION_TOKEN` serves the same tiles through Cesium ion; this is untested.

## Credits

- Höhenmodell © Land Salzburg (CC BY 4.0)
- Luftbild © basemap.at (CC BY 4.0)
- Trasse © OpenStreetMap-Mitwirkende (ODbL)
- CesiumJS (Apache 2.0)

The page shows the data credits along its bottom edge.
