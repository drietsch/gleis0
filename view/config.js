/* Gleis Null · View: configuration
 *
 * ── Splat model (default) ──────────────────────────────────────────────────
 * SPLAT_WORLD: the corridor as Gaussian splats, built from the Land Salzburg
 *   surface model + basemap.at orthophoto by tools/view-splats/splats.py.
 *   Needs no key. When it is set, Google is not used.
 *
 * ── Google 3D (alternative) ────────────────────────────────────────────────
 * GOOGLE_MAPS_KEY: Google Maps Platform browser key with the "Map Tiles API"
 *   enabled. Restrict it in the Google Cloud console to
 *     · API:       Map Tiles API only
 *     · Referrers: https://gleis0.com/*  http://gleis0.com/*  http://localhost:*\/*
 *   A browser key is public by design (it sits in this file); the referrer
 *   restriction is what protects it. Set a quota cap or budget alert.
 *   NOTE: since 8 July 2025 Google refuses Photorealistic 3D Tiles (HTTP 403)
 *   to projects whose billing account has an EEA address:
 *   https://developers.google.com/maps/comms/eea/map-tiles
 * CESIUM_ION_TOKEN (optional): alternatively serves Google's 3D tiles via
 *   Cesium ion, and enables ion-hosted splat assets (ionAssetId below).
 * Without the splat model or a working Google source the page flies over
 * Austria's official aerial photos (basemap.at orthophoto, CC BY 4.0).
 *
 * ── Gaussian splats ────────────────────────────────────────────────────────
 * SPLATS: extra splat layers, e.g. own photo captures of single places, as
 * 3D Tiles whose glTF content uses
 * KHR_gaussian_splatting (+ KHR_gaussian_splatting_compression_spz_2).
 * CesiumJS 1.148 renders these natively, inside the Google city model.
 *
 *   1. Capture a section: walk it with a phone/gimbal, or fly a drone.
 *      The western part (Kleßheimer Allee, Airport West) lies in the control
 *      zone of Salzburg Airport: drone flights need Austro Control approval.
 *      Brewery and private ground need the owner's permission.
 *   2. Train the splat: Postshot, Polycam, Scaniverse, gsplat …
 *   3. Tile it into 3D Tiles, e.g. upload the .ply/.spz to Cesium ion
 *      ("3D Gaussian splats"), which georeferences and tiles it.
 *   4. Add an entry:
 *
 *   SPLATS: [
 *     {
 *       name: 'Panzerhalle',
 *       url: 'splats/panzerhalle/tileset.json',   // or: ionAssetId: 1234567
 *       // Only for tilesets WITHOUT their own georeference:
 *       place: { lon: 13.01020, lat: 47.80733, height: 474, heading: 0 },
 *       // Cut Google's mesh away where the splat sits ([lon, lat] ring):
 *       clip: [[13.0094, 47.8069], [13.0110, 47.8069], [13.0110, 47.8078], [13.0094, 47.8078]],
 *     },
 *   ],
 */
window.GLEIS_VIEW_CONFIG = {
  GOOGLE_MAPS_KEY: '',              // unused while SPLAT_WORLD is set; Google returns 403 for EEA projects
  CESIUM_ION_TOKEN: '',

  FLIGHT: {
    speed: 42,          // m/s along the track
    altitude: 95,       // m above the track
    back: 190,          // m behind the current track point
    ahead: 160,         // m look-ahead along the track
    blend: 3,           // s easing into / out of a stop
    fov: 50,            // degrees
    groundHeight: 474,  // m ellipsoidal (Salzburg ≈ 425 m a.s.l. + geoid); refined from the tiles
  },

  // Own splat model of the corridor, built by tools/view-splats/splats.py.
  // sse: Cesium's maximum screen-space error (lower = sharper, heavier).
  SPLAT_WORLD: { tileset: 'data/splats/tileset.json', corridor: 'data/splats/corridor.json', sse: 6, sseMobile: 12 },

  SPLATS: [],
};
