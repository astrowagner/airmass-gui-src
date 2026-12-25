"""Interactive single-file HTML site for airmass charts (headless, github.io-ready).

The generated page is a single HTML file with no build step: the chart
is drawn on a <canvas>, all astronomy math runs in embedded JavaScript,
and every control on the page is live. The page uses the network only
for the optional live services: open-meteo weather (the hourly chart
overlay and the weather report's daily and hourly tables), the NWS point
forecast
(api.weather.gov, shown in the weather report for United States
sites), CDS Simbad name/coordinate
lookups, finding-chart object queries, the photometry behind the SED
panel, the SED model-spectrum grid file (sed_model_grid.json) and the
sky view's constellation file (constellations.json), both beside the
page and fetched on first use of their panels, and the CDS HiPS2FITS
DSS2-color cutout, shown inline in the finding chart with a scale bar;
the cutout's field of view tracks the chart's diameter.
The Workspace panel's Simbad mirror dropdown picks which of the three
CDS mirrors the page's Simbad links and lookups use: on load each
mirror is probed with a quiet GET (6 s timeout, no loading badge) and
gets a dot, green when it answered and red when it did not; the first
mirror that answers is used unless a saved choice is up; a choice is
saved with the workspace, and the lookups fail over through the other
mirrors in order.
The SED panel plots a target's photometry from its Simbad record
(fetched once per name on first use, then stored with the target)
as magnitudes or, for the eight Vega-calibrated bands U, B, V, R,
I, J, H, K, flux densities (F_lambda or lambda F_lambda), and can
download it as CSV; its plot resizes like the airmass plot
(a drag on the window's bottom edge or corner sets a manual height,
otherwise the height is half the width, both clamped) and follows
the page theme.
The sky view panel (the Sky view checkbox) draws an orthographic view
of the sky above the observatory, zenith at the center, north up,
east left: the 88 modern constellation figures (IAU stick figures
and figure stars, from Stellarium's modern sky culture with
Hipparcos J2000 coordinates, in constellations.json beside the
page), the workspace targets as colored dots (while below the
horizon, dimmed just outside the rim at their next horizon
crossing - the rising point - and unmarked when they never
rise), and a time the user scrolls with
the slider, the ctrl/⌘ wheel (15-minute steps), or the Now button;
hovering a figure star shows its name and V magnitude in a
tooltip (the name is the star's proper name where one is
listed, its Bayer or Flamsteed designation where only a
designation is listed, and its Hipparcos id where neither),
and clicking it opens the star's CDS Simbad object page in
a new tab.
Target names (in the Targets panel, the observing-windows panel, and
the annual calendar), the star chart's caption, and clicking the
encircled crosshair on a hovered finding-chart object (marked on the
star chart and the sky image) each open the object's CDS Simbad
name-search page in a new tab. The workspace passed in
becomes the initial state; user edits persist in the browser via localStorage,
and the page can export the workspace back to a JSON file the desktop app can
open, download the chart as a PNG image, and print the whole page as a PDF
through the browser's print dialog (the PDF button switches to the light
theme for printing and restores the previous theme when the dialog
closes).

The JS astronomy helpers live between the JS-CORE markers and are pure
(no DOM / no Intl) so tests can evaluate them in a JS engine and compare
against astropy.
"""
from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path

from . import __version__
from .chart import (
    PALETTE,
    SHADE,
)
from .observatories import PRESETS, RENAME_MAP, from_dict, to_dict


def _blend_hex(fg_hex: str, alpha: float, bg_hex: str) -> str:
    """Blend a foreground color over a background color.

    Parameters
    ----------
    fg_hex : str
        Foreground color as '#rrggbb'.
    alpha : float
        Foreground opacity, 0 (transparent) to 1 (opaque).
    bg_hex : str
        Background color as '#rrggbb'.

    Returns
    -------
    str
        Resulting color as '#rrggbb'.
    """
    fg = tuple(int(fg_hex[i : i + 2], 16) for i in (1, 3, 5))
    bg = tuple(int(bg_hex[i : i + 2], 16) for i in (1, 3, 5))
    mixed = tuple(round(f * alpha + b * (1.0 - alpha)) for f, b in zip(fg, bg))
    return "#{:02x}{:02x}{:02x}".format(*mixed)


def _js_json(obj) -> str:
    """Serialize a value to JSON that can be embedded in a <script> block.

    Parameters
    ----------
    obj
        Any JSON-serializable Python value.

    Returns
    -------
    str
        JSON text with every '</' escaped as '<\\/' so an embedded
        script cannot break out of its block.
    """
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


#: Color themes for the site: each entry carries the CSS custom
#: property values for the page (``bg``, ``bg_alt``, ``fg``, ``fg_dim``,
#: ``accent``, ``border``, ``error``, ``button``, ``button_hover``), the
#: canvas axis background (``axes_bg``), the canvas glyph colors (``rain``, ``storm`` and
#: ``highlight``, the finding-chart hover crosshair), and a
#: twilight-shading opacity multiplier (``shade``);
#: the SHADE recipes are blended over the axis background at runtime with
#: their alpha scaled by it. The single-color night themes (red,
#: green, blue, purple, pink, yellow, orange, and grayscale_full)
#: share one night palette; each theme's hue comes from a body-wide
#: CSS filter in the page styles (its ``data-theme`` rule),
#: grayscale_full desaturating every color on the page to gray
#: instead. The neutral themes (sepia, solarized, nord, contrast)
#: carry full palettes of their own: sepia a warm paper-light one,
#: solarized and nord classic dark schemes, contrast bold white on
#: black. The colormap themes (viridis, inferno, plasma, and the
#: second variants viridis_2 and inferno_2) carry full
#: color palettes of their own and no filter; a second variant anchors
#: the theme on the opposite end of the same colormap, so viridis_2
#: reads green and inferno_2 reads purple. The grayscale theme is a
#: monochrome palette in the dark theme's family, from a near-black
#: background to white, also without a filter. The cotton_candy
#: theme is a pastel pink-and-blue light palette, and its dark
#: variant (cotton_candy_dark) is near-black with pink and
#: dodger-blue accents; rbg anchors a dark palette on the red,
#: blue, and green primaries; red_white_blue is a deep-navy flag
#: palette with white text, a blue accent, and red highlights.
THEMES = {
    "dark": {
        "bg": "#1e1e2e",
        "bg_alt": "#313244",
        "fg": "#cdd6f4",
        "fg_dim": "#9aa5c4",
        "accent": "#89b4fa",
        "border": "#45475a",
        "error": "#f38ba8",
        "button": "#45475a",
        "button_hover": "#585b70",
        "axes_bg": "#26263a",
        "rain": "#6cb6f5",
        "storm": "#f2c94c",
        "highlight": "#ff5555",
        "shade": 1.0,
    },
    "light": {
        "bg": "#eff1f5",
        "bg_alt": "#e2e5eb",
        "fg": "#4c4f69",
        "fg_dim": "#6c7086",
        "accent": "#1e66f5",
        "border": "#bcc0cc",
        "error": "#d20f39",
        "button": "#ccd0da",
        "button_hover": "#bcc0cc",
        "axes_bg": "#e6e9ef",
        "rain": "#2461c7",
        "storm": "#a16207",
        "highlight": "#d20f39",
        "shade": 1.0,
    },
    "sepia": {
        "bg": "#f4ecd8",
        "bg_alt": "#e8dcc0",
        "fg": "#5b4a36",
        "fg_dim": "#7d6c54",
        "accent": "#8b4513",
        "border": "#cbb994",
        "error": "#a63a2b",
        "button": "#ddd0b2",
        "button_hover": "#cbb994",
        "axes_bg": "#efe5cd",
        "rain": "#4a6b8a",
        "storm": "#a0522d",
        "highlight": "#a63a2b",
        "shade": 1.0,
    },
    "solarized": {
        "bg": "#002b36",
        "bg_alt": "#073642",
        "fg": "#839496",
        "fg_dim": "#586e75",
        "accent": "#268bd2",
        "border": "#0a4352",
        "error": "#dc322f",
        "button": "#073642",
        "button_hover": "#0d4d5e",
        "axes_bg": "#00252e",
        "rain": "#268bd2",
        "storm": "#cb4b16",
        "highlight": "#fdf15a",
        "shade": 1.0,
    },
    "nord": {
        "bg": "#2e3440",
        "bg_alt": "#3b4252",
        "fg": "#d8dee9",
        "fg_dim": "#7b849b",
        "accent": "#88c0d0",
        "border": "#434c5e",
        "error": "#bf616a",
        "button": "#434c5e",
        "button_hover": "#4c566a",
        "axes_bg": "#2a2f3a",
        "rain": "#81a1c1",
        "storm": "#d08770",
        "highlight": "#eceff4",
        "shade": 1.0,
    },
    "contrast": {
        "bg": "#000000",
        "bg_alt": "#141414",
        "fg": "#ffffff",
        "fg_dim": "#b3b3b3",
        "accent": "#ffff00",
        "border": "#ffffff",
        "error": "#ff5555",
        "button": "#000000",
        "button_hover": "#333333",
        "axes_bg": "#000000",
        "rain": "#cccccc",
        "storm": "#ffff00",
        "highlight": "#ffffff",
        "shade": 1.0,
    },
    "grayscale": {
        "bg": "#101010",
        "bg_alt": "#242424",
        "fg": "#c8c8c8",
        "fg_dim": "#8c8c8c",
        "accent": "#ededed",
        "border": "#3e3e3e",
        "error": "#f7f7f7",
        "button": "#363636",
        "button_hover": "#4c4c4c",
        "axes_bg": "#181818",
        "rain": "#a6a6a6",
        "storm": "#dedede",
        "highlight": "#ffffff",
        "shade": 1.0,
    },
    "grayscale_full": {
        "bg": "#000000",
        "bg_alt": "#120300",
        "fg": "#ff5544",
        "fg_dim": "#a63d28",
        "accent": "#ff7755",
        "border": "#4d1a00",
        "error": "#ffa673",
        "button": "#2b0e00",
        "button_hover": "#3f1600",
        "axes_bg": "#0a0200",
        "rain": "#e0552f",
        "storm": "#ff9a66",
        "highlight": "#ffffff",
        "shade": 0.35,
    },
    "red": {
        "bg": "#000000",
        "bg_alt": "#120300",
        "fg": "#ff5544",
        "fg_dim": "#a63d28",
        "accent": "#ff7755",
        "border": "#4d1a00",
        "error": "#ffa673",
        "button": "#2b0e00",
        "button_hover": "#3f1600",
        "axes_bg": "#0a0200",
        "rain": "#e0552f",
        "storm": "#ff9a66",
        "highlight": "#ffffff",
        "shade": 0.35,
    },
    "green": {
        "bg": "#000000",
        "bg_alt": "#120300",
        "fg": "#ff5544",
        "fg_dim": "#a63d28",
        "accent": "#ff7755",
        "border": "#4d1a00",
        "error": "#ffa673",
        "button": "#2b0e00",
        "button_hover": "#3f1600",
        "axes_bg": "#0a0200",
        "rain": "#e0552f",
        "storm": "#ff9a66",
        "highlight": "#ffffff",
        "shade": 0.35,
    },
    "blue": {
        "bg": "#000000",
        "bg_alt": "#120300",
        "fg": "#ff5544",
        "fg_dim": "#a63d28",
        "accent": "#ff7755",
        "border": "#4d1a00",
        "error": "#ffa673",
        "button": "#2b0e00",
        "button_hover": "#3f1600",
        "axes_bg": "#0a0200",
        "rain": "#e0552f",
        "storm": "#ff9a66",
        "highlight": "#ffffff",
        "shade": 0.35,
    },
    "purple": {
        "bg": "#000000",
        "bg_alt": "#120300",
        "fg": "#ff5544",
        "fg_dim": "#a63d28",
        "accent": "#ff7755",
        "border": "#4d1a00",
        "error": "#ffa673",
        "button": "#2b0e00",
        "button_hover": "#3f1600",
        "axes_bg": "#0a0200",
        "rain": "#e0552f",
        "storm": "#ff9a66",
        "highlight": "#ffffff",
        "shade": 0.35,
    },
    "pink": {
        "bg": "#000000",
        "bg_alt": "#120300",
        "fg": "#ff5544",
        "fg_dim": "#a63d28",
        "accent": "#ff7755",
        "border": "#4d1a00",
        "error": "#ffa673",
        "button": "#2b0e00",
        "button_hover": "#3f1600",
        "axes_bg": "#0a0200",
        "rain": "#e0552f",
        "storm": "#ff9a66",
        "highlight": "#ffffff",
        "shade": 0.35,
    },
    "yellow": {
        "bg": "#000000",
        "bg_alt": "#120300",
        "fg": "#ff5544",
        "fg_dim": "#a63d28",
        "accent": "#ff7755",
        "border": "#4d1a00",
        "error": "#ffa673",
        "button": "#2b0e00",
        "button_hover": "#3f1600",
        "axes_bg": "#0a0200",
        "rain": "#e0552f",
        "storm": "#ff9a66",
        "highlight": "#ffffff",
        "shade": 0.35,
    },
    "orange": {
        "bg": "#000000",
        "bg_alt": "#120300",
        "fg": "#ff5544",
        "fg_dim": "#a63d28",
        "accent": "#ff7755",
        "border": "#4d1a00",
        "error": "#ffa673",
        "button": "#2b0e00",
        "button_hover": "#3f1600",
        "axes_bg": "#0a0200",
        "rain": "#e0552f",
        "storm": "#ff9a66",
        "highlight": "#ffffff",
        "shade": 0.35,
    },
    "viridis": {
        "bg": "#2c0b4a",
        "bg_alt": "#3d1663",
        "fg": "#e0e28b",
        "fg_dim": "#6b5b95",
        "accent": "#35b779",
        "border": "#4a2a6b",
        "error": "#fde725",
        "button": "#4a2a6b",
        "button_hover": "#5c3585",
        "axes_bg": "#24093c",
        "rain": "#31688e",
        "storm": "#fde725",
        "highlight": "#fde725",
        "shade": 1.0,
    },
    "viridis_2": {
        "bg": "#143922",
        "bg_alt": "#1b4d2e",
        "fg": "#94d83c",
        "fg_dim": "#5a9030",
        "accent": "#bddf26",
        "border": "#276f41",
        "error": "#fde725",
        "button": "#0f2b1a",
        "button_hover": "#205a36",
        "axes_bg": "#0d2516",
        "rain": "#428cc0",
        "storm": "#fde725",
        "highlight": "#fde725",
        "shade": 1.0,
    },
    "inferno": {
        "bg": "#05010f",
        "bg_alt": "#170a26",
        "fg": "#fda949",
        "fg_dim": "#a04a7a",
        "accent": "#fc7d0b",
        "border": "#4a1a3a",
        "error": "#ff5c33",
        "button": "#2a0f2a",
        "button_hover": "#3d1840",
        "axes_bg": "#10071c",
        "rain": "#9a2f8f",
        "storm": "#fcffa4",
        "highlight": "#fcffa4",
        "shade": 1.0,
    },
    "inferno_2": {
        "bg": "#290836",
        "bg_alt": "#390c44",
        "fg": "#b07ad9",
        "fg_dim": "#734790",
        "accent": "#da2bff",
        "border": "#4a1052",
        "error": "#ff5c33",
        "button": "#1d0626",
        "button_hover": "#430e4c",
        "axes_bg": "#190520",
        "rain": "#f37819",
        "storm": "#fcffa4",
        "highlight": "#fcffa4",
        "shade": 1.0,
    },
    "plasma": {
        "bg": "#0d0860",
        "bg_alt": "#241170",
        "fg": "#fcce25",
        "fg_dim": "#ad3a9e",
        "accent": "#f2844b",
        "border": "#622a8a",
        "error": "#fcce25",
        "button": "#20095c",
        "button_hover": "#351180",
        "axes_bg": "#070438",
        "rain": "#41049d",
        "storm": "#fcdb2c",
        "highlight": "#f0f921",
        "shade": 1.0,
    },
    "cotton_candy": {
        "bg": "#fdeff7",
        "bg_alt": "#f6dcee",
        "fg": "#6b3a66",
        "fg_dim": "#9a6b93",
        "accent": "#c34a9c",
        "border": "#edc9de",
        "error": "#cc3355",
        "button": "#f4cfe5",
        "button_hover": "#eec3e0",
        "axes_bg": "#fae7f2",
        "rain": "#5f83dd",
        "storm": "#c9762c",
        "highlight": "#e0457f",
        "shade": 1.0,
    },
    "cotton_candy_dark": {
        "bg": "#0b0b14",
        "bg_alt": "#181224",
        "fg": "#f8d8ee",
        "fg_dim": "#a8779c",
        "accent": "#ff5fb8",
        "border": "#33243f",
        "error": "#ff6b6b",
        "button": "#241a30",
        "button_hover": "#3a2a4d",
        "axes_bg": "#070710",
        "rain": "#1e90ff",
        "storm": "#ff77c8",
        "highlight": "#ff9de0",
        "shade": 1.0,
    },
    "rbg": {
        "bg": "#0c0c14",
        "bg_alt": "#1b1b29",
        "fg": "#eceaf4",
        "fg_dim": "#8f8da8",
        "accent": "#ff4757",
        "border": "#2c2c44",
        "error": "#ffb03a",
        "button": "#23233a",
        "button_hover": "#32324e",
        "axes_bg": "#08080e",
        "rain": "#3d7bff",
        "storm": "#3ddc64",
        "highlight": "#ffffff",
        "shade": 1.0,
    },
    "red_white_blue": {
        "bg": "#0e1a33",
        "bg_alt": "#1a2a4d",
        "fg": "#f4f7ff",
        "fg_dim": "#93a5c9",
        "accent": "#6c9ef5",
        "border": "#2a3d63",
        "error": "#ff5a5f",
        "button": "#22345c",
        "button_hover": "#33476f",
        "axes_bg": "#0a1428",
        "rain": "#5a9bf0",
        "storm": "#ff5257",
        "highlight": "#ffffff",
        "shade": 1.0,
    },
}


_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Airmass chart &mdash; __OBS_NAME__</title>
<style>
:root {
  --bg: #1e1e2e;
  --bg-alt: #313244;
  --fg: #cdd6f4;
  --fg-dim: #9aa5c4;
  --accent: #89b4fa;
  --border: #45475a;
  --error: #f38ba8;
  --button: #45475a;
  --button-hover: #585b70;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--bg);
  color: var(--fg);
  font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  line-height: 1.45;
}
.wrap { width: 95%; margin: 0 auto; padding: 1.5rem 0 2rem; }
header { position: sticky; top: 0; z-index: 20; background: var(--bg);
         padding: 0.4rem 0.25rem; }
header h1 { margin: 0 0 0.25rem; font-size: 1.5rem; }
header .header-row { display: flex; align-items: baseline; gap: 1rem; }
header .theme-field { margin-left: auto; display: flex; align-items: center;
                      gap: 0.4rem; font-size: 0.83rem; color: var(--fg-dim); }
header .theme-field select { flex: none; }
header .loading-badge { font-size: 0.83rem; color: var(--fg-dim);
                        font-style: italic; }
/* The single-color night themes share one night palette; each theme's
   hue comes from its body-wide filter (angles tuned so the page
   foreground lands on the theme's hue); grayscale_full desaturates
   the page to gray instead. */
html[data-theme="red"] body { filter: grayscale(1) sepia(1) hue-rotate(-38deg)
                              saturate(3.2) brightness(1.08); }
html[data-theme="green"] body { filter: grayscale(1) sepia(1) hue-rotate(116deg)
                                saturate(3.2) brightness(1.08); }
html[data-theme="blue"] body { filter: grayscale(1) sepia(1) hue-rotate(178deg)
                               saturate(3.2) brightness(1.08); }
html[data-theme="purple"] body { filter: grayscale(1) sepia(1) hue-rotate(-127deg)
                                 saturate(3.2) brightness(1.08); }
html[data-theme="pink"] body { filter: grayscale(1) sepia(1) hue-rotate(-44deg)
                               saturate(3.2) brightness(1.08); }
html[data-theme="yellow"] body { filter: grayscale(1) sepia(1) hue-rotate(16deg)
                                 saturate(3.2) brightness(1.08); }
html[data-theme="orange"] body { filter: grayscale(1) sepia(1) hue-rotate(-12deg)
                                 saturate(3.2) brightness(1.08); }
html[data-theme="grayscale_full"] body { filter: grayscale(1); }
.layout { display: grid; grid-template-columns: 340px 1fr; gap: 1rem; margin-top: 1rem; }
@media (max-width: 900px) { .layout { grid-template-columns: 1fr; } }
#sidebar { position: relative; min-width: 0; }
#sidebar-strip { position: absolute; top: 0; bottom: 0; left: 100%;
                 width: 12px; margin-left: 3px; cursor: ew-resize;
                 border-radius: 4px; }
#sidebar-strip:hover { background: var(--accent); opacity: 0.3; }
@media (max-width: 900px) { #sidebar-strip { display: none; } }
.panel { position: relative; background: var(--bg-alt);
         border: 1px solid var(--border);
         border-radius: 10px; padding: 0.75rem 0.9rem; margin-bottom: 0.9rem;
         overflow: auto; }
#sky-star-tip { position: absolute; z-index: 5; padding: 2px 7px;
                border-radius: 4px; font-size: 0.7rem;
                pointer-events: none; white-space: nowrap; }
.panel h2 { font-size: 0.75rem; color: var(--accent); margin: 0 0 0.4rem;
            text-transform: uppercase; letter-spacing: 0.05em;
            position: relative; }
.panel h2:first-child { margin-top: 0; }
.panel h2 .pu, .panel h2 .pd { position: absolute; top: -0.15rem;
        border: none; background: transparent; color: var(--accent);
        font-size: 0.6rem; line-height: 1; padding: 0.05rem 0.12rem;
        cursor: pointer; opacity: 0.55; }
.panel h2 .pu { right: 1.1em; }
.panel h2 .pd { right: 0; }
.panel h2 .pu:hover, .panel h2 .pd:hover { opacity: 1; }
.panel h2 .pu:disabled, .panel h2 .pd:disabled { opacity: 0.2;
        cursor: default; }
label.field { display: flex; align-items: center; gap: 0.5rem; margin: 0.22rem 0;
              font-size: 0.83rem; color: var(--fg-dim); }
label.field span { flex: 0 0 96px; }
.field-row { display: flex; align-items: center; gap: 0.5rem; }
.field-row label.field { flex: 1; }
.field-row button { flex: none; }
.shift-row { display: flex; gap: 0.3rem; margin: 0.22rem 0 0.22rem 104px; }
.shift-btn { flex: 1; padding: 2px 0; font-size: 0.78rem; }
input, select {
  background: var(--bg); color: var(--fg); border: 1px solid var(--border);
  border-radius: 6px; padding: 0.24rem 0.4rem; font: inherit; font-size: 0.83rem;
  flex: 1; min-width: 0;
}
input:focus, select:focus { outline: none; border-color: var(--accent); }
#notes {
  background: var(--bg); color: var(--fg); border: 1px solid var(--border);
  border-radius: 6px; padding: 0.24rem 0.4rem; font: inherit; font-size: 0.83rem;
  width: 100%; box-sizing: border-box; resize: vertical;
}
#notes:focus { outline: none; border-color: var(--accent); }
#notes-print { display: none; white-space: pre-wrap; font: inherit; font-size: 0.83rem; }
input[type="color"] { padding: 0; width: 30px; height: 26px; flex: none; }
button {
  background: var(--button); color: var(--fg); border: 1px solid var(--border);
  border-radius: 6px; padding: 0.28rem 0.7rem; font: inherit; font-size: 0.83rem;
  cursor: pointer;
}
button:hover { background: var(--button-hover); }
.target-row { display: grid; grid-template-columns: 16px 30px 1fr 1fr 1fr 44px auto auto auto auto auto 22px;
              gap: 0.3rem; margin: 0.25rem 0; align-items: center; }
#targets.extra .target-row { grid-template-columns: 16px 30px 1fr 1fr 1fr 44px auto auto 1fr auto auto auto 22px; }
#targets:not(.extra) .target-row .info { display: none; }
.target-row .info { font-size: 0.75rem; color: var(--fg-dim); cursor: pointer;
                    white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.target-row .info:hover { color: var(--fg); }
.target-row .for-chip { font-size: 0.75rem; color: var(--fg-dim);
                        white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.target-row .role { border: none; background: transparent; color: var(--fg-dim);
                    font-size: 0.75rem; padding: 0; cursor: pointer; }
.target-row .role:hover { color: var(--accent); }
.target-row .calbtn { font-size: 0.75rem; padding: 0.15rem 0.45rem; }
.tsec { margin: 0.5rem 0 0.15rem; font-size: 0.9rem; font-weight: 600;
        letter-spacing: 0.05em; text-transform: uppercase; color: var(--fg-dim); }
#targets .dimline { font-size: 0.8rem; color: var(--fg-dim); margin: 0.2rem 0; }
.calpick { margin: 0.2rem 0 0.45rem 0.4rem; border: 1px solid var(--border);
           border-radius: 6px; padding: 0.45rem 0.6rem; }
.calpick .cp-head { display: flex; align-items: center; gap: 0.5rem;
                    flex-wrap: wrap; font-size: 0.83rem; }
.calpick .cp-head label { margin: 0; color: var(--fg-dim); }
.calpick .cp-head input[type="range"] { flex: 1 1 140px; }
.calpick .cp-head span { color: var(--fg-dim); }
.calpick .cp-status { font-size: 0.8rem; color: var(--fg-dim); margin-top: 0.3rem; }
.calpick .cp-status.err { color: var(--error); }
.calpick table { border-collapse: collapse; width: 100%; font-size: 0.8rem;
                 margin-top: 0.35rem; }
.calpick th { text-align: left; font-weight: 600; color: var(--fg-dim);
              padding: 0 0.35rem 0.15rem; }
.calpick td { padding: 0.15rem 0.35rem; border-top: 1px solid var(--border); }
.target-row .nm { color: var(--fg); cursor: pointer;
                  text-decoration: none; white-space: nowrap;
                  overflow: hidden; text-overflow: ellipsis; }
.target-row .nm:hover { color: var(--accent); text-decoration: underline; }
.target-row .nm.dim { color: var(--fg-dim); }
.target-row .rm { border: none; background: transparent; color: var(--fg-dim);
                  font-size: 1.05rem; padding: 0; }
.target-row .rm:hover { color: var(--error); }
.add-row { display: grid; grid-template-columns: 1fr 1fr 1fr auto auto auto;
           gap: 0.3rem; margin-top: 0.35rem; }
.actions { display: flex; gap: 0.5rem; flex-wrap: wrap; }
.ws-row { display: grid; grid-template-columns: 1fr auto auto auto;
          gap: 0.3rem; margin-top: 0.45rem; }
.simbad-row { display: flex; align-items: center; gap: 0.6rem;
              margin-top: 0.45rem; flex-wrap: wrap; }
.simbad-row label.field { margin: 0; flex: 1 1 200px; }
#simbad-lights { display: flex; gap: 0.75rem; flex-wrap: wrap; }
.simbad-light { display: inline-flex; align-items: center; gap: 0.3rem;
                font-size: 0.72rem; color: var(--fg-dim); }
.simbad-dot { width: 9px; height: 9px; border-radius: 50%; flex: none;
              background: var(--fg-dim); opacity: 0.35; }
.simbad-light.up .simbad-dot { background: #3fb950; opacity: 1; }
.simbad-light.down .simbad-dot { background: var(--error); opacity: 1; }
input[type="checkbox"] { flex: none; }
.finding-row { display: flex; gap: 0.5rem; align-items: center;
                 margin-bottom: 0.4rem; flex-wrap: wrap; }
.finding-row label.field { flex: 1 1 180px; margin: 0; }
/* The main chart's control row: content-sized fields, so its
   checkboxes sit tight together instead of stretching across the
   wide chart. The label text sizes to its own width (no wrap), so
   a long label like Nautical twilight stays on one line instead of
   wrapping beside its neighbor's checkbox. */
.chart-controls label.field { flex: 0 0 auto; }
.chart-controls label.field span { flex: 0 0 auto; white-space: nowrap; }
/* The SED panel's control row: content-sized fields (flex-basis
   auto) so all five controls and the CSV button sit on one line at
   the panel's normal width, wrapping to a second line only when the
   panel is narrowed. */
.sed-row { display: flex; gap: 0.5rem; align-items: center;
           margin-bottom: 0.4rem; flex-wrap: wrap; }
.sed-row label.field { flex: 1 1 auto; margin: 0; }
.sky-slider-wrap { flex: 1 1 160px; min-width: 140px; }
/* The sky view's checkbox row: content-sized fields
   (flex-basis auto) so all eight options sit on one line at
   the panel's normal width, wrapping to a second line only
   when the panel is narrowed. */
.sky-checks label.field { flex: 0 0 auto; }
.sky-checks label.field span { flex: 0 0 auto; white-space: nowrap; }
#sky-speed { flex: none; width: 84px; }
#sky-slider { -webkit-appearance: none; appearance: none; width: 100%;
              height: 6px; background: var(--border); border-radius: 3px; }
#sky-slider::-webkit-slider-thumb { -webkit-appearance: none;
                                    appearance: none; width: 14px;
                                    height: 14px; border-radius: 50%;
                                    background: var(--fg); border: none;
                                    cursor: pointer; }
#sky-slider::-moz-range-thumb { width: 14px; height: 14px;
                                border-radius: 50%; background: var(--fg);
                                border: none; cursor: pointer; }
.sky-scale { position: relative; height: 26px; margin-left: 7px;
             margin-right: 7px; margin-bottom: 0.3rem; }
.ss-tick { position: absolute; top: 11px; bottom: 1px; width: 1px;
           background: var(--fg-dim); opacity: 0.5; }
.ss-lab { position: absolute; top: 1px; transform: translateX(-50%);
          font-size: 0.62rem; color: var(--fg-dim);
          white-space: nowrap; }
#sky-time-label { white-space: nowrap;
                  font-family: ui-monospace, SFMono-Regular, Menlo,
                               Consolas, monospace; }
.finding-panes { display: flex; gap: 0.6rem; justify-content: flex-start;
                 align-items: stretch; }
.finding-pane { position: relative; display: flex;
                flex-direction: column; min-width: 0; flex: 0 0 auto; }
.finding-pane canvas { display: block; }
.finding-img-wrap { position: relative; }
.finding-img { display: block; }
.finding-img-overlay { position: absolute; left: 0; top: 0;
                       pointer-events: none; }
.finding-scale { margin: 0.3rem 0 0 8%; }
.finding-scale-label { font-size: 0.7rem; color: var(--fg-dim); }
.finding-scale-bar { height: 3px; background: var(--fg); margin-top: 2px; }
.finding-caption { font-size: 0.75rem; color: var(--fg-dim); text-align: center;
                   margin-top: 0.25rem; }
.finding-status { min-height: 1.15em; font-size: 0.8rem; color: var(--fg-dim);
                  margin-top: 0.3rem; }
#sed-chart { width: 100%; height: 200px; display: block; }
#sed-edge { height: 6px; cursor: ns-resize; }
.sed-target-controls { margin: 0 0 0.2rem 0; }
.sed-target-controls .field { margin-right: 1rem; }
.sed-target-edge { height: 6px; cursor: ns-resize; }
.sed-tooltip { position: absolute; display: none; pointer-events: none;
               z-index: 10; background: var(--bg-alt);
               border: 1px solid var(--border); border-radius: 6px;
               padding: 0.3rem 0.5rem; font: 0.72rem/1.5
               ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
               white-space: pre; color: var(--fg); }
.sed-table { border-collapse: collapse; margin-top: 0.5rem; font-size: 0.8rem; }
.sed-table th, .sed-table td { border: 1px solid var(--border);
                               padding: 0.15rem 0.5rem; text-align: right; }
.sed-table th { color: var(--fg-dim); font-weight: normal; }
.sed-table th:first-child, .sed-table td:first-child { text-align: left; }
.sed-target-section { margin-top: 0.75rem; }
.sed-target-section h3 { margin: 0 0 0.25rem 0; font-size: 0.95rem; }
.sed-target-status { min-height: 1em; font-size: 0.8rem; color: var(--fg-dim); }
.sed-target-chart { width: 100%; height: 200px; display: block; }
.finding-nearest { margin-top: 0.6rem; font-size: 0.72rem; line-height: 1.4;
                   overflow-wrap: break-word; }
.finding-details { flex: 1 1 auto; min-height: 8.8rem; overflow-y: auto;
                   margin-top: 0.6rem; font-size: 0.72rem; line-height: 1.4;
                   overflow-wrap: break-word; }
.finding-details table { border-collapse: collapse; width: 100%;
                         margin: 0.3rem 0 0; }
.finding-details th, .finding-details td { text-align: left; border: none;
                                           padding: 0; }
.finding-details th { color: var(--fg-dim); font-weight: normal;
                      white-space: nowrap; padding-right: 0.5rem; }
.finding-details td { overflow-wrap: break-word; }
.finding-nearest table { border-collapse: collapse; width: 100%;
                         margin: 0.3rem 0 0; }
.finding-nearest th, .finding-nearest td { text-align: left; border: none;
                                           padding: 0; }
.finding-nearest th { color: var(--fg-dim); font-weight: normal;
                      white-space: nowrap; padding-right: 0.5rem; }
.finding-nearest td { overflow-wrap: break-word; }
.finding-dim { color: var(--fg-dim); }
.finding-slot + .finding-slot { margin-top: 0.8rem; }
#finding-zoom { accent-color: var(--accent); padding: 0; height: 22px; }
#finding-zoom-label { flex: none; min-width: 3.2em; text-align: right;
                     color: var(--fg); }
.chart-col { min-width: 0; display: flex; flex-direction: column; }
.chart-box { background: var(--bg); border: 1px solid var(--border);
             border-radius: 10px; padding: 0.5rem; min-width: 0;
             position: relative; }
#summary-panel .sum-total { margin-bottom: 0.5rem; font-size: 0.82rem; color: var(--fg-dim); }
#summary-panel .sum-total b { color: var(--fg); }
#summary-panel .sum-target { margin: 0.35rem 0; font-size: 0.82rem; }
#summary-panel .sum-target b { color: var(--fg); }
#summary-panel .sum-day { display: block; margin-left: 1rem; color: var(--fg-dim);
                          font: 0.78rem/1.6 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
#summary-panel .sum-empty { color: var(--fg-dim); font-size: 0.8rem; }
#calendar-panel .cal-target { margin: 0.35rem 0; font-size: 0.82rem; }
#calendar-panel .cal-target b { color: var(--fg); }
#calendar .cal-table { border-collapse: collapse; margin-left: 0.5rem; font-size: 0.78rem; }
#calendar .cal-table th, #calendar .cal-table td { padding: 0.08rem 0.6rem 0.08rem 0;
                                                   text-align: right; }
#calendar .cal-table th { color: var(--fg-dim); font-weight: normal; }
#wxreport .wx-table { border-collapse: collapse; margin: 0.4rem 0; font-size: 0.82rem; }
#wxreport .wx-table th, #wxreport .wx-table td { padding: 0.08rem 0.6rem 0.08rem 0;
                                                   text-align: left; }
#wxreport .wx-table th { color: var(--fg-dim); font-weight: normal; }
#wxreport .wx-current, #wxreport .wx-links { margin: 0.25rem 0; font-size: 0.82rem; }
#wxreport .wx-error, #wxreport .wx-wait { color: var(--fg-dim); font-size: 0.82rem; }
#wxreport .wx-om-note, #wxreport .wx-nws-note { color: var(--fg-dim); font-size: 0.82rem; margin: 0.4rem 0 0.15rem; }
#calendar .cal-empty { color: var(--fg-dim); font-size: 0.8rem; }
#calendar .cal-note { color: var(--fg-dim); font-size: 0.75rem; margin-bottom: 0.35rem; }
canvas { display: block; width: 100%; }
#legend { display: flex; flex-wrap: wrap; gap: 0.3rem 1rem; margin-top: 0.45rem;
          font-size: 0.78rem; }
#legend .lg { display: inline-flex; align-items: center; gap: 0.35rem; }
#legend .sw { width: 10px; height: 10px; flex: none; border-radius: 2px; }
.chart-nav { display: flex; align-items: center; gap: 0.45rem; margin-top: 0.5rem; }
.hscroll { position: relative; flex: 1; height: 12px; border-radius: 6px;
           background: var(--bg-alt); border: 1px solid var(--border);
           cursor: pointer; }
.hscroll-thumb { position: absolute; top: 1px; bottom: 1px; left: 0;
                 background: var(--accent); opacity: 0.75; border-radius: 5px;
                 cursor: grab; }
.hscroll-thumb:hover { opacity: 0.9; }
.hscroll-thumb:active { cursor: grabbing; opacity: 1; }
.chart-nav button { flex: none; padding: 0.15rem 0.55rem; line-height: 1.2; }
#tooltip { position: absolute; display: none; pointer-events: none; z-index: 10;
           background: var(--bg-alt); border: 1px solid var(--border);
           border-radius: 6px; padding: 0.3rem 0.5rem;
           font: 0.72rem/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
           white-space: pre; color: var(--fg); }
#target-details { margin-top: 0.6rem; font-size: 0.72rem; line-height: 1.45;
                  color: var(--fg); }
#target-details h3 { font-size: 0.72rem; color: var(--fg-dim); font-weight: normal;
                     text-transform: uppercase; letter-spacing: 0.04em;
                     margin: 0.55rem 0 0.2rem; }
#target-details h3:first-child { margin-top: 0; }
#target-details table { border-collapse: collapse; width: 100%; }
#target-details th { color: var(--fg-dim); font-weight: normal; text-align: left;
                     white-space: nowrap; padding-right: 0.5rem;
                     padding-bottom: 0.15rem; vertical-align: top; }
#target-details td { text-align: left; padding-bottom: 0.15rem; }
#target-details .dim { color: var(--fg-dim); margin: 0.4rem 0; }
#xhair { position: absolute; display: none; width: 1px; background: var(--border);
         pointer-events: none; z-index: 9; }
.status { min-height: 1.15em; font-size: 0.8rem; color: var(--error);
          margin-top: 0.4rem; word-break: break-word; }
a { color: var(--accent); }
a:hover { text-decoration: underline; }
footer { margin-top: 1.25rem; color: var(--fg-dim); font-size: 0.8rem; }
footer summary { cursor: pointer; color: var(--fg); }
footer summary:hover { color: var(--accent); }
footer details ul { margin: 0.45rem 0 0.3rem 1.2rem; }
footer .credit { margin-top: 1rem; }
footer a { color: var(--accent); text-decoration: none; }
footer a:hover { text-decoration: underline; }
footer li { margin-bottom: 0.2rem; }
@media print {
  :root { --bg: #ffffff !important; --bg-alt: #ffffff !important;
          --fg: #111318 !important; --fg-dim: #44484f !important;
          --accent: #1e66f5 !important; --border: #999da8 !important;
          --error: #d20f39 !important; --button: #f2f3f5 !important;
          --button-hover: #e4e6ea !important; }
  body { filter: none !important; }
  body { background: #ffffff; }
  .wrap { width: 100%; padding: 0.5rem 0; }
  .layout { display: block; }
  .chart-col { display: block; }
  #sidebar, .chart-col { min-width: 0; }
  .panel { overflow: visible; }
  .chart-box, .finding-slot, .finding-panes, tr, .target-row,
  .sed-target-section, canvas,
  footer .credit { page-break-inside: avoid; break-inside: avoid; }
  #sidebar-strip, .theme-field, .chart-nav, #today-btn, .add-row,
  .target-row .rm, #simbad-btn, #add-btn, #copylink-btn, #import-btn,
  #png-btn, #pdf-btn, #export-btn, #reset-btn, #csv-btn,
  .panel h2 .pu, .panel h2 .pd, footer details { display: none !important; }
  #notes { display: none !important; }
  #notes-print { display: block !important; }
  header { position: static; }
}
</style>
</head>
<body>
<div class="wrap">
<header>
<div class="header-row">
<h1>Airmass chart &mdash; <span id="obs-title">__OBS_NAME__</span></h1>
<label class="theme-field"><span>Theme</span><select id="theme-sel">
  <option value="dark">Dark</option>
  <option value="light">Light</option>
  <option value="sepia">Sepia</option>
  <option value="solarized">Solarized</option>
  <option value="nord">Nord</option>
  <option value="contrast">High contrast</option>
  <option value="grayscale">Grayscale</option>
  <option value="grayscale_full">Grayscale (full)</option>
  <option value="red">Red (night)</option>
  <option value="green">Green (night)</option>
  <option value="blue">Blue (night)</option>
  <option value="purple">Purple (night)</option>
  <option value="pink">Pink (night)</option>
  <option value="yellow">Yellow (night)</option>
  <option value="orange">Orange (night)</option>
  <option value="viridis">Viridis</option>
  <option value="viridis_2">Viridis 2</option>
  <option value="inferno">Inferno</option>
  <option value="inferno_2">Inferno 2</option>
  <option value="plasma">Plasma</option>
  <option value="cotton_candy">Cotton Candy</option>
  <option value="cotton_candy_dark">Cotton Candy (Dark)</option>
  <option value="rbg">RBG</option>
  <option value="red_white_blue">Red/White/Blue</option>
</select></label>
<button id="top-btn" type="button">Top</button>
<span id="loading" class="loading-badge" hidden>Loading&hellip; please wait</span>
</div>
</header>
<div class="layout" id="layout">
<aside id="sidebar">
  <div class="panel" id="panel-observatory">
    <h2>Observatory</h2>
    <label class="field"><span>Preset</span><select id="preset"></select></label>
    <label class="field"><span>Latitude (&deg;)</span><input id="lat" type="number" step="0.00001"></label>
    <label class="field"><span>Longitude (&deg;)</span><input id="lon" type="number" step="0.00001"></label>
    <label class="field"><span>Elevation (m)</span><input id="elev" type="number" step="1"></label>
    <label class="field"><span>Time zone</span><select id="tz"></select></label>
  </div>
  <div class="panel" id="panel-time">
    <h2>Time range (local)</h2>
    <div class="field-row">
      <label class="field"><span>Start</span><input id="start" type="text" placeholder="YYYY-MM-DD HH:MM" spellcheck="false"></label>
      <button id="today-btn" title="Set a one-day range centered on tonight's midpoint (its closing midnight)">Today</button>
    </div>
    <div class="field-row">
      <label class="field"><span>End</span><input id="end" type="text" placeholder="YYYY-MM-DD HH:MM" spellcheck="false"></label>
      <button id="days-1" title="Make the range 1 day long from the start">1</button>
      <button id="days-2" title="Make the range 2 days long from the start">2</button>
      <button id="days-3" title="Make the range 3 days long from the start">3</button>
    </div>
    <div class="shift-row">
      <button id="shift-nmo" class="shift-btn" title="Move the whole range back one month (keeps its duration)">&minus;1 mo</button>
      <button id="shift-nwk" class="shift-btn" title="Move the whole range back one week (keeps its duration)">&minus;1 wk</button>
      <button id="shift-nd" class="shift-btn" title="Move the whole range back one day (keeps its duration)">&minus;1 d</button>
      <button id="shift-pd" class="shift-btn" title="Move the whole range forward one day (keeps its duration)">+1 d</button>
      <button id="shift-pwk" class="shift-btn" title="Move the whole range forward one week (keeps its duration)">+1 wk</button>
      <button id="shift-pmo" class="shift-btn" title="Move the whole range forward one month (keeps its duration)">+1 mo</button>
    </div>
    <div class="field-row">
      <label class="field"><span>Night of</span><select id="night-of"></select></label>
    </div>
  </div>
  <div class="panel" id="panel-display">
    <h2>Display</h2>
    <label class="field"><span class="panel-jump" data-panel="chart-box">Airmass chart</span><input id="chart-chk" type="checkbox" checked title="Show or hide the main chart with its overlay row, legend, and zoom controls; its range, zoom, and overlay choices stay saved with the workspace while it is hidden"></label>
    <label class="field"><span class="panel-jump" data-panel="summary-panel">Windows</span><input id="windows-chk" type="checkbox" checked></label>
    <label class="field"><span>Max airmass</span><input id="threshold" type="number" step="0.1" min="1.05"></label>
    <label class="field"><span>Curve</span><select id="curve-sel">
      <option value="airmass">Airmass</option>
      <option value="altitude">Altitude</option>
      <option value="azimuth">Azimuth</option>
      <option value="pa">Parallactic angle</option>
    </select></label>
    <label class="field"><span class="panel-jump" data-panel="wxreport-panel">Weather report</span><input id="wxreport-chk" type="checkbox"></label>
    <label class="field"><span class="panel-jump" data-panel="calendar-panel">Annual calendar</span><input id="calendar-chk" type="checkbox" checked></label>
    <label class="field"><span class="panel-jump" data-panel="finding-panel">Finding chart</span><input id="finding-chk" type="checkbox"></label>
    <label class="field"><span class="panel-jump" data-panel="sed-panel">SED</span><input id="sed-chk" type="checkbox" title="Plot the selected target's spectral energy distribution from its Simbad photometry"></label>
    <label class="field"><span class="panel-jump" data-panel="sky-panel">Sky view</span><input id="sky-chk" type="checkbox" title="Show the sky above the observatory with the constellation figures and the targets; scroll the time with the slider, the ctrl/⌘ wheel, or the Now button"></label>
    <label class="field"><span class="panel-jump" data-panel="notes-panel">Notes</span><input id="notes-chk" type="checkbox" checked title="Show or hide the Notes panel; the text stays saved with the workspace either way"></label>
  </div>
  <div class="panel" id="panel-targets">
    <h2>Targets</h2>
    <label class="field"><span>Extra info</span><input id="extra-chk" type="checkbox" title="Show a Target details window with each target's Simbad record: magnitudes in all bands, spectral type, parallax with its uncertainty and inverted distance, proper motion, radial velocity, and identifiers; click a row's cross to clear its record and ephemeris"></label>
    <div id="targets"></div>
    <div class="add-row">
      <input id="new-name" placeholder="Name">
      <input id="new-ra" placeholder="RA  h m s / h:m:s / deg">
      <input id="new-dec" placeholder="Dec d m s / d:m:s / deg">
      <select id="new-kind" title="Role of the new row: a science target, or a reference / calibrator star">
        <option value="target" selected>Target</option>
        <option value="reference">Reference</option>
      </select>
      <button id="simbad-btn" title="Look up this name in CDS Simbad">Simbad</button>
      <button id="add-btn">Add</button>
    </div>
    <div class="status" id="targets-status"></div>
    <div id="target-details" style="display:none"></div>
  </div>
  <div class="panel" id="panel-workspace">
    <h2>Workspace</h2>
    <div class="actions">
      <button id="copylink-btn" title="Copy a link that opens this exact setup">Copy link</button>
      <button id="import-btn" title="Load a workspace from an exported JSON file">Import JSON</button>
      <button id="png-btn" title="Download the chart as a PNG image">PNG</button>
      <button id="pdf-btn" title="Export this page as a PDF (opens the print dialog; choose &ldquo;Save as PDF&rdquo;)">PDF</button>
      <button id="export-btn">Export JSON</button>
      <button id="reset-btn">Reset</button>
    </div>
    <div class="ws-row">
      <select id="ws-select" title="Workspaces saved in this browser"></select>
      <button id="ws-save-btn" title="Save the current workspace under a name">Save</button>
      <button id="ws-load-btn" title="Load the selected workspace">Load</button>
      <button id="ws-delete-btn" title="Delete the selected workspace">Del</button>
    </div>
    <div class="simbad-row">
      <label class="field"><span>Simbad mirror</span><select id="simbad-mirror" title="Which CDS Simbad mirror the Simbad links and lookups use; the dots show which mirrors answered the last online check"></select></label>
      <div id="simbad-lights" title="Latest online check of each CDS Simbad mirror (green: answered, red: did not)"></div>
    </div>
    <input type="file" id="import-file" accept=".json,application/json" hidden>
    <div class="status" id="status"></div>
  </div>
  <div id="sidebar-strip" title="Drag to resize the left column"></div>
</aside>
<main class="chart-col">
  <div class="chart-box" id="chart-box">
    <div class="finding-row chart-controls">
      <label class="field"><span>LST axis</span><input id="lst-axis-chk" type="checkbox" title="Label the bottom time axis in local sidereal time (LST) instead of local time"></label>
      <label class="field"><span>Moon</span><input id="moon-chk" type="checkbox"></label>
      <label class="field"><span>Civil twilight</span><input id="civil-chk" type="checkbox"></label>
      <label class="field"><span>Nautical twilight</span><input id="nautical-chk" type="checkbox"></label>
      <label class="field"><span>Dawn/dusk ticks</span><input id="dusk-chk" type="checkbox" checked title="Sunrise and sunset (plus the twilight) tick marks under the time axis; omitted when the range exceeds two weeks"></label>
      <label class="field"><span>Weather</span><input id="weather-chk" type="checkbox"></label>
      <label class="field"><span>Hover text</span><input id="hover-chk" type="checkbox" checked title="Show the hover tooltip's text over the chart (the thin vertical crosshair line follows the cursor either way)"></label>
    </div>
    <canvas id="chart"></canvas>
    <div id="legend"></div>
    <div class="chart-nav">
      <div class="hscroll" id="hscroll" title="Drag to pan, click to jump">
        <div class="hscroll-thumb" id="hscroll-thumb"></div>
      </div>
      <button id="zoom-in" title="Zoom in" aria-label="Zoom in">+</button>
      <button id="zoom-out" title="Zoom out" aria-label="Zoom out">&minus;</button>
      <button id="zoom-reset" title="Reset zoom" aria-label="Reset zoom">&#8634;</button>
      <button id="center-now" title="Center the view on the current time" aria-label="Center on current time">&#9678;</button>
    </div>
    <div id="xhair"></div>
    <div id="tooltip"></div>
  </div>
  <div class="panel" id="finding-panel" style="display:none">
    <h2>Finding chart</h2>
    <div class="finding-row">
      <label class="field"><span>Target</span><select id="finding-target"></select></label>
      <label class="field"><span>Zoom</span>
        <input type="range" id="finding-zoom" min="0" max="1000" step="1"
               value="1000">
        <span id="finding-zoom-label">7.5&prime;</span></label>
    </div>
    <div id="finding-panes" class="finding-panes">
      <div class="finding-pane" id="finding-chart-pane">
        <div class="finding-caption">Star chart <a id="finding-simlink" target="_blank" rel="noopener"></a></div>
        <canvas id="finding-chart"></canvas>
        <div id="finding-nearest" class="finding-nearest"><span class="finding-dim">Hover the star chart or the sky image for object info</span></div>
      </div>
      <div class="finding-pane" id="finding-img-pane">
        <div class="finding-caption">Sky image (DSS2 color, CDS)</div>
        <div id="finding-img-wrap" class="finding-img-wrap">
          <img id="finding-img" class="finding-img" alt="DSS2 color sky image">
          <canvas id="finding-img-overlay" class="finding-img-overlay"></canvas>
        </div>
        <div id="finding-scale" class="finding-scale">
          <span id="finding-scale-label">5&prime;</span>
          <div id="finding-scale-bar" class="finding-scale-bar"></div>
        </div>
        <div id="finding-img-status" class="finding-caption"></div>
        <div id="finding-details" class="finding-details"></div>
      </div>
    </div>
    <div id="finding-rows" style="display:none"></div>
    <div id="finding-status" class="finding-status"></div>
  </div>
  <div class="panel" id="sed-panel" style="display:none">
    <h2>SED</h2>
    <div class="sed-row">
      <label class="field"><span>Target</span><select id="sed-target"></select></label>
      <label class="field"><span>Units</span>
        <select id="sed-units" title="Plotted quantity per band"></select></label>
      <label class="field"><span>Lines</span><input id="sed-lines-chk" type="checkbox" checked title="Connect the plotted points with dashed lines"></label>
      <label class="field"><span>Model fit</span><input id="sed-model-chk" type="checkbox" checked title="Plot the fitted model spectrum (faint diamonds at the plotted bands in the magnitude units, its scaled curve in the flux units)"></label>
      <label class="field"><span>Info</span><input id="sed-info-chk" type="checkbox" checked title="Show the band tables beneath the plot"></label>
      <button id="sed-csv-btn" title="Download the target's photometry as CSV">SED CSV</button>
    </div>
    <div class="status" id="sed-status"></div>
    <canvas id="sed-chart"></canvas>
    <div id="sed-edge" title="Drag to resize the plot"></div>
    <div id="sed-table-wrap"></div>
    <div class="status" id="sed-units-note"></div>
  </div>
  <div class="panel" id="sky-panel" style="display:none">
    <h2>Sky view</h2>
    <div class="finding-row">
      <label class="field"><span>Start</span><input id="sky-start" type="text" placeholder="YYYY-MM-DD HH:MM" spellcheck="false"></label>
      <label class="field"><span>End</span><input id="sky-end" type="text" placeholder="YYYY-MM-DD HH:MM" spellcheck="false"></label>
    </div>
    <div class="finding-row">
      <div class="sky-slider-wrap">
        <input id="sky-slider" type="range">
        <div class="sky-scale" id="sky-scale" title="The sun's rise and set across the range: a tick per crossing with its local time and an up- or down-arrow within a day, the arrows alone under two weeks, and non-overlapping dates at the day boundaries beyond"></div>
      </div>
      <button id="sky-play-btn" title="Sweep the range at the chosen speed, a multiple of real time (1x the default; 100000x plays a day in about 1 s), looping back to the start at the range end; click again to stop">Play</button>
      <select id="sky-speed" title="The Play sweep's speed as a multiple of real time; 1x plays the range at live speed">
        <option value="1">1x</option>
        <option value="2">2x</option>
        <option value="5">5x</option>
        <option value="10">10x</option>
        <option value="100">100x</option>
        <option value="200">200x</option>
        <option value="500">500x</option>
        <option value="1000">1000x</option>
        <option value="2000">2000x</option>
        <option value="5000">5000x</option>
        <option value="10000">10000x</option>
        <option value="20000">20000x</option>
        <option value="50000">50000x</option>
        <option value="100000">100000x</option>
      </select>
      <button id="sky-live-btn" title="Keep the sky view live with the current time: the range becomes the current day/night (local noon to noon) and the view time follows now, refreshed once a second, resetting the Speed to 1x; click again to stop">Live</button>
      <button id="sky-now-btn" title="Set the range to the current day/night (local noon to noon) and the view time to now">Now</button>
      <button id="sky-today-btn" title="Restore the sky range to its default, the chart's range (clears the sky's Start and End); the view time is kept, clamped to the new range">Today</button>
      <span id="sky-time-label" class="status"></span>
    </div>
    <div class="finding-row sky-checks">
      <label class="field"><span>Airmass shading</span><input id="sky-shade-chk" type="checkbox" checked title="Shade the region beyond the max-airmass circle, where the targets are too low, light gray"></label>
      <label class="field"><span>Constellations</span><input id="sky-cons-chk" type="checkbox" checked title="Draw the constellations' stick figures and figure stars"></label>
      <label class="field"><span>Chart line</span><input id="sky-sync-chk" type="checkbox" checked title="Mark the sky view's shown time on the airmass chart with a dashed line, labeled with the local sidereal time at that instant (the RA transiting there)"></label>
      <label class="field"><span>Meridian</span><input id="sky-meridian-chk" type="checkbox" checked title="A dashed line across the meridian, from the northern horizon point through the zenith to the southern one"></label>
      <label class="field"><span>Zenith</span><input id="sky-zenith-chk" type="checkbox" checked title="An X mark at the zenith"></label>
      <label class="field"><span>Sun</span><input id="sky-sun-chk" type="checkbox" checked title="A sun symbol (a disc with eight rays) at the Sun's position, while it is above the horizon"></label>
      <label class="field"><span>Moon</span><input id="sky-moon-chk" type="checkbox" checked title="A moon-phase glyph at the Moon's topocentric position, while it is above the horizon"></label>
      <label class="field"><span>Day background</span><input id="sky-day-chk" type="checkbox" checked title="A day-sky tint that fills the circle while the Sun is up - pale yellow in the light theme, light blue in the dark one - fading in through the morning civil twilight and out through the evening one; the other themes tint with their own day-shade color"></label>
    </div>
    <div class="status" id="sky-status"></div>
    <canvas id="sky-canvas"></canvas>
  </div>
  <div class="panel" id="summary-panel">
    <h2>Observing windows</h2>
    <div class="actions">
      <label class="field"><span>Target</span><select id="windows-target"></select></label>
      <label class="field"><span>Usable bands</span><input id="bands-chk" type="checkbox" checked></label>
    </div>
    <div id="summary"></div>
    <div class="actions">
      <button id="csv-btn" title="Download the observing windows as CSV">Windows CSV</button>
    </div>
  </div>
  <div class="panel" id="wxreport-panel" style="display:none">
    <h2>Weather report</h2>
    <div class="field-row">
      <label class="field"><span>Units</span><select id="wx-units"><option value="metric">Metric</option><option value="imperial">Imperial</option></select></label>
      <label class="field"><span>Timeframe</span><select id="wx-timeframe"><option value="daily">Daily</option><option value="hourly">Hourly</option></select></label>
    </div>
    <div id="wxreport"></div>
  </div>
  <div class="panel" id="calendar-panel">
    <h2>Annual calendar</h2>
    <div class="actions">
      <label class="field"><span>Target</span><select id="calendar-target"></select></label>
    </div>
    <div id="calendar"></div>
  </div>
  <div class="panel" id="notes-panel">
    <h2>Notes</h2>
    <textarea id="notes" rows="4" placeholder="Notes for this workspace &mdash; saved with it and printed in PDFs."></textarea>
    <pre id="notes-print"></pre>
    <div class="actions">
      <button id="notes-txt-btn" title="Download the notes as a text file">Text</button>
    </div>
  </div>
</main>
</div>
<footer>
<details id="instructions">
<summary>Instructions</summary>
<ul>
<li><b>Observatory</b>: pick a preset or enter latitude, longitude, and elevation; the time zone dropdown lists common zones (the current zone is preselected).</li>
<li><b>Time range</b>: the Start and End fields bound the range in local time; both accept a bare date, which completes to local midnight, and unusable text is not committed (the last usable range is kept and the status line says what the fields want); editing the End changes the duration (an End at or before the Start is ignored), and the &minus;1 mo / &minus;1 wk / &minus;1 d / +1 d / +1 wk / +1 mo buttons shift the whole range while keeping its length (month steps follow the local calendar, clamping the day of month); the Today button sets a one-day range centered on tonight's midpoint (the night's closing midnight), running from the current local noon to the next local noon; the 1 / 2 / 3 buttons set the duration to one, two, or three days from the Start; the Night of dropdown jumps the range to any local night from yesterday through two weeks ahead (each entry gives the night's best target altitude and the Moon's illumination at its closing midnight).</li>
<li><b>Display</b>: curve mode (airmass, altitude, azimuth, or parallactic angle) and the Max airmass value; the Airmass chart checkbox shows or hides the main chart with its overlay row, legend, and zoom controls (its range, zoom, and overlay choices stay saved with the workspace while it is hidden); the Windows, Weather report, Annual calendar, Finding chart, SED, Sky view, and Notes checkboxes add their panels; clicking one of those names jumps to its panel, turning it on first if it is off, while clicking the checkbox itself toggles it. The LST axis, Moon, Civil twilight, Nautical twilight, Dawn/dusk ticks, and Weather checkboxes sit in a row above the main chart and toggle those overlays; the Usable bands checkbox sits in the Observing windows panel and toggles the shaded bands showing when each target is at or below the threshold.</li>
<li><b>Panel order</b>: the small up/down arrows at the right end of each window's title move that window one slot up or down within its column (the sidebar windows among themselves, the main-column windows among themselves), skipping hidden windows; the arrows are disabled at the ends. The order is per-page only; it returns to the built-in layout on reload or Reset.</li>
<li><b>Targets</b>: one row per target with its color, name, RA, Dec, and V magnitude; each row's first cell is a checkbox that shows or hides the target in every panel &mdash; while hidden it drops out of the airmass chart (its curve, usable-window band, transit tick, legend entry, and hover line), the sky view, the observing windows, the annual calendar, the SED, the finding chart, and the Target details, and the panels' target dropdowns fall back to the first visible target &mdash; and the choice saves with the workspace and the shared link; the rows sit in a Targets section, and once a reference exists a References &amp; calibrators section appears below it. The name is a link to the object's CDS Simbad page (opens in a new tab; double-click renames it in place, Enter saves, Esc cancels; renaming a target moves the association to it on the references that calibrate it, and unname clears it); the Simbad button looks a name up in CDS Simbad (needs internet), + adds a row, &#8635; refreshes the row's Simbad record (parallax, distance, proper motion, identifiers), and &#215; removes it (clearing the association on the references that pointed at it). The add-row form's role choice makes a new row a Target (the default) or a Reference. Each target row has a ref button that moves it to the references (its curve turns dashed, its sky-view marker a hollow square, its name in the dropdowns, the chart legend, and the Target details marked (ref)), and each reference row a target button that moves it back (clearing its association); a reference that calibrates a target shows a &ldquo;for &lt;name&gt;&rdquo; chip. Each target row also has a Cal button: a picker opens under the row with a radius slider (2&ndash;20&prime;, default 10&prime;) over one CDS Simbad coordinate search (a fixed 20&prime; radius, cached while the target&rsquo;s coordinates stay unchanged, needs internet), ranking up to 12 stellar candidates by separation, V magnitude closeness to the target&rsquo;s, and spectral-type match (workspace objects and non-stellar types excluded), each name linked to CDS Simbad (new tab); Add appends the star as a reference for that target, carrying its V magnitude and spectral type where Simbad states them. The panel's own status line below the form reports the Simbad name lookup, an Add parse error, each row's record refresh, and the calibrator search (including its errors).</li>
<li><b>Main chart</b>: left axis airmass, right axis altitude (parallactic-angle mode keeps only its left axis); bottom axis local time (or LST with the LST axis option), top UTC; the checkbox row above the plot toggles the LST axis, the Moon curve, the civil and nautical twilight overlays, the dawn/dusk ticks (omitted when the range exceeds two weeks), and the weather bands.
Shading marks day, twilight, and night; the red circle at the top marks the current time and stays live with it, the chart redrawing about once a second while it is shown. Hover for each visible target's details (a target hidden with its row's checkbox drops out of every panel and is listed nowhere). The legend under the chart links each target's name to its CDS Simbad page (new tab). The wheel scrolls the page; Ctrl/&#8984;+wheel zooms about the cursor; dragging inside the plot pans; the + / &minus; buttons, the scrollbar, and the arrow keys adjust the view; the &#9678; button expands the time range until the current time sits exactly at its center, mirroring the longer of the before-now and after-now portions onto the shorter side; 0, R, or a double-click resets. A rain drop or a lightning bolt along the top marks forecast hours with rain or thunder, and a moon glyph with its illumination percent marks each local midnight.</li>
<li><b>Observing windows</b>: the Target dropdown lists the first target by default, any other target, or All targets, and the Usable bands checkbox toggles the chart's shaded bands; the target name links to its CDS Simbad page (new tab); per night, the usable windows with durations, transit times and airmass, the field (parallactic-angle) rotation accrued above the airmass threshold, the Moon's phase at mid-night and its rise and set that night (or whether it stays up or down all night), and, with Weather on, the day's maximum hourly rain chance and average clear-sky fraction.</li>
<li><b>Annual calendar</b>: the Target dropdown shows the first target by default, any other target, or All targets; the target name links to its CDS Simbad page (new tab); twelve months of coverage per target &mdash; usable hours, usable nights, hours per night, the span of usable days, and the month's best airmass.</li>
<li><b>Notes</b>: free text saved with the workspace state (the browser's storage, the shared link, and the exported JSON) and printed in PDFs; the Text button downloads it as a notes.txt file.</li>
<li><b>SED</b>: with the SED checkbox in the Display panel, a target SED window plots the selected target&rsquo;s photometry from its CDS Simbad record as magnitude points in the target&rsquo;s color at each band&rsquo;s effective wavelength (logarithmic wavelength axis, brighter magnitudes up, vertical error bars for stated uncertainties, dashed connector lines between the plotted points when the panel&rsquo;s Lines checkbox is on, and the fitted model&rsquo;s faint diamonds at the plotted bands&rsquo; model magnitudes (joined by a dashed connector) in the magnitudes units, or its scaled curve in the flux units, while the panel&rsquo;s Model fit checkbox is on (the default); the Units dropdown chooses magnitudes (the default), F&lambda; (W m&minus;&sup2; &micro;m&minus;&sup1;), or &lambda;F&lambda; (W m&minus;&sup2;), and in the flux units only the Vega-calibrated bands U, B, V, R, I, J, H, K plot (on a logarithmic axis), the others staying in the table and the CSV; the Target dropdown picks a target, or All targets (together) &mdash; every target on the one chart, each in its own color with a legend and a table section per target, each section's heading linking the target's name to its CDS Simbad page (new tab) &mdash; or All targets (separate) &mdash; each target with its own chart and table, stacked, each chart sized to the window&rsquo;s width like the single-target plot, each section carrying its own Lines and Model fit checkboxes (defaulting to the panel&rsquo;s) and a drag strip under its plot that resizes only that plot; a table below the plot lists band, wavelength in &micro;m, magnitude, model magnitude (the fitted model&rsquo;s synthetic photometry per band, a dash where no usable fit exists), F&lambda; (W m&minus;&sup2; &micro;m&minus;&sup1;) and &lambda;F&lambda; (W m&minus;&sup2;) (the record&rsquo;s fluxes in the Vega system, a dash where the band has no sourced zero point, or no effective wavelength for &lambda;F&lambda;), model F&lambda; and model &lambda;F&lambda; (the fit scaling times the model&rsquo;s per-band flux, a dash where no usable fit exists), uncertainty, and reference (each reference cell of a named target&rsquo;s table links to its CDS Simbad name-search page, opening in a new tab, the word Simbad where the record lacks a reference, and a nameless target&rsquo;s cell is a plain dash), and the SED CSV button downloads the same data, with model_magnitude, flux_wm2_um, model_flux_wm2_um, fluxlam_wm2, and model_fluxlam_wm2 columns (empty where no usable fit exists or the band has no sourced zero point) and a &ldquo;# Model:&rdquo; header line naming the fitted model and its statistics when a fit was made, as a CSV file (one block per target with photometry in the All targets choices). The record is fetched once per target name (needs internet) and stored with the target afterwards. The panel fits the one scaling N = (R/d)&sup2; over the U&ndash;K magnitudes with stated errors, where two or more state one (or, where one or none does, over all of them equally weighted, the single stated error ignored) to the minimum-&chi;&sup2; model of the model-spectrum grid (sed_model_grid.json, fetched beside the page on first use; the SVO BT-Settl / BT-NextGen grid, 2300&ndash;10000 K at log g 4.0, 4.5, 5.0, and log g 5.5 to 5000 K, [Fe/H] 0.0; Allard &amp; Homeier 2012, 2012RSPTA.370.2765A; the status prefix &ldquo;Model spectrum (Teff, log g fitted):&rdquo;), and plots the model faint under the points in the panel&rsquo;s units &mdash; diamonds at the plotted bands&rsquo; model magnitudes (joined by a dashed connector) in the magnitudes units, the scaled curve in the flux units &mdash; and &mdash; with a stated parallax &mdash; lists the fitted radius R = d&radic;N with its error and the distance in the status line and the Target details window; a target whose photometry gives no usable fit (no U&ndash;K photometry at all, or a single U&ndash;K magnitude) carries the fit&rsquo;s one-line status note instead. The plot resizes like the airmass chart: dragging the window&rsquo;s bottom edge or corner, or the thin strip directly under the plot (which resizes only the plot, not the window), sets a manual height, and without one its height is half its width (both clamped); it follows the page theme; the axis ranges give the plotted data 20% headroom on each side.
Hovering within 8 px of a plotted point shows a tooltip anchored 12
px below it with the band (the target&rsquo;s name first in the All
targets (together) view), the effective wavelength in &micro;m, and
the magnitude with its uncertainty when stated, both flux values
(F&lambda; and &lambda;F&lambda;) for the Vega-calibrated bands U, B, V,
R, I, J, H, K, and the band&rsquo;s reference where the record states one;
it hides when the pointer moves off the point or off the plot.</li>
<li><b>Sky view</b>: with the Sky view checkbox in the Display panel, a sky view window shows an orthographic view of the sky above the observatory &mdash; zenith at the center, north up, east left, the horizon as a circle with N, E, S, and W just outside it &mdash; with the 88 modern constellations&rsquo; IAU stick-figure lines and figure stars (fetched from constellations.json beside the page on first use of the panel; needs internet) and the targets (a reference / calibrator as a hollow square in its color instead of a dot): above the horizon as a dot in each target&rsquo;s color with its name beside it, below it dimmed just outside the circle at the point where it next crosses the horizon (where it will rise), which stays put while the target is down; a target that never rises is not marked. The sky view has its own Start and End date fields (the chart&rsquo;s range while they are unset; the first edit to either makes the sky&rsquo;s range its own, independent of the chart&rsquo;s). The sky time is scrollable: the slider sets it, the ctrl/⌘ mouse wheel over the view steps it by 15 minutes (up steps forward) while a plain wheel scrolls the page, the Now button sets the range to the current day/night (local noon to noon) and the view time to now, the Live button keeps the view live with the current time (the range at the current day/night and the view time at now, refreshed once a second, resetting the Speed to 1x on start; click it again, or edit the range, to stop it), the Today button restores the range to the chart's (the sky's default, clearing its own Start and End) and keeps the view time, clamped to the new range, and the Play button sweeps the range at the chosen Speed, a multiple of real time (the Speed dropdown offers 1x, the default, 2x, 5x, 10x, 100x, 200x, 500x, 1000x, 2000x, 5000x, 10000x, 20000x, 50000x, and 100000x; a day plays in about 1 s at 100000x), looping back to the start at the range end, each choice clamped to the range; the readout gives it with the date and seconds in the sky&rsquo;s time zone, the local sidereal time, and with the date in UT. The window starts 670 px tall, resizes like the other panels, and follows the page theme. The Airmass shading checkbox (default on) shades the region beyond the max-airmass circle light gray, and the Constellations checkbox (default on) draws the constellations' stick figures and figure stars. The Meridian checkbox (default on) draws a dashed line across the meridian, from the northern horizon point through the zenith to the southern one, and the Zenith checkbox (default on) marks the zenith with an X. The Sun checkbox (default on) shows a disc-and-rays sun symbol at the Sun's position while it is above the horizon, the Moon checkbox (default on) shows a moon-phase glyph at the Moon's topocentric position while it is above the horizon, and the Day background checkbox (default on) fills the circle with a day-sky tint - pale yellow in the light theme, light blue in the dark one - that fades in through the morning civil twilight and out through the evening one (the other themes tint with their own day-shade color instead of either). A small inset in the top-left corner of the view shows Earth's orbit around the Sun for the shown date (viewed from above the north ecliptic pole: the Sun at the center, the Earth a dot on the orbit at its position for the date, moving counterclockwise as the time advances). The Chart line checkbox (default on) marks the sky view's shown time on the airmass chart with a dashed line, labeled with the local sidereal time at that instant (the RA transiting there), with a legend entry. Directly under the slider, on its own track (the bar is inset by half the 14 px thumb width at each end, so a tick sits where the thumb is at that time), a scale bar marks the sun's rise and set across the range, tiered by the range's length: within a day, one tick per crossing, its label (above the tick) the local time and an up- or down-arrow for rising or setting; under two weeks, the arrows alone, one per crossing, no ticks; beyond two weeks, non-overlapping dates at the local day boundaries inside the range (a boundary within 1.5 % of either end is dropped so the labels stay in the bar); when labels crowd, a label within 52 px of the previous kept one (12 px for the bare arrows) is dropped, its tick kept in the day tier. Hovering a figure star shows its name (proper name first, then Bayer or Flamsteed designation, then Hipparcos id) and V magnitude in a small tooltip beside the star; clicking it opens its CDS Simbad object page in a new tab.</li>
<li><b>Workspace</b>: save named copies in this browser (each dropdown label shows the saved setup&rsquo;s name, observatory, target count, and save time in UTC), import an exported JSON file, export, Copy link (encodes the full setup in the URL), download the chart as a PNG, export the whole page as a PDF through the browser&rsquo;s print dialog (choose &lsquo;Save as PDF&rsquo;; it prints in the light theme), pick the Simbad mirror (the dots show which mirrors answered the online check; the first answering mirror is used unless a saved choice is up), and reset to the initial state.</li>
<li><b>Header</b>: the title bar stays pinned at the top of the page as you scroll; its Top button smooth-scrolls back to the very top; while a network reply is in flight (the weather, a Simbad record, the model-spectrum grid, a finding-chart sky image, or the sky view&rsquo;s constellation file) a badge names what is being fetched.</li>
<li><b>Theme</b>: Dark, Light, Sepia, Solarized, Nord, High contrast, Grayscale (a monochrome palette), Grayscale (full) (the night palette with every color on the page desaturated to gray), the night themes Red, Green, Blue, Purple, Pink, Yellow, and Orange, or the Viridis, Inferno, and Plasma colormap themes (with second variants of the first two, Viridis 2 and Inferno 2, the same colormap anchored on its other end), plus the Cotton Candy (a pastel pink-and-blue light theme) and Cotton Candy (Dark) (near-black with pink and dodger-blue accents), RBG (a dark theme built on the red, blue, and green primaries), and Red/White/Blue (deep navy with white text, a blue accent, and red highlights) themes; the choice is remembered in this browser.</li>
</ul>
</details>
<details id="extra-details">
<summary>Extra details</summary>
<ul>
<li>Airmass: Kasten &amp; Young (1989), normalized so X(90&deg;) = 1; the airmass and altitude curves are hidden below the horizon, and in airmass mode the dotted line marks X = 2. The azimuth and parallactic-angle curves are drawn over the whole window, above and below the horizon alike, and break where their value wraps by more than 180&deg; between samples; the parallactic angle (0&deg; on the meridian, positive west of it) spans -180&deg; to +180&deg; on the left axis.</li>
<li>Twilight shading marks day / civil / nautical / astro / night.</li>
<li>Entered ICRS coordinates are precessed to the mean equator/equinox of date (IAU 2006; nutation omitted), so altitudes agree with the desktop app to ~0.01&deg;. The Simbad button looks a name up in CDS Simbad (needs internet; mirrors tried in order).</li>
<li>Chart navigation: the wheel scrolls the page as usual, Ctrl/&#8984;+wheel anywhere over the chart zooms about the cursor, and the + / &minus; buttons zoom, the scrollbar under the chart pans (drag the thumb) or jumps (click the track), dragging inside the plot pans, dragging the left or right plot edge resizes the window, dragging the chart&rsquo;s right edge, bottom edge, or bottom-right corner resizes it (the same edges resize any panel), dragging the strip at the right edge of the left column resizes the whole column, and double-clicking or the &#8634; button resets to the full range; the &#9678; button expands the time range symmetrically about the current time: the longer of the before-now and after-now portions is kept and mirrored onto the shorter side, so the current time sits exactly at the middle of the range (when the current time is outside the range, the range grows until it is contained), and the zoomed view resets to the full range; the arrow keys pan by 10% of the visible window, + / &minus; zoom, and 0 or R resets. The bottom time axis is local (or local sidereal time with the
LST axis option), the top one UTC; hovering shows both times plus each target&rsquo;s altitude, azimuth, airmass, parallactic angle, and its rotation rate in degrees per minute at that instant, while the Hover text checkbox (default on) is set &mdash; a thin vertical crosshair line follows the cursor over the plot either way.</li>
<li>Panel order: the up/down arrows at the right end of each window's title move that window one visible slot up or down within its column (the sidebar windows among themselves, the main-column windows among themselves), skipping hidden windows; the arrows are disabled at the column ends. The order is per-page only and is not saved with the state.</li>
<li>Header: the title bar stays pinned at the top of the page while you scroll (position: sticky with the page's background behind it); its Top button smooth-scrolls the page back to the very top; in the PDF export the header prints in place.</li>
<li>Initial workspace (site/default_workspace.json) generated by airmass-gui on __GENERATED__; a first visit and Reset center its range on tonight's local midnight, keeping its duration. Edits stay in this browser (localStorage) until you export or reset.</li>
<li>Night of: the dropdown in the Time range panel offers the local nights from yesterday through fourteen days ahead, each labeled with the best altitude of up to two targets over that night (sampled every half hour) and the Moon's illumination at the night's closing midnight; choosing an entry sets the range to that local midnight for one day, and any range that does not start on an offered night shows as (custom range).</li>
<li>Sharing: the URL encodes the full workspace (&#35;w= fragment) — Copy link in the Workspace panel copies it, and opening it loads that exact setup.</li>
<li>Workspaces: save named copies in this browser (stored as {state, saved}; copies saved by older versions without a save time keep their name only as the label and still load), import an exported JSON file, download the chart as a PNG image, or export the whole page as a PDF: the PDF button switches the page to the light theme, opens the browser&rsquo;s print dialog, and restores the previous theme when the browser fires afterprint (the @media print rules stack the columns, hide the screen-only buttons, the theme picker, and the footer&rsquo;s Instructions and Extra details, and keep panels, rows, and canvases from splitting across pages &mdash; the print layout is flattened to plain blocks so the chart's break rule is honored, and a chart that does not fit in the remaining space moves whole to the top of the next page; Export JSON keeps the desktop-app file shape).</li>
<li>Simbad mirrors: the Simbad mirror dropdown in the Workspace panel picks which of the three CDS Simbad mirrors (simbad.cfa.harvard.edu, simbad.idia.ac.za, simbad.u-strasbg.fr) the page&rsquo;s Simbad links and lookups use; on load each mirror is probed with a bare GET (6 s timeout, no loading badge) and gets a dot &mdash; green when it answered with a 2xx reply, red when it did not, faint while not yet checked. Without a choice, or a choice on a down mirror, the first mirror that answered (in list order) is used and the dropdown follows it; a choice is saved with the workspace. The name lookup and the finding-chart star query try the chosen mirror first and fail over through the others in order; changing the choice re-renders the targets list, the observing windows, and the annual calendar&rsquo;s Simbad links, and the finding chart&rsquo;s and sky view&rsquo;s links update on their next redraw.</li>
<li>Now: when the current time falls in the displayed window, a red vertical line with a filled circle at the top of the chart marks it, and it stays live without any interaction: a now tick fast-redraws the chart once a second while the current time lies in the window (at most once a minute while it lies before the window), and stops once the current time passes the window's end (the next draw re-arms it to match the window). The sky-time line (with the sky view on and its Chart line option, default on) is a dashed vertical at the sky view's shown time, labeled with the local sidereal time at that instant (the RA transiting there), drawn while that time falls in the window.</li>
<li>Performance: the chart&rsquo;s astronomy &mdash; each target&rsquo;s altitude and azimuth, the Moon&rsquo;s, and the Sun&rsquo;s horizon crossings &mdash; is computed once per state, at grid times one minute apart (capped at one per hour for very long ranges), and reused on every redraw and by the summary and calendar panels, so panning, zooming, and resizing stay fast on long ranges; a view narrower than 64 grid steps computes its target and Moon curves exactly instead of reading the grid.</li>
<li>Windows: the dashed line marks your airmass threshold, colored ticks on the time axis mark transits, and the panel below the chart lists, for the target chosen in its Target dropdown (the first by default, any target, or All targets, which adds the any-target cumulative to the header), per-night windows, transit times and airmass, plus the total field (parallactic-angle) rotation accrued while the target is below the threshold, the Moon's phase (illumination and name) at mid-night, that night's Moon rise and set in local time (or a note that the Moon stays up or down for the whole day's part), and, with Weather on, the day's maximum hourly rain chance and average clear-sky fraction.</li>
<li>Annual calendar: for the target chosen in its Target dropdown (the first by default, any target, or All targets for every one), twelve months of coverage &mdash; usable hours, usable nights (distinct days with at least one usable hour), usable hours per night, the span of usable days, and the local time and airmass of the month&rsquo;s lowest-airmass sample above the horizon. An hour is usable while the target is below the threshold and the sky is dark (sun at or below &minus;12&deg;); sampling is one hour, so windows shorter than about an hour may be missed.</li>
<li>Notes: free text saved with the workspace state (the browser's storage, the shared URL, and the exported JSON) and printed in PDFs &mdash; on screen the text field is shown, and in print a plain-text copy takes its place (browsers clip textarea content to the visible box); the Text button downloads it as a notes.txt file, and an empty field reports that there is nothing to export. It starts blank for a fresh workspace. The Notes checkbox in the Display panel shows or hides the panel (and its print copy) without touching the text, which stays saved and reappears when the panel is re-enabled.</li>
<li>Weather (hidden by default; enable it with the Weather checkbox in the Display panel): the cloud band fills the plot with the hourly cloud cover; a rain drop along the top marks hours with precipitation or at least a 40% rain chance and a lightning bolt marks thunderstorm hours (WMO weather codes 95/96/99); each per-night list adds the day's maximum hourly rain chance and the average clear-sky fraction. The forecast runs from about 16 days back to about 15 days ahead (needs internet).</li>
<li>Weather report (hidden by default; enable it with the Weather report checkbox in the Display panel): the current conditions at the observatory, a caption naming the source, Open-Meteo (open-meteo.com), and the table for the panel's Timeframe choice \u2014 Daily (the default) shows one row per day for eight days, and Hourly shows one row per hour for the next 48 hours (the first row the next local hour, the time labeled with its day except on today's rows) \u2014 condition and its display symbol, temperature (minimum and maximum per day, the hour's temperature on the hourly rows), rain chance, cloud cover (mean per day, per hour on the hourly rows), wind (maximum per day, per hour on the hourly rows), and, on the daily rows, the Moon's illumination at the day's closing midnight (temperatures and wind in the units of the panel's Units choice, metric by default); below the daily table, for United States sites, the official NWS point forecast (condition text, min and max temperature, maximum rain chance, and maximum wind per day; NWS covers seven days, so it is shown with the daily timeframe only), and links to the underlying weather services, including the Meteoblue meteogram for the site's coordinates (needs internet; fetched from open-meteo and api.weather.gov, each cached for one hour; the links open in new tabs).</li>
<li>Moon symbols: a glyph at each local midnight shows the Moon&rsquo;s phase, with its illumination in percent beside it; always shown, independent of the Moon curve.</li>
<li>Targets: with Extra info checked, a Target details window under the rows shows each target's full Simbad record (magnitudes in all bands, spectral type, parallax with its uncertainty and the inverted distance, proper motion, radial velocity, and identifiers), its heading linking the target's name to the object's CDS Simbad page (new tab); a row's status text shows the stored ephemeris point count, and clicking its cross clears the record and ephemeris.</li>
<li>Finding chart (hidden by default; enable it with the Finding chart checkbox in the Display panel): a star chart centered on the selected target &mdash; the Target dropdown offers each target, or an All targets choice that shows one finding chart and sky image per workspace target, stacked in rows &mdash; drawn from a Simbad coordinate query (needs internet; nearby objects sized by V magnitude, N / E arrows, north up, east left, and a cross on each other workspace target, names to the left of the crosses), plus an inline sky image: a DSS2 color cutout generated by the CDS HiPS2FITS service (up to 15&prime; across at about 1.8&Prime; per pixel; needs internet), a scale bar below it, and a note that the image is unavailable if the service does not reply with one; the chart and the image are centered on the target&rsquo;s J2000 position so they agree, and the cutout&rsquo;s field of view is twice the chart&rsquo;s radius, so the two cover the same field; the chart and the image are the same fixed size, and each window grows taller, not wider, as its info tables fill in; hovering the star chart or the sky image shows the equatorial coordinates under the cursor and, for the nearest Simbad object drawn in the pane being hovered (the star query reaches past both panes&rsquo; fields to the canvas diagonal), its name and angular offset from the cursor (the nearest object is marked with an encircled crosshair on whichever of the star chart and the sky image shows it, in the theme&rsquo;s highlight color: red in dark and light, white in the single-color night themes, and bright yellow in the colormap themes), with its basic fields below the star chart (RA/Dec, magnitudes in all available bands, spectral type, object type, offset from the target, and bibliography/note counts) and its record fields below the sky image (parallax with uncertainty, distance, proper motion, radial velocity, and identifiers), a dash in a row the object lacks; the record fields come from a second Simbad lookup by name, shown as a "querying" row while in flight (cached per name, throttled to one query per 1.5 s, retried after about 10 minutes on failure);; the star chart&rsquo;s caption links the selected target to its CDS Simbad name-search page (opens in a new tab), clicking the encircled crosshair on the star chart or the sky image opens the hovered object&rsquo;s page (new tab), and target names in the Targets panel open the same pages; the star query pads the radius out to the square canvas&rsquo;s diagonal, so the whole canvas is covered; the zoom slider (logarithmic) runs the search radius from 0.5&prime; to 7.5&prime;, the sky image&rsquo;s maximum field (15&prime; across), with the current radius shown beside it, the chart re-scaling live as the slider moves and the sky image re-fetching to match (each row in the All targets rows follows its own target).</li>
<li>SED (hidden by default; enable it with the SED checkbox in the Display panel): a magnitude plot of the selected target&rsquo;s photometry from its CDS Simbad record &mdash; the same record the Targets panel&rsquo;s refresh button and the Target details window use, fetched once per target name on first use (needs internet) and then stored with the target &mdash; with each band as a point at its effective wavelength (U, B, V, R, I, the u&prime;&ndash;z&prime; prime-designation bands, Gaia G/BP/RP, J, H, K, W1&ndash;W4, and Hubble F606W/F814W; a band without a known effective wavelength is kept in the table and the CSV but not plotted), the target&rsquo;s color, a vertical error bar for a stated uncertainty, a dashed connector between the plotted points when the panel&rsquo;s Lines checkbox is on (checked by default), the fitted model&rsquo;s faint diamonds at the plotted bands&rsquo; model magnitudes (joined by a dashed connector) in the magnitudes units, or its scaled faint solid curve in the flux units, while the panel&rsquo;s Model fit checkbox is on (checked by default), and a logarithmic wavelength axis with brighter magnitudes up; a table below the plot lists band, wavelength in &micro;m, magnitude, model magnitude (the fitted model&rsquo;s synthetic photometry per band, &minus;2.5 log(N &times; the model&rsquo;s band flux / the Vega zero-point flux), a dash where no usable fit exists), F&lambda; and &lambda;F&lambda; (the record&rsquo;s fluxes, the Vega zero point scaled by 10^(&minus;0.4 &times; magnitude), with &lambda;F&lambda; at the record&rsquo;s effective wavelength; a dash where the band has no sourced zero point, or no effective wavelength for &lambda;F&lambda;), model F&lambda; and model &lambda;F&lambda; (the fit scaling N times the model&rsquo;s per-band flux, with &lambda;F&lambda; at the zero-point pivot; a dash where no usable fit exists), uncertainty, and reference, with a dash where the record lacks a value; each reference cell of a named target&rsquo;s table links to its CDS Simbad name-search page (new tab), the word Simbad where the record lacks a reference, and a nameless target&rsquo;s cell is a plain dash. A nameless target, a record with no photometry, or a failed lookup leaves an explanatory status line instead of a plot; the Target dropdown&rsquo;s last two choices cover every workspace target: All targets (together) draws all of them on the one chart, each in its own color, with a legend naming the targets, per-point band labels dropped, and a table section per target (a note in the section where a target has no photometry or its lookup fails), each section's heading linking the target's name to its CDS Simbad page (new tab), and All targets (separate) gives each target its own chart and table stacked in the window with the main chart hidden, each chart sized to the window&rsquo;s width like the single-target plot, each section carrying its own Lines and Model fit checkboxes (defaulting to the panel&rsquo;s choices, re-synced to them until first toggled) and a drag strip under its plot that sets that section&rsquo;s manual height (160&ndash;560 px, like the single plot&rsquo;s strip; per section, not workspace state; the window grows to fit all the sections); in either, a nameless target or a lookup failure leaves a note in that target&rsquo;s section instead of a plot. The SED CSV button downloads band, wavelength_um, magnitude, magnitude_err, model_magnitude, flux_wm2_um, model_flux_wm2_um, fluxlam_wm2, and model_fluxlam_wm2 (empty where no usable fit exists or the band has no sourced zero point) with a header comment carrying the target, its ICRS coordinates, the Simbad source, the fitted model and its statistics as a &ldquo;# Model:&rdquo; line (the fit status line with the &ldquo;Model spectrum&rdquo; prefix renamed; present only when a fit was made), and the UTC generation time (in the All targets choices, one block per target with photometry, in target order, into a single file). For a target whose record states a usable spectral type, the panel fits the one scaling N = (R/d)&sup2; minimizing &chi;&sup2; = &sum; w (F &minus; NM)&sup2; over the U&ndash;K magnitudes with stated errors, where two or more state one (F the band&rsquo;s Vega zero-point flux scaled by 10^(&minus;0.4 &times; magnitude), M the model flux per unit stellar surface area at the band, w = 1/sigma&sup2; with sigma the magnitude error propagated through the zero-point flux; a band without a stated error is weighted 1, the only weight in play where one or none of the U&ndash;K bands states an error, the single stated error then ignored) to the minimum-&chi;&sup2; model of the 157-model grid &mdash; the SVO BT-Settl / BT-NextGen grid, 2300&ndash;10000 K at log g 4.0, 4.5, 5.0 (and log g 5.5 to 5000 K), [Fe/H] 0.0, alpha 0 (fetched by the panel from sed_model_grid.json beside the page on first use; generated from the hover2pi/btsettl mirror of the SVO VOTables, read 2026-11-28; the mirror carries no metallicity slices, so [Fe/H] stays 0.0; fluxes in W m&minus;&sup2; &micro;m&minus;&sup1; per unit stellar surface area; Allard &amp; Homeier 2012, 2012RSPTA.370.2765A) &mdash; searching cool-to-hot and low-to-high log g, a tie keeping the cooler, lower-log g model, the status prefix being &ldquo;Model spectrum (Teff, log g fitted):&rdquo;, and it plots the model faint under the points in the panel&rsquo;s units &mdash; diamonds at the plotted bands&rsquo; model magnitudes (joined by a dashed connector) in the magnitudes units, the scaled curve in the flux units &mdash; while the panel&rsquo;s Model fit checkbox is on; with a stated parallax it lists the fitted radius R = d&radic;N with its error and the distance d = 1000/plx with its error in the status line and the Target details window; a target whose photometry gives no usable fit (no U&ndash;K photometry at all, or a single U&ndash;K magnitude) carries the fit&rsquo;s one-line status note instead. A direct VizieR coordinate query was planned for the panel but was returning no rows on 2026-11-28, so it uses the Simbad record the page already queries. The plot resizes with its window like the airmass chart (a manual height set by dragging the window&rsquo;s bottom edge or corner, or the thin strip under the plot itself, otherwise half its width, both clamped) and follows the page theme; the axis ranges give the plotted data 20% headroom on each side (0.8&times; to 1.2&times; of the plotted wavelength range, and a fifth of the magnitude span on each side, the span first widened to 0.5 mag when narrower, so a single point still has room). The Units dropdown offers magnitudes (the default), F&lambda; (W m&minus;&sup2; &micro;m&minus;&sup1;), and &lambda;F&lambda; (W m&minus;&sup2;): a band&rsquo;s plotted flux is its Vega zero point &mdash; a per-band f&nu;(0) at the band&rsquo;s pivot wavelength &mdash; scaled by 10^(&minus;0.4 &times; magnitude); the page assumes the record&rsquo;s magnitudes are Vega-system, so the U&ndash;I zero points come from Bessell &amp; Murphy 2011&rsquo;s AB&nu; offsets (U +0.771, B &minus;0.138, V &minus;0.023, R +0.160, I +0.402; Table 3, read 2026-11-28) applied to the AB anchor 3631 Jy (the AB definition ABMAG = &minus;2.5 log(F&nu;) &minus; 48.60 with F&nu; in erg cm&minus;2 s&minus;1 Hz&minus;1) with V(Vega) = 0.03, at the Table 5 pivots 0.3597&ndash;0.7981 &micro;m, and J, H, K use the synthetic-Vega 2MASS zero points 1594, 1024, 666.7 Jy at 1.235, 1.662, 2.159 &micro;m (Cohen, Wheaton &amp; Megeath 2003, Table 2, read 2026-11-28; cross-checked against Ma&iacutec; Apellaniz &amp; Pantaleoni Gonz&aacute;lez 2021&rsquo;s Vega 2MASS zero points within ~0.05 mag); F&lambda; = f&nu; c/&lambda;&sup2; at the pivot and &lambda;F&lambda; = F&lambda; &times; &lambda;; in the flux units the other bands (no sourced Vega zero point) stay in the table and the CSV, a line at the panel&rsquo;s bottom (below the table area) names the omitted bands &mdash; each with its target in parentheses &mdash; and the plot shows a note when none of them plots; the flux axis is logarithmic, gridded at the 1-2-5 (then 1-5, then 1) mantissas per decade in scientific notation, with the same 0.8&times; to 1.2&times; headroom, multiplicatively, on the flux range.
Hovering within 8 px of a plotted point raises a tooltip anchored
12 px below the point (flipped to the point&rsquo;s left side when it
would overflow the panel&rsquo;s right edge) with the band (the
target&rsquo;s name plus two spaces in the together view), the
effective wavelength in &micro;m to three decimals, the magnitude
with its uncertainty when the record states one, both flux values
under their units&rsquo; axis labels (F&lambda; and &lambda;F&lambda;) in
three-decimal exponential notation for the Vega-calibrated bands
(U, B, V, R, I, J, H, K), and finally the band&rsquo;s reference where the
record states one; it hides when the pointer leaves the point or
the canvas, when the panel updates or the canvases redraw, and
while a panel or plot drag is in progress.</li>
<li>Sky view: with the Sky view checkbox on, a circle is the horizon (zenith at the center, north up, east left, N, E, S, W just outside it); a target&rsquo;s altitude a maps to a radius r&middot;cos(a) from the center by the same precession-and-horizon transform as the airmass chart, so the view and the chart&rsquo;s curves never disagree. The canvas&rsquo;s height is the panel&rsquo;s height minus its header&rsquo;s height (the canvas&rsquo;s offset from the panel&rsquo;s top plus the panel&rsquo;s bottom padding, read from the layout), so it starts at 670 px (0.85 times the previous 788 px), above the 200 px floor a manual panel height allows, and stays put as the header&rsquo;s rows change. The scale bar under the slider marks the sun&rsquo;s rise and set of the range, tiered by the range&rsquo;s length in days: within a day, one tick per 0&deg; crossing placed at the crossing&rsquo;s fraction of the bar&rsquo;s width (the bar is inset by half the 14 px thumb width at each end, so each tick sits where the slider&rsquo;s thumb is at that time), its label &mdash; above the tick, in the bar&rsquo;s top strip &mdash; the local time plus an up- or down-arrow for rising or setting, a label whose center would come within 52 px of the previous kept label&rsquo;s dropped, its tick kept; under two weeks, the arrows alone, one per crossing with no ticks, an arrow whose center would come within 12 px of the previous kept one dropped; beyond two weeks, the sun marks drop and the bar labels the local day boundaries (the local midnights inside the range, nextLocalMidnight) with non-overlapping dates (scaleDateLabel, the short month name plus the two-digit day, as in &ldquo;Nov 26&rdquo;), a boundary within 1.5 % of either end skipped so the labels stay in the bar and a date whose center would come within 52 px of the previous kept one dropped. With the Airmass shading option (default on), the annulus from r&middot;cos(altFromAirmass(threshold)) to the rim is filled light gray; the constellation figures and figure stars are drawn only while the Constellations option (default on) is set; a dashed line across the meridian (from the northern horizon point through the zenith to the southern one) is drawn while the Meridian option (default on) is set, and an X at the zenith while the Zenith option (default on) is set; a disc-and-rays sun symbol is drawn at the Sun's position (the low-precision geocentric RA/Dec from sunRaDec, projected through the same horizon transform without precession) while the Sun option (default on) is set, and the small moon-phase glyph (drawMoonGlyph, the phase's elongation from moonPhaseInfo) at the Moon's topocentric position (the parallax-corrected RA/Dec from moonTopocentric, with the observatory's elevation) while the Moon option (default on) is set, each only while it is above the horizon; while the Day background option (default on) is set the circle is filled with the day-sky tint (SKY_DAY_BLUE, the light theme's pale yellow SKY_DAY_LIGHT, or the other themes' day-shade color, THEME.shade.day) at daySkyAlpha of the Sun's altitude (1 at and above the horizon, 0 at -6 deg and below, linear in between) times daySkyOpacity of the saved theme (40%, two steps, two times SKY_DAY_OPACITY_STEP, darker in the single-color night themes), so the tint stays semi-transparent and the stars show through it, and it fades in through the morning civil twilight and out through the evening one. The top-left corner of the canvas carries a small inset of Earth's orbit around the Sun for the view time (drawEarthOrbitInset): a backing disc (the theme's background, a border stroke) of radius 0.2 times the horizon radius, clamped to 34 to 120 px, centered 12 px from the top-left corner, the orbit circle at 0.72 times that radius, the Sun at the center (drawSunSymbol), and the Earth a 5 px dot in the theme's rain color at its heliocentric ecliptic longitude (earthLon, the Sun's true ecliptic longitude plus 180 deg), longitude 0 at the right, growing counterclockwise, the orbit&rsquo;s true direction as seen from above the north ecliptic pole, the four solstices and equinoxes marked by ticks on the orbit with the month&rsquo;s name just inside (Sep at the right and Mar at the left a little further in, Dec at the top, and Jun at the bottom). The 88 modern constellations&rsquo; IAU stick figures and figure stars come from Stellarium&rsquo;s modern sky culture with Hipparcos J2000 coordinates (read 2026-11-30), fetched from constellations.json beside the page on first use; a target below the horizon is dimmed just outside the circle, at the point where it next crosses the horizon (its rising point, so the marker stays still while the target is down), and a target that never rises is not marked. The sky time &mdash; the slider, the ctrl/⌘ wheel (15-minute steps; a plain wheel scrolls the page), the Now button (which also sets the range to the current day/night, local noon to noon), the Live button (which keeps the range at the current day/night and the view time at now, one tick per second, resetting the speed to 1x when it starts, until clicked again or the range is manually edited), the Today button (which restores the range to the chart&rsquo;s, the sky&rsquo;s default, clearing the own Start and End and keeping the view time, clamped to the new range), or the Play button&rsquo;s sweep at the speed chosen in the Speed dropdown (a multiple of real time: 1x, the default, 2x, 5x, 10x, 100x, 200x, 500x, 1000x, 2000x, 5000x, 10000x, 20000x, 50000x, or 100000x; 33 ms ticks, each advancing 33 ms times the speed, so a day plays in about 1 s at 100000x; a speed or range change mid-sweep takes effect from the next tick; it wraps at the range end back to the range start and keeps looping until clicked again) &mdash; is clamped to the range, which is the sky view&rsquo;s own Start and End (options skyStart, a normalized stamp, and skyDays, in days; the pair is rejected when either is unusable, and the chart&rsquo;s range while the pair is unset, the first edit to either field materializing the own range from the displayed start and duration), and the readout shows it with the date and seconds in the observatory&rsquo;s local time, the mean local sidereal time (Meeus GMST plus the geodetic longitude), and with the date in UT, and a PDF printed at any moment shows the view at the slider&rsquo;s time. Hovering a figure star (within 8 px of it) shows its name and V magnitude in a tooltip beside the star; the name is the star&rsquo;s proper name where the common-name file lists one, its Bayer or Flamsteed designation where only a designation is listed, and its Hipparcos id where neither; clicking a star opens its CDS Simbad object page in a new tab (the exact Hipparcos-id lookup, so a star with only a catalogue name still reaches its record). With the Chart line option (default on), the airmass chart carries a dashed line at the sky time, a small circle on the top border, and a legend entry, labeled with the mean local sidereal time at that instant (the RA transiting there); it is drawn only while the sky view is on and the sky time lies in the chart's window, and it follows the sky time as the slider, wheel, Now, Live, Today, or Play moves it (each change schedules the chart's debounced redraw; while one is pending, continuous input, like the slider dragged or the sweep, also moves it at each step with a fast redraw that skips the panels, and the pending full redraw settles 150 ms after the last step).</li>
<li>Moon: with Moon checked, a dashed curve shows the Moon&rsquo;s airmass as seen from the observatory (topocentric position, geocentric position plus diurnal parallax) and the tooltip adds its altitude, illumination fraction, phase name, and angular separation from each target.</li>
<li>Touch and keys: a single finger pans (on the right edge, bottom edge, or corner of the chart or any panel it resizes that window instead; on the sidebar strip it resizes the left column), two fingers pinch to zoom, and a tap shows the crosshair line and, with the Hover text checkbox (default on), the tooltip; the arrow keys pan, + / - zoom around the center, and 0 or r resets the window. With Civil / Nautical twilight checked, thin vertical lines mark the sun&rsquo;s -6&deg; and -12&deg; crossings.</li>
</ul>
</details>
<p class="credit">Airmass chart v__VERSION__ by K. Wagner (UArizona) &middot; <a href="http://kevinwagner.space">kevinwagner.space</a> &middot; <a href="https://github.com/astrowagner/airmass-gui-src">source</a> &middot; <a href="https://github.com/astrowagner/airmass-gui-src/blob/main/LICENSE">MIT licensed</a></p>
</footer>
</div>
<script>
"use strict";

/*JS-CORE-BEGIN*/
// Pure astronomy / parsing helpers (no DOM, no Intl).
// Cross-checked against astropy in tests/test_site.py.

/**
 * Wrap an angle into [0, 360) degrees.
 *
 * @param {number} x - Angle in degrees, any sign.
 * @returns {number} Equivalent angle in [0, 360).
 */
function wrap360(x) { return ((x % 360) + 360) % 360; }

/**
 * Signed angular difference a - b, wrapped to [-180, 180).
 *
 * wrap360 returns [0, 360), so a small negative offset comes back
 * near 360 degrees; use this where the offset feeds a linear
 * small-angle mapping (the sky image's pixel scale) instead of an
 * absolute angle, where wrap360 is right.
 *
 * @param {number} a - First angle, degrees.
 * @param {number} b - Second angle, degrees.
 * @returns {number} a - b wrapped to [-180, 180), degrees.
 */
function signedDeltaDeg(a, b) {
  var d = (a - b) % 360;
  if (d >= 180) d -= 360;
  if (d < -180) d += 360;
  return d;
}
/**
 * Convert degrees to radians.
 *
 * @param {number} x - Angle in degrees.
 * @returns {number} Angle in radians.
 */
function d2r(x) { return x * Math.PI / 180; }
/**
 * Convert radians to degrees.
 *
 * @param {number} x - Angle in radians.
 * @returns {number} Angle in degrees.
 */
function r2d(x) { return x * 180 / Math.PI; }

/**
 * Convert Unix epoch milliseconds to Julian Date.
 *
 * @param {number} ms - UTC epoch milliseconds.
 * @returns {number} Julian Date.
 */
function jdFromUtcMs(ms) { return ms / 86400000 + 2440587.5; }

/**
 * Greenwich mean sidereal time from Meeus (1998).
 *
 * Agrees with the IAU-2006 definition to < 0.0011 deg.
 *
 * @param {number} jd - Julian Date.
 * @returns {number} GMST in degrees, [0, 360).
 */
function gmstMeeus(jd) {
  var d = jd - 2451545.0;
  var t = d / 36525.0;
  return wrap360(280.46061837 + 360.98564736629 * d + 0.000387933 * t + (t * t) / 38710000);
}

/**
 * Local sidereal time for a geodetic longitude.
 *
 * @param {number} jd - Julian Date.
 * @param {number} lonDeg - Geodetic longitude in degrees, positive east.
 * @returns {number} LST in degrees, [0, 360).
 */
function lstDeg(jd, lonDeg) { return wrap360(gmstMeeus(jd) + lonDeg); }

/**
 * Round local-sidereal-time ticks for the bottom time axis.
 *
 * Ticks fall on LST hours that are multiples of the smallest step
 * of the ladder 0.5, 1, 2, 4, 6, 12, 24 h keeping the tick count
 * to 12 or fewer; when even 24 h would leave more, every m-th
 * 0 h tick is kept (a 365-day view keeps one in 31).
 *
 * @param {number} v0 - View start, UTC epoch milliseconds.
 * @param {number} v1 - View end, UTC epoch milliseconds.
 * @param {number} lonDeg - Geodetic longitude, degrees, positive east.
 * @returns {Array.<Object>} Ticks as {ms, h}; ms is the UTC epoch
 *     milliseconds of the tick and h the LST hour, 0-24, at which
 *     it sits, sorted by ms.
 */
function lstTimeTicks(v0, v1, lonDeg) {
  var sidDayMs = 86164090.5;
  var spanH = (v1 - v0) / 3600000 * 1.00273790935;
  var ladder = [0.5, 1, 2, 4, 6, 12, 24];
  var stepH = 24;
  for (var i = 0; i < ladder.length; i++) {
    if (spanH / ladder[i] <= 12) { stepH = ladder[i]; break; }
  }
  var skip = stepH === 24 ? Math.max(1, Math.ceil(spanH / (24 * 12))) : 1;
  var l0 = lstDeg(jdFromUtcMs(v0), lonDeg);
  var ticks = [];
  for (var k = 0; k * stepH < 24; k++) {
    var delta = wrap360(k * stepH * 15 - l0);
    var t = v0 + delta / 360 * sidDayMs;
    var count = 0;
    while (t <= v1) {
      if (count % skip === 0) ticks.push({ ms: t, h: k * stepH });
      t += sidDayMs;
      count++;
    }
  }
  ticks.sort(function (a, b) { return a.ms - b.ms; });
  return ticks;
}

/**
 * Geometric altitude of an equatorial source.
 *
 * @param {number} raH - Right ascension in hours.
 * @param {number} decDeg - Declination in degrees.
 * @param {number} jd - Julian Date.
 * @param {number} latDeg - Observer latitude in degrees.
 * @param {number} lonDeg - Observer longitude in degrees, positive east.
 * @returns {number} Altitude in degrees; negative below the horizon.
 */
function altitude(raH, decDeg, jd, latDeg, lonDeg) {
  var ha = d2r(wrap360(lstDeg(jd, lonDeg) - raH * 15));
  var s = Math.sin(d2r(latDeg)) * Math.sin(d2r(decDeg)) +
          Math.cos(d2r(latDeg)) * Math.cos(d2r(decDeg)) * Math.cos(ha);
  return r2d(Math.asin(Math.max(-1, Math.min(1, s))));
}

/**
 * Horizon coordinates of an equatorial source.
 *
 * @param {number} raH - Right ascension in hours.
 * @param {number} decDeg - Declination in degrees.
 * @param {number} jd - Julian Date.
 * @param {number} latDeg - Observer latitude in degrees.
 * @param {number} lonDeg - Observer longitude in degrees, positive east.
 * @returns {{alt: number, az: number}} Altitude in degrees and azimuth in
 *     degrees, clockwise from north through east.
 */
function horizonCoords(raH, decDeg, jd, latDeg, lonDeg) {
  var ha = d2r(wrap360(lstDeg(jd, lonDeg) - raH * 15));
  var phi = d2r(latDeg), dec = d2r(decDeg);
  var cp = Math.cos(phi), sp = Math.sin(phi);
  var cd = Math.cos(dec), sd = Math.sin(dec);
  var ch = Math.cos(ha), sh = Math.sin(ha);
  var zUp = sd * sp + cd * cp * ch;
  var alt = r2d(Math.asin(Math.max(-1, Math.min(1, zUp))));
  var az = wrap360(r2d(Math.atan2(-cd * sh, sd * cp - cd * sp * ch)));
  return { alt: alt, az: az };
}

/**
 * Parallactic angle q: angle at the object between the vertical circle and the hour circle.
 *
 * 0 on the meridian, positive west of it; NaN where the hour circle is
 * undefined (object at the celestial pole or at the zenith).
 *
 * @param {number} raH - Right ascension in hours.
 * @param {number} decDeg - Declination in degrees.
 * @param {number} jd - Julian Date.
 * @param {number} latDeg - Observer latitude in degrees.
 * @param {number} lonDeg - Observer longitude in degrees, positive east.
 * @returns {number} q in degrees, or NaN.
 */
function parallacticAngle(raH, decDeg, jd, latDeg, lonDeg) {
  var hor = horizonCoords(raH, decDeg, jd, latDeg, lonDeg);
  if (Math.abs(decDeg) >= 89.99 || hor.alt >= 89.99) return NaN;
  var ha = d2r(wrap360(lstDeg(jd, lonDeg) - raH * 15));
  var phi = d2r(latDeg), dec = d2r(decDeg);
  return r2d(Math.atan2(
    Math.cos(phi) * Math.sin(ha),
    Math.sin(phi) * Math.cos(dec) - Math.cos(phi) * Math.sin(dec) * Math.cos(ha)
  ));
}

/**
 * Rate of change of the parallactic angle, in degrees per minute.
 *
 * Central difference: the parallactic angle is sampled 30 s before and
 * after the instant, the 360-degree wrap between the two samples is
 * undone, and the result is the change over the full one-minute span.
 *
 * @param {number} raH - Right ascension in hours.
 * @param {number} decDeg - Declination in degrees.
 * @param {number} jd - Julian Date of the central instant.
 * @param {number} latDeg - Observer latitude in degrees.
 * @param {number} lonDeg - Observer longitude in degrees, positive east.
 * @returns {number} dPA/dt in degrees per minute, or NaN where the
 *     parallactic angle is undefined.
 */
function parallacticAngleRate(raH, decDeg, jd, latDeg, lonDeg) {
  var halfMin = 30 / 86400;
  var qPlus = parallacticAngle(raH, decDeg, jd + halfMin, latDeg, lonDeg);
  var qMinus = parallacticAngle(raH, decDeg, jd - halfMin, latDeg, lonDeg);
  if (!isFinite(qPlus) || !isFinite(qMinus)) return NaN;
  var dq = qPlus - qMinus;
  if (dq > 180) dq -= 360;
  if (dq < -180) dq += 360;
  return dq;
}

// Cubic-in-T coefficients (a0..a3) of element (i,j) of the IAU 2006
// precession matrix; see precessIcrsToTete.
var PREC = [
  [[0.9999999996062562, -2.1969297619512713e-08, -0.00029719232752057473, -1.0114765190709189e-07],
   [-6.441078856070561e-11, -0.02236038696016588, -6.7450623683643375e-06, 2.2182280752204036e-06],
   [-1.8423325298910764e-11, -0.00971659701165348, 2.0810738950801485e-06, 9.63543008198074e-07]],
  [[6.934748246821439e-11, 0.022360387230982312, 6.746186239891443e-06, -2.2185904659856523e-06],
   [0.9999999996697424, -1.848286552434681e-08, -0.0002499873528838399, -1.2605619559802516e-07],
   [-1.444713293875262e-10, 1.1680395998077555e-07, -0.0001086306631635869, -1.7402145308112042e-08]],
  [[7.123689993411714e-12, 0.009716596387706123, -2.0836605130397537e-06, -9.627094011907582e-07],
   [-1.4592286977355824e-10, -1.3290190160297146e-07, -0.000108630885301105, 2.0003846174793192e-08],
   [0.9999999999365136, -3.486436381556712e-09, -4.7204974649895375e-05, 2.4908549929831116e-08]]
];

/**
 * Precess ICRS coordinates to the mean equator/equinox of date.
 *
 * IAU 2006 precession, nutation omitted. PREC is a cubic-in-T fit of the
 * ERFA pn06 matrix over T in [-1, 2] (residual < 1e-8 rad).
 *
 * @param {number} raDeg - Right ascension in degrees, J2000.
 * @param {number} decDeg - Declination in degrees, J2000.
 * @param {number} jd - Julian Date of the target epoch.
 * @returns {{raDeg: number, dec: number}} Coordinates in the mean
 *     equator/equinox of date, degrees.
 */
function precessIcrsToTete(raDeg, decDeg, jd) {
  var T = (jd - 2451545.0) / 36525.0;
  var T2 = T * T, T3 = T2 * T;
  var x = Math.cos(d2r(decDeg)) * Math.cos(d2r(raDeg));
  var y = Math.cos(d2r(decDeg)) * Math.sin(d2r(raDeg));
  var z = Math.sin(d2r(decDeg));
  var M = [[0, 0, 0], [0, 0, 0], [0, 0, 0]];
  var i, j, c;
  for (i = 0; i < 3; i++) {
    for (j = 0; j < 3; j++) {
      c = PREC[i][j];
      M[i][j] = c[0] + c[1] * T + c[2] * T2 + c[3] * T3;
    }
  }
  var wx = M[0][0] * x + M[0][1] * y + M[0][2] * z;
  var wy = M[1][0] * x + M[1][1] * y + M[1][2] * z;
  var wz = M[2][0] * x + M[2][1] * y + M[2][2] * z;
  var decT = r2d(Math.asin(Math.max(-1, Math.min(1, wz))));
  var raT = wrap360(r2d(Math.atan2(wy, wx)));
  return { raDeg: raT, dec: decT };
}
/**
 * Parse a SIMBAD ASCII object record.
 *
 * Name comes from the first non-C.D.S. line of the header; RA/Dec from
 * the ICRS coordinate line. Photometry and astrometry are read from
 * their labelled lines, null when absent: mag from "Flux V", spec from
 * "Spectral type:", plx (with plxErr) from "Parallax:", pmRa/pmDec
 * (with pmRaErr/pmDecErr) from "Proper motions:", rv from "Radial
 * Velocity:", and fluxes from every "Flux X" line. The idents list and
 * idTotal come from the "Identifiers (n):" block, three 36-character
 * columns per indented line.
 *
 * @param {string} text - Response body for output.format=ASCII.
 * @returns {?{name: string, raDeg: number, dec: number,
 *     mag: ?number, spec: ?string, plx: ?number, plxErr: ?number,
 *     pmRa: ?number, pmDec: ?number, pmRaErr: ?number,
 *     pmDecErr: ?number, rv: ?number,
 *     fluxes: Object<string, {value: number, err: ?number, ref: ?string}>,
 *     idents: string[], idTotal: ?number}} J2000 name, RA in degrees
 *     and Dec in degrees, plus mag (V magnitude), spec (spectral
 *     type), plx (parallax, mas), plxErr (parallax error, mas),
 *     pmRa/pmDec (proper motion, mas/yr), pmRaErr/pmDecErr (their
 *     errors, mas/yr), rv (radial velocity, km/s), fluxes (band ->
 *     {value: magnitude, err: magnitude error or null when the record
 *     marks it '~', ref: the bibliography code after the error brackets
 *     and quality letter, or null when the record lacks one}), idents
 *     (alternative identifiers, block order)
 *     and idTotal (their count, null when the block is absent); null
 *     where a line is absent, and null for the whole record when no
 *     coordinates are present.
 */
function simbadParseRecord(text) {
  var lines = String(text).split("\n");
  var i, s, m;
  var name = null;
  for (i = 0; i < lines.length && i < 4; i++) {
    s = lines[i].replace(/^\s+|\s+$/g, "");
    if (s !== "" && s.indexOf("C.D.S") !== 0) { name = s; break; }
  }
  var re = /Coordinates\(ICRS,ep=J2000,eq=2000\):\s+(\d+)\s+(\d+)\s+([\d.]+)\s+([+-]?\d+)\s+(\d+)\s+([\d.]+)/;
  var reMag = /^Flux V\s*:\s*(-?[\d.]+)/;
  var reSpec = /^Spectral type:\s*(\S+)/;
  var rePlx = /^Parallax:\s*([\d.]+)\s*\[([~\d.]+)?/;
  var rePm = /^Proper motions:\s*([+-]?[\d.]+)\s+([+-]?[\d.]+)\s*\[([+-]?[\d.]+)\s+([+-]?[\d.]+)/;
  var reRv = /^Radial Velocity:\s*(-?[\d.]+)/;
  var reFlux = /^Flux\s+([A-Za-z0-9]+)\s*:\s*(-?[\d.]+)\s*\[([~\d.]+)/;
  var reIdents = /^Identifiers \((\d+)\):/;
  var mag = null, spec = null, plx = null, plxErr = null;
  var pmRa = null, pmDec = null, pmRaErr = null, pmDecErr = null;
  var rv = null;
  var fluxes = {}, idents = [], idTotal = null;
  for (i = 0; i < lines.length; i++) {
    if (mag === null && (m = reMag.exec(lines[i]))) mag = parseFloat(m[1]);
    if (spec === null && (m = reSpec.exec(lines[i]))) spec = m[1];
    if (plx === null && (m = rePlx.exec(lines[i]))) {
      plx = parseFloat(m[1]);
      plxErr = (m[2] !== undefined && m[2] !== "~") ? parseFloat(m[2]) : null;
    }
    if (pmRa === null && (m = rePm.exec(lines[i]))) {
      pmRa = parseFloat(m[1]); pmDec = parseFloat(m[2]);
      pmRaErr = parseFloat(m[3]); pmDecErr = parseFloat(m[4]);
    }
    if (rv === null && (m = reRv.exec(lines[i]))) rv = parseFloat(m[1]);
    if ((m = reFlux.exec(lines[i])) && !(m[1] in fluxes)) {
      var rest = lines[i].slice(m[0].length);
      rest = rest.replace(/^\s*\]\s*/, "").replace(/^[A-Z]\s+/, "");
      fluxes[m[1]] = { value: parseFloat(m[2]),
                       err: (m[3] === "~") ? null : parseFloat(m[3]),
                       ref: (rest.trim() !== "") ? rest.trim() : null };
    }
    if (idTotal === null && (m = reIdents.exec(lines[i]))) {
      idTotal = parseInt(m[1], 10);
      for (var j = i + 1; j < lines.length; j++) {
        var l = lines[j];
        if (l.trim() === "" || l.charAt(0) !== " ") break;
        var body = l.trim();
        for (var c = 0; c < 3; c++) {
          var piece = body.substring(c * 36, (c + 1) * 36).trim();
          if (piece !== "") idents.push(piece);
        }
      }
    }
  }
  for (i = 0; i < lines.length; i++) {
    m = re.exec(lines[i]);
    if (m) {
      var raDeg = (parseFloat(m[1]) + parseFloat(m[2]) / 60 + parseFloat(m[3]) / 3600) * 15;
      var dec = Math.abs(parseFloat(m[4])) + parseFloat(m[5]) / 60 + parseFloat(m[6]) / 3600;
      if (m[4].charAt(0) === "-") dec = -dec;
      return { name: name || "Unknown", raDeg: raDeg, dec: dec,
               mag: mag, spec: spec, plx: plx, plxErr: plxErr,
               pmRa: pmRa, pmDec: pmDec, pmRaErr: pmRaErr,
               pmDecErr: pmDecErr, rv: rv, fluxes: fluxes,
               idents: idents, idTotal: idTotal };
    }
  }
  return null;
}

/**
 * Invert a parallax into a distance.
 *
 * @param {?number} plxMas - Parallax in mas.
 * @param {?number} plxErrMas - Parallax uncertainty in mas, or null.
 * @returns {{pc: ?number, errPc: ?number}} Distance d = 1000/plx in
 *     pc and propagated uncertainty d * plxErr/plx in pc; pc is null
 *     when the parallax is absent or non-positive, errPc null when the
 *     parallax error is absent or zero.
 */
function parallaxDistance(plxMas, plxErrMas) {
  if (plxMas == null || !isFinite(plxMas) || plxMas <= 0)
    return { pc: null, errPc: null };
  var pc = 1000 / plxMas;
  var errPc = (plxErrMas != null && isFinite(plxErrMas) && plxErrMas > 0)
    ? pc * plxErrMas / plxMas : null;
  return { pc: pc, errPc: errPc };
}

/**
 * Format a distance in pc (kpc above 1000 pc) with its uncertainty.
 *
 * @param {?number} pc - Distance in pc.
 * @param {?number} errPc - Distance uncertainty in pc, or null.
 * @returns {?string} e.g. "7.68 pc \u00b1 0.02 pc" or "1.500 kpc \u00b1
 *     0.030 kpc"; null when pc is null or non-finite. Two decimals in
 *     pc, three in kpc (one at and above 10 kpc), so the uncertainty
 *     keeps visible digits instead of rounding to 0.00.
 */
function formatDistance(pc, errPc) {
  if (pc == null || !isFinite(pc)) return null;
  var v = pc, e = errPc, unit = " pc";
  if (pc >= 1000) {
    v = pc / 1000;
    e = (e != null && isFinite(e)) ? e / 1000 : null;
    unit = " kpc";
  }
  var digits = v >= 10 ? 1 : (unit === " kpc" ? 3 : 2);
  var s = v.toFixed(digits) + unit;
  if (e != null && isFinite(e) && e > 0)
    s += " \u00b1 " + e.toFixed(digits) + unit;
  return s;
}

/**
 * Format proper motion components with errors and signs.
 *
 * @param {number} pmRa - RA component, mas/yr.
 * @param {number} pmDec - Dec component, mas/yr.
 * @param {?number} pmRaErr - RA component error, mas/yr, or null.
 * @param {?number} pmDecErr - Dec component error, mas/yr, or null.
 * @returns {string} e.g. "RA +200.94\u00b10.32 / Dec +286.23\u00b10.40
 *     mas/yr".
 */
function pmText(pmRa, pmDec, pmRaErr, pmDecErr) {
  var q = function (v, err) {
    var s = (v >= 0 ? "+" : "\u2212") + Math.abs(v).toFixed(2);
    if (err != null && isFinite(err)) s += "\u00b1" + err.toFixed(2);
    return s;
  };
  return "RA " + q(pmRa, pmRaErr) + " / Dec " + q(pmDec, pmDecErr) +
         " mas/yr";
}


// Kasten & Young (1989) airmass at 90 deg; normalizes the formula to 1 at the zenith.
var ZENITH_X = 1 / (1 + 0.50572 * Math.pow(96.07995, -1.6364));

/**
 * Kasten & Young (1989) airmass, normalized so X(90 deg) = 1.
 *
 * @param {number} altDeg - Altitude in degrees; negative values
 *     extrapolate below the horizon.
 * @returns {number} Airmass X.
 */
function kastyAir(altDeg) {
  return (1 / (Math.sin(d2r(altDeg)) + 0.50572 * Math.pow(altDeg + 6.07995, -1.6364))) / ZENITH_X;
}

/**
 * Airmass for altitude in degrees; Infinity below the horizon.
 *
 * @param {number} altDeg - Altitude in degrees.
 * @returns {number} Airmass X, or Infinity at or below 0 deg.
 */
function airmass(altDeg) { return altDeg > 0 ? kastyAir(altDeg) : Infinity; }

/**
 * Airmass at the horizon (altitude 0 deg), ~= 37.93.
 *
 * @returns {number} Airmass X.
 */
function horizonX() { return kastyAir(0); }

/**
 * Invert the airmass formula: X -> altitude in degrees.
 *
 * Bisection over [0, 90] deg; X is clipped to [1, horizonX()].
 *
 * @param {number} x - Airmass.
 * @returns {number} Altitude in degrees.
 */
function altFromAirmass(x) {
  var target = Math.min(Math.max(x, 1), horizonX());
  if (target <= 1) return 90;
  var lo = 0, hi = 90;
  for (var i = 0; i < 100; i++) {
    var mid = 0.5 * (lo + hi);
    if (hi - lo <= 1e-9) break;
    if (kastyAir(mid) > target) lo = mid; else hi = mid;
  }
  return 0.5 * (lo + hi);
}

/**
 * Low-precision geocentric Sun position (Meeus).
 *
 * @param {number} jd - Julian Date.
 * @returns {{raH: number, dec: number, lon: number}} RA in hours,
 *     Dec in degrees, and the Sun's true ecliptic longitude in
 *     degrees (0 to 360).
 */
function sunRaDec(jd) {
  var n = jd - 2451545.0;
  var L = 280.460 + 0.9856474 * n;
  var g = d2r(357.529 + 0.9856003 * n);
  var lam = d2r(L + 1.915 * Math.sin(g) + 0.020 * Math.sin(2 * g));
  var eps = d2r(23.439 - 0.0000004 * n);
  var dec = r2d(Math.asin(Math.sin(eps) * Math.sin(lam)));
  var raH = wrap360(r2d(Math.atan2(Math.cos(eps) * Math.sin(lam), Math.cos(lam)))) / 15;
  return { raH: raH, dec: dec, lon: wrap360(r2d(lam)) };
}

/**
 * Earth's heliocentric ecliptic longitude, degrees, 0 to 360.
 *
 * The Sun's true ecliptic longitude (sunRaDec's lon) plus 180
 * deg: the geocentric Sun and the heliocentric Earth sit
 * opposite on the line through the Sun (light time ignored,
 * about 0.2 deg, invisible at the orbit inset's scale).
 * Low precision, as in sunRaDec.
 *
 * @param {number} jd - Julian Date.
 * @returns {number} Earth's heliocentric ecliptic longitude, deg.
 */
function earthLon(jd) {
  return wrap360(sunRaDec(jd).lon + 180);
}

/**
 * Sun's geometric altitude for an observer.
 *
 * @param {number} jd - Julian Date.
 * @param {number} latDeg - Observer latitude in degrees.
 * @param {number} lonDeg - Observer longitude in degrees, positive east.
 * @returns {number} Solar altitude in degrees.
 */
function sunAltitude(jd, latDeg, lonDeg) {
  var sun = sunRaDec(jd);
  return altitude(sun.raH, sun.dec, jd, latDeg, lonDeg);
}

/**
 * Classify sky darkness from solar altitude.
 *
 * @param {number} altDeg - Solar altitude in degrees.
 * @returns {string} One of "day", "civil", "nautical", "astro", "night",
 *     per the 0/-6/-12/-18 deg thresholds.
 */
function classifySunAlt(altDeg) {
  if (altDeg > 0) return "day";
  if (altDeg > -6) return "civil";
  if (altDeg > -12) return "nautical";
  if (altDeg > -18) return "astro";
  return "night";
}

/**
 * Split a time span into solar-shading intervals.
 *
 * Sun-altitude crossings of 0/-6/-12/-18 deg are located on a 10-min
 * sample grid with linear interpolation.
 *
 * @param {number} startMs - Span start, epoch ms.
 * @param {number} endMs - Span end, epoch ms.
 * @param {number} latDeg - Observer latitude in degrees.
 * @param {number} lonDeg - Observer longitude in degrees, positive east.
 * @returns {number[][]} Rows [startMs, endMs, kind], kind per
 *     classifySunAlt.
 */
function sunShading(startMs, endMs, latDeg, lonDeg) {
  var step = 10 * 60 * 1000;
  var n = Math.ceil((endMs - startMs) / step) + 1;
  var t = new Array(n), alt = new Array(n);
  var i;
  for (i = 0; i < n; i++) {
    t[i] = startMs + i * step;
    alt[i] = sunAltitude(jdFromUtcMs(t[i]), latDeg, lonDeg);
  }
  var events = [];
  var thresholds = [0, -6, -12, -18];
  for (var thI = 0; thI < thresholds.length; thI++) {
    var th = thresholds[thI];
    for (i = 0; i < n - 1; i++) {
      var a0 = alt[i] - th, a1 = alt[i + 1] - th;
      if (a0 === 0) continue;
      if (Math.sign(a0) !== Math.sign(a1)) {
        events.push(t[i] + (a0 / (a0 - a1)) * (t[i + 1] - t[i]));
      }
    }
  }
  events.sort(function (a, b) { return a - b; });
  var bounds = [startMs].concat(events, [endMs]);
  var out = [];
  for (i = 0; i < bounds.length - 1; i++) {
    var a = bounds[i], b = bounds[i + 1];
    if (b - a < 86.4) continue; // 1e-6 day, in ms
    out.push([a, b, classifySunAlt(sunAltitude(jdFromUtcMs(0.5 * (a + b)), latDeg, lonDeg))]);
  }
  return out;
}

/**
 * Contiguous true runs in a boolean sample array.
 *
 * Samples sit at startMs + i * stepMs; run endpoints extend half a step
 * in each direction.
 *
 * @param {boolean[]} ok - Sample flags.
 * @param {number} startMs - Epoch ms of the first sample.
 * @param {number} stepMs - Sample spacing, ms.
 * @returns {number[][]} Rows [startMs, endMs].
 */
function trueRuns(ok, startMs, stepMs) {
  var runs = [], i = 0, n = ok.length;
  while (i < n) {
    if (!ok[i]) { i++; continue; }
    var j = i;
    while (j + 1 < n && ok[j + 1]) j++;
    runs.push([startMs + i * stepMs - stepMs / 2, startMs + j * stepMs + stepMs / 2]);
    i = j + 1;
  }
  return runs;
}

/**
 * Transit times: instants when the local sidereal time passes the target's RA of date.
 *
 * The sidereal time is in the equinox of date, so raH must be the
 * precessed (TETE) right ascension, not J2000: with the J2000 RA the
 * transits of 2026-11 come out early by 52 s (Vega) to 186 s (Dec
 * +80) at the LBT. The wrapped LST-RA difference crossing 180 deg
 * downward; 10-min scan with bisection refinement.
 *
 * @param {number} raH - Target right ascension of date in hours.
 * @param {number} startMs - Scan start, epoch ms.
 * @param {number} endMs - Scan end, epoch ms.
 * @param {number} lonDeg - Observer longitude in degrees, positive east.
 * @returns {number[]} Transit times in epoch ms.
 */
function transitTimes(raH, startMs, endMs, lonDeg) {
  var times = [];
  var step = 10 * 60 * 1000;
  var prev = wrap360(lstDeg(jdFromUtcMs(startMs), lonDeg) - raH * 15);
  for (var t = startMs + step; t <= endMs; t += step) {
    var d = wrap360(lstDeg(jdFromUtcMs(t), lonDeg) - raH * 15);
    if (prev > 180 && d <= 180) {
      var lo = t - step, hi = t;
      for (var it = 0; it < 50; it++) {
        var mid = 0.5 * (lo + hi);
        var dm = wrap360(lstDeg(jdFromUtcMs(mid), lonDeg) - raH * 15);
        if (dm > 180) lo = mid; else hi = mid;
      }
      times.push(0.5 * (lo + hi));
    }
    prev = d;
  }
  return times;
}

/**
 * Times at which the Sun's altitude crosses a threshold.
 *
 * Both rising and falling crossings; 10-min scan with bisection
 * refinement.
 *
 * @param {number} startMs - Scan start, epoch ms.
 * @param {number} endMs - Scan end, epoch ms.
 * @param {number} latDeg - Observer latitude in degrees.
 * @param {number} lonDeg - Observer longitude in degrees, positive east.
 * @param {number} altThreshold - Threshold solar altitude in degrees.
 * @returns {number[]} Crossing times in epoch ms.
 */
function twilightEvents(startMs, endMs, latDeg, lonDeg, altThreshold) {
  var out = [];
  var step = 10 * 60 * 1000;
  var prev = sunAltitude(jdFromUtcMs(startMs), latDeg, lonDeg) - altThreshold;
  for (var t = startMs + step; t <= endMs; t += step) {
    var a = sunAltitude(jdFromUtcMs(t), latDeg, lonDeg) - altThreshold;
    if ((prev < 0 && a >= 0) || (prev > 0 && a <= 0)) {
      var lo = t - step, hi = t;
      var fLo = prev;
      for (var it = 0; it < 50; it++) {
        var mid = 0.5 * (lo + hi);
        var fMid = sunAltitude(jdFromUtcMs(mid), latDeg, lonDeg) - altThreshold;
        if ((fLo < 0 && fMid > 0) || (fLo > 0 && fMid < 0)) { hi = mid; }
        else { lo = mid; fLo = fMid; }
      }
      out.push(0.5 * (lo + hi));
    }
    prev = a;
  }
  return out;
}

/**
 * Times at which the Sun crosses 0, -6, -12, -18 deg, with direction.
 *
 * The IAU twilight limits, lettered S (sunrise/sunset), C (civil),
 * N (nautical) and A (astronomical). Built on twilightEvents; each
 * crossing records the Sun's direction, dir, of +1 rising or -1
 * setting, from the altitude 5 min either side of the crossing.
 *
 * @param {number} startMs - Scan start, epoch ms.
 * @param {number} endMs - Scan end, epoch ms.
 * @param {number} latDeg - Observer latitude in degrees.
 * @param {number} lonDeg - Observer longitude in degrees, positive east.
 * @returns {Object[]} Crossings sorted by time; each entry is
 *     {ms (epoch ms), alt (the threshold in degrees), dir (+1 or -1)}.
 */
function sunEvents(startMs, endMs, latDeg, lonDeg) {
  var thresholds = [0, -6, -12, -18];
  var out = [];
  for (var ti = 0; ti < thresholds.length; ti++) {
    var evs = twilightEvents(startMs, endMs, latDeg, lonDeg, thresholds[ti]);
    for (var ei = 0; ei < evs.length; ei++) {
      var a = sunAltitude(jdFromUtcMs(evs[ei] - 5 * 60 * 1000), latDeg, lonDeg);
      var b = sunAltitude(jdFromUtcMs(evs[ei] + 5 * 60 * 1000), latDeg, lonDeg);
      out.push({ ms: evs[ei], alt: thresholds[ti], dir: b > a ? 1 : -1 });
    }
  }
  out.sort(function (p, q) { return p.ms - q.ms; });
  return out;
}

// ------------------------------------------------------------------- Moon
// Truncated NAO 1954/ELP theory (105 terms): geocentric ecliptic
// coordinates in the mean equinox of date, nutation omitted. Ported to
// ES5 from the astronomy-engine CalcMoon reference
// (https://github.com/cosinekitty/astronomy); the mean-equinox-of-date
// convention matches precessIcrsToTete above. Agrees with astropy's
// geocentric apparent position to ~0.015 deg (the residual is nutation
// + delta T). The ported code is under the MIT license; its copyright
// and permission notices follow unchanged (see THIRD_PARTY_NOTICES):
//
// MIT License
//
// Copyright (c) 2019-2025 Don Cross <cosinekitty@gmail.com>
//
// Permission is hereby granted, free of charge, to any person obtaining a copy
// of this software and associated documentation files (the "Software"), to deal
// in the Software without restriction, including without limitation the rights
// to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
// copies of the Software, and to permit persons to whom the Software is
// furnished to do so, subject to the following conditions:
//
// The above copyright notice and this permission notice shall be included in all
// copies or substantial portions of the Software.
//
// THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
// IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
// FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
// AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
// LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
// OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
// SOFTWARE.
var MOON_PI2 = 2 * Math.PI;
var MOON_ARC = 3600 * (180 / Math.PI); // arcseconds per radian
var MOON_EARTH_RADIUS_AU = 6378.1366 / 1.4959787069098932e+8;
/**
 * Fractional part of x.
 *
 * @param {number} x - Any real number.
 * @returns {number} x - floor(x), in [0, 1).
 */
function moFrac(x) { return x - Math.floor(x); }
/**
 * Mean obliquity of the ecliptic.
 *
 * IAU 1980 polynomial in T (Julian centuries from J2000).
 *
 * @param {number} jd - Julian Date.
 * @returns {number} Obliquity in degrees.
 */
function meanObliqDeg(jd) {
  var t = (jd - 2451545.0) / 36525.0;
  var asec = (((((-0.0000000434 * t
      - 0.000000576) * t
      + 0.00200340) * t
      - 0.0001831) * t
      - 46.836769) * t + 84381.406);
  return asec / 3600.0;
}
/**
 * Geocentric Moon position from the truncated NAO 1954/ELP theory.
 *
 * 105 terms; ecliptic coordinates in the mean equinox of date, nutation
 * omitted. Agrees with astropy's geocentric apparent position to
 * ~0.015 deg (residual is nutation + delta T); the geocentric
 * position is not what an observer sees, so use moonTopocentric for
 * the Moon's altitude and separations.
 *
 * @param {number} jd - Julian Date.
 * @returns {{geo_eclip_lon: number, geo_eclip_lat: number, distance_au: number}}
 *     Ecliptic longitude in radians, latitude in radians, and geocentric
 *     distance in AU.
 */
function calcMoon(jd) {
    var T = (jd - 2451545.0) / 36525;
    function DeclareArray1(xmin, xmax) {
        var array = [];
        var i;
        for (i = 0; i <= xmax - xmin; ++i) {
            array.push(0);
        }
        return { min: xmin, array: array };
    }
    function DeclareArray2(xmin, xmax, ymin, ymax) {
        var array = [];
        for (var i = 0; i <= xmax - xmin; ++i) {
            array.push(DeclareArray1(ymin, ymax));
        }
        return { min: xmin, array: array };
    }
    function ArrayGet2(a, x, y) {
        var m = a.array[x - a.min];
        return m.array[y - m.min];
    }
    function ArraySet2(a, x, y, v) {
        var m = a.array[x - a.min];
        m.array[y - m.min] = v;
    }
    var S, MAX, ARG, FAC, I, J, T2, DGAM, DLAM, N, GAM1C, SINPI, L0, L, LS, F, D, DL0, DL, DLS, DF, DD, DS;
    var coArray = DeclareArray2(-6, 6, 1, 4);
    var siArray = DeclareArray2(-6, 6, 1, 4);
    function CO(x, y) {
        return ArrayGet2(coArray, x, y);
    }
    function SI(x, y) {
        return ArrayGet2(siArray, x, y);
    }
    function SetCO(x, y, v) {
        return ArraySet2(coArray, x, y, v);
    }
    function SetSI(x, y, v) {
        return ArraySet2(siArray, x, y, v);
    }
    function AddThe(c1, s1, c2, s2, func) {
        func(c1 * c2 - s1 * s2, s1 * c2 + c1 * s2);
    }
    function Sine(phi) {
        return Math.sin(MOON_PI2 * phi);
    }
    T2 = T * T;
    DLAM = 0;
    DS = 0;
    GAM1C = 0;
    SINPI = 3422.7000;
    var S1 = Sine(0.19833 + 0.05611 * T);
    var S2 = Sine(0.27869 + 0.04508 * T);
    var S3 = Sine(0.16827 - 0.36903 * T);
    var S4 = Sine(0.34734 - 5.37261 * T);
    var S5 = Sine(0.10498 - 5.37899 * T);
    var S6 = Sine(0.42681 - 0.41855 * T);
    var S7 = Sine(0.14943 - 5.37511 * T);
    DL0 = 0.84 * S1 + 0.31 * S2 + 14.27 * S3 + 7.26 * S4 + 0.28 * S5 + 0.24 * S6;
    DL = 2.94 * S1 + 0.31 * S2 + 14.27 * S3 + 9.34 * S4 + 1.12 * S5 + 0.83 * S6;
    DLS = -6.40 * S1 - 1.89 * S6;
    DF = 0.21 * S1 + 0.31 * S2 + 14.27 * S3 - 88.70 * S4 - 15.30 * S5 + 0.24 * S6 - 1.86 * S7;
    DD = DL0 - DLS;
    DGAM = (-3332E-9 * Sine(0.59734 - 5.37261 * T)
        - 539E-9 * Sine(0.35498 - 5.37899 * T)
        - 64E-9 * Sine(0.39943 - 5.37511 * T));
    L0 = MOON_PI2 * moFrac(0.60643382 + 1336.85522467 * T - 0.00000313 * T2) + DL0 / MOON_ARC;
    L = MOON_PI2 * moFrac(0.37489701 + 1325.55240982 * T + 0.00002565 * T2) + DL / MOON_ARC;
    LS = MOON_PI2 * moFrac(0.99312619 + 99.99735956 * T - 0.00000044 * T2) + DLS / MOON_ARC;
    F = MOON_PI2 * moFrac(0.25909118 + 1342.22782980 * T - 0.00000892 * T2) + DF / MOON_ARC;
    D = MOON_PI2 * moFrac(0.82736186 + 1236.85308708 * T - 0.00000397 * T2) + DD / MOON_ARC;
    for (I = 1; I <= 4; ++I) {
        switch (I) {
            case 1:
                ARG = L;
                MAX = 4;
                FAC = 1.000002208;
                break;
            case 2:
                ARG = LS;
                MAX = 3;
                FAC = 0.997504612 - 0.002495388 * T;
                break;
            case 3:
                ARG = F;
                MAX = 4;
                FAC = 1.000002708 + 139.978 * DGAM;
                break;
            case 4:
                ARG = D;
                MAX = 6;
                FAC = 1.0;
                break;
            default: throw "Internal error: I = " + I;
        }
        SetCO(0, I, 1);
        SetCO(1, I, Math.cos(ARG) * FAC);
        SetSI(0, I, 0);
        SetSI(1, I, Math.sin(ARG) * FAC);
        for (J = 2; J <= MAX; ++J) {
            AddThe(CO(J - 1, I), SI(J - 1, I), CO(1, I), SI(1, I), function (c, s) { SetCO(J, I, c); SetSI(J, I, s); });
        }
        for (J = 1; J <= MAX; ++J) {
            SetCO(-J, I, CO(J, I));
            SetSI(-J, I, -SI(J, I));
        }
    }
    function Term(p, q, r, s) {
        var result = { x: 1, y: 0 };
        var I = [0, p, q, r, s]; // I[0] is not used; it is a placeholder
        for (var k = 1; k <= 4; ++k)
            if (I[k] !== 0)
                AddThe(result.x, result.y, CO(I[k], k), SI(I[k], k), function (c, s) { result.x = c; result.y = s; });
        return result;
    }
    function AddSol(coeffl, coeffs, coeffg, coeffp, p, q, r, s) {
        var result = Term(p, q, r, s);
        DLAM += coeffl * result.y;
        DS += coeffs * result.y;
        GAM1C += coeffg * result.x;
        SINPI += coeffp * result.x;
    }
    AddSol(13.9020, 14.0600, -0.0010, 0.2607, 0, 0, 0, 4);
    AddSol(0.4030, -4.0100, 0.3940, 0.0023, 0, 0, 0, 3);
    AddSol(2369.9120, 2373.3600, 0.6010, 28.2333, 0, 0, 0, 2);
    AddSol(-125.1540, -112.7900, -0.7250, -0.9781, 0, 0, 0, 1);
    AddSol(1.9790, 6.9800, -0.4450, 0.0433, 1, 0, 0, 4);
    AddSol(191.9530, 192.7200, 0.0290, 3.0861, 1, 0, 0, 2);
    AddSol(-8.4660, -13.5100, 0.4550, -0.1093, 1, 0, 0, 1);
    AddSol(22639.5000, 22609.0700, 0.0790, 186.5398, 1, 0, 0, 0);
    AddSol(18.6090, 3.5900, -0.0940, 0.0118, 1, 0, 0, -1);
    AddSol(-4586.4650, -4578.1300, -0.0770, 34.3117, 1, 0, 0, -2);
    AddSol(3.2150, 5.4400, 0.1920, -0.0386, 1, 0, 0, -3);
    AddSol(-38.4280, -38.6400, 0.0010, 0.6008, 1, 0, 0, -4);
    AddSol(-0.3930, -1.4300, -0.0920, 0.0086, 1, 0, 0, -6);
    AddSol(-0.2890, -1.5900, 0.1230, -0.0053, 0, 1, 0, 4);
    AddSol(-24.4200, -25.1000, 0.0400, -0.3000, 0, 1, 0, 2);
    AddSol(18.0230, 17.9300, 0.0070, 0.1494, 0, 1, 0, 1);
    AddSol(-668.1460, -126.9800, -1.3020, -0.3997, 0, 1, 0, 0);
    AddSol(0.5600, 0.3200, -0.0010, -0.0037, 0, 1, 0, -1);
    AddSol(-165.1450, -165.0600, 0.0540, 1.9178, 0, 1, 0, -2);
    AddSol(-1.8770, -6.4600, -0.4160, 0.0339, 0, 1, 0, -4);
    AddSol(0.2130, 1.0200, -0.0740, 0.0054, 2, 0, 0, 4);
    AddSol(14.3870, 14.7800, -0.0170, 0.2833, 2, 0, 0, 2);
    AddSol(-0.5860, -1.2000, 0.0540, -0.0100, 2, 0, 0, 1);
    AddSol(769.0160, 767.9600, 0.1070, 10.1657, 2, 0, 0, 0);
    AddSol(1.7500, 2.0100, -0.0180, 0.0155, 2, 0, 0, -1);
    AddSol(-211.6560, -152.5300, 5.6790, -0.3039, 2, 0, 0, -2);
    AddSol(1.2250, 0.9100, -0.0300, -0.0088, 2, 0, 0, -3);
    AddSol(-30.7730, -34.0700, -0.3080, 0.3722, 2, 0, 0, -4);
    AddSol(-0.5700, -1.4000, -0.0740, 0.0109, 2, 0, 0, -6);
    AddSol(-2.9210, -11.7500, 0.7870, -0.0484, 1, 1, 0, 2);
    AddSol(1.2670, 1.5200, -0.0220, 0.0164, 1, 1, 0, 1);
    AddSol(-109.6730, -115.1800, 0.4610, -0.9490, 1, 1, 0, 0);
    AddSol(-205.9620, -182.3600, 2.0560, 1.4437, 1, 1, 0, -2);
    AddSol(0.2330, 0.3600, 0.0120, -0.0025, 1, 1, 0, -3);
    AddSol(-4.3910, -9.6600, -0.4710, 0.0673, 1, 1, 0, -4);
    AddSol(0.2830, 1.5300, -0.1110, 0.0060, 1, -1, 0, 4);
    AddSol(14.5770, 31.7000, -1.5400, 0.2302, 1, -1, 0, 2);
    AddSol(147.6870, 138.7600, 0.6790, 1.1528, 1, -1, 0, 0);
    AddSol(-1.0890, 0.5500, 0.0210, 0.0000, 1, -1, 0, -1);
    AddSol(28.4750, 23.5900, -0.4430, -0.2257, 1, -1, 0, -2);
    AddSol(-0.2760, -0.3800, -0.0060, -0.0036, 1, -1, 0, -3);
    AddSol(0.6360, 2.2700, 0.1460, -0.0102, 1, -1, 0, -4);
    AddSol(-0.1890, -1.6800, 0.1310, -0.0028, 0, 2, 0, 2);
    AddSol(-7.4860, -0.6600, -0.0370, -0.0086, 0, 2, 0, 0);
    AddSol(-8.0960, -16.3500, -0.7400, 0.0918, 0, 2, 0, -2);
    AddSol(-5.7410, -0.0400, 0.0000, -0.0009, 0, 0, 2, 2);
    AddSol(0.2550, 0.0000, 0.0000, 0.0000, 0, 0, 2, 1);
    AddSol(-411.6080, -0.2000, 0.0000, -0.0124, 0, 0, 2, 0);
    AddSol(0.5840, 0.8400, 0.0000, 0.0071, 0, 0, 2, -1);
    AddSol(-55.1730, -52.1400, 0.0000, -0.1052, 0, 0, 2, -2);
    AddSol(0.2540, 0.2500, 0.0000, -0.0017, 0, 0, 2, -3);
    AddSol(0.0250, -1.6700, 0.0000, 0.0031, 0, 0, 2, -4);
    AddSol(1.0600, 2.9600, -0.1660, 0.0243, 3, 0, 0, 2);
    AddSol(36.1240, 50.6400, -1.3000, 0.6215, 3, 0, 0, 0);
    AddSol(-13.1930, -16.4000, 0.2580, -0.1187, 3, 0, 0, -2);
    AddSol(-1.1870, -0.7400, 0.0420, 0.0074, 3, 0, 0, -4);
    AddSol(-0.2930, -0.3100, -0.0020, 0.0046, 3, 0, 0, -6);
    AddSol(-0.2900, -1.4500, 0.1160, -0.0051, 2, 1, 0, 2);
    AddSol(-7.6490, -10.5600, 0.2590, -0.1038, 2, 1, 0, 0);
    AddSol(-8.6270, -7.5900, 0.0780, -0.0192, 2, 1, 0, -2);
    AddSol(-2.7400, -2.5400, 0.0220, 0.0324, 2, 1, 0, -4);
    AddSol(1.1810, 3.3200, -0.2120, 0.0213, 2, -1, 0, 2);
    AddSol(9.7030, 11.6700, -0.1510, 0.1268, 2, -1, 0, 0);
    AddSol(-0.3520, -0.3700, 0.0010, -0.0028, 2, -1, 0, -1);
    AddSol(-2.4940, -1.1700, -0.0030, -0.0017, 2, -1, 0, -2);
    AddSol(0.3600, 0.2000, -0.0120, -0.0043, 2, -1, 0, -4);
    AddSol(-1.1670, -1.2500, 0.0080, -0.0106, 1, 2, 0, 0);
    AddSol(-7.4120, -6.1200, 0.1170, 0.0484, 1, 2, 0, -2);
    AddSol(-0.3110, -0.6500, -0.0320, 0.0044, 1, 2, 0, -4);
    AddSol(0.7570, 1.8200, -0.1050, 0.0112, 1, -2, 0, 2);
    AddSol(2.5800, 2.3200, 0.0270, 0.0196, 1, -2, 0, 0);
    AddSol(2.5330, 2.4000, -0.0140, -0.0212, 1, -2, 0, -2);
    AddSol(-0.3440, -0.5700, -0.0250, 0.0036, 0, 3, 0, -2);
    AddSol(-0.9920, -0.0200, 0.0000, 0.0000, 1, 0, 2, 2);
    AddSol(-45.0990, -0.0200, 0.0000, -0.0010, 1, 0, 2, 0);
    AddSol(-0.1790, -9.5200, 0.0000, -0.0833, 1, 0, 2, -2);
    AddSol(-0.3010, -0.3300, 0.0000, 0.0014, 1, 0, 2, -4);
    AddSol(-6.3820, -3.3700, 0.0000, -0.0481, 1, 0, -2, 2);
    AddSol(39.5280, 85.1300, 0.0000, -0.7136, 1, 0, -2, 0);
    AddSol(9.3660, 0.7100, 0.0000, -0.0112, 1, 0, -2, -2);
    AddSol(0.2020, 0.0200, 0.0000, 0.0000, 1, 0, -2, -4);
    AddSol(0.4150, 0.1000, 0.0000, 0.0013, 0, 1, 2, 0);
    AddSol(-2.1520, -2.2600, 0.0000, -0.0066, 0, 1, 2, -2);
    AddSol(-1.4400, -1.3000, 0.0000, 0.0014, 0, 1, -2, 2);
    AddSol(0.3840, -0.0400, 0.0000, 0.0000, 0, 1, -2, -2);
    AddSol(1.9380, 3.6000, -0.1450, 0.0401, 4, 0, 0, 0);
    AddSol(-0.9520, -1.5800, 0.0520, -0.0130, 4, 0, 0, -2);
    AddSol(-0.5510, -0.9400, 0.0320, -0.0097, 3, 1, 0, 0);
    AddSol(-0.4820, -0.5700, 0.0050, -0.0045, 3, 1, 0, -2);
    AddSol(0.6810, 0.9600, -0.0260, 0.0115, 3, -1, 0, 0);
    AddSol(-0.2970, -0.2700, 0.0020, -0.0009, 2, 2, 0, -2);
    AddSol(0.2540, 0.2100, -0.0030, 0.0000, 2, -2, 0, -2);
    AddSol(-0.2500, -0.2200, 0.0040, 0.0014, 1, 3, 0, -2);
    AddSol(-3.9960, 0.0000, 0.0000, 0.0004, 2, 0, 2, 0);
    AddSol(0.5570, -0.7500, 0.0000, -0.0090, 2, 0, 2, -2);
    AddSol(-0.4590, -0.3800, 0.0000, -0.0053, 2, 0, -2, 2);
    AddSol(-1.2980, 0.7400, 0.0000, 0.0004, 2, 0, -2, 0);
    AddSol(0.5380, 1.1400, 0.0000, -0.0141, 2, 0, -2, -2);
    AddSol(0.2630, 0.0200, 0.0000, 0.0000, 1, 1, 2, 0);
    AddSol(0.4260, 0.0700, 0.0000, -0.0006, 1, 1, -2, -2);
    AddSol(-0.3040, 0.0300, 0.0000, 0.0003, 1, -1, 2, 0);
    AddSol(-0.3720, -0.1900, 0.0000, -0.0027, 1, -1, -2, 2);
    AddSol(0.4180, 0.0000, 0.0000, 0.0000, 0, 0, 4, 0);
    AddSol(-0.3300, -0.0400, 0.0000, 0.0000, 3, 0, 2, 0);
    function ADDN(coeffn, p, q, r, s) {
        return coeffn * Term(p, q, r, s).y;
    }
    N = 0;
    N += ADDN(-526.069, 0, 0, 1, -2);
    N += ADDN(-3.352, 0, 0, 1, -4);
    N += ADDN(+44.297, +1, 0, 1, -2);
    N += ADDN(-6.000, +1, 0, 1, -4);
    N += ADDN(+20.599, -1, 0, 1, 0);
    N += ADDN(-30.598, -1, 0, 1, -2);
    N += ADDN(-24.649, -2, 0, 1, 0);
    N += ADDN(-2.000, -2, 0, 1, -2);
    N += ADDN(-22.571, 0, +1, 1, -2);
    N += ADDN(+10.985, 0, -1, 1, -2);
    DLAM += (+0.82 * Sine(0.7736 - 62.5512 * T) + 0.31 * Sine(0.0466 - 125.1025 * T)
        + 0.35 * Sine(0.5785 - 25.1042 * T) + 0.66 * Sine(0.4591 + 1335.8075 * T)
        + 0.64 * Sine(0.3130 - 91.5680 * T) + 1.14 * Sine(0.1480 + 1331.2898 * T)
        + 0.21 * Sine(0.5918 + 1056.5859 * T) + 0.44 * Sine(0.5784 + 1322.8595 * T)
        + 0.24 * Sine(0.2275 - 5.7374 * T) + 0.28 * Sine(0.2965 + 2.6929 * T)
        + 0.33 * Sine(0.3132 + 6.3368 * T));
    S = F + DS / MOON_ARC;
    var lat_seconds = (1.000002708 + 139.978 * DGAM) * (18518.511 + 1.189 + GAM1C) * Math.sin(S) - 6.24 * Math.sin(3 * S) + N;
    return {
        geo_eclip_lon: MOON_PI2 * moFrac((L0 + DLAM / MOON_ARC) / MOON_PI2),
        geo_eclip_lat: (Math.PI / (180 * 3600)) * lat_seconds,
        distance_au: (MOON_ARC * MOON_EARTH_RADIUS_AU) / (0.999953253 * SINPI)
    };
}

/**
 * Moon's equatorial position and geocentric distance.
 *
 * @param {number} jd - Julian Date.
 * @returns {{raH: number, dec: number, distAu: number}} RA in hours,
 *     Dec in degrees, geocentric distance in AU.
 */
function moonRaDec(jd) {
  var m = calcMoon(jd);
  var eps = d2r(meanObliqDeg(jd));
  var cosL = Math.cos(m.geo_eclip_lon);
  var sinL = Math.sin(m.geo_eclip_lon);
  var x = Math.cos(m.geo_eclip_lat) * cosL;
  var y = Math.cos(m.geo_eclip_lat) * sinL;
  var z = Math.sin(m.geo_eclip_lat);
  var ye = y * Math.cos(eps) - z * Math.sin(eps);
  var ze = y * Math.sin(eps) + z * Math.cos(eps);
  var raH = r2d(Math.atan2(ye, x)) / 15.0;
  if (raH < 0) raH += 24.0;
  return { raH: raH, dec: r2d(Math.asin(ze)), distAu: m.distance_au };
}
/**
 * Moon's topocentric equatorial position for an observer.
 *
 * The geocentric position from moonRaDec shifted by the diurnal
 * parallax, so the result is the Moon the observer actually sees
 * rather than the Moon seen from the Earth's centre. The correction
 * is from Meeus, Astronomical Algorithms (2nd ed.), chapters 11 and
 * 40, with u the reduced latitude, rs and rc the observer's position
 * components scaled by the equatorial radius, sp the equatorial
 * radius over the Moon's distance in the same units, and H the local
 * hour angle, in radians.
 *
 * @param {number} jd - Julian Date.
 * @param {number} latDeg - Geodetic latitude in degrees, positive north.
 * @param {number} lonDeg - Geodetic longitude in degrees, positive east.
 * @param {number} elevM - Elevation above mean sea level in meters.
 * @returns {{raH: number, dec: number, distAu: number}} Topocentric RA
 *     in hours, topocentric Dec in degrees, geocentric distance in AU
 *     (unchanged; the parallax scale uses it).
 */
function moonTopocentric(jd, latDeg, lonDeg, elevM) {
  var m = moonRaDec(jd);
  var phi = d2r(latDeg), dec = d2r(m.dec), d = m.distAu;
  var H = d2r(wrap360(lstDeg(jd, lonDeg) - m.raH * 15));
  var u = Math.atan(0.99664719 * Math.tan(phi));
  var rs = 0.99664719 * Math.sin(u) + (elevM / 6378140) * Math.sin(phi);
  var rc = Math.cos(u) + (elevM / 6378140) * Math.cos(phi);
  var sp = (6378.14 / 149597870.7) / d;
  var dRA = Math.atan2(-rc * sp * Math.sin(H), Math.cos(dec) - rc * sp * Math.cos(H));
  var raH = m.raH + r2d(dRA) / 15.0;
  if (raH < 0) raH += 24.0; else if (raH >= 24.0) raH -= 24.0;
  var decTopo = Math.atan2((Math.sin(dec) - rs * sp) * Math.cos(dRA),
                           Math.cos(dec) - rc * sp * Math.cos(H));
  return { raH: raH, dec: r2d(decTopo), distAu: d };
}
/**
 * Bisect a Moon horizon crossing bracketed by two samples.
 *
 * Narrows the bracket until it is under two seconds wide and
 * returns its midpoint.
 *
 * @param {function(number): number} altAt - Moon altitude in degrees
 *     at a time, from moonTopocentric and horizonCoords.
 * @param {number} loMs - Sample time on the start side, epoch ms:
 *     the below-horizon sample when rising, the above-horizon one
 *     when setting.
 * @param {number} hiMs - Sample time on the end side, epoch ms:
 *     the opposite horizon side from loMs.
 * @param {boolean} rising - True for a rising crossing (the
 *     crossing from below to above the horizon), false for a
 *     setting one.
 * @returns {number} Crossing time in epoch ms, accurate to about
 *     one second.
 */
function _moonCrossTime(altAt, loMs, hiMs, rising) {
  var lo = loMs, hi = hiMs;
  for (var i = 0; i < 40 && (hi - lo) > 2000; i++) {
    var mid = Math.round(0.5 * (lo + hi));
    if (rising ? altAt(mid) >= 0 : altAt(mid) <= 0) hi = mid; else lo = mid;
  }
  return Math.round(0.5 * (lo + hi));
}

/**
 * The Moon's horizon crossings within a span of local time.
 *
 * Scans the topocentric Moon's altitude at five-minute steps from
 * start to end and refines each horizon crossing by bisection.
 * Only the first rising and the first setting crossing are
 * reported. No refraction is applied, so a reported crossing lags
 * the apparent (refracted) rise or set by up to about three
 * minutes.
 *
 * @param {number} dayStartMs - Span start, epoch ms.
 * @param {number} dayEndMs - Span end, epoch ms.
 * @param {number} latDeg - Geodetic latitude in degrees, positive
 *     north.
 * @param {number} lonDeg - Geodetic longitude in degrees, positive
 *     east.
 * @param {number} elevM - Elevation above mean sea level in meters.
 * @returns {{rise: ?number, set: ?number, upAll: boolean, downAll:
 *     boolean}} The first rising crossing and the first setting
 *     crossing in epoch ms, or null when that crossing does not
 *     occur in the span; upAll is true when the Moon is above the
 *     horizon for the whole span, downAll when it is below for
 *     the whole span.
 */
function moonRiseSet(dayStartMs, dayEndMs, latDeg, lonDeg, elevM) {
  var stepMs = 300000;
  var n = Math.max(2, Math.round((dayEndMs - dayStartMs) / stepMs) + 1);
  var altAt = function (ms) {
    var jd = jdFromUtcMs(ms);
    var m = moonTopocentric(jd, latDeg, lonDeg, elevM);
    return horizonCoords(m.raH, m.dec, jd, latDeg, lonDeg).alt;
  };
  var rise = null, set = null;
  var prevMs = dayStartMs, prevAlt = altAt(dayStartMs);
  for (var i = 1; i < n; i++) {
    var ms = Math.min(dayStartMs + i * stepMs, dayEndMs);
    var alt = altAt(ms);
    if (prevAlt < 0 && alt >= 0 && rise == null)
      rise = _moonCrossTime(altAt, prevMs, ms, true);
    else if (prevAlt > 0 && alt <= 0 && set == null)
      set = _moonCrossTime(altAt, prevMs, ms, false);
    prevMs = ms;
    prevAlt = alt;
  }
  var still = rise == null && set == null;
  return { rise: rise, set: set,
           upAll: still && prevAlt > 0,
           downAll: still && prevAlt <= 0 };
}
/**
 * Angular separation between two equatorial positions.
 *
 * @param {number} raH1 - RA of position 1, hours.
 * @param {number} dec1 - Dec of position 1, degrees.
 * @param {number} raH2 - RA of position 2, hours.
 * @param {number} dec2 - Dec of position 2, degrees.
 * @returns {number} Separation in degrees.
 */
function angularSep(raH1, dec1, raH2, dec2) {
  var d1 = d2r(dec1), d2 = d2r(dec2);
  var dra = d2r(raH1 * 15.0 - raH2 * 15.0);
  var c = Math.sin(d1) * Math.sin(d2) + Math.cos(d1) * Math.cos(d2) * Math.cos(dra);
  return r2d(Math.acos(Math.max(-1, Math.min(1, c))));
}
/**
 * Moon's elongation and illuminated fraction.
 *
 * @param {number} jd - Julian Date.
 * @returns {{sepDeg: number, illum: number}} Solar-Moon separation in
 *     degrees and illuminated fraction, 0 (new) to 1 (full).
 */
function moonPhase(jd) {
  var m = moonRaDec(jd);
  var s = sunRaDec(jd);
  return {
    sepDeg: angularSep(m.raH, m.dec, s.raH, s.dec),
    illum: (1 - Math.cos(d2r(angularSep(m.raH, m.dec, s.raH, s.dec)))) / 2
  };
}

/**
 * Geocentric Sun ecliptic longitude.
 *
 * Converts the Meeus low-precision equatorial position to the mean
 * ecliptic of date with the mean obliquity.
 *
 * @param {number} jd - Julian Date.
 * @returns {number} Ecliptic longitude in degrees, 0 to 360.
 */
function sunEclLonDeg(jd) {
  var s = sunRaDec(jd);
  var ra = d2r(s.raH * 15);
  var dec = d2r(s.dec);
  var eps = d2r(meanObliqDeg(jd));
  var lon = Math.atan2(Math.sin(ra) * Math.cos(eps) + Math.tan(dec) * Math.sin(eps),
                       Math.cos(ra));
  return wrap360(r2d(lon));
}

/**
 * Moon's ecliptic elongation from the Sun.
 *
 * The mean-ecliptic-of-date longitudes from calcMoon and
 * sunEclLonDeg, wrapped to 0 to 360.
 *
 * @param {number} jd - Julian Date.
 * @returns {number} Elongation in degrees: 0 new, 90 first quarter,
 *     180 full, 270 last quarter, back to 360 new.
 */
function moonElongationDeg(jd) {
  return wrap360(r2d(calcMoon(jd).geo_eclip_lon) - sunEclLonDeg(jd));
}

/**
 * Moon phase: illuminated fraction, elongation, phase name, and age.
 *
 * @param {number} jd - Julian Date.
 * @returns {{illum: number, elongDeg: number, name: string,
 *     ageDays: number}} The illuminated fraction from 0 (new) to 1
 *     (full), the solar-Moon ecliptic elongation in degrees, the
 *     nearest of the eight phase names (buckets of 45 deg in
 *     elongation, centered on the principal phases), and the lunar
 *     age in days, the elongation in revolutions times the
 *     29.530589 d synodic month.
 */
function moonPhaseInfo(jd) {
  var names = ["new moon", "waxing crescent", "first quarter",
               "waxing gibbous", "full moon", "waning gibbous",
               "last quarter", "waning crescent"];
  var e = moonElongationDeg(jd);
  return {
    illum: moonPhase(jd).illum,
    elongDeg: e,
    name: names[Math.floor(wrap360(e + 22.5) / 45) % 8],
    ageDays: e / 360 * 29.530589,
  };
}

/**
 * Classify an hourly forecast as a rain or storm symbol, or nothing.
 *
 * A WMO weather code of 95, 96, or 99 (thunderstorm) takes precedence;
 * otherwise a positive precipitation rate or a precipitation
 * probability of at least 40 percent marks rain.
 *
 * @param {{prec: ?number, wc: ?number, pp: ?number}} h - Hourly
 *     forecast fields: precipitation in mm, WMO weather code, and
 *     precipitation probability in percent.
 * @returns {?string} "storm", "rain", or null.
 */
function weatherSymbolKind(h) {
  if (h.wc === 95 || h.wc === 96 || h.wc === 99) return "storm";
  if ((h.prec != null && h.prec > 0) || (h.pp != null && h.pp >= 40))
    return "rain";
  return null;
}

/**
 * WMO weather interpretation codes to short texts, as published by
 * open-meteo for its weather_code field.
 *
 * @type {Object<number, string>}
 */
var WMO_TEXT = {
  0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
  45: "Fog", 48: "Fog", 51: "Drizzle", 53: "Drizzle", 55: "Drizzle",
  56: "Freezing drizzle", 57: "Freezing drizzle", 61: "Rain",
  63: "Rain", 65: "Rain", 66: "Freezing rain", 67: "Freezing rain",
  71: "Snow", 73: "Snow", 75: "Snow", 77: "Snow", 80: "Rain showers",
  81: "Rain showers", 82: "Rain showers", 85: "Snow showers",
  86: "Snow showers", 95: "Thunderstorm", 96: "Thunderstorm with hail",
  99: "Thunderstorm with hail"
};

/**
 * Text for a WMO weather interpretation code.
 *
 * @param {?number} code - WMO weather code, or null when absent.
 * @returns {string} The code's text, "Code N" for a code without a
 *     text, or "Unknown" for null.
 */
function wmoText(code) {
  if (code == null) return "Unknown";
  return WMO_TEXT[code] != null ? WMO_TEXT[code] : "Code " + code;
}

/**
 * WMO weather interpretation codes to display glyphs, paired with
 * WMO_TEXT in the Weather report.
 *
 * @type {Object<number, string>}
 */
var WMO_ICON = {
  0: "\u2600", 1: "\ud83c\udf24", 2: "\u26c5", 3: "\u2601",
  45: "\ud83c\udf2b", 48: "\ud83c\udf2b", 51: "\ud83c\udf26",
  53: "\ud83c\udf26", 55: "\ud83c\udf26", 56: "\ud83c\udf27",
  57: "\ud83c\udf27", 61: "\ud83c\udf27", 63: "\ud83c\udf27",
  65: "\ud83c\udf27", 66: "\ud83c\udf27", 67: "\ud83c\udf27",
  71: "\ud83c\udf28", 73: "\ud83c\udf28", 75: "\ud83c\udf28",
  77: "\ud83c\udf28", 80: "\ud83c\udf27", 81: "\ud83c\udf27",
  82: "\ud83c\udf27", 85: "\ud83c\udf28", 86: "\ud83c\udf28",
  95: "\u26c8", 96: "\u26c8", 99: "\u26c8"
};

/**
 * Display glyph for a WMO weather interpretation code.
 *
 * The glyph is the symbol the Weather report shows beside a
 * condition; the mapping is a display choice, while the codes are
 * open-meteo's WMO weather interpretation codes.
 *
 * @param {?number} code - WMO weather code, or null when absent.
 * @returns {string} The code's glyph, or "" for null or a code
 *     without one.
 */
function wmoIcon(code) {
  if (code == null) return "";
  return WMO_ICON[code] != null ? WMO_ICON[code] : "";
}

/**
 * Split a sexagesimal entry into its numeric parts.
 *
 * @param {string} text - Entry with colons, h/m/s or
 *     degree/arcminute/arcsecond marks, or space separators.
 * @returns {number[]} One number per part, in order; NaN where a part is
 *     not numeric.
 */
function _parts(text) {
  var s = String(text).trim().toLowerCase();
  var tokens = ["h", "m", "s", "deg", "d", "\u00b0", "\u2032", "\u2033"];
  var i;
  for (i = 0; i < tokens.length; i++) s = s.split(tokens[i]).join(" ");
  return s.replace(/:/g, " ").split(/\s+/).filter(function (p) { return p !== ""; }).map(Number);
}

/**
 * Parse a right ascension entry to decimal hours.
 *
 * Accepts h:m:s, two or three space-separated numbers (h m s),
 * decimal hours, or decimal degrees (values > 24 are divided by 15).
 *
 * @param {string} text - RA entry.
 * @returns {number} RA in hours, [0, 24).
 * @throws {Error} When the entry is empty or malformed.
 */
function parseRa(text) {
  var s = String(text).trim();
  if (!s) throw new Error("RA is empty");
  var vals = null;
  if (s.indexOf(":") >= 0 || /[hms]/.test(s.toLowerCase())) {
    vals = _parts(s);
  } else {
    var tokens = s.split(/\s+/);
    if (tokens.length >= 2 && tokens.length <= 3) vals = tokens.map(Number);
  }
  if (vals !== null) {
    if (vals.length < 1 || vals.length > 3 || vals.some(function (v) { return !isFinite(v); })) {
      throw new Error("unparseable RA: " + text);
    }
    while (vals.length < 3) vals.push(0);
    if (Math.abs(vals[1]) >= 60 || Math.abs(vals[2]) >= 60) {
      throw new Error("unparseable RA: " + text);
    }
    return (vals[0] + vals[1] / 60 + vals[2] / 3600) % 24;
  }
  var value = Number(s);
  if (!isFinite(value)) throw new Error("unparseable RA: " + text);
  return (value > 24 ? value / 15 : value) % 24;
}

/**
 * Parse a declination entry to decimal degrees.
 *
 * Accepts d:m:s, two or three space-separated numbers (d m s), or
 * decimal degrees; a negative leading degree part, or a leading '-',
 * signs the whole entry.
 *
 * @param {string} text - Dec entry.
 * @returns {number} Declination in degrees, [-90, 90].
 * @throws {Error} When the entry is empty or malformed.
 */
function parseDec(text) {
  var s = String(text).trim();
  if (!s) throw new Error("Dec is empty");
  var vals = null;
  if (s.indexOf(":") >= 0 || /[\u00b0\u2032\u2033]/.test(s) || /[dms]/.test(s.toLowerCase())) {
    vals = _parts(s);
  } else {
    var tokens = s.split(/\s+/);
    if (tokens.length >= 2 && tokens.length <= 3) vals = tokens.map(Number);
  }
  if (vals !== null) {
    if (vals.length < 1 || vals.length > 3 || vals.some(function (v) { return !isFinite(v); })) {
      throw new Error("unparseable Dec: " + text);
    }
    while (vals.length < 3) vals.push(0);
    if (Math.abs(vals[1]) >= 60 || Math.abs(vals[2]) >= 60) {
      throw new Error("unparseable Dec: " + text);
    }
    var sign = s.charAt(0) === "-" ? -1 : 1;
    return sign * (Math.abs(vals[0]) + vals[1] / 60 + vals[2] / 3600);
  }
  var value = Number(s);
  if (!isFinite(value)) throw new Error("unparseable Dec: " + text);
  if (Math.abs(value) > 90) throw new Error("Dec out of range: " + text);
  return value;
}

// ------------------------------------------------- shareable URL fragments
// The full workspace state lives in location.hash as "#w=<urlencoded JSON>";
// encodeShareFragment / decodeShareFragment are the engine-tested pair that
// writes and reads it.
/**
 * Encode a workspace as a location.hash fragment.
 *
 * @param {string} json - Workspace JSON text.
 * @returns {string} "#w=" + URL-encoded text.
 */
function encodeShareFragment(json) { return "#w=" + encodeURIComponent(json); }

/**
 * Escape a string for safe HTML text content.
 *
 * @param {string} s - Text.
 * @returns {string} Text with &, <, >, double quote and single quote escaped.
 */
function htmlEscape(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

/**
 * Read a workspace from a location.hash fragment.
 *
 * @param {string} hash - location.hash value, or empty.
 * @returns {?Object} The parsed workspace object, or null when the
 *     fragment is absent or not a JSON object.
 */
function decodeShareFragment(hash) {
  var h = String(hash || "");
  if (h.indexOf("#w=") !== 0) return null;
  var text;
  try { text = decodeURIComponent(h.slice(3)); } catch (e) { return null; }
  var s;
  try { s = JSON.parse(text); } catch (e2) { return null; }
  if (!s || typeof s !== "object" || Array.isArray(s)) return null;
  return s;
}

/**
 * J2000 coordinates of a target at an instant.
 *
 * A target without an ephemeris returns its catalog ra/dec (J2000),
 * unchanged. A target with a stored ephemeris (obj.ephemeris, rows
 * [ms, raDeg, decDeg] sorted by time) is linearly interpolated in ra
 * and dec between the bracketing rows, the ra difference taken across
 * the 0/360 deg wrap; times outside the table clamp to the nearest
 * row, so a moving target simply freezes before and after its
 * coverage.
 *
 * @param {{ra?: string, dec?: string, ephemeris?: ?Array}} obj - Target
 *     record: ra and dec are J2000 coordinates in the usual string form
 *     (h:m:s or decimal degrees for ra, d:m:s or decimal for dec), and
 *     ephemeris is the stored rows [ms, raDeg, decDeg]. At least one of
 *     ra/dec or ephemeris must be present.
 * @param {number} ms - Epoch ms.
 * @returns {{raDeg: number, dec: number}} J2000 coordinates; raDeg in
 *     degrees, 0-360.
 * @throws {Error} When the target has neither usable ra/dec nor an
 *     ephemeris.
 */
function objCoords(obj, ms) {
  var ep = obj.ephemeris;
  if (ep && ep.length > 0) {
    if (ms <= ep[0][0]) return { raDeg: wrap360(ep[0][1]), dec: ep[0][2] };
    for (var i = 0; i < ep.length - 1; i++) {
      if (ms <= ep[i + 1][0]) {
        var a = ep[i], b = ep[i + 1];
        var f = (b[0] - a[0]) === 0 ? 0 : (ms - a[0]) / (b[0] - a[0]);
        var dra = (b[1] - a[1] + 540) % 360 - 180;
        return { raDeg: wrap360(a[1] + dra * f), dec: a[2] + (b[2] - a[2]) * f };
      }
    }
    var last = ep[ep.length - 1];
    return { raDeg: wrap360(last[1]), dec: last[2] };
  }
  return { raDeg: parseRa(obj.ra) * 15, dec: parseDec(obj.dec) };
}

/**
 * True when the target carries any Simbad record field.
 *
 * @param {{mag?: ?number, spec?: ?string, plx?: ?number,
 *     pmRa?: ?number, rv?: ?number,
 *     fluxes?: ?Object<string, {value: number, err: ?number}>,
 *     idents?: ?Array<string>}} obj - Target record per
 *     simbadParseRecord.
 * @returns {boolean} True when any recorded field is present.
 */
function hasSimbadRecord(obj) {
  return (obj.mag != null && isFinite(obj.mag)) || obj.spec != null
    || (obj.plx != null && isFinite(obj.plx))
    || (obj.pmRa != null && isFinite(obj.pmRa))
    || (obj.rv != null && isFinite(obj.rv))
    || (obj.fluxes && Object.keys(obj.fluxes).length > 0)
    || (obj.idents && obj.idents.length > 0);
}

/**
 * The short status text for a target's edit row.
 *
 * The Simbad record itself lives in the Target details panel
 * (renderTargetDetails); the row shows the stored ephemeris
 * point count and, whenever a record or ephemeris is stored, a cross
 * that clears them on click.
 *
 * @param {{mag?: ?number, spec?: ?string, plx?: ?number,
 *     pmRa?: ?number, rv?: ?number,
 *     fluxes?: ?Object<string, {value: number, err: ?number}>,
 *     idents?: ?Array<string>, ephemeris?: ?Array}} obj - Target
 *     record; ephemeris is the stored rows.
 * @returns {string} e.g. "eph 72 pts \u00d7" or "\u00d7"; empty when
 *     the target carries no lookup info.
 */
function targetInfoText(obj) {
  var hasRecord = hasSimbadRecord(obj);
  var parts = [];
  if (obj.ephemeris) parts.push("eph " + obj.ephemeris.length + " pts");
  if (hasRecord || obj.ephemeris) parts.push("\u00d7");
  return parts.join(" ");
}

/**
 * Detail table of a target's Simbad record.
 *
 * One row per field present: name, magnitudes (every "Flux X" band in
 * U B V R I J H K order, errors as \u00b1, falling back to the row's V
 * magnitude when no fluxes were stored), spectral type, parallax with
 * its error, distance (parallaxDistance), proper motion (pmText),
 * radial velocity, and identifiers (first 12, with the rest counted).
 * Extra rows are inserted after the spectral-type row, at the end
 * when the record has none.
 *
 * @param {{name?: string, mag?: ?number, fluxes?: Object<string,
 *     {value: number, err: ?number}>, spec?: ?string, plx?: ?number,
 *     plxErr?: ?number, pmRa?: ?number, pmDec?: ?number,
 *     pmRaErr?: ?number, pmDecErr?: ?number, rv?: ?number,
 *     idents?: string[], idTotal?: ?number}} obj - Target record per
 *     simbadParseRecord (the state object the Simbad button fills).
 * @param {Array} [extraRows] - [label, text] rows (labels unescaped,
 *     values htmlEscape-d like the others) inserted after the SpT
 *     row, e.g. the SED model-spectrum rows (sedModelDetailRows).
 * @returns {string} HTML <table> with a label column (th) and value
 *     column (td) per present field, values htmlEscape-d; "" when the
 *     target carries no Simbad fields and no extra rows.
 */
function targetDetailTable(obj, extraRows) {
  var rows = [];
  var insertAt = null;
  if (obj.name) rows.push(["Name", String(obj.name)]);
  var mags = [];
  var order = ["U", "B", "V", "R", "I", "J", "H", "K"];
  var f = obj.fluxes || {};
  order.concat(Object.keys(f).filter(function (b) {
    return order.indexOf(b) < 0;
  }).sort()).forEach(function (b) {
    var e = f[b];
    if (e && isFinite(e.value))
      mags.push(b + " " + e.value.toFixed(2) +
        (e.err != null && isFinite(e.err)
           ? " \u00b1" + e.err.toFixed(2) : ""));
  });
  if (mags.length === 0 && obj.mag != null && isFinite(obj.mag))
    mags.push("V " + obj.mag.toFixed(2));
  if (mags.length > 0) rows.push(["Mags", mags.join("  ")]);
  if (obj.spec) {
    rows.push(["SpT", String(obj.spec)]);
    insertAt = rows.length;
  }
  if (obj.plx != null && isFinite(obj.plx)) {
    rows.push(["Parallax", obj.plx.toFixed(2) +
      (obj.plxErr != null && isFinite(obj.plxErr) ? " \u00b1 " + obj.plxErr.toFixed(2) : "") +
      " mas"]);
    var d = parallaxDistance(obj.plx, obj.plxErr);
    if (d.pc != null && isFinite(d.pc)) rows.push(["Distance", formatDistance(d.pc, d.errPc)]);
  }
  if (obj.pmRa != null && isFinite(obj.pmRa)
      && obj.pmDec != null && isFinite(obj.pmDec))
    rows.push(["Proper motion", pmText(obj.pmRa, obj.pmDec,
                                       obj.pmRaErr, obj.pmDecErr)]);
  if (obj.rv != null && isFinite(obj.rv))
    rows.push(["Radial velocity", obj.rv.toFixed(1) + " km/s"]);
  if (obj.idents && obj.idents.length > 0) {
    var nMore = (obj.idTotal != null && obj.idTotal > obj.idents.length)
        ? obj.idTotal - obj.idents.length : 0;
    rows.push(["Identifiers", obj.idents.slice(0, 12).join(", ") +
      (nMore > 0 ? " (+ " + nMore + " more)" : "")]);
  }
  (extraRows || []).forEach(function (r) {
    if (insertAt == null) rows.push(r);
    else rows.splice(insertAt++, 0, r);
  });
  if (rows.length === 0) return "";
  return "<table>" + rows.map(function (r) {
    return "<tr><th>" + r[0] + "</th><td>" + htmlEscape(r[1]) +
           "</td></tr>";
  }).join("") + "</table>";
}

/**
 * Total parallactic-angle (field) rotation of a target over a time interval.
 *
 * Samples the parallactic angle on a 15-minute grid from t0 to t1
 * (both endpoints included), unwraps successive increments at the 180
 * degree wrap of the angle, sums them, and takes the magnitude, so the
 * result is the true total rotation even when it exceeds 180 degrees.
 *
 * @param {Object} obj - A state target (RA/Dec, optional ephemeris; as
 *     consumed by objCoords).
 * @param {number} t0 - Interval start, epoch milliseconds (UTC).
 * @param {number} t1 - Interval end, epoch milliseconds (UTC).
 * @param {number} latDeg - Observatory latitude in degrees.
 * @param {number} lonDeg - Observatory longitude in degrees.
 * @returns {number} Total field rotation in degrees (>= 0), or NaN when
 *     the coordinates are unparseable or every sample is undefined (e.g.
 *     a target at the celestial pole).
 */
function fieldRotationDeg(obj, t0, t1, latDeg, lonDeg) {
  var times = [t0];
  for (var ms = t0 + 900000; ms < t1; ms += 900000) times.push(ms);
  if (times[times.length - 1] !== t1) times.push(t1);
  var prev = null, total = 0;
  for (var i = 0; i < times.length; i++) {
    var c;
    try { c = objCoords(obj, times[i]); } catch (e) { continue; }
    var jd = jdFromUtcMs(times[i]);
    var tt = precessIcrsToTete(c.raDeg, c.dec, jd);
    var q = parallacticAngle(tt.raDeg / 15, tt.dec, jd, latDeg, lonDeg);
    if (!isFinite(q)) continue;
    if (prev !== null) {
      var dq = q - prev;
      if (dq > 180) dq -= 360;
      if (dq < -180) dq += 360;
      total += dq;
    }
    prev = q;
  }
  return prev === null ? NaN : Math.abs(total);
}

/**
 * Twelve monthly observing summaries for one target, on a 1-hour grid.
 *
 * Samples 8784 consecutive hours from monthStartMs (local midnight on
 * the first day of the first month), assigning each sample to its local
 * calendar month. For each month it reports the maximum altitude, the
 * time and airmass of the lowest sample above the horizon, and, for the
 * usable hours, the count, distinct local days, and first/last day. An
 * hour is usable when the target is at or below the threshold airmass
 * while the sky is dark (sun altitude at or below -12 deg,
 * astronomical night).
 *
 * @param {function(number): {raDeg: number, dec: number}} coords -
     J2000 coordinates of the target at each sample time (objCoords
     for a state target; a constant for a static target).
 * @param {string} tz - IANA time zone name.
 * @param {number} lat - Observatory latitude in degrees.
 * @param {number} lon - Observatory longitude in degrees.
 * @param {number} monthStartMs - Epoch ms of local midnight on the
 *     first day of the first month.
 * @param {number} threshold - Max airmass X for a "usable" hour.
 * @returns {Array} 12 entries, first the month of monthStartMs, each
 *     {label ("Mon YYYY"), maxAlt (degrees; -Infinity when the target
 *     never rises), minAir (airmass; Infinity when it never rises),
 *     hours (float, count of sample hours with X <= threshold),
 *     nights (count of distinct local days with at least one usable
 *     hour), firstDay (local day of the first usable hour, null when
 *     the month has none), lastDay (local day of the last usable
 *     hour), bestMs (epoch ms of the lowest-airmass sample above the
 *     horizon; null when the target never rises in the month)}.
 */
function annualCalendarMonths(coords, tz, lat, lon, monthStartMs, threshold) {
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var p0 = tzParts(tz, monthStartMs);
  var months = [], nights = [], first = [], k, ms, p, b;
  for (b = 0; b < 12; b++) {
    nights.push({});
    months.push({ label: "", maxAlt: -Infinity, minAir: Infinity, hours: 0,
                  nights: 0, bestMs: null, firstDay: null, lastDay: null });
  }
  for (k = 0; k < 8784; k++) {
    ms = monthStartMs + k * 3600000;
    p = tzParts(tz, ms);
    b = (p.year * 12 + p.month) - (p0.year * 12 + p0.month);
    if (b < 0 || b > 11) continue;
    var jd = jdFromUtcMs(ms);
    var c = coords(ms);
    var tt = precessIcrsToTete(c.raDeg, c.dec, jd);
    var hd = horizonCoords(tt.raDeg / 15, tt.dec, jd, lat, lon);
    if (first[b] === undefined) {
      first[b] = true;
      months[b].label = MONTHS[p.month - 1] + " " + p.year;
    }
    if (hd.alt > months[b].maxAlt) months[b].maxAlt = hd.alt;
    if (hd.alt <= 0) continue;
    var x = airmass(hd.alt);
    if (x < months[b].minAir) {
      months[b].minAir = x;
      months[b].bestMs = ms;
    }
    if (x <= threshold && sunAltitude(jd, lat, lon) <= -12) {
      months[b].hours += 1;
      if (nights[b][p.day] === undefined) {
        nights[b][p.day] = true;
        months[b].nights += 1;
      }
      if (months[b].firstDay === null) months[b].firstDay = p.day;
      months[b].lastDay = p.day;
    }
  }
  return months;
}

/**
 * Project a sky coordinate onto a gnomonic (tangent-plane) chart.
 *
 * The tangent plane at (ra0Deg, dec0Deg) carries the unit basis
 * vectors E (toward increasing RA, i.e. local east), N (toward
 * increasing Dec, i.e. local north), and C (toward the chart
 * center). The result is the offset from the center in tangent-plane
 * radians, positive east and north.
 *
 * @param {number} raDeg - RA of the point, degrees.
 * @param {number} decDeg - Dec of the point, degrees.
 * @param {number} ra0Deg - RA of the chart center, degrees.
 * @param {number} dec0Deg - Dec of the chart center, degrees.
 * @returns {?{x: number, y: number}} Tangent-plane offset in radians,
 *     x east and y north; null when the point lies on or past the
 *     antipodal great circle (denominator at or below 1e-9).
 */
function gnomonicProject(raDeg, decDeg, ra0Deg, dec0Deg) {
  var v = [Math.cos(d2r(decDeg)) * Math.cos(d2r(raDeg)),
           Math.cos(d2r(decDeg)) * Math.sin(d2r(raDeg)),
           Math.sin(d2r(decDeg))];
  var e0 = d2r(ra0Deg), d0 = d2r(dec0Deg);
  var E = [-Math.sin(e0), Math.cos(e0), 0];
  var N = [-Math.sin(d0) * Math.cos(e0), -Math.sin(d0) * Math.sin(e0),
           Math.cos(d0)];
  var C = [Math.cos(d0) * Math.cos(e0), Math.cos(d0) * Math.sin(e0),
           Math.sin(d0)];
  var dot = function (a, b) { return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]; };
  var denom = dot(v, C);
  if (denom <= 1e-9) return null;
  return { x: dot(v, E) / denom, y: dot(v, N) / denom };
}

/**
 * Invert a gnomonic projection back to RA/Dec.
 *
 * The inverse of gnomonicProject: the tangent-plane offsets (x east,
 * y north, radians) are added to the center's unit vector along the
 * local east and north axes, then normalized back to the sky.
 *
 * @param {number} xRad - Tangent-plane offset east of the center, radians.
 * @param {number} yRad - Tangent-plane offset north of the center, radians.
 * @param {number} ra0Deg - RA of the projection center, degrees.
 * @param {number} dec0Deg - Dec of the projection center, degrees.
 * @returns {{raDeg: number, dec: number}} RA in degrees [0, 360) and
 *     Dec in signed degrees of the point.
 */
function gnomonicUnproject(xRad, yRad, ra0Deg, dec0Deg) {
  var e0 = d2r(ra0Deg), d0 = d2r(dec0Deg);
  var E = [-Math.sin(e0), Math.cos(e0), 0];
  var N = [-Math.sin(d0) * Math.cos(e0), -Math.sin(d0) * Math.sin(e0),
           Math.cos(d0)];
  var C = [Math.cos(d0) * Math.cos(e0), Math.cos(d0) * Math.sin(e0),
           Math.sin(d0)];
  var vx = C[0] + xRad * E[0] + yRad * N[0],
      vy = C[1] + xRad * E[1] + yRad * N[1],
      vz = C[2] + xRad * E[2] + yRad * N[2];
  var n = Math.sqrt(vx * vx + vy * vy + vz * vz);
  return { raDeg: wrap360(r2d(Math.atan2(vy, vx))),
           dec: r2d(Math.asin(vz / n)) };
}

/**
 * Format an equatorial position as hour-minute-second and degree-minute-second.
 *
 * RA as "HH MM SS.ss" and Dec as "+DD MM SS.ss", seconds to two
 * decimals (sub-arcsecond precision); the sign covers the Dec.
 *
 * @param {number} raDeg - RA, degrees (0-360).
 * @param {number} decDeg - Dec, degrees, signed.
 * @returns {string} e.g. "18 37 49.90 +38 48 29.84".
 */
function formatRaDecHms(raDeg, decDeg) {
  var p2 = function (n) { return n < 10 ? "0" + n : String(n); };
  var p5 = function (x) {
    var t = x.toFixed(2);
    return t.length === 4 ? "0" + t : t;
  };
  var ra = wrap360(raDeg);
  var h = Math.floor(ra / 15), rest = (ra - h * 15) * 4;
  var m = Math.floor(rest), s = (rest - m) * 60;
  if (s >= 60) { m += 1; s -= 60; }
  if (m >= 60) { h += 1; m -= 60; }
  var dd = Math.floor(Math.abs(decDeg)),
      drest = (Math.abs(decDeg) - dd) * 60;
  var dm = Math.floor(drest), ds = (drest - dm) * 60;
  if (ds >= 60) { dm += 1; ds -= 60; }
  if (dm >= 60) { dd += 1; dm -= 60; }
  return p2(h) + " " + p2(m) + " " + p5(s) + " " +
         (decDeg < 0 ? "-" : "+") + p2(dd) + " " + p2(dm) + " " + p5(ds);
}

/**
 * Format an angular offset from a finding-chart center.
 *
 * @param {?number} arcsec - Offset, arcsec; null or non-finite when
 *     absent.
 * @returns {?string} "X.X\u2033" for offsets under 60 arcsec,
 *     "X.XX\u2032" above; null when arcsec is null or non-finite.
 */
function findingOffsetText(arcsec) {
  if (arcsec == null || !isFinite(arcsec)) return null;
  if (arcsec < 60) return arcsec.toFixed(1) + "\u2033";
  return (arcsec / 60).toFixed(2) + "\u2032";
}

/**
 * Merge a finding-chart row's magnitudes with its Simbad record.
 *
 * The row's U B V R I fields come first, labeled to two decimals;
 * then the record's fluxes, every band in U B V R I J H K order with
 * the remaining bands appended sorted, each with its error as
 * \u00b1, skipping the bands already listed from the row.
 *
 * @param {{u: ?number, b: ?number, v: ?number, r: ?number,
 *     i: ?number}} row - Object per simbadCooParse; u/b/v/r/i are
 *     the U B V R I magnitudes (null when absent).
 * @param {?{fluxes: ?Object<string, {value: number, err: ?number}>}}
 *     extra - Simbad sim-id record for the same object per
 *     simbadParseRecord, or null.
 * @returns {string[]} Magnitude labels, e.g. ["V 0.03",
 *     "J -0.18 \u00b10.21"]; empty when no magnitude is present.
 */
function findingMagList(row, extra) {
  var mags = [];
  var listed = {};
  [["U", row.u], ["B", row.b], ["V", row.v], ["R", row.r], ["I", row.i]]
    .forEach(function (d) {
      if (d[1] != null && isFinite(d[1])) {
        mags.push(d[0] + " " + d[1].toFixed(2));
        listed[d[0]] = true;
      }
    });
  if (extra && extra.fluxes) {
    var order = ["U", "B", "V", "R", "I", "J", "H", "K"];
    order.concat(Object.keys(extra.fluxes).filter(function (b) {
      return order.indexOf(b) < 0;
    }).sort()).forEach(function (b) {
      if (listed[b]) return;
      var e = extra.fluxes[b];
      if (e && isFinite(e.value))
        mags.push(b + " " + e.value.toFixed(2) +
          (e.err != null && isFinite(e.err)
             ? " \u00b1" + e.err.toFixed(2) : ""));
    });
  }
  return mags;
}

/**
 * Build the basic-field table for one finding-chart Simbad object.
 *
 * The rows below the star chart of a hovered object: RA/Dec, the
 * magnitudes present (findingMagList, the row's U B V R I merged
 * with the record's fluxes), the spectral type (the coordinate
 * table's, falling back to the record's), the Simbad object type,
 * the offset from the query center (findingOffsetText), and the
 * bibliography/note counts (the missing one of the two filled with
 * 0). Every row always renders; a field blank for this object shows
 * a "-" cell.
 *
 * @param {{raDeg: number, dec: number, u: ?number, b: ?number,
 *     v: ?number, r: ?number, i: ?number, spt: ?string,
 *     typ: ?string, distArcsec: ?number, bib: ?number,
 *     notn: ?number}} row - Object per simbadCooParse.
 * @param {?{spec: ?string,
 *     fluxes: ?Object<string, {value: number, err: ?number}>}}
 *     extra - Simbad sim-id record for the same object per
 *     simbadParseRecord, or null.
 * @returns {string} HTML <table> with a label column (th) and value
 *     column (td) per row, values htmlEscape-d; six rows, a "-" cell
 *     where a field is blank.
 */
function findingBasicTable(row, extra) {
  var rows = [["RA/Dec", formatRaDecHms(row.raDeg, row.dec)]];
  var mags = findingMagList(row, extra);
  rows.push(["Mags", mags.length > 0 ? mags.join("  ") : "-"]);
  var spt = row.spt || (extra && extra.spec);
  rows.push(["SpT", spt ? String(spt) : "-"]);
  rows.push(["Type", row.typ ? String(row.typ) : "-"]);
  var off = findingOffsetText(row.distArcsec);
  rows.push(["From target", off != null ? off : "-"]);
  rows.push(["Bib/Notes",
             (row.bib != null || row.notn != null)
               ? (row.bib != null ? row.bib : 0) + " / " +
                 (row.notn != null ? row.notn : 0)
               : "-"]);
  return "<table>" + rows.map(function (r) {
    return "<tr><th>" + r[0] + "</th><td>" + htmlEscape(r[1]) +
           "</td></tr>";
  }).join("") + "</table>";
}

/**
 * Build the record-expansion table for one finding-chart object.
 *
 * The rows below the sky image of a hovered object: parallax with
 * its error, distance (parallaxDistance, formatDistance), proper
 * motion (pmText), radial velocity, and identifiers (first 12, the
 * rest counted). Every row always renders; a field the record lacks
 * shows a "-" cell. While the record lookup is in flight the table
 * is a single "querying" row.
 *
 * @param {?{plx: ?number, plxErr: ?number, pmRa: ?number,
 *     pmDec: ?number, pmRaErr: ?number, pmDecErr: ?number,
 *     rv: ?number, idents: ?string[]}} extra - Simbad sim-id record
 *     for the object per simbadParseRecord, or null.
 * @param {boolean} pending - True while the record lookup is in
 *     flight; the table is then a single "querying" row.
 * @returns {string} HTML <table> with a label column (th) and value
 *     column (td) per row, values htmlEscape-d.
 */
function findingDetailTable(extra, pending) {
  if (pending)
    return "<table><tr><th>Details</th><td>querying Simbad\u2026</td></tr></table>";
  var parallax = "-";
  if (extra && extra.plx != null && isFinite(extra.plx))
    parallax = extra.plx.toFixed(2) +
      (extra.plxErr != null && isFinite(extra.plxErr)
         ? " \u00b1 " + extra.plxErr.toFixed(2) : "") +
      " mas";
  var distance = "-";
  if (extra && extra.plx != null && isFinite(extra.plx)) {
    var d = parallaxDistance(extra.plx, extra.plxErr);
    if (d.pc != null && isFinite(d.pc)) distance = formatDistance(d.pc, d.errPc);
  }
  var pm = "-";
  if (extra && extra.pmRa != null && isFinite(extra.pmRa)
      && extra.pmDec != null && isFinite(extra.pmDec))
    pm = pmText(extra.pmRa, extra.pmDec, extra.pmRaErr, extra.pmDecErr);
  var rv = "-";
  if (extra && extra.rv != null && isFinite(extra.rv))
    rv = extra.rv.toFixed(1) + " km/s";
  var idents = "-";
  if (extra && extra.idents && extra.idents.length > 0)
    idents = extra.idents.slice(0, 12).join(", ") +
      (extra.idents.length > 12
         ? " (+ " + (extra.idents.length - 12) + " more)" : "");
  var rows = [["Parallax", parallax], ["Distance", distance],
              ["Proper motion", pm], ["Radial velocity", rv],
              ["Identifiers", idents]];
  return "<table>" + rows.map(function (r) {
    return "<tr><th>" + r[0] + "</th><td>" + htmlEscape(r[1]) +
           "</td></tr>";
  }).join("") + "</table>";
}

/**
 * Parse a Simbad sim-coo ASCII coordinate-query response.
 *
 * The response is a pipe-separated table. The header row contains an
 * 'identifier' cell, a 'coord1 (...)' cell, and optional 'dist(asec)',
 * 'typ', 'spec. type', 'Mag U'..'Mag I', '#bib', and '#not' cells; the
 * column indices are read from that row, so mirrors that reorder or
 * drop columns still parse. Data rows begin with a numeric object
 * number; a coordinate cell like '18 36 56.33635 +38 47 01.2802' is
 * converted to degrees, and '~' or an empty cell marks a missing
 * value.
 *
 * @param {string} text - Raw sim-coo response body.
 * @returns {{rows: Array, count: ?number}} Rows in response order
 *     (Simbad sorts by angular distance); each row is {raDeg, dec,
 *     name, u, b, v, r, i, spt, typ, distArcsec, bib, notn} with RA in
 *     [0, 360) degrees, Dec in degrees, name the identifier, u/b/v/r/i
 *     the U B V R I magnitudes, spt the spectral type, typ the Simbad
 *     object type, distArcsec the offset from the query center in
 *     arcsec, and bib/notn the bibliography and note counts; a field
 *     is null when its column is absent or the cell is '~'/empty.
 *     count is the 'Number of objects' total (null when absent).
 *     Empty rows and null count when no header row is found.
 */
function simbadCooParse(text) {
  var lines = String(text).split("\n");
  var mo = /Number of objects\s*:\s*(\d+)/.exec(String(text));
  var count = mo ? parseInt(mo[1], 10) : null;
  var hIdx = -1;
  for (var i = 0; i < lines.length; i++) {
    if (lines[i].indexOf("identifier") !== -1 && lines[i].indexOf("|") !== -1) {
      hIdx = i; break;
    }
  }
  if (hIdx < 0) return { rows: [], count: count };
  var cells = lines[hIdx].split("|");
  var iIdx = -1, cIdx = -1, dIdx = -1, tIdx = -1, sptIdx = -1;
  var uIdx = -1, bIdx = -1, rIdx = -1, imIdx = -1, vIdx = -1;
  var bibIdx = -1, notIdx = -1;
  for (var j = 0; j < cells.length; j++) {
    var c = cells[j].trim();
    if (c === "identifier") iIdx = j;
    else if (/^coord1/i.test(c)) cIdx = j;
    else if (/^dist\s*\(/i.test(c)) dIdx = j;
    else if (c === "typ") tIdx = j;
    else if (c === "spec. type") sptIdx = j;
    else if (c === "Mag U") uIdx = j;
    else if (c === "Mag B") bIdx = j;
    else if (c === "Mag R") rIdx = j;
    else if (c === "Mag I") imIdx = j;
    else if (c === "Mag V") vIdx = j;
    else if (c === "#bib") bibIdx = j;
    else if (c === "#not") notIdx = j;
  }
  if (iIdx < 0 || cIdx < 0) return { rows: [], count: count };
  var cellNum = function (parts, idx) {
    if (idx < 0 || parts.length <= idx) return null;
    var t = parts[idx].trim();
    if (t === "" || t === "~") return null;
    var n = parseFloat(t);
    return isFinite(n) ? n : null;
  };
  var cellStr = function (parts, idx) {
    if (idx < 0 || parts.length <= idx) return null;
    var t = parts[idx].trim();
    return (t === "" || t === "~") ? null : t;
  };
  var coordRe = /^(\d+)\s+(\d+)\s+([\d.]+)\s+([+-])(\d+)\s+(\d+)\s+([\d.]+)\s*$/;
  var rows = [];
  for (var k = hIdx + 1; k < lines.length; k++) {
    var line = lines[k];
    if (!line || line.charAt(0) === "#") continue;
    var parts = line.split("|");
    if (parts.length <= Math.max(iIdx, cIdx)) continue;
    if (!/^\s*\d+\s*$/.test(parts[0])) continue;
    var cm = coordRe.exec(parts[cIdx].trim());
    if (!cm) continue;
    var raDeg = (+cm[1]) * 15 + (+cm[2]) / 4 + (+cm[3]) / 240;
    var dec = (+cm[5]) + (+cm[6]) / 60 + (+cm[7]) / 3600;
    if (cm[4] === "-") dec = -dec;
    rows.push({ raDeg: wrap360(raDeg), dec: dec,
                name: parts[iIdx].trim(),
                u: cellNum(parts, uIdx), b: cellNum(parts, bIdx),
                v: cellNum(parts, vIdx), r: cellNum(parts, rIdx),
                i: cellNum(parts, imIdx),
                spt: cellStr(parts, sptIdx), typ: cellStr(parts, tIdx),
                distArcsec: cellNum(parts, dIdx),
                bib: cellNum(parts, bibIdx),
                notn: cellNum(parts, notIdx) });
  }
  return { rows: rows, count: count };
}

/**
 * Convert a V magnitude to a finding-chart star marker radius.
 *
 * @param {?number} v - V magnitude; null or non-finite for unknown.
 * @returns {number} Marker radius in px, brighter stars larger
 *     (5.8 - 0.36 v, clamped to [1.8, 7]); 1.8 for unknown.
 */
function findingStarSize(v) {
  if (v == null || !isFinite(v)) return 1.8;
  return Math.max(1.8, Math.min(7, 5.8 - 0.36 * v));
}

/**
 * Pad a finding-chart display radius to the Simbad query radius.
 *
 * The square canvas extends past the drawing circle to its corners,
 * so the coordinate query must reach the square's half-diagonal: the
 * display radius times sqrt(2) times the canvas half-side over the
 * circle's radius (half-side minus the 8 px drawing margin).
 *
 * @param {number} radiusArcmin - Display radius, arcmin.
 * @param {number} size - Canvas CSS side, px.
 * @returns {number} Query radius covering the full square, arcmin.
 */
function findingQueryRadius(radiusArcmin, size) {
  return radiusArcmin * Math.SQRT2 * size / 2 / (size / 2 - 8);
}


/**
 * Format a finding-chart search radius for status lines.
 *
 * @param {number} radiusArcmin - Search radius, arcmin.
 * @returns {string} The radius with a prime mark below 60 arcmin
 *     ("0.5" becomes "0.5\u2032") and a degree mark at 60 arcmin and
 *     above ("300" becomes "5\u00b0").
 */
function findingRadiusText(radiusArcmin) {
  if (radiusArcmin < 60) return String(radiusArcmin) + "\u2032";
  return String(radiusArcmin / 60) + "\u00b0";
}

/**
 * Map a finding-chart zoom slider position to a search radius.
 *
 * Logarithmic in radius so the slider keeps fine resolution at the
 * small end: position 0 is 0.5 arcmin and position 1000 is 7.5
 * arcmin, the sky image cutout's half field (FINDING_FOV_MAX_DEG,
 * 0.25 deg), the maximum zoom-out. The result is rounded to one
 * decimal below 10 arcmin and to a whole arcmin at and above it.
 *
 * @param {number} t - Slider position, 0-1000.
 * @returns {number} Search radius, arcmin (0.5-7.5).
 */
function findingRadiusFromZoom(t) {
  var r = 0.5 * Math.pow(15, t / 1000);
  return r < 10 ? Math.round(r * 10) / 10 : Math.round(r);
}

// The field of view of the inline CDS sky image at maximum
// zoom-out, in degrees, the HiPS2FITS fov parameter, the cutout's
// center-row width (the recorded FITS reply's WCS gives 0.250000397
// deg for fov 0.25, tests/fixtures/cds_hips2fits_m31_fits.fits). As
// the zoom slider moves, the cutout's field of view becomes twice
// the chart's radius, so the cutout's width always matches the
// chart's search circle.
var FINDING_FOV_MAX_DEG = 0.25;

/**
 * Pick the scale bar's length for the inline sky image.
 *
 * The bar spans one third of the cutout's width, so its length is the
 * field of view over three, rounded down to the largest round length
 * (1, 2, 5, 10 or 30 arcmin) that still fits; for the 15 arcmin
 * cutout at maximum zoom-out the bar is 5 arcmin, one third of the
 * image's width.
 *
 * @param {number} fovArcmin - The cutout's field of view across,
 *     arcmin.
 * @returns {number} Scale bar length in arcmin (1, 2, 5, 10 or 30).
 */
function findingScaleArcmin(fovArcmin) {
  var i, lengths = [1, 2, 5, 10, 30], pick = 1;
  for (i = 0; i < lengths.length; i++) {
    if (lengths[i] <= fovArcmin / 3.0) pick = lengths[i];
  }
  return pick;
}

/**
 * Build the CDS HiPS2FITS URL for a DSS2-color sky image cutout.
 *
 * The HiPS2FITS service generates a centered image cutout from a HiPS
 * survey (CDS service page at
 * https://alasky.cds.unistra.fr/hips-image-services/hips2fits, read
 * 2026-11-27): hips names the survey by keyword ("DSS2/color"
 * resolves to the CDS_P_DSS2_color HiPS; the ID string
 * "CDS_P_DSS2_color" is rejected), projection TAN with fov the
 * center-row field in degrees, width and height the pixel dimensions,
 * and format jpg the image reply (500 x 500 at fov 0.25: the recorded
 * FITS reply's WCS,
 * tests/fixtures/cds_hips2fits_m31_fits.fits, gives a 0.250000397 deg
 * center-row field, about 1.8 arcsec per pixel, the survey's native
 * resolution). The center is the J2000
 * position, the same frame the finding chart is drawn in.
 *
 * @param {number} raDeg - RA of the image center, degrees (0-360),
 *     J2000.
 * @param {number} decDeg - Dec of the image center, degrees, signed,
 *     J2000.
 * @param {number} fovDeg - Center-row field of view, degrees, the
 *     HiPS2FITS fov parameter; default FINDING_FOV_MAX_DEG, the
 *     field at maximum zoom-out.
 * @returns {string} URL of the JPEG cutout. The caller shows the
 *     reply inline in the finding pane with a scale bar
 *     (findingScaleArcmin) and says the image is unavailable when
 *     the load fails.
 */
function hips2fitsImageUrl(raDeg, decDeg, fovDeg) {
  var fov = (fovDeg == null) ? FINDING_FOV_MAX_DEG : fovDeg;
  return "https://alasky.cds.unistra.fr/hips-image-services/hips2fits?" +
         "hips=DSS2%2Fcolor" +
         "&width=500" +
         "&height=500" +
         "&projection=TAN" +
         "&fov=" + Number(fov.toFixed(6)) +
         "&ra=" + wrap360(raDeg).toFixed(5) +
         "&dec=" + decDeg.toFixed(5) +
         "&format=jpg";
}


/**
 * Blend a foreground hex color over a background hex color.
 *
 * @param {string} fgHex - Foreground color as '#rrggbb'.
 * @param {number} alpha - Foreground opacity, 0 (transparent) to 1 (opaque).
 * @param {string} bgHex - Background color as '#rrggbb'.
 * @returns {string} Resulting color as '#rrggbb'.
 */
function blendHex(fgHex, alpha, bgHex) {
  var i, c = "#", m, h;
  for (i = 0; i < 3; i++) {
    m = Math.round(parseInt(fgHex.slice(1 + 2 * i, 3 + 2 * i), 16) * alpha +
                   parseInt(bgHex.slice(1 + 2 * i, 3 + 2 * i), 16) * (1.0 - alpha));
    h = m.toString(16);
    c += (h.length < 2 ? "0" + h : h);
  }
  return c;
}

/*JS-CORE-END*/

// --------------------------------------------------------------- embedded data
var INITIAL =
__INITIAL__;
var OBSERVATORIES =
__OBSERVATORIES__;
var PRESET_RENAMES =
__PRESET_RENAMES__;
var PALETTE =
__PALETTE__;
var SHADE =
__SHADE__;
var THEMES =
__THEMES__;
/**
 * SIMBAD mirrors tried in order, as in the desktop app (see
 * airmass_gui.lookup for the same list).
 *
 * The page keeps one selected mirror (state.options.simbadMirror)
 * for its links and lookups: the Workspace panel's Simbad mirror
 * dropdown sets it, the dots beside it show which mirrors answered
 * the last online check, and simbadMirrorIndex picks the one in use.
 */
var SIMBAD_ENDPOINTS = [
  "https://simbad.cfa.harvard.edu/simbad/sim-id",
  "https://simbad.idia.ac.za/simbad/sim-id",
  "https://simbad.u-strasbg.fr/simbad/sim-id",
];
var THEME = null;
var STATE_KEY = "airmass-gui-site-state";
var FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif';

/**
 * Shortcut for document.getElementById.
 *
 * @param {string} id - Element id.
 * @returns {HTMLElement}
 */
function $(id) { return document.getElementById(id); }
/**
 * Set the status line.
 *
 * Messages issued by the Targets panel's controls are written to
 * that panel's own line by setTargetsStatus instead.
 *
 * @param {string} msg - Message; empty clears it.
 */
function setStatus(msg) { $("status").textContent = msg || ""; }
/**
 * Set the status line of the Targets panel.
 *
 * Feedback issued by the Targets panel's controls (the Simbad
 * name lookup, the Add button's parse error and success clear,
 * and each row's name link and record refresh) is written here
 * instead of the Workspace panel's status line, so a panel's
 * feedback stays in the panel that owns the control.
 *
 * @param {string} msg - Message; empty clears it.
 */
function setTargetsStatus(msg) { $("targets-status").textContent = msg || ""; }

/**
 * The message of a thrown value for status lines.
 *
 * @param {*} err - The value thrown by the failing call.
 * @returns {string} Its message, or its string form.
 */
function errText(err) {
  return err && err.message ? String(err.message) : String(err);
}

/**
 * Log a page error to the browser console when one exists.
 *
 * @param {string} label - The failing call's name.
 * @param {*} err - The value thrown by the failing call.
 * @returns {undefined} Nothing returned.
 *
 * Outputs: a console entry when the console exists.
 */
function consoleError(label, err) {
  if (typeof console !== "undefined" && console.error)
    console.error("airmass-gui: " + label, err);
}

/**
 * Short names of the network fetches currently in flight.
 */
var LOADING_NAMES = [];

/**
 * Start showing the header's loading badge for one fetch.
 *
 * The badge stays hidden until a fetch begins; the fetch's name is
 * added only once, so two in-flight fetches of the same kind share
 * one entry, and endLoad hides the badge as soon as the first of
 * them settles.
 *
 * @param {string} name - The fetch's short name, e.g. "weather".
 * @returns {undefined} Nothing returned.
 *
 * Outputs: the #loading badge's visibility and text.
 */
function beginLoad(name) {
  if (LOADING_NAMES.indexOf(name) === -1) LOADING_NAMES.push(name);
  updateLoadingBadge();
}

/**
 * Stop showing the header's loading badge for one fetch.
 *
 * The fetch's name is removed when present; the badge hides when no
 * names remain.
 *
 * @param {string} name - The fetch's short name, e.g. "weather".
 * @returns {undefined} Nothing returned.
 *
 * Outputs: the #loading badge's visibility and text.
 */
function endLoad(name) {
  var i = LOADING_NAMES.indexOf(name);
  if (i >= 0) LOADING_NAMES.splice(i, 1);
  updateLoadingBadge();
}

/**
 * Draw the header's loading badge from LOADING_NAMES.
 *
 * The badge shows while any network reply is in flight, naming the
 * fetches ("Loading weather, Simbad\u2026 please wait"); it hides
 * when none are.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: the #loading badge's visibility and text.
 */
function updateLoadingBadge() {
  var el = $("loading");
  el.hidden = LOADING_NAMES.length === 0;
  el.textContent = LOADING_NAMES.length
    ? "Loading " + LOADING_NAMES.join(", ") + "\u2026 please wait"
    : "Loading\u2026 please wait";
}

// ------------------------------------------------------------------- state
/**
 * Deep-copy a JSON-compatible value.
 *
 * @param {*} o - Value to copy.
 * @returns {*} Independent copy of the value.
 */
function deepCopy(o) { return JSON.parse(JSON.stringify(o)); }

/**
 * Clamp a panel's target selection to the workspace's targets.
 *
 * One of the sentinel values is always kept as is ("all" for the
 * observing-windows, annual-calendar, and finding-chart panels;
 * "separate" and "together" for the SED panel, when passed). A
 * numeric index is kept only when it is a whole number in 0 through
 * nobj - 1; anything else (missing, stale, or out of range after a
 * target was removed) falls back to the first target, "0".
 *
 * @param {*} v - Saved value of state.options.windowsTarget,
 *     state.options.calendarTarget, or state.options.sedTarget.
 * @param {number} nobj - Number of targets in state.objects (0 when
 *     the state has none).
 * @param {Array} [sentinels] - Non-numeric values kept as is;
 *     defaults to ["all"].
 * @returns {string} A sentinel from sentinels, a valid index as a
 *     string, or "0".
 */
function clampPanelTarget(v, nobj, sentinels) {
  sentinels = sentinels || ["all"];
  if (sentinels.indexOf(v) !== -1) return v;
  var i = parseInt(v, 10);
  if (isFinite(i) && i >= 0 && i < nobj) return String(i);
  return "0";
}

/**
 * The workspace indices of the visible (not hidden) targets.
 *
 * A target whose Targets row checkbox is off (obj.hidden true) drops
 * out of every panel; the panels' target dropdowns list only the
 * visible targets and fall back to the first of them, so a selection
 * pointing at a hidden target never renders.
 *
 * @returns {number[]} The indices into state.objects whose objects
 *     carry no hidden flag, in workspace order.
 */
function visibleTargetIdx() {
  var out = [];
  state.objects.forEach(function (obj, i) {
    if (obj.hidden !== true) out.push(i);
  });
  return out;
}

/**
 * Fill the display options with their defaults and apply the preset table.
 *
 * Keeps older saved states and imported files working. Every load path
 * (loadState, loadWorkspaceDoc, Reset) passes through here, so this is
 * where old preset names are renamed and the preset table is made
 * authoritative: when the observatory carries a preset name (after the
 * rename), its name, lat, lon, elevation_m, and timezone are taken from
 * OBSERVATORIES and the saved numbers are ignored. An observatory with
 * no preset name keeps its saved values.
 *
 * Target colors are sanitised too: a color that is not a six-digit hex
 * (a workspace can arrive in a #w= link or an imported file) is
 * replaced with the palette color for that row, so only a palette hex
 * ever reaches the chart or the legend. The notes are kept only as a
 * string; an absent or non-string notes field becomes the empty string,
 * so the Notes field starts blank for a fresh workspace.
 *
 * @param {Object} s - Workspace state; its options object is completed
 *     in place with defaults for every display option. The curve option
 *     is validated against the three modes and falls back to
 *     "airmass". The windowsTarget, calendarTarget, and sedTarget
 *     options are clamped to the target list (clampPanelTarget);
 *     sedTarget additionally keeps its "separate" and "together"
 *     All targets choices, the sedLines and sedModel options are
 *     kept only as booleans (true when absent or not a boolean), and
 *     sedUnits is validated against the three choices, falling
 *     back to "mag". The sky display option is kept only as a
 *     boolean, default off, and the skyTime option (the sky view's
 *     time, ms since the epoch) only as a finite number, an absent
 *     or non-numeric value becoming null; the skyShade option (the
 *     shading beyond the max-airmass circle), the skyCons option
 *     (the constellation figures), and the skySync option (the
 *     sky-time line on the airmass chart), the skyMeridian option
 *     (the dashed meridian line), the skyZenith option (the X at
 *     the zenith), the skySun option (the Sun symbol), the skyMoon
 *     option (the Moon glyph), and the skyDay option (the day-sky
 *     background) are kept only as booleans, on when absent or not
 *     false. The notes display option
 *     is kept only as a boolean, default on. The simbadMirror option
 *     (the Workspace panel's explicit Simbad mirror choice, an index
 *     into SIMBAD_ENDPOINTS) is kept only as a finite number in
 *     range, floored to an integer; anything else becomes null, the
 *     auto default that follows the best mirror that answers.
 * @returns {Object} The same state object.
 */
function normalizeState(s) {
  s.notes = (typeof s.notes === "string") ? s.notes : "";
  if (s && s.observatory) {
    var obs = s.observatory;
    if (PRESET_RENAMES[obs.preset]) obs.preset = PRESET_RENAMES[obs.preset];
    if (PRESET_RENAMES[obs.name]) obs.name = PRESET_RENAMES[obs.name];
    for (var i = 0; i < OBSERVATORIES.length; i++) {
      if (OBSERVATORIES[i].name === obs.preset) {
        obs.name = OBSERVATORIES[i].name;
        obs.lat = OBSERVATORIES[i].lat;
        obs.lon = OBSERVATORIES[i].lon;
        obs.elevation_m = OBSERVATORIES[i].elevation_m;
        obs.timezone = OBSERVATORIES[i].timezone;
        break;
      }
    }
  }
  if (Array.isArray(s.objects)) {
    for (var oi = 0; oi < s.objects.length; oi++) {
      var o = s.objects[oi];
      if (!/^#[0-9a-fA-F]{6}$/.test(o.color || ""))
        o.color = PALETTE[oi % PALETTE.length];
      if (o.kind !== "reference") delete o.kind;
      if (typeof o.calOf !== "string" || o.calOf === "") delete o.calOf;
      if (o.hidden !== true) delete o.hidden;
      var simNums = ["mag", "plx", "plxErr", "pmRa", "pmDec",
                       "pmRaErr", "pmDecErr", "rv"];
      for (var sf = 0; sf < simNums.length; sf++)
        if (!(typeof o[simNums[sf]] === "number"
              && isFinite(o[simNums[sf]]))) delete o[simNums[sf]];
    }
    var targetNames = {};
    for (var tn = 0; tn < s.objects.length; tn++) {
      var t = s.objects[tn];
      if (t.kind === "reference") continue;
      if (typeof t.name === "string" && t.name.trim())
        targetNames[t.name.trim()] = true;
    }
    for (var rc = 0; rc < s.objects.length; rc++) {
      var r = s.objects[rc];
      if (r.calOf && !targetNames[r.calOf]) delete r.calOf;
    }
  }
  var opts = {
    threshold: 1.7,
    chart: true,
    windows: true,
    bands: true,
    moon: false,
    civil: false,
    nautical: false,
    dusk: true,
    calendar: true,
    weather: false,
    wxReport: false,
    wxUnits: "metric",
    wxTimeframe: "daily",
    curve: "airmass",
    lstAxis: false,
  hoverText: true,
    extraInfo: false,
    finding: false,
    sed: false,
    sedLines: true,
    sedModel: true,
    sedUnits: "mag",
    sedInfo: true,
    sky: false,
    skyShade: true,
    skyCons: true,
    skySync: true,
    skyMeridian: true,
    skyZenith: true,
    skySun: true,
    skyMoon: true,
    skyDay: true,
    skyTime: null,
    skyStart: null,
    skyDays: null,
  skySpeed: 1,
    notes: true,
    windowsTarget: "0",
    calendarTarget: "0",
    sedTarget: "0",
    simbadMirror: null,
  };
  if (s.options) {
    for (var k in opts) { if (s.options[k] != null) opts[k] = s.options[k]; }
  }
  if (opts.curve !== "airmass" && opts.curve !== "altitude" && opts.curve !== "azimuth" && opts.curve !== "pa")
    opts.curve = "airmass";
  var nobj = Array.isArray(s.objects) ? s.objects.length : 0;
  opts.windowsTarget = clampPanelTarget(opts.windowsTarget, nobj);
  opts.calendarTarget = clampPanelTarget(opts.calendarTarget, nobj);
  opts.sedTarget = clampPanelTarget(opts.sedTarget, nobj,
                                    ["separate", "together"]);
  opts.sedLines = opts.sedLines === true;
  opts.sedModel = opts.sedModel === true;
  opts.sedInfo = opts.sedInfo !== false;
  opts.sky = opts.sky === true;
  opts.skyShade = opts.skyShade !== false;
  opts.skyCons = opts.skyCons !== false;
  opts.skySync = opts.skySync !== false;
  opts.skyMeridian = opts.skyMeridian !== false;
  opts.skyZenith = opts.skyZenith !== false;
  opts.skySun = opts.skySun !== false;
  opts.skyMoon = opts.skyMoon !== false;
  opts.skyDay = opts.skyDay !== false;
  if (typeof opts.skyTime !== "number" || !isFinite(opts.skyTime))
    opts.skyTime = null;
  var sks = (typeof opts.skyStart === "string")
    ? parseStamp(opts.skyStart) : null;
  var skd = (typeof opts.skyDays === "number" && isFinite(opts.skyDays)
             && opts.skyDays > 0) ? opts.skyDays : null;
  if (sks === null || skd === null) {
    opts.skyStart = null;
    opts.skyDays = null;
  } else {
    opts.skyStart = sks;
    opts.skyDays = skd;
  }
  if ([1, 2, 5, 10, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000, 100000].indexOf(opts.skySpeed) === -1)
    opts.skySpeed = 1;
  opts.notes = opts.notes === true;
  opts.chart = opts.chart === true;
  opts.lstAxis = opts.lstAxis === true;
  opts.hoverText = opts.hoverText !== false;
  if (opts.sedUnits !== "flux" && opts.sedUnits !== "fluxlam")
    opts.sedUnits = "mag";
  if (opts.wxUnits !== "imperial")
    opts.wxUnits = "metric";
  if (opts.wxTimeframe !== "hourly")
    opts.wxTimeframe = "daily";
  if (typeof opts.simbadMirror === "number" &&
      isFinite(opts.simbadMirror) && opts.simbadMirror >= 0 &&
      opts.simbadMirror < SIMBAD_ENDPOINTS.length)
    opts.simbadMirror = Math.floor(opts.simbadMirror);
  else
    opts.simbadMirror = null;
  s.options = opts;
  return s;
}

/**
 * Check that a value has the workspace shape.
 *
 * @param {*} s - Value to check.
 * @returns {boolean} True when s has observatory, objects, and time_range.
 */
function stateLooksValid(s) {
  return !!(s && s.observatory && Array.isArray(s.objects) && s.time_range);
}

/**
 * Rewrite an observatory preset renamed in a later version to its current name.
 *
 * Presets moved from "facility (mountain)" to "mountain (facility)" display
 * names; states saved under an old name are mapped forward so shared links
 * and saved workspaces keep working. Custom names that are not pre-rename
 * presets are left unchanged.
 *
 * @param {Object} s State to migrate in place.
 * @returns {Object} The same state, with observatory preset and name updated
 *     when they carry a pre-rename name.
 */
function migratePresetRename(s) {
  if (!s || !s.observatory) return s;
  var oldPreset = s.observatory.preset;
  var oldName = s.observatory.name;
  if (PRESET_RENAMES[oldPreset]) s.observatory.preset = PRESET_RENAMES[oldPreset];
  if (PRESET_RENAMES[oldName]) s.observatory.name = PRESET_RENAMES[oldName];
  return s;
}

/**
 * Start stamp that centers a range on tonight's local midnight, keeping its duration.
 *
 * Tonight is the local day of the current instant in the state's
 * observatory time zone; the midnight is the 00:00 that ends it. The
 * start is that midnight minus half the range's duration, rounded to
 * the minute, formatted as local wall time.
 *
 * @param {Object} s - State with observatory (timezone) and time_range (days).
 * @returns {string} Start as 'YYYY-MM-DD HH:MM' in the observatory's time zone.
 */
function todayStart(s) {
  var tz = resolveTz(s.observatory.timezone);
  var p = tzParts(tz, Date.now());
  var midnight = wallToUtc(tz, p.year, p.month, p.day, 0, 0, 0) + 86400000;
  var startMs = Math.round((midnight - s.time_range.days * 86400000 / 2) / 60000) * 60000;
  var sp = tzParts(tz, startMs);
  return sp.year + "-" + pad2(sp.month) + "-" + pad2(sp.day) + " " +
         pad2(sp.hour) + ":" + pad2(sp.minute);
}

/**
 * The local nights the Night-of dropdown offers.
 *
 * The nights run from the local day before the current local day
 * through fourteen days ahead. Each entry is the range start for that
 * night (its 00:00) with a one-day duration. The entry's label is the
 * local date with a relational tag (yesterday, tonight, tomorrow) for
 * the current and adjacent local days, then, for up to two targets
 * with a parseable position, the maximum altitude each reaches over
 * the night (sampled every half hour), and the Moon's illumination at
 * the night's closing local midnight.
 *
 * @returns {Array<{value: string, label: string, dayMs: number}>} One
 *     entry per night in date order, where value is the local day's
 *     'YYYY-MM-DD', label is the dropdown text, and dayMs is the
 *     night's start in UTC epoch ms.
 */
function nightOfOptions() {
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var obs = state.observatory;
  var tz = resolveTz(obs.timezone);
  var today0 = wallToUtc(tz, tzParts(tz, Date.now()).year,
                         tzParts(tz, Date.now()).month,
                         tzParts(tz, Date.now()).day, 0, 0, 0);
  var targets = [];
  state.objects.forEach(function (obj, oi) {
    if (obj.hidden === true) return;  // hidden targets are out of the panel
    try {
      parseRa(obj.ra);
      parseDec(obj.dec);
    } catch (e) { return; }
    targets.push({ name: obj.name || "Target " + (oi + 1), obj: obj });
  });
  var out = [];
  for (var k = -1; k <= 14; k++) {
    var p = tzParts(tz, today0 + k * 86400000);
    var dayStart = wallToUtc(tz, p.year, p.month, p.day, 0, 0, 0);
    var tag = k === -1 ? "yesterday" : k === 0 ? "tonight"
              : k === 1 ? "tomorrow" : String(p.year);
    var label = MONTHS[p.month - 1] + " " + p.day + " (" + tag + ")";
    var alts = [];
    targets.slice(0, 2).forEach(function (t) {
      var best = -90;
      for (var s = 0; s < 48; s++) {
        var ms = dayStart + s * 1800000;
        var jd = jdFromUtcMs(ms);
        var c = objCoords(t.obj, ms);
        var tt = precessIcrsToTete(c.raDeg, c.dec, jd);
        var a = altitude(tt.raDeg / 15, tt.dec, jd, obs.lat, obs.lon);
        if (a > best) best = a;
      }
      if (best > 0) alts.push(t.name + " " + Math.round(best) + "\u00b0");
    });
    if (alts.length) label += " \u00b7 " + alts.join(" \u00b7 ");
    var mp = moonPhaseInfo(jdFromUtcMs(dayStart + 86400000));
    label += " \u00b7 moon " + Math.round(mp.illum * 100) + "%";
    out.push({ value: p.year + "-" + pad2(p.month) + "-" + pad2(p.day),
               label: label, dayMs: dayStart });
  }
  return out;
}

/**
 * Refill the Night-of dropdown and mark the night the range currently shows.
 *
 * The entry for the local day of the range's start is selected when
 * that day is among the offered nights; otherwise the leading
 * "(custom range)" entry is selected, and choosing it changes nothing.
 *
 * Outputs: the #night-of options and selection.
 */
function refreshNightOf() {
  var sel = $("night-of");
  sel.innerHTML = "";
  var custom = document.createElement("option");
  custom.value = "";
  custom.textContent = "(custom range)";
  sel.appendChild(custom);
  var match = "";
  var startMs = startUtcMs();
  if (startMs != null) {
    var p = tzParts(resolveTz(state.observatory.timezone), startMs);
    match = p.year + "-" + pad2(p.month) + "-" + pad2(p.day);
  }
  var chosen = "";
  nightOfOptions().forEach(function (o) {
    var opt = document.createElement("option");
    opt.value = o.value;
    opt.textContent = o.label;
    sel.appendChild(opt);
    if (o.value === match) chosen = o.value;
  });
  sel.value = chosen;
}

/**
 * Load the initial state: URL fragment, then saved state, then the embedded workspace.
 *
 * The loaded state is passed through migratePresetRename before
 * normalization. When the state comes from the embedded workspace (a
 * first visit), its range is centered on tonight's local midnight,
 * keeping its duration; a state from the URL fragment or the browser's
 * storage keeps its own start.
 *
 * A stored range that is unusable would otherwise open the page
 * with every time control dead (the 1/2/3 duration buttons, the
 * shift buttons, centering, and the zoom controls all key off the
 * start stamp), so before normalization a nonpositive or missing
 * duration is set to one day, and when either the start or the
 * duration is unusable the range is re-centered on tonight's local
 * midnight (todayStart), keeping the (now positive) duration.
 *
 * @returns {Object} Normalized state.
 */
function loadState() {
  var s = null;
  try {
    var fromUrl = decodeShareFragment(window.location.hash);
    if (stateLooksValid(fromUrl)) s = fromUrl;
  } catch (e) { s = null; }
  if (s === null) {
    try {
      var raw = localStorage.getItem(STATE_KEY);
      if (raw) {
        var stored = JSON.parse(raw);
        if (stateLooksValid(stored)) s = stored;
      }
    } catch (e) { /* fall through to INITIAL */ }
  }
  if (s === null) {
    s = deepCopy(INITIAL);
    s.time_range.start = todayStart(s);
  }
  migratePresetRename(s);
  var badDays = !isFinite(s.time_range.days) || s.time_range.days <= 0;
  var badStart = !parseStamp(s.time_range.start);
  if (badDays) s.time_range.days = 1;
  if (badDays || badStart) s.time_range.start = todayStart(s);
  return normalizeState(s);
}

var state = loadState();

/**
 * Persist the state to browser storage and the URL fragment.
 */
function saveState() {
  try { localStorage.setItem(STATE_KEY, JSON.stringify(state)); } catch (e) { /* private mode */ }
  try {
    window.history.replaceState(null, "", encodeShareFragment(JSON.stringify(state)));
  } catch (e) { /* e.g. pages opened from file:// */ }
}

// ---------------------------------------------------------- time / timezone
var _fmtCache = {};
/**
 * Cached Intl.DateTimeFormat for 'YYYY-MM-DD HH:MM:SS' parts in a time zone.
 *
 * @param {string} tz - IANA time zone name.
 * @returns {Intl.DateTimeFormat}
 */
function tzFormatter(tz) {
  if (!_fmtCache) _fmtCache = {};
  if (!_fmtCache[tz]) {
    _fmtCache[tz] = new Intl.DateTimeFormat("en-CA", {
      timeZone: tz, hourCycle: "h23",
      year: "numeric", month: "2-digit", day: "2-digit",
      hour: "2-digit", minute: "2-digit", second: "2-digit",
    });
  }
  return _fmtCache[tz];
}
/**
 * Cached Intl.DateTimeFormat for short time-axis labels in a time zone.
 *
 * @param {string} tz - IANA time zone name.
 * @returns {Intl.DateTimeFormat}
 */
function fmtLabel(tz) {
  if (!_fmtCache["label:" + tz]) {
    _fmtCache["label:" + tz] = new Intl.DateTimeFormat("en-US", {
      timeZone: tz, hourCycle: "h23",
      month: "short", day: "2-digit", hour: "2-digit", minute: "2-digit",
    });
  }
  return _fmtCache["label:" + tz];
}
/**
 * The sky scale bar's date label for an instant in a time zone.
 *
 * The short month name of the instant's local month plus the
 * zero-padded day, as in 'Nov 26'.
 *
 * @param {string} tz - IANA time zone name.
 * @param {number} ms - Epoch ms.
 * @returns {string} The label, as in 'Nov 26'.
 */
function scaleDateLabel(tz, ms) {
  var m = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul",
           "Aug", "Sep", "Oct", "Nov", "Dec"];
  var p = tzParts(tz, ms);
  return m[p.month - 1] + " " + pad2(p.day);
}
/**
 * Local date parts of an instant in a time zone.
 *
 * @param {string} tz - IANA time zone name.
 * @param {number} ms - Epoch ms.
 * @returns {Object} year, month, day, hour, minute, second.
 */
function tzParts(tz, ms) {
  var out = {};
  var parts = tzFormatter(tz).formatToParts(new Date(ms));
  for (var i = 0; i < parts.length; i++) out[parts[i].type] = Number(parts[i].value);
  return out;
}
/**
 * Validate a time zone name, falling back to UTC.
 *
 * @param {string} tz - IANA time zone name, or empty.
 * @returns {string} A usable time zone name.
 */
function resolveTz(tz) {
  if (!tz) return "UTC";
  try { new Intl.DateTimeFormat("en-CA", { timeZone: tz }); return tz; }
  catch (e) { return "UTC"; }
}

/**
 * Convert a naive wall time in a time zone to UTC epoch ms.
 *
 * Iterates up to four times to fix the UTC offset (DST transitions).
 *
 * @param {string} tz - IANA time zone name.
 * @param {number} y - Year.
 * @param {number} mo - Month, 1-12.
 * @param {number} d - Day of month.
 * @param {number} h - Hour, 0-23.
 * @param {number} mi - Minute, 0-59.
 * @param {number} s - Second, 0-59.
 * @returns {number} Epoch ms.
 */
function wallToUtc(tz, y, mo, d, h, mi, s) {
  var want = Date.UTC(y, mo - 1, d, h, mi, s);
  var guess = want;
  for (var i = 0; i < 4; i++) {
    var p = tzParts(tz, guess);
    var got = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second);
    if (got === want) return guess;
    guess += want - got;
  }
  return guess;
}

/**
 * UTC epoch ms of the workspace start stamp (local wall time).
 *
 * @returns {?number} null when the start string is not 'YYYY-MM-DD HH:MM'.
 */
function startUtcMs() {
  var m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})/.exec(String(state.time_range.start || ""));
  if (!m) return null;
  return wallToUtc(resolveTz(state.observatory.timezone),
                   +m[1], +m[2], +m[3], +m[4], +m[5], 0);
}
/**
 * UTC epoch ms of start + duration.
 *
 * @returns {?number} null when startUtcMs is null.
 */
function endUtcMs() {
  var s = startUtcMs();
  return s == null ? null : s + state.time_range.days * 86400000;
}
/**
 * Zero-pad an integer to two digits.
 *
 * @param {number} n - Integer.
 * @returns {string}
 */
function pad2(n) { return (n < 10 ? "0" : "") + n; }
/**
 * Format an instant as 'YYYY-MM-DD HH:MM' in the observatory's time zone.
 *
 * @param {number} ms - Epoch ms.
 * @returns {string}
 */
function localStamp(ms) {
  var p = tzParts(resolveTz(state.observatory.timezone), ms);
  return p.year + "-" + pad2(p.month) + "-" + pad2(p.day) +
         " " + pad2(p.hour) + ":" + pad2(p.minute);
}
/**
 * First local midnight at or after an instant.
 *
 * @param {string} tz - IANA time zone name.
 * @param {number} afterMs - Epoch ms.
 * @returns {number} Epoch ms of the next local midnight.
 */
function nextLocalMidnight(tz, afterMs) {
  var ms = afterMs;
  for (var i = 0; i < 5; i++) {
    var p = tzParts(tz, ms);
    var mid = wallToUtc(tz, p.year, p.month, p.day, 0, 0, 0);
    if (mid >= afterMs) return mid;
    ms = mid + 86400000;
  }
  return afterMs;
}

/**
 * Parse a local wall-clock stamp, normalizing to 'YYYY-MM-DD HH:MM'.
 *
 * Accepts 'YYYY-MM-DD HH:MM' (a space or 'T' separator) and a bare
 * 'YYYY-MM-DD', which completes to local midnight. Out-of-range
 * parts (a month outside 1-12, a day beyond the month's length, an
 * hour above 23, or a minute above 59) and anything else return
 * null, so the caller can keep the last usable value.
 *
 * @param {string} text - The stamp text to parse.
 * @returns {?string} The stamp as 'YYYY-MM-DD HH:MM', or null when
 *     the text does not parse.
 */
function parseStamp(text) {
  var m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})$/.exec(String(text));
  var y, mo, d, h = 0, mi = 0, dm;
  if (m) {
    y = +m[1]; mo = +m[2]; d = +m[3]; h = +m[4]; mi = +m[5];
  } else {
    dm = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(text));
    if (!dm) return null;
    y = +dm[1]; mo = +dm[2]; d = +dm[3];
  }
  if (mo < 1 || mo > 12 || d < 1 || d > monthLen(y, mo) ||
      h > 23 || mi > 59)
    return null;
  return y + "-" + pad2(mo) + "-" + pad2(d) + " " +
         pad2(h) + ":" + pad2(mi);
}
/**
 * Time-axis tick instants for a view.
 *
 * Chooses a step (1/12 h up to 96 h) keeping the tick count at 12 or
 * fewer, anchored to local midnight.
 *
 * @param {number} startMs - View start, epoch ms.
 * @param {number} endMs - View end, epoch ms.
 * @param {string} tz - IANA time zone name.
 * @returns {number[]} Tick instants in epoch ms.
 */
function timeTicks(startMs, endMs, tz) {
  var hours = (endMs - startMs) / 3600000;
  var candidates = [1 / 12, 1 / 6, 1 / 4, 0.25, 0.5, 1, 2, 3, 4, 6, 12, 24, 48, 72, 96];
  var stepH = 96;
  for (var i = 0; i < candidates.length; i++) {
    if (hours / candidates[i] <= 12) { stepH = candidates[i]; break; }
  }
  var stepMs = Math.round(stepH * 3600000);
  var base = nextLocalMidnight(tz, startMs - stepMs);
  if (stepH < 24) base -= stepMs; // anchor the grid to local midnight
  var first = base + Math.ceil((startMs - base) / stepMs) * stepMs;
  var ticks = [];
  for (var t = first; t <= endMs; t += stepMs) ticks.push(t);
  return ticks;
}

// ------------------------------------------------------------------ controls
/**
 * Push the state into every control on the page, then render the data panels.
 *
 * The control fields take their values straight from the state. The
 * target list, the finding chart and SED panels, and the Simbad
 * mirror row render from the stored state; each renders in its own
 * try/catch, because init
 * calls this before draw, so a throw here would skip the draw and the
 * saved workspace would show a blank chart. A failure instead reports
 * itself in the failing panel's own status line and in the browser
 * console.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: the values of the page's controls; the targets box, the
 *     finding chart panel, the SED panel, and the Simbad mirror row;
 *     a panel status line when one of those renders fails.
 */
function syncAllControls() {
  var obs = state.observatory;
  $("obs-title").textContent = obs.name || "Custom observatory";
  var isPreset = false;
  for (var i = 0; i < OBSERVATORIES.length; i++) {
    if (OBSERVATORIES[i].name === obs.preset) isPreset = true;
  }
  $("preset").value = isPreset ? obs.preset : "Custom";
  $("lat").value = obs.lat;
  $("lon").value = obs.lon;
  $("elev").value = obs.elevation_m;
  buildTzSelect();
  $("start").value = String(state.time_range.start || "").replace("T", " ");
  var end = endUtcMs();
  $("end").value = end == null ? "" : localStamp(end);
  refreshNightOf();
  $("chart-chk").checked = !!state.options.chart;
  $("windows-chk").checked = !!state.options.windows;
  $("bands-chk").checked = !!state.options.bands;
  $("threshold").value = state.options.threshold;
  $("curve-sel").value = state.options.curve;
  $("lst-axis-chk").checked = !!state.options.lstAxis;
  $("moon-chk").checked = !!state.options.moon;
  $("civil-chk").checked = !!state.options.civil;
  $("nautical-chk").checked = !!state.options.nautical;
  $("dusk-chk").checked = !!state.options.dusk;
  $("weather-chk").checked = !!state.options.weather;
  $("hover-chk").checked = state.options.hoverText;
  $("wxreport-chk").checked = !!state.options.wxReport;
  $("wx-units").value = state.options.wxUnits;
  $("wx-timeframe").value = state.options.wxTimeframe;
  $("calendar-chk").checked = !!state.options.calendar;
  $("extra-chk").checked = !!state.options.extraInfo;
  chartBox.style.display = state.options.chart ? "" : "none";
  $("summary-panel").style.display = state.options.windows ? "" : "none";
  $("wxreport-panel").style.display = state.options.wxReport ? "" : "none";
  $("finding-chk").checked = !!state.options.finding;
  $("finding-panel").style.display = state.options.finding ? "" : "none";
  $("sed-chk").checked = !!state.options.sed;
  $("sed-lines-chk").checked = !!state.options.sedLines;
  $("sed-model-chk").checked = !!state.options.sedModel;
  $("sed-info-chk").checked = state.options.sedInfo;
  $("sed-units").value = state.options.sedUnits;
  $("sed-panel").style.display = state.options.sed ? "" : "none";
  $("sky-chk").checked = !!state.options.sky;
  $("sky-shade-chk").checked = !!state.options.skyShade;
  $("sky-cons-chk").checked = !!state.options.skyCons;
  $("sky-sync-chk").checked = !!state.options.skySync;
  $("sky-meridian-chk").checked = !!state.options.skyMeridian;
  $("sky-zenith-chk").checked = !!state.options.skyZenith;
  $("sky-sun-chk").checked = !!state.options.skySun;
  $("sky-moon-chk").checked = !!state.options.skyMoon;
  $("sky-day-chk").checked = !!state.options.skyDay;
  $("sky-speed").value = String(state.options.skySpeed);
  $("sky-panel").style.display = state.options.sky ? "" : "none";
  var sr = skyRange();
  $("sky-start").value = sr == null ? "" : localStamp(sr[0]);
  $("sky-end").value = sr == null ? "" : localStamp(sr[1]);
  $("notes-chk").checked = !!state.options.notes;
  $("notes-panel").style.display = state.options.notes ? "" : "none";
  $("notes").value = state.notes;
  $("notes-print").textContent = state.notes;
  try {
    renderTargets();
  } catch (err) {
    $("targets").textContent = "Targets list failed: " + errText(err);
    consoleError("renderTargets", err);
  }
  if (state.options.finding) {
    try {
      updateFindingChart();
    } catch (err) {
      var fstatus = $("finding-status");
      if (fstatus) fstatus.textContent =
        "Finding chart failed: " + errText(err);
      consoleError("updateFindingChart", err);
    }
  }
  if (state.options.sed) {
    try {
      updateSedPanel();
    } catch (err) {
      var sstatus = $("sed-status");
      if (sstatus) sstatus.textContent = "SED panel failed: " + errText(err);
      consoleError("updateSedPanel", err);
    }
  }
  if (state.options.sky) {
    try {
      drawSky();
    } catch (err) {
      var ystatus = $("sky-status");
      if (ystatus) ystatus.textContent =
        "Sky view failed: " + errText(err);
      consoleError("drawSky", err);
    }
  }
  try {
    renderSimbadMirror();
  } catch (err) {
    setStatus("Simbad mirror row failed: " + errText(err));
    consoleError("renderSimbadMirror", err);
  }
}

/**
 * Fill the preset combobox with the observatory list plus Custom.
 *
 * Presets sharing a site (names of the form "site (facility)") are grouped
 * in an optgroup labelled by the site, each option showing only the
 * facility; every other preset is a plain option. Option values always
 * carry the full preset name.
 */
function buildPresetSelect() {
  var sel = $("preset");
  sel.innerHTML = "";
  var sites = {};
  var order = [];
  OBSERVATORIES.forEach(function (p) {
    var sep = p.name.indexOf(" (");
    var site = sep === -1 ? p.name : p.name.slice(0, sep);
    var facility = sep === -1 ? "" : p.name.slice(sep + 2, -1);
    if (!sites[site]) { sites[site] = []; order.push(site); }
    sites[site].push({name: p.name, facility: facility});
  });
  order.sort();
  order.forEach(function (site) {
    var items = sites[site].sort(function (a, b) { return a.facility < b.facility ? -1 : 1; });
    if (items.length === 1) {
      var opt = document.createElement("option");
      opt.value = items[0].name;
      opt.textContent = items[0].name;
      sel.appendChild(opt);
      return;
    }
    var group = document.createElement("optgroup");
    group.label = site;
    items.forEach(function (item) {
      var opt = document.createElement("option");
      opt.value = item.name;
      opt.textContent = item.facility;
      group.appendChild(opt);
    });
    sel.appendChild(group);
  });
  var custom = document.createElement("option");
  custom.value = "Custom";
  custom.textContent = "Custom";
  sel.appendChild(custom);
}

// IANA zones offered by the time-zone dropdown, west to east.
var TZ_CHOICES = [
  "UTC",
  "Pacific/Honolulu", "America/Anchorage", "America/Los_Angeles",
  "America/Phoenix", "America/Denver", "America/Chicago",
  "America/Mexico_City", "America/Bogota", "America/New_York",
  "America/Halifax", "America/St_Johns", "America/Sao_Paulo",
  "America/Argentina/Buenos_Aires",
  "Atlantic/Azores", "Europe/London", "Europe/Madrid", "Europe/Paris",
  "Europe/Berlin", "Europe/Kiev", "Africa/Cairo", "Africa/Johannesburg",
  "Asia/Dubai", "Asia/Karachi", "Asia/Kolkata", "Asia/Singapore",
  "Asia/Shanghai", "Asia/Tokyo",
  "Australia/Perth", "Australia/Sydney", "Pacific/Auckland"
];

/**
 * Fill the time-zone dropdown with the offered zones plus the current one.
 *
 * Rebuilds the option list from scratch (TZ_CHOICES in order) and
 * selects the observatory's current time zone. A non-empty current zone
 * that is not in TZ_CHOICES is appended at the end so an imported or
 * legacy workspace never loses its zone.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: the tz select's option list and selection.
 */
function buildTzSelect() {
  var sel = $("tz");
  sel.innerHTML = "";
  var cur = state.observatory.timezone || "";
  var names = TZ_CHOICES.slice();
  if (cur && names.indexOf(cur) < 0) names.push(cur);
  names.forEach(function (n) {
    var opt = document.createElement("option");
    opt.value = n;
    opt.textContent = n;
    sel.appendChild(opt);
  });
  sel.value = cur || "UTC";
}

/**
 * Write the observatory form fields into the state, dropping the preset key when a field drifts from the preset.
 */
function commitObsFields() {
  var obs = state.observatory;
  var lat = parseFloat($("lat").value);
  var lon = parseFloat($("lon").value);
  var elev = parseFloat($("elev").value);
  var tz = $("tz").value.trim();
  if (isFinite(lat)) obs.lat = lat;
  if (isFinite(lon)) obs.lon = lon;
  if (isFinite(elev)) obs.elevation_m = elev;
  if (tz) obs.timezone = tz;
  if (obs.preset) {
    var p = null;
    for (var i = 0; i < OBSERVATORIES.length; i++) {
      if (OBSERVATORIES[i].name === obs.preset) p = OBSERVATORIES[i];
    }
    var changed = p === null ||
      Math.abs(obs.lat - p.lat) > 1e-4 ||
      Math.abs(obs.lon - p.lon) > 1e-4 ||
      Math.abs(obs.elevation_m - p.elevation_m) > 0.5 ||
      obs.timezone !== p.timezone;
    if (changed) {
      obs.preset = null;
      $("preset").value = "Custom";
    }
  }
  obs.name = obs.preset || "Custom observatory";
}

/**
 * Observe an observatory field edit: commit, save, redraw.
 */
function onObsField() {
  commitObsFields();
  saveState();
  scheduleRedraw();
}

/**
 * Next unused palette color for a new target.
 *
 * @returns {string} Hex color.
 */
function nextColor() {
  var used = state.objects.map(function (o) { return o.color; });
  for (var i = 0; i < PALETTE.length; i++) {
    if (used.indexOf(PALETTE[i]) < 0) return PALETTE[i];
  }
  return PALETTE[state.objects.length % PALETTE.length];
}

/**
 * Render the Target details window for the Extra info option.
 *
 * Lists one targetDetailTable per target that carries Simbad record
 * fields (under a heading whose target name links to the object's
 * CDS Simbad page, targetNameLink), and a dim placeholder line per
 * target without them (the name linked the same way where named);
 * the whole window is hidden when the option is off. Each table also carries the SED model-spectrum rows
 * (sedModelDetailRows) where the target carries a usable fit; while
 * the model-spectrum grid is not yet loaded, those rows are absent
 * and the window re-renders once the grid arrives (sedModelGrid).
 *
 * @returns {void} Sets #target-details' content and visibility from
 *     state.options.extraInfo and state.objects.
 */
function renderTargetDetails() {
  var box = $("target-details");
  box.style.display = state.options.extraInfo ? "" : "none";
  if (!state.options.extraInfo) return;
  var html = "";
  state.objects.forEach(function (obj) {
    if (obj.hidden === true) return;
    var name = (obj.name || "Target") +
      (obj.kind === "reference" ? " (ref)" : "");
    if (hasSimbadRecord(obj)) {
      html += "<h3>" + targetNameLink(name, obj.name) + "</h3>"
          + targetDetailTable(obj, sedModelDetailRows(obj));
    } else {
      html += "<div class=\"dim\">" + targetNameLink(name, obj.name)
          + ": no Simbad record ("
          + (obj.name ? "press Simbad"
                      : "enter a name and press Simbad") + ")</div>";
    }
  });
  if (!html && state.objects.length)
    html = '<div class="dim">No targets to list \u2014 untick the box in their Targets row.</div>';
  box.innerHTML = html;
  if (!SED_MODEL_GRID &&
      state.objects.some(function (o) { return hasSimbadRecord(o); }))
    sedModelGrid().then(function () {
      if (state.options.extraInfo) renderTargetDetails();
    }, function () {});
}

/**
 * Build one Targets-panel edit row for a workspace object.
 *
 * Grid cells, in order: the show/hide checkbox (every panel: while
 * hidden, the target drops out of the airmass chart (its curve,
 * usable-window band, transit tick, legend entry, and hover line), the
 * sky view, the observing windows, the annual calendar, the SED, the
 * finding chart, the Target details, and the panels' target dropdowns
 * (which list only the visible targets and fall back to the first
 * visible one); off sets obj.hidden true, on deletes it), the
 * color picker, name link (a CDS Simbad link, simbadNameUrl, new tab;
 * an unnamed object shows a dim role label and reports instead;
 * double-click renames in place, startNameEdit), RA, Dec, V magnitude,
 * the Cal button on targets (references carry an empty spacer), the
 * "for <name>" association chip, the ephemeris info cross, the role
 * toggle (ref/target), the Simbad record refresh, and Remove. Every
 * edit writes straight to the object and then afterTargetChange; panel
 * feedback goes to the status line (setTargetsStatus).
 *
 * @param {Object} obj - The object in state.objects.
 * @param {number} i - Its index in state.objects (Remove splices it).
 * @returns {Element} The row element, handlers wired.
 */
function buildTargetRow(obj, i) {
  var row = document.createElement("div");
  row.className = "target-row";
  var isRef = obj.kind === "reference";
  row.innerHTML =
      '<input type="checkbox" class="showchk" title="Show or hide this target in every panel (airmass chart, sky view, observing windows, annual calendar, SED, finding chart, Target details, and the panel target dropdowns)">' +
      '<input type="color" title="Color">' +
      '<a class="nm" target="_blank" rel="noopener" title="Open in CDS Simbad (new tab); double-click to rename"></a>' +
      '<input placeholder="RA (h m s / h:m:s / deg)" title="RA">' +
      '<input placeholder="Dec (d m s / d:m:s / deg)" title="Dec">' +
      '<input placeholder="V mag" title="V magnitude" inputmode="decimal">' +
      (isRef ? '<span></span>'
             : '<button class="calbtn" title="Pick calibrators / reference stars near this target (Simbad coordinate search)" type="button">Cal</button>') +
      '<span class="for-chip"></span>' +
      '<span class="info" title="Ephemeris status; click the cross to clear the Simbad record and ephemeris"></span>' +
      '<button class="role" title="' +
          (isRef ? "Move back to the targets"
                 : "Move to the references & calibrators") +
          '" type="button">' + (isRef ? "target" : "ref") + "</button>" +
      '<button class="sb" title="Refresh this target\'s Simbad record (parallax, distance, proper motion, identifiers)" type="button">&#8635;</button>' +
      '<button class="rm" title="Remove" type="button">&#215;</button>';
    var kids = row.children;
    kids[1].value = /^#[0-9a-fA-F]{6}$/.test(obj.color || "") ? obj.color : PALETTE[i % PALETTE.length];
    kids[0].checked = obj.hidden !== true;
    var nm = obj.name ? String(obj.name).trim() : "";
    kids[2].textContent = nm || (isRef ? "Reference" : "Target");
    if (!nm) kids[2].className = "nm dim";
    if (nm) kids[2].href = simbadNameUrl(nm);
    var nameOpenTimer = null;
    kids[2].addEventListener("click", function () {
      if (!nm) {
        setTargetsStatus("Give this target a name to link it to CDS Simbad");
        return;
      }
      // Delay the open so a double-click can rename instead.
      if (nameOpenTimer != null) clearTimeout(nameOpenTimer);
      nameOpenTimer = setTimeout(function () {
        nameOpenTimer = null;
        window.open(simbadNameUrl(nm), "_blank", "noopener");
      }, 300);
    });
    kids[2].addEventListener("dblclick", function () {
      if (nameOpenTimer != null) {
        clearTimeout(nameOpenTimer);
        nameOpenTimer = null;
      }
      startNameEdit(obj, kids[2]);
    });
    kids[3].value = obj.ra || "";
    kids[4].value = obj.dec || "";
    kids[5].value = obj.mag != null && isFinite(obj.mag) ? obj.mag : "";
    kids[7].textContent = obj.calOf ? "for " + obj.calOf : "";
    if (obj.calOf)
      kids[7].title = "This reference calibrates the target \u201c" + obj.calOf + "\u201d";
    kids[8].textContent = targetInfoText(obj);
    kids[0].addEventListener("change", function () {
      if (this.checked) delete obj.hidden; else obj.hidden = true;
      renderTargets();
      afterTargetChange();
    });
    kids[1].addEventListener("input", function () { obj.color = this.value; afterTargetChange(); });
    kids[3].addEventListener("input", function () {
      obj.ra = this.value; delete obj.ephemeris;
      if (calPick && calPick.name === nm) {
        delete calQueryCache[nm]; calPick = null; renderTargets();
      }
      afterTargetChange();
    });
    kids[4].addEventListener("input", function () {
      obj.dec = this.value; delete obj.ephemeris;
      if (calPick && calPick.name === nm) {
        delete calQueryCache[nm]; calPick = null; renderTargets();
      }
      afterTargetChange();
    });
    if (!isRef)
      kids[6].addEventListener("click", function () { toggleCalPick(obj); });
    kids[5].addEventListener("input", function () {
      var v = parseFloat(this.value);
      if (isFinite(v)) obj.mag = v; else delete obj.mag;
      afterTargetChange();
    });
    kids[8].addEventListener("click", function () {
      delete obj.mag; delete obj.spec; delete obj.plx; delete obj.ephemeris;
      delete obj.plxErr; delete obj.pmRa; delete obj.pmDec;
      delete obj.pmRaErr; delete obj.pmDecErr; delete obj.rv;
      delete obj.fluxes; delete obj.idents; delete obj.idTotal;
      renderTargets();
      afterTargetChange();
    });
    kids[9].addEventListener("click", function () {
      if (isRef) { delete obj.kind; delete obj.calOf; }
      else obj.kind = "reference";
      renderTargets();
      afterTargetChange();
    });
    kids[10].addEventListener("click", function () {
      var nm2 = obj.name ? String(obj.name).trim() : "";
      if (!nm2) {
        setTargetsStatus("Give this target a name to refresh its Simbad record");
        return;
      }
      setTargetsStatus("Refreshing \u201c" + nm2 + "\u201d from Simbad\u2026");
      simbadLookup(nm2)
        .then(function (record) {
          if (record.mag != null && isFinite(record.mag)) obj.mag = record.mag;
          else delete obj.mag;
          if (record.spec) obj.spec = record.spec; else delete obj.spec;
          if (record.plx != null && isFinite(record.plx)) {
            obj.plx = record.plx;
            if (record.plxErr != null && isFinite(record.plxErr)) obj.plxErr = record.plxErr;
            else delete obj.plxErr;
          } else { delete obj.plx; delete obj.plxErr; }
          if (record.pmRa != null && isFinite(record.pmRa)
              && record.pmDec != null && isFinite(record.pmDec)) {
            obj.pmRa = record.pmRa;
            obj.pmDec = record.pmDec;
            if (record.pmRaErr != null && isFinite(record.pmRaErr)) obj.pmRaErr = record.pmRaErr;
            else delete obj.pmRaErr;
            if (record.pmDecErr != null && isFinite(record.pmDecErr)) obj.pmDecErr = record.pmDecErr;
            else delete obj.pmDecErr;
          } else {
            delete obj.pmRa; delete obj.pmDec;
            delete obj.pmRaErr; delete obj.pmDecErr;
          }
          if (record.rv != null && isFinite(record.rv)) obj.rv = record.rv; else delete obj.rv;
          if (record.fluxes && Object.keys(record.fluxes).length > 0)
            obj.fluxes = record.fluxes; else delete obj.fluxes;
          if (record.idents && record.idents.length > 0) {
            obj.idents = record.idents.slice(0, 12);
            obj.idTotal = record.idTotal != null ? record.idTotal
                                                 : record.idents.length;
          } else { delete obj.idents; delete obj.idTotal; }
          renderTargets();
          afterTargetChange();
          setTargetsStatus("Updated \u201c" + record.name + "\u201d from Simbad");
        })
        .catch(function (error) {
          setTargetsStatus(error.message);
        });
    });
    kids[11].addEventListener("click", function () {
      var dn = obj.name ? String(obj.name).trim() : "";
      state.objects.forEach(function (o) {
        if (o !== obj && o.calOf === dn) delete o.calOf;
      });
      if (calPick && calPick.name === dn) calPick = null;
      state.objects.splice(i, 1);
      renderTargets();
      afterTargetChange();
    });
    return row;
}

/**
 * Rebuild the Targets panel: one edit row per object (buildTargetRow),
 * grouped into a Targets section and, only when a reference exists, a
 * References & calibrators section below it; an empty target section
 * gets a dim hint. Under the open target's row (calPick) the
 * calibrator picker panel is inserted (insertCalPick).
 *
 * @returns {void} Rebuilds #targets, then refreshes the windows,
 *     calendar, and finding target dropdowns, the SED target dropdown,
 *     and the Target details window.
 */
function renderTargets() {
  var box = $("targets");
  box.className = state.options.extraInfo ? "extra" : "";
  box.innerHTML = "";
  var hasRefs = false;
  state.objects.forEach(function (obj) {
    if (obj.kind === "reference") hasRefs = true;
  });
  var groups = [{ kind: "target", title: "Targets" }];
  if (hasRefs)
    groups.push({ kind: "reference", title: "References & calibrators" });
  groups.forEach(function (g) {
    var head = document.createElement("h3");
    head.className = "tsec";
    head.textContent = g.title;
    box.appendChild(head);
    var any = false;
    state.objects.forEach(function (obj, i) {
      if ((obj.kind === "reference") !== (g.kind === "reference")) return;
      any = true;
      var row = buildTargetRow(obj, i);
      box.appendChild(row);
      if (g.kind === "target" && calPick &&
          calPick.name === (obj.name || "").trim())
        insertCalPick(obj, row);
    });
    if (g.kind === "target" && !any) {
      var dim = document.createElement("div");
      dim.className = "dimline";
      dim.textContent = "No targets yet \u2014 add one below.";
      box.appendChild(dim);
    }
  });
  refreshFindingTargets();
  refreshTargetSelect($("windows-target"), state.options.windowsTarget);
  state.options.windowsTarget = $("windows-target").value;
  refreshTargetSelect($("calendar-target"), state.options.calendarTarget);
  state.options.calendarTarget = $("calendar-target").value;
  refreshSedTargets();
  state.options.sedTarget = $("sed-target").value;
  renderTargetDetails();
}

/**
 * Rename a target in place from its name link.
 *
 * Swaps the anchor for a text input carrying the current name; Enter
 * or blur commits (trimmed; an empty name unnames the target) and
 * Esc cancels, keeping the old name; either way the row re-renders.
 *
 * @param {Object} obj - The target in state.objects.
 * @param {Element} cell - The name anchor in its row.
 * @returns {void}
 */
function startNameEdit(obj, cell) {
  var oldNm = obj.name ? String(obj.name).trim() : "";
  var input = document.createElement("input");
  input.placeholder = "Name";
  input.title = "Name (Enter saves, Esc cancels)";
  input.value = oldNm;
  input.focus();
  input.select();
  var done = false;
  var finish = function (commit) {
    if (done) return;
    done = true;
    if (commit) {
      var nm = String(input.value).trim();
      if (nm) obj.name = nm; else delete obj.name;
      if (nm !== oldNm) {
        state.objects.forEach(function (o) {
          if (o.calOf === oldNm) {
            if (nm) o.calOf = nm; else delete o.calOf;
          }
        });
        if (calPick && calPick.name === oldNm) {
          if (nm) calPick.name = nm; else calPick = null;
        }
      }
    }
    renderTargets();
    afterTargetChange();
  };
  input.addEventListener("keydown", function (e) {
    if (e.key === "Enter") finish(true);
    else if (e.key === "Escape") finish(false);
  });
  input.addEventListener("blur", function () { finish(true); });
  cell.parentElement.insertBefore(input, cell);
  cell.remove();
}

/**
 * Save and redraw after a target row edit.
 */
function afterTargetChange() {
  saveState();
  scheduleRedraw();
  scheduleFinding();
  scheduleSed();
}

// ------------------------------------------------------- calibrator picker
// The per-target Cal button (buildTargetRow) opens a picker panel
// under the target's row (insertCalPick): one Simbad coordinate query
// at a fixed 20 arcmin (simbadCooLookup, mirror failover included),
// cached per target name keyed by "ra|dec" (calQueryCache), filtered
// client-side by a 2-20 arcmin radius slider, ranked by calPickScore
// (separation, V-magnitude match to the target, spectral-class match),
// up to CALPICK_ROWS rows; Add appends the star as a reference object
// (addCalPickCandidate) carrying calOf, the target's name. calPick,
// {name, radius}, names the open picker (null when closed); the panel
// re-render re-inserts it under its row.

var CALPICK_QUERY_ARCMIN = 20;
var CALPICK_MIN_ARCMIN = 2;
var CALPICK_MAX_ARCMIN = 20;
var CALPICK_ROWS = 12;
var calPick = null;
var calQueryCache = {};

/**
 * Whether a sim-coo row looks like a usable calibrator star.
 *
 * @param {Object} row - simbadCooParse row.
 * @returns {boolean} False for non-stellar types (nebulae, galaxies,
 *     clusters, AGN/QSO, pulsars, supernovae, background sources);
 *     true otherwise (an unknown type passes).
 */
function calPickStellar(row) {
  var t = row.typ || "";
  return !/nebul|galax|cluster|AGN|QSO|pulsar|\bSNR\b|\bSN\s?\d|background/i.test(t);
}

/**
 * Spectral class position for scoring (O, B, A, F, G, K, M).
 *
 * @param {?string} spt - Simbad "spec. type" string.
 * @returns {number} Index 0-6, or -1 when the class is unknown.
 */
function calPickClass(spt) {
  if (!spt) return -1;
  var c = String(spt).trim().charAt(0).toUpperCase();
  return "OBAFGKM".indexOf(c);
}

/**
 * Score a calibrator candidate for the picker's ranking.
 *
 * @param {Object} row - sim-coo row (v, spt).
 * @param {number} sepArcmin - Separation from the target, arcmin.
 * @param {Object} target - The workspace target (mag, spec).
 * @returns {number} Score in [0, 1]: 0.45 the closeness (1 at or under
 *     10 arcmin, 0 beyond 20), 0.4 the V match times the unknown-V
 *     factor (1 within 2 mag, 0 beyond 7; 0.5 when either V is missing,
 *     times 0.6 when the row's V is missing), 0.15 the spectral-class
 *     term (1 same, 0.8 adjacent, 0.5 otherwise or unknown).
 */
function calPickScore(row, sepArcmin, target) {
  var s;
  if (sepArcmin <= 2) s = sepArcmin / 2;
  else if (sepArcmin <= 10) s = 1;
  else s = Math.max(0, 1 - (sepArcmin - 10) / 10);
  var tv = target.mag != null && isFinite(target.mag) ? target.mag : null;
  var rv = row.v != null && isFinite(row.v) ? row.v : null;
  var m;
  if (tv == null || rv == null) m = 0.5;
  else {
    var dv = Math.abs(rv - tv);
    m = dv <= 2 ? 1 : Math.max(0, 1 - (dv - 2) / 5);
  }
  var noV = row.v != null && isFinite(row.v) ? 1 : 0.6;
  var sp = 0.5;
  var tc = calPickClass(target.spec);
  var rc = calPickClass(row.spt);
  if (tc >= 0 && rc >= 0)
    sp = tc === rc ? 1 : (Math.abs(tc - rc) === 1 ? 0.8 : 0.5);
  return 0.45 * s + 0.4 * m * noV + 0.15 * sp;
}

/**
 * Open or close the calibrator picker under a target row.
 *
 * @param {Object} obj - The target (a name is needed).
 * @returns {void} Toggles calPick and re-renders the panel.
 */
function toggleCalPick(obj) {
  var nm = obj.name ? String(obj.name).trim() : "";
  if (!nm) {
    setTargetsStatus("Give this target a name to pick calibrators");
    return;
  }
  if (calPick && calPick.name === nm) calPick = null;
  else calPick = { name: nm, radius: 10 };
  renderTargets();
}

/**
 * Build the picker panel for a target and insert it under its row.
 *
 * @param {Object} obj - The target object (name, coordinates, mag, spec).
 * @param {Element} rowEl - The target's row element.
 * @returns {void} Inserts the .calpick div (radius slider, status
 *     line, candidate table) right after the row; a cached query renders
 *     its table at once, otherwise one sim-coo query is issued and the
 *     table fills in (stale replies are ignored, calPick name-guarded).
 */
function insertCalPick(obj, rowEl) {
  var nm = obj.name ? String(obj.name).trim() : "";
  var p = document.createElement("div");
  p.className = "calpick";
  p.innerHTML =
    '<div class="cp-head">' +
    "<label>Calibrators within</label>" +
    '<input type="range" min="' + CALPICK_MIN_ARCMIN + '" max="' +
        CALPICK_MAX_ARCMIN + '" step="1" value="' + calPick.radius + '">' +
    "<span>" + calPick.radius + "\u2032</span>" +
    "</div>" +
    '<div class="cp-status"></div>' +
    '<div class="cp-table"></div>';
  rowEl.parentElement.insertBefore(p, rowEl.nextSibling);
  var head = p.children[0];
  var slider = head.children[1];
  var unit = head.children[2];
  var status = p.children[1];
  var table = p.children[2];
  slider.addEventListener("input", function () {
    calPick.radius = parseInt(this.value, 10);
    unit.textContent = calPick.radius + "\u2032";
    var key = (obj.ra || "") + "|" + (obj.dec || "");
    var cached = calQueryCache[nm];
    if (cached && cached.key === key)
      renderCalPickTable(obj, table, cached.rows);
  });
  var key = (obj.ra || "") + "|" + (obj.dec || "");
  var cached = calQueryCache[nm];
  if (cached && cached.key === key) {
    status.textContent = "Stars within " + CALPICK_QUERY_ARCMIN +
      "\u2032; the slider narrows the list.";
    renderCalPickTable(obj, table, cached.rows);
    return;
  }
  var raDeg, decDeg;
  try {
    raDeg = parseRa(obj.ra) * 15;
    decDeg = parseDec(obj.dec);
  } catch (err) {
    status.textContent = err.message;
    status.className = "cp-status err";
    return;
  }
  status.textContent = "Querying Simbad stars within " +
    CALPICK_QUERY_ARCMIN + "\u2032 of \u201c" + nm + "\u201d\u2026";
  simbadCooLookup(raDeg, decDeg, CALPICK_QUERY_ARCMIN)
    .then(function (result) {
      if (!calPick || calPick.name !== nm) return;
      calQueryCache[nm] = { key: key, rows: result.rows };
      status.textContent = "Stars within " + CALPICK_QUERY_ARCMIN +
        "\u2032; the slider narrows the list.";
      renderCalPickTable(obj, table, result.rows);
    })
    .catch(function (error) {
      if (!calPick || calPick.name !== nm) return;
      status.textContent = error.message;
      status.className = "cp-status err";
    });
}

/**
 * Rank, filter, and draw the picker's candidate table.
 *
 * @param {Object} obj - The target object (its name, mag, spec, and
 *     coordinates for the separation fallback and the workspace check).
 * @param {Element} table - The table container div in the picker.
 * @param {Array} rows - The full 20 arcmin sim-coo rows (cached set).
 * @returns {void} Fills table with up to CALPICK_ROWS ranked rows
 *     (rank, name link, separation, V, delta-V, spectral type, score,
 *     Add) or a no-candidates note; workspace objects (by name or
 *     closer than 0.3 arcmin) and non-stellar types are excluded, and
 *     only rows within calPick.radius rank.
 */
function renderCalPickTable(obj, table, rows) {
  var known = {};
  var knownClose = [];
  state.objects.forEach(function (o) {
    var on = o.name ? String(o.name).trim().toLowerCase() : "";
    if (on) known[on] = true;
    var rc;
    try { rc = [parseRa(o.ra), parseDec(o.dec)]; }
    catch (err) { rc = null; }
    if (rc) knownClose.push(rc);
  });
  var tRaH = null, tDec = null;
  try { tRaH = parseRa(obj.ra); tDec = parseDec(obj.dec); }
  catch (err) { tRaH = null; tDec = null; }
  var cands = [];
  for (var ri = 0; ri < rows.length; ri++) {
    var row = rows[ri];
    if (!calPickStellar(row)) continue;
    var rname = row.name ? row.name.trim() : "";
    if (rname && known[rname.toLowerCase()]) continue;
    var dup = false;
    for (var ki = 0; ki < knownClose.length; ki++) {
      if (angularSep(knownClose[ki][0], knownClose[ki][1],
                     row.raDeg / 15, row.dec) < 0.3 / 60) {
        dup = true;
        break;
      }
    }
    if (dup) continue;
    var sep = (row.distArcsec != null && isFinite(row.distArcsec))
      ? row.distArcsec / 60
      : (tRaH != null
         ? angularSep(tRaH, tDec, row.raDeg / 15, row.dec) * 60
         : CALPICK_MAX_ARCMIN + 1);
    if (!isFinite(sep) || sep > calPick.radius) continue;
    cands.push({ row: row, sep: sep, score: calPickScore(row, sep, obj) });
  }
  cands.sort(function (a, b) { return b.score - a.score; });
  if (cands.length === 0) {
    table.innerHTML =
      '<div class="dimline">No usable candidates within ' +
      calPick.radius + "\u2032 (workspace objects and non-stellar types are excluded).</div>";
    return;
  }
  var top = cands.slice(0, CALPICK_ROWS);
  var html =
    "<table><tr><th>#</th><th>Name</th><th>sep</th><th>V</th>" +
    "<th>&Delta;V</th><th>SpT</th><th>score</th><th></th></tr>";
  var tv = obj.mag != null && isFinite(obj.mag) ? obj.mag : null;
  for (var ci = 0; ci < top.length; ci++) {
    var cand = top[ci];
    var r = cand.row;
    var dv = null;
    if (r.v != null && isFinite(r.v) && tv != null)
      dv = Math.round((r.v - tv) * 10) / 10;
    html +=
      "<tr>" +
      "<td>" + (ci + 1) + "</td>" +
      '<td><a href="' + simbadNameUrl(r.name) +
      '" target="_blank" rel="noopener">' + htmlEscape(r.name) + "</a></td>" +
      "<td>" + cand.sep.toFixed(1) + "\u2032</td>" +
      "<td>" + (r.v != null && isFinite(r.v) ? r.v.toFixed(1) : "\u2014") + "</td>" +
      "<td>" + (dv != null ? (dv < 0 ? "" : "+") + dv.toFixed(1)
                           : "\u2014") + "</td>" +
      "<td>" + htmlEscape(r.spt || "\u2014") + "</td>" +
      "<td>" + cand.score.toFixed(2) + "</td>" +
      '<td><button type="button" data-calname="' +
      htmlEscape(r.name) + '">Add</button></td>' +
      "</tr>";
  }
  html += "</table>";
  table.innerHTML = html;
  var btns = table.querySelectorAll("button[data-calname]");
  for (var bi = 0; bi < btns.length; bi++) {
    btns[bi].addEventListener("click", function () {
      var nm = this.getAttribute("data-calname");
      for (var ai = 0; ai < top.length; ai++) {
        if (top[ai].row.name === nm) {
          addCalPickCandidate(obj, top[ai].row);
          break;
        }
      }
    });
  }
}

/**
 * Add a picker candidate to the workspace as a reference for the target.
 *
 * @param {Object} obj - The target the picker belongs to.
 * @param {Object} row - The sim-coo row to add (name, coordinates, V, spec).
 * @returns {void} Appends the reference object (calOf the target's name,
 *     its V magnitude and spectral type when Simbad states them),
 *     closes the picker, and re-renders and saves.
 */
function addCalPickCandidate(obj, row) {
  var nm = obj.name ? String(obj.name).trim() : "";
  var o = {
    name: row.name,
    ra: sexagesimalString(wrap360(row.raDeg) / 15, 2),
    dec: (row.dec < 0 ? "-" : "+") + sexagesimalString(Math.abs(row.dec), 2),
    color: nextColor(),
    kind: "reference",
  };
  if (nm) o.calOf = nm;
  if (row.v != null && isFinite(row.v)) o.mag = row.v;
  if (row.spt) o.spec = row.spt;
  state.objects.push(o);
  calPick = null;
  renderTargets();
  setTargetsStatus("Added \u201c" + row.name + "\u201d as a reference" +
    (nm ? " for \u201c" + nm + "\u201d" : ""));
  afterTargetChange();
}

var WS_KEY = "airmass-gui:workspaces";

/**
 * Read named workspaces from browser storage.
 *
 * Entries are name -> {state, saved}, with saved the UTC wall time;
 * entries saved by an older version as name -> state (a bare state)
 * are accepted too.
 *
 * @returns {Object} Name -> entry map, {} when absent or corrupt.
 */
function readWorkspaces() {
  try {
    var raw = localStorage.getItem(WS_KEY);
    var ws = raw ? JSON.parse(raw) : {};
    if (ws && typeof ws === "object" && !Array.isArray(ws)) return ws;
  } catch (e) { /* ignore */ }
  return {};
}

/**
 * Write named workspaces to browser storage.
 *
 * @param {Object} ws - Name -> state map.
 */
function writeWorkspaces(ws) {
  try { localStorage.setItem(WS_KEY, JSON.stringify(ws)); } catch (e) { /* private mode */ }
}

/**
 * Fill the workspace select box with the stored workspaces.
 *
 * The label of an entry stored as {state, saved} is the name, the
 * stored state's observatory, the target count, and the save time,
 * joined by the middle dot; an entry stored as a bare state (older
 * version) keeps its name only.
 *
 * Outputs: the #ws-select options.
 */
function refreshWsSelect() {
  var sel = $("ws-select");
  var ws = readWorkspaces();
  var names = Object.keys(ws).sort();
  sel.innerHTML = "";
  if (names.length === 0) {
    var opt = document.createElement("option");
    opt.value = "";
    opt.textContent = "(no workspaces saved in this browser)";
    sel.appendChild(opt);
    return;
  }
  names.forEach(function (name) {
    var entry = ws[name];
    var label = name;
    if (entry && entry.state) {
      var s = entry.state;
      var bits = [name];
      if (s.observatory && s.observatory.name)
        bits.push(s.observatory.name);
      if (Array.isArray(s.objects))
        bits.push(s.objects.length + " target" +
                  (s.objects.length === 1 ? "" : "s"));
      if (entry.saved) bits.push("saved " + entry.saved);
      label = bits.join(" \u00b7 ");
    }
    var opt = document.createElement("option");
    opt.value = name;
    opt.textContent = label;
    sel.appendChild(opt);
  });
}

/**
 * Switch the page to a workspace document.
 *
 * @param {Object} s - Workspace state to load.
 * @param {string} sourceLabel - Label for the status line (e.g. a file name).
 * @returns {boolean} False, with a status message, when s is not a valid workspace.
 */
function loadWorkspaceDoc(s, sourceLabel) {
  if (!stateLooksValid(s)) {
    setStatus("Not a valid airmass-gui workspace");
    return false;
  }
  state = normalizeState(deepCopy(s));
  view = null;
  hideTooltip();
  syncAllControls();
  saveState();
  draw();
  setStatus("Loaded " + sourceLabel);
  return true;
}

/**
 * Download the state as a JSON workspace file.
 *
 * The document keeps the desktop-app file shape, including the notes.
 */
function exportWorkspace() {
  var doc = {
    version: 1,
    created: INITIAL.created || "",
    modified: new Date().toISOString().slice(0, 19).replace("T", " "),
    observatory: state.observatory,
    objects: state.objects,
    time_range: state.time_range,
    notes: state.notes,
  };
  var blob = new Blob([JSON.stringify(doc, null, 2)], { type: "application/json" });
  var a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "airmass-workspace.json";
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(a.href);
}

// --------------------------------------------------------------------- chart
// Chart canvas and its 2D context.
var canvas = $("chart");
var ctx = canvas.getContext("2d");
var lastPlot = null;  // plot rectangle from the most recent draw()
var lastCurve = null;  // curve mode drawn in the most recent draw()
var view = null;      // current time window {t0, t1}; null = full range
var dragState = null; // in-progress edge/pan/resize drag
var chartBox = $("chart").parentElement;  // rounded chart container
var chartSizeH = null;  // manual canvas height (px); null = width-proportional

/**
 * Size the canvas to its container width and the device pixel ratio.
 *
 * The height is proportional to the width until the chart is manually
 * resized (bottom edge or corner drag), after which the manual height
 * persists for the session.
 *
 * @returns {{w: number, h: number}} CSS pixel size of the canvas.
 */
function sizeCanvas() {
  var dpr = window.devicePixelRatio || 1;
  var w = Math.max(320, canvas.clientWidth);
  var h = chartSizeH != null ? chartSizeH :
          Math.round(Math.min(775, Math.max(425, w * 0.495 * 1.25)));
  canvas.style.height = h + "px";
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { w: w, h: h };
}

/**
 * Format an instant as 'HH:MM' in a time zone.
 *
 * @param {string} tz - IANA time zone name.
 * @param {number} ms - Epoch ms.
 * @returns {string}
 */
function hmStr(tz, ms) {
  var p = tzParts(tz, ms);
  return pad2(p.hour) + ":" + pad2(p.minute);
}

/**
 * Format an instant as 'HH:MM:SS' in a time zone.
 *
 * @param {string} tz - IANA time zone name.
 * @param {number} ms - Epoch ms.
 * @returns {string}
 */
function hmsStr(tz, ms) {
  var p = tzParts(tz, ms);
  return pad2(p.hour) + ":" + pad2(p.minute) + ":" + pad2(p.second);
}

/**
 * Clear the observing-window summary panel.
 */
function clearSummary() {
  $("summary").innerHTML = "";
  $("summary-panel").style.display = "none";
}

/**
 * Compute the observing-window data for the summary panel and CSV export.
 *
 * The observing-window data memo __sumCache (declared just above the
 * function) stores
 * the last result: key (the JSON key it was computed for, or null
 * when nothing is stored) and data (the summaryData result for that
 * key, or null).
 *
 * Samples each target's altitude at at most 800 instants over the full
 * range, reading the shared astronomy grid (ensureAstroGrid) when the
 * target has a grid row and falling back to the exact altitude
 * otherwise, thresholds it at the chosen max airmass (a window is a
 * run with X <= the threshold), and assigns each run to the local day
 * where it starts (a run crossing midnight is listed in full on its
 * start day). Transit times and their airmass are recorded per day.
 * The Moon's horizon crossings within each day's part (gridMoonRiseSet)
 * are computed for every day; when weather is on, each day also gets
 * the mean clear-sky fraction and the maximum hourly rain chance from
 * the cached open-meteo hours (weatherHours).
 *
 * The result is memoized: it is recomputed only when the range,
 * observatory, threshold, target list, or (when weather is on) the
 * weather cache changes, and the stored object is shared, so callers
 * must not modify it.
 *
 * @returns {?Object} null when the time range is unparseable; otherwise
 *     {tz (the resolved time zone), threshold (the max airmass), days
 *     ([[startMs, endMs, 'YYYY-MM-DD']]), targets ([{oi (the state
 *     target's index in state.objects, for the panel's target
 *     dropdown filter), obj (the state target), name, totalH
 *     (hours at or below the threshold over the whole range), days
 *     ([{everUp (the target was above the horizon that day), maxAlt
 *     (degrees), runs ([[startMs, endMs)]], transits ([{ms, x (airmass,
 *     Infinity below the horizon)}])}])]}), anyH (the union hours
 *     across all targets), weather (null when weather is off, else
 *     per day: null when that day has no cached hours, else {clear
 *     (mean clear-sky fraction in percent, 0 to 100), rain (the
 *     maximum hourly rain chance in percent, 0 to 100, null when the
 *     day's hours carry no probability)}), and moon (per day:
 *     {rise, set (the first rising and setting horizon crossings in
 *     epoch ms, null when absent), upAll, downAll (the Moon is up or
 *     down for the whole day's part, per gridMoonRiseSet)})}.
 */
var __sumCache = { key: null, data: null };

function summaryData() {
  var obs = state.observatory;
  var tz = resolveTz(obs.timezone);
  var startMs = startUtcMs(), endMs = endUtcMs();
  if (startMs == null || endMs == null) return null;
  var wxId = state.options.weather
    ? __wxCache.key + ":" + __wxCache.fetchedMs
    : "off";
  var key = JSON.stringify([startMs, endMs, obs.lat, obs.lon,
                            obs.elevation_m, tz,
                            state.options.threshold, wxId,
                            state.objects.map(function (obj) {
                              return [obj.ra, obj.dec,
                                      obj.ephemeris ? obj.ephemeris.length
                                                    : null,
                                      obj.hidden === true];
                            })]);
  if (__sumCache.key === key) return __sumCache.data;
  var grid = ensureAstroGrid();
  var thrAlt = altFromAirmass(state.options.threshold);
  var step = Math.max(60000, (endMs - startMs) / 800);
  var n = Math.ceil((endMs - startMs) / step) + 1;
  var days = [];
  var dayStart = startMs;
  while (dayStart < endMs) {
    var dayEnd = Math.min(nextLocalMidnight(tz, dayStart + 1), endMs);
    if (dayEnd - dayStart < 3600000) dayEnd = endMs; // degenerate tz data: ensure progress
    var p = tzParts(tz, dayStart + 1000);
    days.push([dayStart, dayEnd, p.year + "-" + pad2(p.month) + "-" + pad2(p.day)]);
    dayStart = dayEnd;
  }
  var targets = [], okArrays = [];
  state.objects.forEach(function (obj, oi) {
    if (obj.hidden === true) return;  // hidden targets are out of the panel
    var name = obj.name || "Target " + (oi + 1);
    try {
      parseRa(obj.ra);
      parseDec(obj.dec);
    } catch (e) { return; }
    var altAt = [], grow = grid.targets[oi];
    for (var k = 0; k < n; k++) {
      var ms = startMs + k * step;
      if (ms > endMs) break;
      if (grow != null) {
        altAt.push(gridArrSample(grid, grow.alt, ms));
      } else {
        var jd = jdFromUtcMs(ms);
        var c = objCoords(obj, ms);
        var tt = precessIcrsToTete(c.raDeg, c.dec, jd);
        altAt.push(altitude(tt.raDeg / 15, tt.dec, jd, obs.lat, obs.lon));
      }
    }
    var ok = altAt.map(function (a) { return a >= thrAlt; });
    okArrays.push(ok);
    var runs = trueRuns(ok, startMs, step);
    var totalH = 0;
    runs.forEach(function (run) { totalH += (run[1] - run[0]) / 3600000; });
    var dayRuns = [];
    days.forEach(function () { dayRuns.push([]); });
    runs.forEach(function (run) {
      var dayIdx = 0;
      for (var di = 0; di < days.length; di++) {
        if (run[0] >= days[di][0]) { dayIdx = di; break; }
        dayIdx = di;
      }
      dayRuns[dayIdx].push(run);
    });
    var dayInfo = [];
    days.forEach(function (day, di) {
      var everUp = false, maxAlt = -90;
      var dayEndIdx = Math.min(n - 1, Math.ceil((day[1] - startMs) / step));
      for (var ki = Math.max(0, Math.floor((day[0] - startMs) / step));
           ki <= dayEndIdx; ki++) {
        if (altAt[ki] > 0) everUp = true;
        if (altAt[ki] > maxAlt) maxAlt = altAt[ki];
      }
      var transits = [];
      var mid = objCoords(obj, 0.5 * (day[0] + day[1]));
      var midRa = precessIcrsToTete(mid.raDeg, mid.dec, jdFromUtcMs(day[0])).raDeg / 15;
      transitTimes(midRa, day[0], day[1], obs.lon).forEach(function (tm) {
        var jd = jdFromUtcMs(tm);
        var tc = objCoords(obj, tm);
        var tt = precessIcrsToTete(tc.raDeg, tc.dec, jd);
        var altT = altitude(tt.raDeg / 15, tt.dec, jd, obs.lat, obs.lon);
        transits.push({ ms: tm, x: airmass(altT) });
      });
      dayInfo.push({ everUp: everUp, maxAlt: maxAlt,
                     runs: dayRuns[di], transits: transits });
    });
    targets.push({ oi: oi, obj: obj, name: name, totalH: totalH, days: dayInfo });
  });
  var anyOk = okArrays.length ? okArrays[0].slice() : [];
  okArrays.forEach(function (arr) {
    for (var ai = 0; ai < arr.length; ai++) { if (arr[ai]) anyOk[ai] = true; }
  });
  var anyH = 0;
  if (okArrays.length) {
    trueRuns(anyOk, startMs, step).forEach(function (run) {
      anyH += (run[1] - run[0]) / 3600000;
    });
  }
  var moon = days.map(function (day) {
    return gridMoonRiseSet(day[0], day[1]);
  });
  var weather = null;
  if (state.options.weather) {
    var wHours = weatherHours();
    weather = days.map(function (day) {
      var sum = 0, count = 0, rain = null;
      if (wHours) {
        for (var wi = 0; wi < wHours.length; wi++) {
          var wh = wHours[wi];
          if (wh.ms >= day[0] && wh.ms < day[1]) {
            sum += wh.cc; count++;
            if (wh.pp != null && (rain == null || wh.pp > rain)) rain = wh.pp;
          }
        }
      }
      return count > 0 ? { clear: 100 - sum / count, rain: rain } : null;
    });
  }
  var data = { tz: tz, threshold: state.options.threshold, days: days,
               targets: targets, anyH: anyH, weather: weather,
               moon: moon };
  __sumCache.key = key;
  __sumCache.data = data;
  return data;
}

/**
 * Markup for a target name linked to its CDS Simbad page.
 *
 * The name displays escaped (htmlEscape) and the href is the
 * URL-encoded name-search URL (simbadNameUrl), so a name from the
 * workspace can neither inject markup nor break out of the
 * attribute. The observing-windows and calendar panels build their
 * rows as markup strings and use this; the Targets panel builds its
 * link with DOM calls instead (renderTargets).
 *
 * @param {string} displayName - Text to show: the object's name when
 *     named, else the "Target N" placeholder.
 * @param {string} [objName] - The object's own name; empty or absent
 *     (a placeholder) renders plain escaped text, no link.
 * @returns {string} Anchor markup (new tab, noopener) around the
 *     escaped name, or the escaped name alone.
 */
function targetNameLink(displayName, objName) {
  var nm = objName ? String(objName).trim() : "";
  if (!nm) return htmlEscape(displayName);
  return '<a href="' + simbadNameUrl(nm) + '" target="_blank" ' +
         'rel="noopener">' + htmlEscape(displayName) + "</a>";
}

/**
 * Render the observing-window summary panel from summaryData().
 *
 * The target name is a link to the object's CDS Simbad page
 * (targetNameLink, new tab); an unnamed target's placeholder is
 * plain text.
 *
 * The panel lists only the visible target chosen in its Target
 * dropdown (state.options.windowsTarget; "all" for every visible
 * target, a numeric index as a string for one; hidden targets are
 * out); the cumulative header carries the any-target union only when
 * every target is listed. It notes the selection when the chosen
 * target has no usable coordinates, asks for a target when there is
 * none at all, and shows an all-hidden note when every target is
 * hidden.
 *
 * Shows the cumulative totals header, then, per listed target and
 * local day, the window list with durations, the total field
 * rotation accrued while the target is below the airmass threshold
 * (fieldRotationDeg),
 * transit airmass, the Moon's phase at the local midnight the day's
 * part of the chart touches (the one that ends it when it runs to a
 * midnight, else the one that starts it, else the middle of the
 * part), that night's Moon rise and set in local time (or a note
 * that the Moon stays up or down for the whole day's part), the
 * day's maximum hourly rain chance and average clear-sky fraction
 * when weather is on, and below-horizon or no-window notes.
 */
function renderSummary() {
  var box = $("summary");
  box.innerHTML = "";
  var obs = state.observatory;
  if (!state.options.windows) {
    $("summary-panel").style.display = "none";
    return;
  }
  var data = summaryData();
  if (!data) {
    $("summary-panel").style.display = "none";
    return;
  }
  var want = state.options.windowsTarget;
  var shown = data.targets.filter(function (t) {
    return want === "all" || t.oi === parseInt(want, 10);
  });
  var html = "", anyTarget = shown.length > 0;
  if (anyTarget) {
    var head = [];
    shown.forEach(function (t) { head.push(targetNameLink(t.name, t.obj.name) + " " + t.totalH.toFixed(1) + " h"); });
    if (want === "all")
      head.push("any target " + data.anyH.toFixed(1) + " h");
    html = '<div class="sum-total"><b>Cumulative X \u2264 ' +
           data.threshold.toFixed(2) + ':</b>  ' + head.join(";  ") + "</div>";
  }
  shown.forEach(function (t) {
    html += '<div class="sum-target"><b>' + targetNameLink(t.name, t.obj.name) + "</b>";
    t.days.forEach(function (d, di) {
      var parts = [];
      if (!d.everUp) {
        parts.push("below horizon");
      } else if (d.runs.length === 0) {
        parts.push("no time with X \u2264 " + data.threshold.toFixed(2) +
                   " (max alt " + d.maxAlt.toFixed(1) + "\u00b0)");
      } else {
        d.runs.forEach(function (run) {
          var rot = fieldRotationDeg(t.obj, run[0], run[1], obs.lat, obs.lon);
          var note = isFinite(rot) ? "rot " + rot.toFixed(1) + "\u00b0" : "\u2014";
          parts.push(hmStr(data.tz, run[0]) + "\u2013" + hmStr(data.tz, run[1]) +
                     " \u00b7 " + ((run[1] - run[0]) / 3600000).toFixed(1) + " h" +
                     " \u00b7 " + note);
        });
        d.transits.forEach(function (tr) {
          parts.push("transit " + hmStr(data.tz, tr.ms) +
                     " \u00b7 X " + (isFinite(tr.x) ? tr.x.toFixed(2) : "\u2014"));
        });
      }
      // Moon phase at the local midnight the day's part touches:
      // the one that ends it when it runs to a midnight, else the
      // one that starts it, else the middle of the part.
      var dpart = data.days[di];
      var mpAt = dpart[1];
      var pe = tzParts(data.tz, mpAt);
      if (pe.hour !== 0 || pe.minute !== 0 || pe.second !== 0) {
        var ps = tzParts(data.tz, dpart[0]);
        if (ps.hour === 0 && ps.minute === 0 && ps.second === 0) mpAt = dpart[0];
        else mpAt = 0.5 * (dpart[0] + dpart[1]);
      }
      var mp = moonPhaseInfo(jdFromUtcMs(mpAt));
      parts.push("moon " + Math.round(mp.illum * 100) + "% " + mp.name);
      var mo = data.moon[di];
      if (mo.upAll) {
        parts.push("moon up all night");
      } else if (mo.downAll) {
        parts.push("moon below horizon all night");
      } else {
        var evs = [];
        if (mo.rise != null)
          evs.push([mo.rise, "moonrise " + hmStr(data.tz, mo.rise)]);
        if (mo.set != null)
          evs.push([mo.set, "moonset " + hmStr(data.tz, mo.set)]);
        evs.sort(function (a, b) { return a[0] - b[0]; });
        evs.forEach(function (e) { parts.push(e[1]); });
      }
      if (data.weather && data.weather[di]) {
        var wx = data.weather[di];
        if (wx.rain != null) parts.push("rain " + Math.round(wx.rain) + "%");
        if (wx.clear != null)
          parts.push(Math.round(wx.clear) + "% clear");
      }
      html += '<span class="sum-day">' + data.days[di][2] + ":  " + parts.join(";  ") + "</span>";
    });
    html += "</div>";
  });
  if (!anyTarget)
    html = state.objects.length === 0
      ? '<div class="sum-empty">Add a target to list its observing windows.</div>'
      : state.objects.every(function (o) { return o.hidden === true; })
        ? '<div class="sum-empty">All targets are hidden \u2014 untick the box in their Targets row.</div>'
        : '<div class="sum-empty">The selected target has no usable coordinates.</div>';
  box.innerHTML = html;
  $("summary-panel").style.display = "";
}

/**
 * Render the Weather report panel from the cached forecast reply.
 *
 * The panel is hidden when the option is off. When on, it shows a
 * current-conditions line (temperature, wind speed, cloud cover
 * and rain chance in percent, condition), a caption naming the
 * source, Open-Meteo (open-meteo.com), and the table for the
 * panel's Timeframe choice: Daily (the default) gives one row per
 * forecast day for eight local days (condition, min and max
 * temperature, maximum rain chance, mean cloud cover, maximum wind,
 * and the Moon's illumination in percent at the day's closing local
 * midnight); Hourly gives one row per hour for the next 48 hours
 * (the first row the next local hour, the time labeled with its day
 * except on today's rows; condition, temperature, rain chance,
 * cloud cover, wind). Each condition is shown with its display
 * symbol, and an absent value leaves its cell empty. Temperature
 * and wind follow the panel's Units choice: metric (the default)
 * shows degrees Celsius and km/h; imperial shows degrees Fahrenheit
 * (Celsius times 9/5 plus 32) and miles per hour (km/h times
 * 0.621371).
 * For United States sites (nwsUsSite) the panel also shows the
 * official NWS point forecast from api.weather.gov with the daily
 * timeframe: a caption and a second table with one row per day
 * (forecast text, min and max temperature, maximum rain chance,
 * maximum wind; NWS covers seven days), an error note when the
 * fetch fails, and a loading note while it is in flight. The NWS
 * days are cached per site for one hour (nwsReportRefresh) and
 * normalized to Celsius and km/h at parse time, so the panel's
 * Units choice converts them like the open-meteo values. Non-US
 * sites show no NWS section.
 *
 * With no cached reply the panel shows a loading note; after a
 * failed fetch it shows the error instead of data. Every value
 * from the reply reaches the page only through DOM calls
 * (textContent and properties), never through markup strings.
 */

function renderWxReport() {
  var panel = $("wxreport-panel");
  var box = $("wxreport");
  if (!state.options.wxReport) {
    panel.style.display = "none";
    box.innerHTML = "";
    return;
  }
  panel.style.display = "";
  box.innerHTML = "";
  if (__wxReportError) {
    var err = document.createElement("p");
    err.className = "wx-error";
    err.textContent = __wxReportError;
    box.appendChild(err);
    return;
  }
  var body = __wxReportCache.body;
  if (!body || !body.daily || !Array.isArray(body.daily.time)) {
    var wait = document.createElement("p");
    wait.className = "wx-wait";
    wait.textContent = "Weather report: loading";
    box.appendChild(wait);
    return;
  }
  var imp = state.options.wxUnits === "imperial";
  var TUNIT = imp ? "\u00b0F" : "\u00b0C";
  var tconv = imp ? function (t) { return t * 9 / 5 + 32; }
                  : function (t) { return t; };
  var WUNIT = imp ? "mph" : "km/h";
  var wconv = imp ? function (w) { return w * 0.621371; }
                  : function (w) { return w; };
  var c = body.current || {};
  var cur = document.createElement("p");
  cur.className = "wx-current";
  var parts = [];
  if (c.temperature_2m != null)
    parts.push(tconv(c.temperature_2m).toFixed(1) + " " + TUNIT);
  if (c.wind_speed_10m != null)
    parts.push("wind " + wconv(c.wind_speed_10m).toFixed(1) + " " + WUNIT);
  if (c.cloud_cover != null) parts.push("cloud " + c.cloud_cover + "%");
  if (c.precipitation_probability != null)
    parts.push("rain " + c.precipitation_probability + "%");
  if (c.weather_code != null) {
    var cicon = wmoIcon(c.weather_code);
    parts.push(cicon ? cicon + " " + wmoText(c.weather_code)
                     : wmoText(c.weather_code));
  }
  cur.textContent = parts.length ? "Now: " + parts.join(", ") : "Now: no data";
  box.appendChild(cur);
  var obs = state.observatory;
  var MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
                "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
  var haveHourly = body.hourly != null &&
    Array.isArray(body.hourly.time) && body.hourly.time.length;
  var tf = (state.options.wxTimeframe === "hourly" && haveHourly)
           ? "hourly" : "daily";
  var cap = document.createElement("p");
  cap.className = "wx-om-note";
  cap.textContent = "Open-Meteo (open-meteo.com) \u2014 the model " +
    "forecast for this location; " + (tf === "hourly"
    ? "the next 48 hours." : "the next eight local days.");
  box.appendChild(cap);
  if (tf === "hourly") {
    var h = body.hourly;
    var htz = resolveTz(obs.timezone);
    var hp = tzParts(htz, Date.now());
    var hwall = wallToUtc(htz, hp.year, hp.month, hp.day,
                          hp.hour + 1, 0, 0);
    var hsp = tzParts(htz, hwall);
    var hstartStr = hsp.year + "-" + pad2(hsp.month) + "-" +
                    pad2(hsp.day) + "T" + pad2(hsp.hour) + ":00";
    var hi = -1;
    for (var k = 0; k < h.time.length; k++) {
      if (String(h.time[k]) >= hstartStr) { hi = k; break; }
    }
    var htable = document.createElement("table");
    htable.className = "wx-table";
    var hhead = document.createElement("thead");
    var httr = document.createElement("tr");
    ["Time", "Condition", "Temp (" + TUNIT + ")", "Rain %",
     "Cloud %", "Wind (" + WUNIT + ")"].forEach(function (t) {
      var hth = document.createElement("th");
      hth.textContent = t;
      httr.appendChild(hth);
    });
    hhead.appendChild(httr);
    var htb = document.createElement("tbody");
    for (var r = 0; r <= 48 && hi >= 0 && hi + r < h.time.length; r++) {
      var k2 = hi + r;
      var hm = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(String(h.time[k2]));
      if (!hm) continue;
      var htr = document.createElement("tr");
      var hcells = [
        (hm[1] + "-" + hm[2] + "-" + hm[3] ===
         hp.year + "-" + pad2(hp.month) + "-" + pad2(hp.day))
          ? hm[4] + ":" + hm[5]
          : MONTHS[+hm[2] - 1] + " " + hm[3] + " " + hm[4] + ":" + hm[5],
        (function () {
          var hwc = h.weather_code ? h.weather_code[k2] : null;
          var hicon = wmoIcon(hwc);
          return hicon ? hicon + " " + wmoText(hwc) : wmoText(hwc);
        })(),
        h.temperature_2m != null && h.temperature_2m[k2] != null
            ? tconv(h.temperature_2m[k2]).toFixed(1) + " " + TUNIT
            : "",
        h.precipitation_probability != null
            && h.precipitation_probability[k2] != null
            ? h.precipitation_probability[k2] + "%" : "",
        h.cloud_cover != null && h.cloud_cover[k2] != null
            ? h.cloud_cover[k2] + "%" : "",
        h.wind_speed_10m != null && h.wind_speed_10m[k2] != null
            ? wconv(h.wind_speed_10m[k2]).toFixed(1) + " " + WUNIT
            : ""
      ];
      hcells.forEach(function (t) {
        var htd = document.createElement("td");
        htd.textContent = t;
        htr.appendChild(htd);
      });
      htb.appendChild(htr);
    }
    htable.appendChild(hhead);
    htable.appendChild(htb);
    box.appendChild(htable);
  } else {
    var d = body.daily;
    var table = document.createElement("table");
    table.className = "wx-table";
    var head = document.createElement("thead");
    var htr = document.createElement("tr");
    ["Date", "Condition", "Tmin (" + TUNIT + ")", "Tmax (" + TUNIT +
     ")", "Rain %", "Cloud %", "Wind max (" + WUNIT + ")",
     "Moon %"].forEach(function (t) {
      var th = document.createElement("th");
      th.textContent = t;
      htr.appendChild(th);
    });
    head.appendChild(htr);
    var tb = document.createElement("tbody");
    for (var i = 0; i < d.time.length; i++) {
      var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(d.time[i]));
      if (!m) continue;
      var tr = document.createElement("tr");
      var cells = [
        MONTHS[+m[2] - 1] + " " + m[3],
        (function () {
          var wc = d.weather_code ? d.weather_code[i] : null;
          var icon = wmoIcon(wc);
          return icon ? icon + " " + wmoText(wc) : wmoText(wc);
        })(),
        d.temperature_2m_min != null && d.temperature_2m_min[i] != null
            ? tconv(d.temperature_2m_min[i]).toFixed(1) + " " + TUNIT
            : "",
        d.temperature_2m_max != null && d.temperature_2m_max[i] != null
            ? tconv(d.temperature_2m_max[i]).toFixed(1) + " " + TUNIT
            : "",
        d.precipitation_probability_max != null
            && d.precipitation_probability_max[i] != null
            ? d.precipitation_probability_max[i] + "%" : "",
        d.cloudcover_mean != null && d.cloudcover_mean[i] != null
            ? d.cloudcover_mean[i] + "%" : "",
        d.wind_speed_10m_max != null && d.wind_speed_10m_max[i] != null
            ? wconv(d.wind_speed_10m_max[i]).toFixed(1) + " " + WUNIT
            : "",
        (function () {
          var closing = wallToUtc(resolveTz(obs.timezone),
                                  +m[1], +m[2], +m[3] + 1, 0, 0, 0);
          return Math.round(
            moonPhaseInfo(jdFromUtcMs(closing)).illum * 100) + "%";
        })()
      ];
      cells.forEach(function (t) {
        var td = document.createElement("td");
        td.textContent = t;
        tr.appendChild(td);
      });
      tb.appendChild(tr);
    }
    table.appendChild(head);
    table.appendChild(tb);
    box.appendChild(table);
    if (nwsUsSite(obs.lat, obs.lon)) {
      var ndays = __nwsReportCache.days;
      if (__nwsReportError) {
        var nerr = document.createElement("p");
        nerr.className = "wx-error";
        nerr.textContent = __nwsReportError;
        box.appendChild(nerr);
      } else if (ndays) {
        var ncap = document.createElement("p");
        ncap.className = "wx-nws-note";
        ncap.textContent = "NWS point forecast (weather.gov) \u2014 " +
          "the official NWS forecast for this location; NWS covers " +
          "seven days.";
        box.appendChild(ncap);
        var ntable = document.createElement("table");
        ntable.className = "wx-table";
        var nhead = document.createElement("thead");
        var nhtr = document.createElement("tr");
        ["Date", "Forecast", "Tmin (" + TUNIT + ")", "Tmax (" + TUNIT +
         ")", "Rain %", "Wind max (" + WUNIT + ")"].forEach(function (t) {
          var nth = document.createElement("th");
          nth.textContent = t;
          nhtr.appendChild(nth);
        });
        nhead.appendChild(nhtr);
        var ntb = document.createElement("tbody");
        for (var i = 0; i < d.time.length; i++) {
          var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(String(d.time[i]));
          if (!m) continue;
          var nd = ndays[m[1] + "-" + m[2] + "-" + m[3]];
          if (!nd || (nd.tmax == null && nd.tmin == null)) continue;
          var ntr = document.createElement("tr");
          [
            MONTHS[+m[2] - 1] + " " + m[3],
            nd.texts.join("; "),
            nd.tmin == null ? "" : tconv(nd.tmin).toFixed(1) + " " + TUNIT,
            nd.tmax == null ? "" : tconv(nd.tmax).toFixed(1) + " " + TUNIT,
            nd.pop + "%",
            nd.wind > 0 ? wconv(nd.wind).toFixed(1) + " " + WUNIT : ""
          ].forEach(function (t) {
            var ntd = document.createElement("td");
            ntd.textContent = t;
            ntr.appendChild(ntd);
          });
          ntb.appendChild(ntr);
        }
        ntable.appendChild(nhead);
        ntable.appendChild(ntb);
        box.appendChild(ntable);
      } else if (__nwsReportFlight) {
        var nwait = document.createElement("p");
        nwait.className = "wx-wait";
        nwait.textContent = "NWS forecast: loading";
        box.appendChild(nwait);
      }
    }
  }
  var links = document.createElement("p");
  links.className = "wx-links";
  var label = document.createElement("span");
  label.textContent = "Weather services: ";
  links.appendChild(label);
  [["https://open-meteo.com/", "open-meteo.com"],
   ["https://www.windy.com/", "windy.com"],
   ["https://www.weather.gov/", "weather.gov"],
   ["https://www.wunderground.com/", "wunderground.com"],
   ["https://www.meteoblue.com/en/weather/forecast?latitude=" +
    obs.lat + "&longitude=" + obs.lon, "meteoblue.com"]]
  .forEach(function (pair, k) {
    if (k > 0) {
      var sep = document.createElement("span");
      sep.textContent = " \u00b7 ";
      links.appendChild(sep);
    }
    var a = document.createElement("a");
    a.setAttribute("href", pair[0]);
    a.setAttribute("target", "_blank");
    a.setAttribute("rel", "noopener");
    a.textContent = pair[1];
    links.appendChild(a);
  });
  box.appendChild(links);
}

var __calCache = { key: null, data: null };

/**
 * Compute the annual calendar data for the calendar panel, memoized.
 *
 * Covers the twelve months starting with the month that contains the
 * range start (local time), sampling once per hour; the year-long
 * sampling is cached and only re-run when the observatory, range start,
 * threshold, or target list changes.
 *
 * @returns {?Object} null when the time range is unparseable; otherwise
 *     {threshold (max airmass), targets (one per visible target,
 *     hidden targets excluded: [{oi (the workspace object's index in
 *     state.objects, for the panel's target dropdown filter), name,
 *     obj (the workspace object, for the name link), months (12
 *     entries per annualCalendarMonths)}])}.
 */
function calendarData() {
  var startMs = startUtcMs();
  if (startMs == null) return null;
  var obs = state.observatory;
  var tz = resolveTz(obs.timezone);
  var key = JSON.stringify([
    obs.lat, obs.lon, tz, state.options.threshold, state.time_range.start,
    state.objects.map(function (obj) {
      return [obj.ra, obj.dec, obj.ephemeris ? obj.ephemeris.length : null,
              obj.hidden === true];
    }),
  ]);
  if (__calCache.key === key) return __calCache.data;
  var p0 = tzParts(tz, startMs);
  var monthStart = wallToUtc(tz, p0.year, p0.month, 1, 0, 0, 0);
  var targets = [];
  state.objects.forEach(function (obj, oi) {
    if (obj.hidden === true) return;  // hidden targets are out of the panel
    try {
      parseRa(obj.ra);
      parseDec(obj.dec);
    } catch (e) { return; }
    targets.push({
      oi: oi,
      name: obj.name || "Target " + (oi + 1),
      obj: obj,
      months: annualCalendarMonths(function (ms) { return objCoords(obj, ms); },
                                   tz, obs.lat, obs.lon,
                                   monthStart, state.options.threshold),
    });
  });
  var data = { threshold: state.options.threshold, targets: targets };
  __calCache.key = key;
  __calCache.data = data;
  return data;
}

/**
 * Render the annual calendar panel.
 *
 * A note explains the sampling grid and the usable definition. The
 * target name is a link to the object's CDS Simbad page
 * (targetNameLink, new tab); an unnamed target's placeholder is
 * plain text. The panel shows only the visible target chosen in its
 * Target dropdown (state.options.calendarTarget; "all" for every
 * visible target, a numeric index as a string for one; hidden
 * targets are out), and shows an all-hidden note when every target
 * is hidden. Per target: a season line (max altitude, total usable
 * hours,
 * first-to-last usable month, and the year's lowest-airmass sample
 * above the horizon as local date/time and airmass; or no usable
 * month; or never rises) above a 12-row table: usable hours, usable
 * nights (distinct local days with at least one usable hour), usable
 * hours per night, span of usable local days, and the local time and
 * airmass of the month's lowest-airmass sample above the horizon.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: the #calendar contents and the #calendar-panel visibility
 *     (hidden when the calendar is off or the range is unparseable).
 */
function renderCalendar() {
  var box = $("calendar");
  if (!state.options.calendar) {
    $("calendar-panel").style.display = "none";
    return;
  }
  var data = calendarData();
  if (!data) {
    box.innerHTML = "";
    $("calendar-panel").style.display = "none";
    return;
  }
  var want = state.options.calendarTarget;
  var shown = data.targets.filter(function (t) {
    return want === "all" || t.oi === parseInt(want, 10);
  });
  var html = "";
  if (data.targets.length === 0) {
    html = state.objects.length === 0
      ? '<div class="cal-empty">Add a target to see its annual coverage.</div>'
      : '<div class="cal-empty">All targets are hidden \u2014 untick the box in their Targets row.</div>';
  } else if (shown.length === 0) {
    html = '<div class="cal-empty">The selected target has no usable coordinates.</div>';
  } else {
    html += '<div class="cal-note">Sampled once per hour; usable = X &#8804; ' +
            data.threshold.toFixed(2) + " while the sky is dark (sun " +
            "&#8804; -12&#176;). Best hour is the local time of the " +
            "month's lowest-airmass sample above the horizon.</div>";
  }
  var tz = resolveTz(state.observatory.timezone);
  shown.forEach(function (t) {
    var maxAlt = -Infinity, minAir = Infinity, totalH = 0,
        seasonA = null, seasonB = null, bestMs = null;
    t.months.forEach(function (m) {
      if (m.maxAlt > maxAlt) maxAlt = m.maxAlt;
      if (m.minAir < minAir) {
        minAir = m.minAir;
        bestMs = m.bestMs;
      }
      if (m.hours > 0) {
        totalH += m.hours;
        if (seasonA === null) seasonA = m.label;
        seasonB = m.label;
      }
    });
    var line;
    if (!isFinite(maxAlt)) {
      line = "never rises above the horizon";
    } else if (totalH === 0) {
      line = "max alt " + maxAlt.toFixed(1) + "\u00b0 \u00b7 no usable month";
    } else {
      line = "max alt " + maxAlt.toFixed(1) + "\u00b0 \u00b7 " +
             totalH.toFixed(0) + " h, " + seasonA + " \u2013 " + seasonB +
             " \u00b7 best X " + minAir.toFixed(4) +
             " (" + localStamp(bestMs) + " local)";
    }
    html += '<div class="cal-target"><b>' +
            targetNameLink(t.name, t.obj.name) + "</b> " +
            line + "</div>";
    html += '<table class="cal-table"><tr><th>Month</th><th>Usable h</th>' +
            "<th>Usable nights</th><th>h/night</th><th>Usable days</th>" +
            "<th>Best hour</th><th>Best X</th></tr>";
    t.months.forEach(function (m) {
      var days = m.firstDay === null ? "\u2014" :
        (m.firstDay === m.lastDay ? String(m.firstDay) :
         m.firstDay + "\u2013" + m.lastDay);
      var hour = "\u2014";
      if (m.bestMs !== null) {
        var bp = tzParts(tz, m.bestMs);
        hour = pad2(bp.hour) + ":" + pad2(bp.minute);
      }
      var perNight = m.nights === 0 ? "\u2014" : (m.hours / m.nights).toFixed(1);
      html += "<tr><td>" + m.label + "</td><td>" + m.hours.toFixed(1) +
              "</td><td>" + (m.nights === 0 ? "\u2014" : m.nights) +
              "</td><td>" + perNight + "</td><td>" + days + "</td><td>" +
              hour + "</td><td>" +
              (isFinite(m.minAir) ? m.minAir.toFixed(4) : "\u2014") +
              "</td></tr>";
    });
    html += "</table></div>";
  });
  box.innerHTML = html;
  $("calendar-panel").style.display = "";
}

/**
 * Render the curve legend as an HTML row under the chart canvas.
 *
 * Entries are built with DOM calls (createElement, style.background,
 * style.opacity, textContent) rather than a string of markup: the
 * colors and names come from the workspace, and a string-built
 * style attribute could break out with an embedded quote. A target
 * entry with a set objName renders its name as a link to the
 * object's CDS Simbad page (simbadNameUrl, new tab); the Moon and
 * cloud-cover entries stay plain text. The cloud-cover entry's
 * swatch uses a higher alpha than the band itself so it reads at
 * this size. The DOM is rewritten only when the legend entries
 * actually change, so fast redraws are free.
 *
 * @param {Array} legend Legend entries {name, color, alpha,
 *     objName}; alpha is optional and applied to the swatch only,
 *     and objName (optional) makes the name a Simbad link.
 *
 * Outputs:
 *   Sets the contents and visibility of #legend.
 */
function renderLegend(legend) {
  var key = JSON.stringify(legend);
  if (key !== lastLegendKey) {
    var box = $("legend");
    box.innerHTML = "";
    for (var li = 0; li < legend.length; li++) {
      var e = legend[li];
      var item = document.createElement("span");
      item.className = "lg";
      var sw = document.createElement("span");
      sw.className = "sw";
      sw.style.background = e.color;
      if (e.alpha != null) sw.style.opacity = e.alpha;
      item.appendChild(sw);
      var label;
      var onm = e.objName ? String(e.objName).trim() : "";
      if (onm) {
        label = document.createElement("a");
        label.href = simbadNameUrl(onm);
        label.target = "_blank";
        label.rel = "noopener";
        label.title = "Open in CDS Simbad (new tab)";
      } else {
        label = document.createElement("span");
      }
      label.textContent = e.name;
      item.appendChild(label);
      box.appendChild(item);
    }
    lastLegendKey = key;
  }
  $("legend").style.display = legend.length === 0 ? "none" : "";
}

var lastLegendKey = null;

/**
 * Build the observing-window CSV for download.
 *
 * One row per window: date, target, start, end (local HH:MM),
 * duration_h, transit, transit_airmass. The transit columns are filled
 * only on the first row of each target-day, from that day's first
 * transit.
 *
 * @returns {?string} CSV text, or null when the time range is unparseable.
 */
function windowsCsv() {
  var data = summaryData();
  if (!data) return null;
  var lines = ["date,target,start,end,duration_h,transit,transit_airmass"];
  data.targets.forEach(function (t) {
    t.days.forEach(function (d, di) {
      for (var i = 0; i < d.runs.length; i++) {
        var run = d.runs[i];
        var transit = "", tx = "";
        if (i === 0 && d.transits.length > 0) {
          transit = hmStr(data.tz, d.transits[0].ms);
          tx = isFinite(d.transits[0].x) ? d.transits[0].x.toFixed(2) : "";
        }
        lines.push([data.days[di][2], csvEsc(t.name), hmStr(data.tz, run[0]),
                    hmStr(data.tz, run[1]),
                    ((run[1] - run[0]) / 3600000).toFixed(2), transit, tx].join(","));
      }
    });
  });
  return lines.join("\n");
}

/**
 * Quote a value for CSV.
 *
 * @param {*} s - Value to format.
 * @returns {string} The value as text, quoted with doubled inner
 *     quotes when it contains a comma, quote, or newline.
 */
function csvEsc(s) {
  s = String(s);
  return /["\n,]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}

// Effective wavelengths (um) of the common photometric bands; the SED
// plot places each band at its effective wavelength. A band not
// listed stays in the SED table and the CSV export but is not drawn.
// U-I are the Bessell & Murphy 2011 (arXiv:1112.2698) Table 5 pivot
// wavelengths (read 2026-11-28, matching SED_VEGA_ZEROPOINTS);
// J-K are the 2MASS pivot wavelengths of those zero points. The
// prime-marked entries are the prime-designation bands some
// catalogs report.
var SED_BAND_WAVELENGTHS = {
  U: 0.3597, B: 0.4377, V: 0.5488, R: 0.6515, I: 0.7981,
  u: 0.366, g: 0.475, r: 0.617, i: 0.748, z: 0.894,
  "u\u2032": 0.355, "g\u2032": 0.475, "r\u2032": 0.62,
  "i\u2032": 0.75, "z\u2032": 0.895,
  G: 0.737, BP: 0.564, RP: 0.797, Y: 1.02,
  J: 1.235, H: 1.662, K: 2.159,
  W1: 3.35, W2: 4.6, W3: 12, W4: 22,
  F606W: 0.606, F814W: 0.814
};

// Vega zero points for the eight common bands. The page assumes the
// magnitudes in a Simbad photometry record are Vega-system, so a
// band's flux is its Vega f_nu(0) at the pivot wavelength scaled by
// 10^(-0.4 * mag). U-I: Bessell & Murphy 2011 (arXiv:1112.2698,
// Table 3, read 2026-11-28) give the AB_nu offsets, applied to the
// AB anchor 3631 Jy (the AB definition ABMAG = -2.5 log(F_nu)
// - 48.60 with F_nu in erg cm^-2 s^-1 Hz^-1) with their
// V(Vega) = 0.03, at the Table 5 pivots (um). J-H-K: the
// synthetic-Vega 2MASS zero points in Jy at their pivot wavelengths
// (Cohen, Wheaton & Megeath 2003, arXiv:astro-ph/0304350, Table 2,
// read 2026-11-28; cross-checked against Maiz Apellaniz &
// Pantaleoni Gonzalez 2021's Vega 2MASS zero points,
// arXiv:1807.11686, within ~0.05 mag). A band with no zero point
// here stays magnitude-only: its flux would need a zero point that
// could not be verified from a source, so the flux plots omit it.
var SED_C_MS = 299792458;  // m/s, exact
var SED_AB_ANCHOR_JY = 3631;  // AB f_nu(0), Jy
var SED_VEGA_V_MAG = 0.03;  // Vega's V magnitude in Bessell & Murphy
var SED_VEGA_ZEROPOINTS = {
  U: { zp: 0.771, um: 0.3597 },
  B: { zp: -0.138, um: 0.4377 },
  V: { zp: -0.023, um: 0.5488 },
  R: { zp: 0.160, um: 0.6515 },
  I: { zp: 0.402, um: 0.7981 },
  J: { jy: 1594.0, um: 1.235 },
  H: { jy: 1024.0, um: 1.662 },
  K: { jy: 666.7, um: 2.159 }
};

// The Units dropdown's options: [value, label]. The select in the
// page is empty; these are the labels' single source.
var SED_UNITS = [["mag", "Magnitudes"],
                 ["flux", "F\u03bb (W m\u207b\u00b2 \u00b5m\u207b\u00b9)"],
                 ["fluxlam", "\u03bbF\u03bb (W m\u207b\u00b2)"]];

// The BT-Settl / BT-NextGen model-spectrum grid, fetched on first
// use as sed_model_grid.json beside the page (the same file as
// src/airmass_gui/sed_model_grid.json): 157 models, 2300-10000 K at
// log g 4.0, 4.5, 5.0 (and log g 5.5 to 5000 K), [Fe/H] 0.0, alpha
// 0, the SVO Theoretical Data Access Service grid (Allard & Homeier
// 2012, 2012RSPTA.370.2765A); fluxes in W m^-2 um^-1 per unit
// stellar surface area. See that file's source block and
// tools/make_sed_model_grid.py.
var SED_MODEL_GRID = null;
var SED_GRID_URL = "sed_model_grid.json";
var __sedGridPromise = null;

/**
 * Load the SED model-spectrum grid, once.
 *
 * The grid (sed_model_grid.json beside the page) is fetched on first
 * use with a force-cached fetch, JSON.parsed, and cached in
 * SED_MODEL_GRID; concurrent calls share the in-flight fetch, later
 * calls the cache, and a failed fetch clears the promise so a later
 * call re-fetches.
 *
 * @returns {Promise} A promise for the parsed grid (SED_MODEL_GRID);
 *     rejects with the fetch or parse error.
 *
 * Outputs: the header's loading badge (shown as "SED models" while
 *     the grid fetch is in flight, hidden once it settles).
 */
function sedModelGrid() {
  if (SED_MODEL_GRID) return Promise.resolve(SED_MODEL_GRID);
  if (__sedGridPromise) return __sedGridPromise;
  beginLoad("SED models");
  __sedGridPromise = fetch(SED_GRID_URL, { cache: "force-cache" })
      .then(function (resp) {
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        return resp.text();
      })
      .then(function (text) {
        SED_MODEL_GRID = JSON.parse(text);
        __sedGridPromise = null;
        return SED_MODEL_GRID;
      })
      .catch(function (error) {
        __sedGridPromise = null;
        throw error;
      })
      .finally(function () { endLoad("SED models"); });
  return __sedGridPromise;
}

// ----------------------------------------------------- sky view panel
// The constellation figures, fetched on first use as
// constellations.json beside the page (the same file as
// src/airmass_gui/constellations.json): the 88 modern
// constellations' IAU stick-figure lines and label positions, plus
// 710 figure stars keyed by Hipparcos id (J2000 coordinates and V
// magnitude) — Stellarium's modern sky culture
// (skycultures/modern/index.json) and the Hipparcos main catalogue
// (hip_main.dat), both read 2026-11-30. See that file's source
// block.
var SKY_CONSTELLATIONS = null;
// The last drawn sky view's projection, or null while none is on
// screen: the circle center c and radius r (CSS px), the view
// time's Julian date, and the observatory's geodetic latitude and
// east longitude (degrees). The star tooltip projects through it.
var SKY_VIEW = null;
var SKY_CONST_URL = "constellations.json";
var __skyConstPromise = null;

/**
 * Load the constellation figures, once.
 *
 * The file (constellations.json beside the page) is fetched on
 * first use with a no-store fetch (the file changes with each
 * build, so a browser-cached copy must not be served), JSON.parsed,
 * and cached in
 * SKY_CONSTELLATIONS; concurrent calls share the in-flight fetch,
 * later calls the cache, and a failed fetch clears the promise so a
 * later call re-fetches.
 *
 * @returns {Promise} A promise for the parsed file
 *     (SKY_CONSTELLATIONS); rejects with the fetch or parse error.
 *
 * Outputs: the header's loading badge (shown as "Sky constellations"
 *     while the fetch is in flight, hidden once it settles).
 */
function skyConstellations() {
  if (SKY_CONSTELLATIONS) return Promise.resolve(SKY_CONSTELLATIONS);
  if (__skyConstPromise) return __skyConstPromise;
  beginLoad("Sky constellations");
  __skyConstPromise = fetch(SKY_CONST_URL, { cache: "no-store" })
      .then(function (resp) {
        if (!resp.ok) throw new Error("HTTP " + resp.status);
        return resp.text();
      })
      .then(function (text) {
        SKY_CONSTELLATIONS = JSON.parse(text);
        __skyConstPromise = null;
        return SKY_CONSTELLATIONS;
      })
      .catch(function (error) {
        __skyConstPromise = null;
        throw error;
      })
      .finally(function () { endLoad("Sky constellations"); });
  return __skyConstPromise;
}

/**
 * Project an altitude/azimuth point into the sky view's circle.
 *
 * The zenith is the circle's center c, the radius is r, north is up
 * and east is left: the point sits r times the cosine of its
 * altitude from the center (the horizon at the rim) along its
 * (east, north) direction.
 *
 * @param {number} altDeg - Altitude above the horizon, degrees.
 * @param {number} azDeg - Azimuth from north through east, degrees.
 * @param {{x: number, y: number}} c - Circle center, CSS px.
 * @param {number} r - Circle radius, CSS px.
 * @returns {?{x: number, y: number}} The CSS px position, or null
 *     when the point is below the horizon.
 */
function skyProject(altDeg, azDeg, c, r) {
  if (altDeg < 0) return null;
  var cf = Math.cos(d2r(altDeg));
  var north = cf * Math.cos(d2r(azDeg));
  var east = cf * Math.sin(d2r(azDeg));
  return { x: c.x - r * east, y: c.y - r * north };
}

/**
 * UTC epoch ms of a normalized stamp in the observatory's time zone.
 *
 * @param {string} stamp - The stamp as 'YYYY-MM-DD HH:MM'.
 * @returns {?number} Epoch ms; null when the stamp is not normalized.
 */
function stampToUtc(stamp) {
  var m = /^(\d{4})-(\d{2})-(\d{2})[ T](\d{2}):(\d{2})$/.exec(
      String(stamp || ""));
  if (!m) return null;
  return wallToUtc(resolveTz(state.observatory.timezone),
                   +m[1], +m[2], +m[3], +m[4], +m[5], 0);
}

/**
 * The sky view's time range.
 *
 * The sky view's own Start and End when both are set (options
 * skyStart, a normalized stamp, and skyDays, in days), else the
 * chart's range (startUtcMs and endUtcMs), so the view follows the
 * chart until its own date fields are first used.
 *
 * @returns {?Array<number>} [start, end] in epoch ms; null when no
 *     usable range (an own end at or before its start, or an
 *     absent/empty chart range).
 */
function skyRange() {
  if (state.options.skyStart != null && state.options.skyDays != null) {
    var s = stampToUtc(state.options.skyStart);
    var e = (s == null) ? null : s + state.options.skyDays * 86400000;
    if (e != null && e > s) return [s, e];
  }
  var cs = startUtcMs();
  var ce = endUtcMs();
  if (cs == null || ce == null || ce <= cs) return null;
  return [cs, ce];
}

/**
 * The UTC start of the sky view's current day/night.
 *
 * The day/night runs from local noon to local noon in the
 * state's observatory time zone. When now is before its local
 * noon the window starts at the previous noon, so now is always
 * inside the window.
 *
 * @returns {number} Epoch ms of the window's start.
 */
function skyNowStart() {
  var tz = resolveTz(state.observatory.timezone);
  var p = tzParts(tz, Date.now());
  var noon = wallToUtc(tz, p.year, p.month, p.day, 12, 0, 0);
  return (noon > Date.now()) ? noon - 86400000 : noon;
}

/**
 * The sky view's current time.
 *
 * state.options.skyTime when set, else now when now falls in the
 * range, else the range's midpoint; the result is clamped to the
 * range (skyRange).
 *
 * @returns {?number} The time, ms since the epoch; null when the
 *     range is absent or empty (end at or before start).
 */
function skyTimeMs() {
  var r = skyRange();
  if (r == null) return null;
  var s = r[0];
  var e = r[1];
  var t = state.options.skyTime;
  if (t == null) {
    var now = Date.now();
    t = (now >= s && now <= e) ? now : (s + e) / 2;
  }
  if (t < s) t = s;
  if (t > e) t = e;
  return t;
}

/**
 * The sky view's play-sweep speed, a multiple of real time.
 *
 * state.options.skySpeed when it is one of the Speed dropdown's
 * values (1, 2, 5, 10, 100, 200, 500, 1000, 2000, 5000, 10000,
 * 20000, 50000, 100000),
 * else 1 (real time).
 *
 * @returns {number} The speed multiple.
 */
function skySpeed() {
  var sp = state.options.skySpeed;
  return [1, 2, 5, 10, 100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000, 100000].indexOf(sp) === -1 ? 1 : sp;
}

/**
 * Set the sky view's time, clamped to the range (skyRange), and
 * redraw it.
 *
 * @param {number} ms - Time, ms since the epoch.
 *
 * Outputs: state.options.skyTime set to the clamped time; the sky
 *     view redrawn at it, and the airmass chart's sky-time line (the
 *     sky view on with its Chart line option set) moved to the new
 *     time at once while a debounced chart redraw is already pending
 *     and the time lies in the chart's window (continuous input,
 *     like the slider dragged or the play sweep, moves the sky time
 *     faster than the 150 ms debounce, which would otherwise keep
 *     re-arming the pending redraw until the input stops and leave
 *     the line frozen); a full redraw settles 150 ms after the last
 *     step.
 */
function setSkyTime(ms) {
  var r = skyRange();
  if (r == null) return;
  var s = r[0];
  var e = r[1];
  if (ms < s) ms = s;
  if (ms > e) ms = e;
  state.options.skyTime = ms;
  drawSky();
  if (redrawTimer != null && state.options.sky && state.options.skySync) {
    var vr = viewRange();
    if (vr.t0 != null && ms >= vr.t0 && ms <= vr.t1)
      draw(true);
  }
  scheduleRedraw();
}

/**
 * The sky view's play-sweep timer id (or null while stopped).
 */
var __skyPlayTimer = null;

/**
 * Stop the sky view's play sweep.
 *
 * A no-op when it is not running.
 *
 * Outputs: the pending sweep timer cleared; the play button's
 *     label back to Play.
 */
function skyStopPlay() {
  if (__skyPlayTimer != null) {
    clearTimeout(__skyPlayTimer);
    __skyPlayTimer = null;
  }
  var b = $("sky-play-btn");
  if (b) b.textContent = "Play";
}

/**
 * Start or stop the sky view's play sweep.
 *
 * Sweeps skyRange from the view time (or the range start when the
 * view time is at or past the range end), at the Speed dropdown's
 * multiple of real time (skySpeed, 1x the default, up to 100000x
 * &mdash; a day in about 1 s): 33 ms ticks, each advancing the
 * time by 33 ms times the speed. The sweep wraps at the range end
 * (back to the range start, keeping the overshoot) and follows the
 * range if it changes mid-sweep (setSkyTime clamps); it keeps
 * looping until stopped, and a speed change takes effect from the
 * next tick.
 *
 * Starting the sweep stops the live follow (skyLiveToggle), and
 * starting the live follow stops the sweep.
 *
 * Outputs: state.options.skyTime advanced on every tick (wrapped
 *     at the range end); the sky view redrawn at each, and the
 *     airmass chart's sky-time line (the sky view on with its Chart
 *     line option set) moved with each step; the button's label
 *     Play or Stop; __skyPlayTimer the pending timer, or null
 *     while stopped.
 */
function skyPlayToggle() {
  if (__skyPlayTimer != null) {
    skyStopPlay();
    return;
  }
  skyStopLive();
  var r = skyRange();
  if (r == null) return;
  var s = r[0];
  var e = r[1];
  if (state.options.skyTime == null || state.options.skyTime >= e)
    state.options.skyTime = s;
  var b = $("sky-play-btn");
  if (b) b.textContent = "Stop";
  var tick = function () {
    var rr = skyRange();
    if (rr == null) {
      skyStopPlay();
      return;
    }
    var step = Math.max(1, Math.round(33 * skySpeed()));
    var t = skyTimeMs() + step;
    if (t >= rr[1])
      t = rr[0] + ((t - rr[0]) % (rr[1] - rr[0]));
    setSkyTime(t);
    __skyPlayTimer = setTimeout(tick, 33);
  };
  __skyPlayTimer = setTimeout(tick, 33);
}

/**
 * The sky view's live-follow timer id (or null while stopped).
 */
var __skyLiveTimer = null;

/**
 * Stop the sky view's live follow.
 *
 * A no-op when it is not running.
 *
 * Outputs: the pending live timer cleared; the live button's
 *     label back to Live.
 */
function skyStopLive() {
  if (__skyLiveTimer != null) {
    clearTimeout(__skyLiveTimer);
    __skyLiveTimer = null;
  }
  var b = $("sky-live-btn");
  if (b) b.textContent = "Live";
}

/**
 * Start or stop the sky view's live follow.
 *
 * While on, once a second the range is set to the current day/night
 * (local noon to local noon, skyNowStart, as the Now button sets
 * it) and the view time to now, so the view always shows the sky
 * right now; a local noon crossing moves the range's start by a
 * day and the view follows. Starting it stops the play sweep
 * (skyPlayToggle stops it when the sweep starts) and resets the
 * Speed to 1x, the dropdown set to match; it stops on a second
 * click, on unchecking the panel, on Reset, or on a manual edit of
 * the range (a committed Start or End stamp, or the Today button).
 *
 * Outputs: on start state.options.skySpeed set to 1 (the Speed
 *     dropdown's value to 1), and on every tick state.options.skyStart and skyDays set to
 *     the current day/night, the Start and End fields updated, and
 *     state.options.skyTime set to now; the sky view redrawn at
 *     each tick, and the airmass chart's sky-time line moved; the
 *     button's label Live or Stop live; __skyLiveTimer the pending
 *     timer, or null while stopped.
 */
function skyLiveToggle() {
  if (__skyLiveTimer != null) {
    skyStopLive();
    return;
  }
  state.options.skySpeed = 1;
  var sp = $("sky-speed");
  if (sp) sp.value = "1";
  saveState();
  skyStopPlay();
  var b = $("sky-live-btn");
  if (b) b.textContent = "Stop live";
  var tick = function () {
    var startMs = skyNowStart();
    state.options.skyStart = localStamp(startMs);
    state.options.skyDays = 1;
    var r = skyRange();
    $("sky-start").value = localStamp(startMs);
    $("sky-end").value = r == null ? "" : localStamp(r[1]);
    setSkyTime(Date.now());
    saveState();
    __skyLiveTimer = setTimeout(tick, 1000);
  };
  tick();
}

/**
 * Project a J2000 point to the sky view's circle.
 *
 * The point is precessed to the mean equator and equinox of date
 * and transformed to the observatory's horizon system exactly as
 * the chart does, so the view agrees with the chart to ~0.01 deg;
 * below the horizon it lands on the rim (altitude zero along the
 * same azimuth), so constellation lines terminate at the circle's
 * edge.
 *
 * @param {number} raDeg - J2000 right ascension, degrees.
 * @param {number} decDeg - J2000 declination, degrees.
 * @param {number} jd - Julian date of the view time.
 * @param {number} latDeg - Geodetic latitude, degrees.
 * @param {number} lonDeg - East longitude, degrees.
 * @param {{x: number, y: number}} c - Circle center, CSS px.
 * @param {number} r - Circle radius, CSS px.
 * @returns {{x: number, y: number, alt: number, az: number}} The
 *     CSS px position (the altitude clamped to the rim for the
 *     position only) and the point's true altitude and azimuth,
 *     degrees.
 */
function skyPoint(raDeg, decDeg, jd, latDeg, lonDeg, c, r) {
  var co = precessIcrsToTete(raDeg, decDeg, jd);
  var hz = horizonCoords(co.raDeg / 15, co.dec, jd, latDeg, lonDeg);
  var p = skyProject(Math.max(0, hz.alt), hz.az, c, r);
  return { x: p.x, y: p.y, alt: hz.alt, az: hz.az };
}

/**
 * Project a date-equinox sky point to the sky view.
 *
 * The sky view's Sun and Moon arrive as date-equinox RAs (sunRaDec
 * and moonTopocentric), so the same horizon-and-projection
 * transform as skyPoint with the precession step skipped.
 *
 * @param {number} raH - RA in hours, equinox of date.
 * @param {number} decDeg - Declination in degrees, equinox of date.
 * @param {number} jd - Julian date of the view time.
 * @param {number} latDeg - Geodetic latitude, degrees.
 * @param {number} lonDeg - East longitude, degrees.
 * @param {{x: number, y: number}} c - Circle center, CSS px.
 * @param {number} r - Circle radius, CSS px.
 * @returns {{x: number, y: number, alt: number, az: number}} The
 *     CSS px position (the altitude clamped to the rim for the
 *     position only) and the point's true altitude and azimuth,
 *     degrees.
 */
function skyPointRaHours(raH, decDeg, jd, latDeg, lonDeg, c, r) {
  var hz = horizonCoords(raH, decDeg, jd, latDeg, lonDeg);
  var p = skyProject(Math.max(0, hz.alt), hz.az, c, r);
  return { x: p.x, y: p.y, alt: hz.alt, az: hz.az };
}

/**
 * Find the figure star nearest to a point in the sky view.
 *
 * Every figure star in the constellation file is projected to the
 * view with skyPoint; the nearest one above the horizon within 8
 * CSS px of the point wins (stars below the horizon do not
 * compete). The star's name comes from the file's names block:
 * its proper name, else its Bayer or Flamsteed designation, else
 * the catalogue name "HIP n".
 *
 * @param {number} xCss - The point's x, CSS px from the canvas's
 *     left edge.
 * @param {number} yCss - The point's y, CSS px from the canvas's
 *     top edge.
 * @param {{x: number, y: number}} c - Circle center, CSS px.
 * @param {number} r - Circle radius, CSS px.
 * @param {number} jd - Julian date of the view time.
 * @param {number} latDeg - Geodetic latitude, degrees.
 * @param {number} lonDeg - East longitude, degrees.
 * @returns {?{hip: string, name: string, vmag: number,
 *     x: number, y: number}} The nearest visible star - its
 *     Hipparcos id, display name, V magnitude, and projected
 *     position in CSS px - or null when no star is within 8 px.
 */
function skyStarAt(xCss, yCss, c, r, jd, latDeg, lonDeg) {
  var stars = SKY_CONSTELLATIONS.stars;
  var names = SKY_CONSTELLATIONS.names;
  var best = null;
  var bestD2 = 8 * 8;
  for (var hip in stars) {
    var p = skyPoint(stars[hip][0], stars[hip][1], jd, latDeg, lonDeg,
                    c, r);
    if (p.alt < 0) continue;
    var dx = p.x - xCss;
    var dy = p.y - yCss;
    var d2 = dx * dx + dy * dy;
    if (d2 < bestD2) {
      bestD2 = d2;
      best = { hip: hip, name: (names && names[hip]) || ("HIP " + hip),
               vmag: stars[hip][2], x: p.x, y: p.y };
    }
  }
  return best;
}

/**
 * Hide the sky view's star tooltip.
 *
 * The tooltip is a div appended to the sky panel at page load
 * (positioned absolutely inside it); this blanks it while no star
 * is being shown.
 *
 * Outputs: the #sky-star-tip div's display.
 */
function hideSkyStarTip() {
  if (__skyTip) __skyTip.style.display = "none";
}

/**
 * Show the sky view's star tooltip for the hovered star.
 *
 * Finds the hovered star with skyStarAt through the last drawn
 * projection (SKY_VIEW) and, on a hit, writes the star's name and
 * V magnitude into the tooltip (through textContent) and places
 * it to the right of the star, flipping to the left when it would
 * run past the panel's right edge; with no drawn view or no hit
 * the tooltip is hidden.
 *
 * @param {number} xCss - The mouse's x, CSS px from the canvas's
 *     left edge.
 * @param {number} yCss - The mouse's y, CSS px from the canvas's
 *     top edge.
 *
 * Outputs: the #sky-star-tip div's display, text, and position.
 */
function updateSkyStarTip(xCss, yCss) {
  if (!__skyTip || !SKY_VIEW) { hideSkyStarTip(); return; }
  var hit = skyStarAt(xCss, yCss, SKY_VIEW.c, SKY_VIEW.r, SKY_VIEW.jd,
                      SKY_VIEW.lat, SKY_VIEW.lon);
  if (!hit) { hideSkyStarTip(); return; }
  __skyTip.textContent = hit.name + "  V " + hit.vmag.toFixed(2);
  __skyTip.style.display = "block";
  __skyTip.style.background = THEME.bg;
  __skyTip.style.color = THEME.fg;
  __skyTip.style.border = "1px solid " + THEME.border;
  var canvasRect = $("sky-canvas").getBoundingClientRect();
  var panelRect = $("sky-panel").getBoundingClientRect();
  var px = canvasRect.left - panelRect.left + hit.x + 14;
  var py = canvasRect.top - panelRect.top + hit.y + 12;
  if (px + __skyTip.offsetWidth + 8 > panelRect.right - panelRect.left)
    px = canvasRect.left - panelRect.left + hit.x - __skyTip.offsetWidth - 14;
  __skyTip.style.left = px + "px";
  __skyTip.style.top = py + "px";
}

/**
 * Project a constellation segment to the sky view, clipped to the
 * visible sky.
 *
 * Both ends go through skyPoint. A segment that crosses the
 * horizon is re-terminated at the point where its great circle
 * actually crosses the horizon (the chord between the two
 * direction vectors, intersected with the horizon plane) rather
 * than at the rim point of the hidden end's azimuth, so the
 * figure tracks the true horizon crossing; a segment whose ends
 * are both below the horizon is not drawn at all.
 *
 * @param {number} ra1Deg - J2000 right ascension of end 1, degrees.
 * @param {number} dec1Deg - J2000 declination of end 1, degrees.
 * @param {number} ra2Deg - J2000 right ascension of end 2, degrees.
 * @param {number} dec2Deg - J2000 declination of end 2, degrees.
 * @param {number} jd - Julian date of the view time.
 * @param {number} latDeg - Geodetic latitude, degrees.
 * @param {number} lonDeg - East longitude, degrees.
 * @param {{x: number, y: number}} c - Circle center, CSS px.
 * @param {number} r - Circle radius, CSS px.
 * @returns {?{a: {x: number, y: number, alt: number, az: number},
 *     b: {x: number, y: number, alt: number, az: number}}} The
 *     two projected endpoints, the hidden end replaced by the
 *     horizon crossing (alt zero), or null when both ends are
 *     below the horizon.
 */
function skySegment(ra1Deg, dec1Deg, ra2Deg, dec2Deg, jd, latDeg, lonDeg,
                    c, r) {
  var p1 = skyPoint(ra1Deg, dec1Deg, jd, latDeg, lonDeg, c, r);
  var p2 = skyPoint(ra2Deg, dec2Deg, jd, latDeg, lonDeg, c, r);
  if (p1.alt >= 0 && p2.alt >= 0) return { a: p1, b: p2 };
  if (p1.alt < 0 && p2.alt < 0) return null;
  var vis = p1.alt >= 0 ? p1 : p2;
  var hid = p1.alt >= 0 ? p2 : p1;
  var cv = Math.cos(d2r(vis.alt)), sv = Math.sin(d2r(vis.alt));
  var v1 = { x: cv * Math.sin(d2r(vis.az)), y: cv * Math.cos(d2r(vis.az)), z: sv };
  var ch = Math.cos(d2r(hid.alt)), sh = Math.sin(d2r(hid.alt));
  var v2 = { x: ch * Math.sin(d2r(hid.az)), y: ch * Math.cos(d2r(hid.az)), z: sh };
  var t = v1.z / (v1.z - v2.z);
  var nx = v1.x + t * (v2.x - v1.x);
  var ny = v1.y + t * (v2.y - v1.y);
  var nlen = Math.sqrt(nx * nx + ny * ny);
  var cross = { x: c.x - r * nx / nlen, y: c.y - r * ny / nlen, alt: 0,
                az: (Math.atan2(nx, ny) * 180 / Math.PI + 360) % 360 };
  return p1.alt >= 0 ? { a: p1, b: cross } : { a: cross, b: p2 };
}

/**
 * Find the target's next horizon crossing and its azimuth.
 *
 * The altitude equation, sin(alt) = sin(lat)sin(dec) +
 * cos(lat)cos(dec)cos(H), at alt zero gives cos(H0) =
 * -tan(lat)tan(dec); that has no solution for circumpolar targets
 * (which never set) and targets below the rising limit (which never
 * rise), and both give null. The position is precessed to the
 * equinox of date as everywhere else in the sky view; the crossing
 * after jd is the nearer of the two hour angles (+H0 a set, -H0 a
 * rise) to the current hour angle (LST minus RA), and its azimuth
 * uses the same transform as horizonCoords.
 *
 * @param {number} raDeg - J2000 right ascension, degrees.
 * @param {number} decDeg - J2000 declination, degrees.
 * @param {number} jd - Julian Date.
 * @param {number} latDeg - Geodetic latitude, degrees.
 * @param {number} lonDeg - East longitude, degrees.
 * @returns {?{azDeg: number, rising: boolean}} The next crossing's
 *     azimuth, degrees from north through east, and whether it is a
 *     rise (true) or a set (false); null when the target never
 *     crosses the horizon.
 */
function skyNextCrossing(raDeg, decDeg, jd, latDeg, lonDeg) {
  var co = precessIcrsToTete(raDeg, decDeg, jd);
  var phi = d2r(latDeg), dec = d2r(co.dec);
  var ch0 = -Math.tan(phi) * Math.tan(dec);
  if (ch0 > 1 || ch0 < -1) return null;
  var h0 = Math.acos(ch0);
  var twopi = 2 * Math.PI;
  var ha = d2r(wrap360(lstDeg(jd, lonDeg) - co.raDeg));
  var dRise = (-h0 - ha) % twopi;
  if (dRise < 0) dRise += twopi;
  var dSet = (h0 - ha) % twopi;
  if (dSet < 0) dSet += twopi;
  var rising = dRise < dSet;
  var hc = rising ? -h0 : h0;
  var cd = Math.cos(dec), sd = Math.sin(dec);
  var az = wrap360(r2d(Math.atan2(-cd * Math.sin(hc),
                                   sd * Math.cos(phi) - cd * Math.sin(phi) * Math.cos(hc))));
  return { azDeg: az, rising: rising };
}

/**
 * The sky panel's header height, in CSS px.
 *
 * The canvas's offset from the panel's top (its offsetTop; the
 * panel is position: relative, so it is the canvas's offset
 * parent) plus the panel's bottom padding from getComputedStyle
 * (0 where the browser exposes no computed style, as in the test
 * stubs): the header's true height, read from the layout rather
 * than assumed, so the canvas height stays stable when the
 * header's rows change.
 *
 * @param {HTMLElement} panel - The #sky-panel element.
 * @param {HTMLCanvasElement} canvas - The #sky-canvas element.
 *
 * @returns {number} The header's height in CSS px.
 */
function skyHeaderH(panel, canvas) {
  var top = canvas.offsetTop || 0;
  var pad = 0;
  if (typeof getComputedStyle === "function") {
    var cs = getComputedStyle(panel);
    pad = (cs && parseFloat(cs.paddingBottom)) || 0;
  }
  return top + pad;
}

/**
 * Render the sky view's time scale bar under its slider.
 *
 * The bar's marks tier by the range's length in days. A range of a
 * day or less marks the sun's 0 deg crossings of [s, e]
 * (gridSunEventsFull, the twilight thresholds dropped): one tick
 * per crossing, each tick's left the crossing's fraction of the
 * range in percent, its label the local HH:MM (the observatory's
 * time zone) plus an up- or down-arrow for rising or setting. A
 * range under two weeks marks the crossings with the arrows alone,
 * no ticks. A range of two weeks or more drops the sun marks and
 * instead labels the local day boundaries (the local midnights
 * inside the range, nextLocalMidnight) with non-overlapping dates
 * (scaleDateLabel, the short month name plus the two-digit day, as
 * in 'Nov 26'), skipping a boundary within 1.5 % of either end so
 * the labels stay inside the bar. In every tier a label whose center
 * would come within the tier's spacing (52 px with times or dates,
 * 12 px with bare arrows) of the previous kept label's is dropped;
 * in the day tier the dropped label's tick stays. The labels sit
 * above the ticks (the 26 px bar carries them at the top, the ticks
 * from 11 px down) so a crowded field never overlaps the text. The
 * bar is cleared and rebuilt on every draw, so it tracks the range
 * and the observatory; tick and label colors are the theme's faint
 * foreground (CSS). The bar lives in the slider's own flex cell,
 * directly under the slider, inset by half the 14 px thumb width at
 * each side, so it spans the track exactly: a mark at the
 * crossing's (or boundary's) fraction of the bar is at the thumb's
 * center for that time.
 *
 * @param {number} s - Range start, ms since the epoch.
 * @param {number} e - Range end, ms since the epoch.
 *
 * Outputs: the #sky-scale element's tick and label children,
 *     rebuilt.
 */
function renderSkyScale(s, e) {
  var el = $("sky-scale");
  if (!el) return;
  while (el.children.length) el.removeChild(el.children[0]);
  var w = el.offsetWidth || 600;
  var tz = resolveTz(state.observatory.timezone);
  var days = (e - s) / 86400000;

  function add(cls, frac, text) {
    var node = document.createElement(cls === "ss-lab" ? "span" : "div");
    node.className = cls;
    node.style.left = (frac * 100) + "%";
    if (text) node.textContent = text;
    el.appendChild(node);
  }

  if (days <= 1) {
    var evs = gridSunEventsFull(s, e, state.observatory.lat,
                                state.observatory.lon)
        .filter(function (ev) { return String(ev.alt) === "0"; });
    var last = -1e9;
    for (var i = 0; i < evs.length; i++) {
      var ev = evs[i];
      var frac = (ev.ms - s) / (e - s);
      add("ss-tick", frac, null);
      var x = frac * w;
      if (x - last < 52) continue;
      add("ss-lab", frac, hmStr(tz, ev.ms) +
          (ev.dir > 0 ? "\u2191" : "\u2193"));
      last = x;
    }
    return;
  }

  if (days < 14) {
    var arrows = gridSunEventsFull(s, e, state.observatory.lat,
                                   state.observatory.lon)
        .filter(function (ev) { return String(ev.alt) === "0"; });
    var lastA = -1e9;
    for (var j = 0; j < arrows.length; j++) {
      var ax = ((arrows[j].ms - s) / (e - s)) * w;
      if (ax - lastA < 12) continue;
      add("ss-lab", (arrows[j].ms - s) / (e - s),
          arrows[j].dir > 0 ? "\u2191" : "\u2193");
      lastA = ax;
    }
    return;
  }

  var lastD = -1e9;
  var b = nextLocalMidnight(tz, s);
  while (b < e) {
    var bfrac = (b - s) / (e - s);
    if (bfrac >= 0.015 && bfrac <= 0.985) {
      var bx = bfrac * w;
      if (bx - lastD >= 52) {
        add("ss-lab", bfrac, scaleDateLabel(tz, b));
        lastD = bx;
      }
    }
    b = nextLocalMidnight(tz, b + 1);
  }
}

// The day-sky background's colors: the dark theme's light blue
// and the light theme's pale yellow; every other theme tints
// with its own day-shade color, THEME.shade.day.
var SKY_DAY_BLUE = "#a9c7e8";
var SKY_DAY_LIGHT = "#f2dfa5";

// The day-sky tint's maximum opacity, and its step; the tint
// stays semi-transparent so the stars and figures show through
// it.
var SKY_DAY_OPACITY = 0.4;
var SKY_DAY_OPACITY_STEP = 0.05;

// The single-color night themes (red, green, blue, purple, pink,
// yellow, orange, and grayscale_full): their body-wide filter dims
// the page, so their day tint runs two steps darker than the base
// opacity.
var SINGLE_COLOR_THEMES = {
  red: 1, green: 1, blue: 1, purple: 1, pink: 1, yellow: 1,
  orange: 1, grayscale_full: 1
};

/**
 * The day-sky tint's maximum opacity for a theme.
 *
 * SKY_DAY_OPACITY, plus two steps in the single-color night
 * themes, whose tint runs two steps darker.
 *
 * @param {string} theme - The saved theme name, a key of THEMES.
 * @returns {number} The opacity cap, 0 to 1.
 */
function daySkyOpacity(theme) {
  return SKY_DAY_OPACITY +
      ((SINGLE_COLOR_THEMES[theme] || 0) ? 2 * SKY_DAY_OPACITY_STEP : 0);
}

/**
 * Draw the sky view's sun symbol.
 *
 * A filled disc with eight short rays, in the theme's storm color
 * (a warm color that stays visible on every theme).
 *
 * @param {CanvasRenderingContext2D} ctx - The sky canvas's 2d
 *     context.
 * @param {number} x - Symbol center x, canvas px.
 * @param {number} y - Symbol center y, canvas px.
 */
function drawSunSymbol(ctx, x, y) {
  ctx.beginPath();
  ctx.arc(x, y, 4.5, 0, 2 * Math.PI);
  ctx.fillStyle = THEME.storm;
  ctx.fill();
  ctx.lineWidth = 1;
  ctx.strokeStyle = THEME.storm;
  for (var k = 0; k < 8; k++) {
    var a = d2r(45 * k);
    ctx.beginPath();
    ctx.moveTo(x + 6.5 * Math.cos(a), y + 6.5 * Math.sin(a));
    ctx.lineTo(x + 9 * Math.cos(a), y + 9 * Math.sin(a));
    ctx.stroke();
  }
}

/**
 * The day-sky background's opacity for a Sun altitude.
 *
 * 1 while the Sun is at or above the horizon, 0 at -6 deg or
 * lower, linear in between: the tint fades in through the morning
 * civil twilight and out through the evening one.
 *
 * @param {number} altDeg - Solar altitude in degrees.
 * @returns {number} The fade fraction, 0 to 1; drawSky scales it
 *     by daySkyOpacity of the theme, so the tint never fills in
 *     fully opaque.
 */
function daySkyAlpha(altDeg) {
  if (altDeg >= 0) return 1;
  if (altDeg <= -6) return 0;
  return (altDeg + 6) / 6;
}

/**
 * Draw the sky view's Earth-orbit inset, a small corner image.
 *
 * The top-left corner of the sky canvas shows Earth's orbit
 * around the Sun viewed from above the north ecliptic pole: a
 * backing disc (the theme's background, a border stroke) of
 * radius 0.2 of the horizon radius, clamped to 34 to 120 px,
 * centered 12 px from the top-left corner, the orbit a circle
 * at 0.72 of it, the Sun at the center (drawSunSymbol), and
 * the Earth a 5 px dot in the theme's rain color on the orbit
 * at its heliocentric ecliptic longitude for the view time
 * (earthLon). Ecliptic longitude 0 is at the right (3
 * o'clock), growing counterclockwise, so the Earth moves the
 * way it really does as the time advances. The four solstices
 * and equinoxes are marked by short ticks on the orbit at the
 * seasons' heliocentric longitudes (Sep 0, Dec 90, Mar 180,
 * and Jun 270 deg), each labeled with its month just inside
 * the orbit (the left and right labels a little further in).
 *
 * @param {CanvasRenderingContext2D} ctx - The sky canvas context.
 * @param {number} jd - The view time, Julian Date.
 */
function drawEarthOrbitInset(ctx, jd) {
  var rin = Math.max(34, Math.min(0.2 * SKY_VIEW.r, 120));
  var cx = rin + 12;
  var cy = rin + 12;
  ctx.save();
  ctx.beginPath();
  ctx.arc(cx, cy, rin, 0, 2 * Math.PI);
  ctx.fillStyle = THEME.bg;
  ctx.fill();
  ctx.strokeStyle = THEME.border;
  ctx.lineWidth = 1;
  ctx.stroke();
  var ro = 0.72 * rin;
  ctx.beginPath();
  ctx.arc(cx, cy, ro, 0, 2 * Math.PI);
  ctx.strokeStyle = THEME.fg_dim;
  ctx.lineWidth = 1;
  ctx.stroke();
  var seasons = [[0, "Sep"], [90, "Dec"], [180, "Mar"],
                 [270, "Jun"]];
  for (var m = 0; m < seasons.length; m++) {
    var sa = d2r(seasons[m][0]);
    var sx = Math.cos(sa);
    var sy = -Math.sin(sa);
    ctx.beginPath();
    ctx.moveTo(cx + (ro - 3) * sx, cy + (ro - 3) * sy);
    ctx.lineTo(cx + (ro + 3) * sx, cy + (ro + 3) * sy);
    ctx.stroke();
  }
  drawSunSymbol(ctx, cx, cy);
  ctx.fillStyle = THEME.fg_dim;
  ctx.font = "10px " + FONT;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  for (var n = 0; n < seasons.length; n++) {
    var ta = d2r(seasons[n][0]);
    var lr = seasons[n][0] % 180 === 0 ? ro - 13 : ro - 10;
    ctx.fillText(seasons[n][1], cx + lr * Math.cos(ta),
                 cy - lr * Math.sin(ta));
  }
  var lon = d2r(earthLon(jd));
  ctx.beginPath();
  ctx.arc(cx + ro * Math.cos(lon), cy - ro * Math.sin(lon), 5,
          0, 2 * Math.PI);
  ctx.fillStyle = THEME.rain;
  ctx.fill();
  ctx.strokeStyle = THEME.bg;
  ctx.lineWidth = 1;
  ctx.stroke();
  ctx.restore();
}

/**
 * Draw the sky view.
 *
 * An orthographic view of the sky above the observatory, the
 * zenith at the center, north up, east left, from the same
 * precess-to-date and horizon transform the chart uses, so it
 * agrees with the chart to ~0.01 deg. The constellation figures
 * are clipped to the circle: each line segment ends on the rim
 * where it crosses the horizon when one end is below it (a
 * segment fully below the horizon is not drawn), the figure
 * stars are dots
 * sized by V magnitude, and each figure's name is drawn at its
 * label while the label is above the horizon. The workspace
 * targets sit on top: solid dots in their colors with their names
 * while above the horizon; while below it, a target is dimmed just
 * outside the rim at the point where it next crosses the horizon
 * (its rising point), still there until the crossing, and a
 * target that never rises is not marked. The view time is skyTimeMs
 * over the sky view's own range (skyRange: its own Start and End
 * fields when set, else the chart's range); the slider, the ctrl/⌘
 * wheel's 15-minute steps, the Now button, the Live button's follow
 * (skyLiveToggle), and the Play button's sweep (skyPlayToggle,
 * about 10 s per range) all set it through
 * setSkyTime, and the readout gives it with the date in the
 * observatory's local time, the mean local sidereal time, and with
 * the date in UT. Beyond the
 * max-airmass circle (the annulus from
 * r*cos(altFromAirmass(threshold)) to the rim) is shaded light
 * gray (alpha 0.18) while the panel's Airmass shading option is on
 * (the default), and the constellation figures are drawn only while
 * its Constellations option is on (the default). On top of all of
 * it, the Sun and the
 * Moon while they are above the horizon, each on while its own
 * panel option is on (both on by default): the Sun as a disc with
 * eight rays in the theme's storm color at its geocentric
 * position (sunRaDec through skyPointRaHours), the Moon as the
 * small phase glyph (drawMoonGlyph with the phase's elongation
 * from moonPhaseInfo) at its topocentric position
 * (moonTopocentric with the observatory's elevation). A day-sky
 * tint - the light theme's pale yellow (SKY_DAY_LIGHT), the dark
 * theme's light blue (SKY_DAY_BLUE), every other theme's day-shade
 * color (THEME.shade.day) - fills the circle while the Sun is up,
 * at daySkyAlpha of the Sun's altitude times daySkyOpacity of the
 * saved theme (40%; two steps, two times SKY_DAY_OPACITY_STEP,
 * darker in the single-color night themes) - full at the horizon
 * and above, gone by -6 deg, so it fades in through the morning
 * civil twilight and out through the evening one - while the
 * panel's Day background option is on (the default). The top-left
 * corner of the canvas
 * carries a small inset of Earth's orbit around the Sun for
 * the view time (drawEarthOrbitInset): a backing disc (the
 * theme's background, a border stroke) of radius 0.2 times
 * the horizon radius, clamped to 34 to 120 px, centered 12 px
 * from the top-left corner, the orbit circle at 0.72 times
 * that radius, the Sun at the center (drawSunSymbol), and the
 * Earth a 5 px dot in the theme's rain color at its
 * heliocentric ecliptic longitude (earthLon, the Sun's true
 * ecliptic longitude plus 180 deg), longitude 0 at the right,
 * growing counterclockwise, as seen from above the north
 * ecliptic pole. Under the
 * slider, a scale bar marks the sun's 0 deg crossings of the range
 * (renderSkyScale), tiered by the range's length in days: within a
 * day, one tick per crossing, its label &mdash; above the tick &mdash;
 * the local time and an up- or down-arrow for rising or setting;
 * under two weeks, the arrows alone; beyond two weeks,
 * non-overlapping dates at the local day boundaries. A dashed line across the meridian (from
 * the northern horizon point through the zenith to the southern
 * one) is drawn while the panel's Meridian option is on (the
 * default), and an X at the zenith while its Zenith option is on
 * (the default). The canvas fills its window: its height is the
 * panel's height minus its header's height (skyHeaderH), read from
 * the layout, so it stays put as the header's rows change; without
 * a manual panel height the canvas starts at 670 px (0.85 times the
 * previous 788 px), above the 200 px floor a manual panel height
 * allows, and it follows the page theme and redraws as the panel
 * resizes.
 *
 * Outputs: the sky canvas drawn at the view time; the slider's
 *     min/max/step/value, the time readout, and the scale bar's
 *     ticks and labels synced to the range and the view time; the
 *     panel's status line shows the loading
 *     or error note while the constellation file is unavailable
 *     (or the range is unusable), else it is cleared; SKY_VIEW set
 *     to the projection (or null while nothing is drawn) and the
 *     star tooltip updated for the mouse's last position if the
 *     mouse is over the canvas.
 */
function drawSky() {
  if (!state.options.sky) {
    SKY_VIEW = null;
    hideSkyStarTip();
    return;
  }
  var el = $("sky-canvas");
  var dpr = window.devicePixelRatio || 1;
  var w = Math.max(320, el.clientWidth || 720);
  var panel = $("sky-panel");
  var ph = parseFloat(panel.style.height);
  var hh = skyHeaderH(panel, el);
  var h = (panel.style.height !== "" && isFinite(ph))
    ? Math.max(200, ph - hh)
    : Math.max(670, (panel.clientHeight || 0) - hh);
  el.style.height = h + "px";
  el.width = Math.max(1, Math.round(w * dpr));
  el.height = Math.max(1, Math.round(h * dpr));
  var ctx = el.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = THEME.bg;
  ctx.fillRect(0, 0, w, h);
  var status = $("sky-status");
  var sr = skyRange();
  var s = sr == null ? null : sr[0];
  var e = sr == null ? null : sr[1];
  if (s == null || e == null || e <= s) {
    SKY_VIEW = null;
    hideSkyStarTip();
    if (status) status.textContent =
      "Sky view: set a usable time range to draw it.";
    return;
  }
  var t = skyTimeMs();
  var slider = $("sky-slider");
  slider.min = String(s);
  slider.max = String(e);
  slider.step = "60000";
  slider.value = String(t);
  var label = $("sky-time-label");
  if (label) {
    var lstSec = Math.round(lstDeg(jdFromUtcMs(t),
                                   state.observatory.lon) / 15 * 3600);
    lstSec %= 86400;
    var tz = resolveTz(state.observatory.timezone);
    var lp = tzParts(tz, t);
    var up = tzParts("UTC", t);
    label.textContent = "Sky time " +
        lp.year + "-" + pad2(lp.month) + "-" + pad2(lp.day) + " " +
        hmsStr(tz, t) + " local, LST " +
        pad2(Math.floor(lstSec / 3600)) + ":" +
        pad2(Math.floor((lstSec % 3600) / 60)) + ":" + pad2(lstSec % 60) +
        ", " + up.year + "-" + pad2(up.month) + "-" + pad2(up.day) + " " +
        hmsStr("UTC", t) + " UT";
  }
  renderSkyScale(s, e);
  if (!SKY_CONSTELLATIONS) {
    SKY_VIEW = null;
    hideSkyStarTip();
    if (status) status.textContent = "Loading constellations\u2026";
    skyConstellations()
        .then(function () {
          if (status) status.textContent = "";
          drawSky();
        })
        .catch(function (err) {
          if (status) status.textContent =
            "Constellation data unavailable: " + errText(err);
        });
    return;
  }
  if (status) status.textContent = "";
  var jd = jdFromUtcMs(t);
  var lat = state.observatory.lat;
  var lon = state.observatory.lon;
  var c = { x: w / 2, y: h / 2 };
  var r = Math.min(w, h) / 2 - 24;
  SKY_VIEW = { c: c, r: r, jd: jd, lat: lat, lon: lon };

  // horizon circle and cardinal labels
  ctx.strokeStyle = THEME.border;
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  ctx.arc(c.x, c.y, r, 0, 2 * Math.PI);
  ctx.stroke();
  ctx.fillStyle = THEME.fg_dim;
  ctx.font = "12px " + FONT;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText("N", c.x, c.y - r - 12);
  ctx.fillText("S", c.x, c.y + r + 12);
  ctx.fillText("E", c.x - r - 12, c.y);
  ctx.fillText("W", c.x + r + 12, c.y);

  // day-sky tint, faded through the civil twilight band (Day on)
  if (state.options.skyDay) {
    var dayA = daySkyAlpha(sunAltitude(jd, lat, lon));
    if (dayA > 0) {
      ctx.save();
      ctx.globalAlpha = dayA * daySkyOpacity(savedTheme);
      ctx.fillStyle = (savedTheme === "light")
        ? SKY_DAY_LIGHT
        : (savedTheme === "dark" ? SKY_DAY_BLUE : THEME.shade.day);
      ctx.beginPath();
      ctx.arc(c.x, c.y, r, 0, 2 * Math.PI);
      ctx.fill();
      ctx.restore();
    }
  }

  // airmass shading beyond the threshold-altitude circle
  if (state.options.skyShade) {
    ctx.beginPath();
    ctx.arc(c.x, c.y, r, 0, 2 * Math.PI);
    ctx.arc(c.x, c.y, r * Math.cos(d2r(altFromAirmass(
        state.options.threshold))), 0, 2 * Math.PI, true);
    ctx.fillStyle = "rgba(140,140,140,0.18)";
    ctx.fill("evenodd");
  }

  // constellation figures, clipped to the circle (Constellations on)
  if (state.options.skyCons) {
    ctx.save();
    ctx.beginPath();
    ctx.arc(c.x, c.y, r, 0, 2 * Math.PI);
    ctx.clip();
    var cons = SKY_CONSTELLATIONS.constellations;
    ctx.globalAlpha = 0.85;
    ctx.strokeStyle = THEME.fg_dim;
    ctx.lineWidth = 1;
    for (var ci = 0; ci < cons.length; ci++) {
      var cn = cons[ci];
      for (var li = 0; li < cn.lines.length; li++) {
        var seg = cn.lines[li];
        var sp = skySegment(seg[0], seg[1], seg[2], seg[3], jd, lat, lon,
                            c, r);
        if (!sp) continue;
        ctx.beginPath();
        ctx.moveTo(sp.a.x, sp.a.y);
        ctx.lineTo(sp.b.x, sp.b.y);
        ctx.stroke();
      }
      var lab = skyPoint(cn.label[0], cn.label[1], jd, lat, lon, c, r);
      if (lab.alt >= 0) {
        ctx.fillStyle = THEME.fg_dim;
        ctx.font = "11px " + FONT;
        ctx.fillText(cn.name, lab.x, lab.y);
      }
    }
    var stars = SKY_CONSTELLATIONS.stars;
    ctx.fillStyle = THEME.fg;
    for (var hip in stars) {
      var st = skyPoint(stars[hip][0], stars[hip][1], jd, lat, lon, c, r);
      if (st.alt < 0) continue;
      var rad = Math.max(1, Math.min(3, 3.2 - 0.22 * stars[hip][2]));
      ctx.beginPath();
      ctx.arc(st.x, st.y, rad, 0, 2 * Math.PI);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
    ctx.restore();
  }

  // meridian line (Meridian on): dashed, north through zenith to south
  if (state.options.skyMeridian) {
    ctx.save();
    ctx.strokeStyle = THEME.fg_dim;
    ctx.lineWidth = 1;
    ctx.setLineDash([6, 4]);
    ctx.beginPath();
    ctx.moveTo(c.x, c.y - r);
    ctx.lineTo(c.x, c.y + r);
    ctx.stroke();
    ctx.restore();
  }

  // zenith mark (Zenith on): an X at the center
  if (state.options.skyZenith) {
    ctx.save();
    ctx.strokeStyle = THEME.fg;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(c.x - 6, c.y - 6);
    ctx.lineTo(c.x + 6, c.y + 6);
    ctx.moveTo(c.x + 6, c.y - 6);
    ctx.lineTo(c.x - 6, c.y + 6);
    ctx.stroke();
    ctx.restore();
  }

  // workspace targets on top
  ctx.font = "12px " + FONT;
  for (var ti = 0; ti < state.objects.length; ti++) {
    var obj = state.objects[ti];
    if (obj.hidden === true) continue;  // hidden targets stay out of the sky view
    var co2;
    try { co2 = objCoords(obj, t); } catch (err) { continue; }
    var tp = skyPoint(co2.raDeg, co2.dec, jd, lat, lon, c, r);
    var name = obj.name || ("target " + (ti + 1));
    if (tp.alt >= 0) {
      if (obj.kind === "reference") {
        ctx.strokeStyle = obj.color;
        ctx.lineWidth = 1.5;
        ctx.strokeRect(tp.x - 3.5, tp.y - 3.5, 7, 7);
      } else {
        ctx.fillStyle = obj.color;
        ctx.beginPath();
        ctx.arc(tp.x, tp.y, 4, 0, 2 * Math.PI);
        ctx.fill();
      }
      ctx.textAlign = "left";
      ctx.fillText(name, tp.x + 7, tp.y - 7);
    } else {
      var nxt = skyNextCrossing(co2.raDeg, co2.dec, jd, lat, lon);
      if (!nxt) continue;
      ctx.globalAlpha = 0.35;
      var bx = c.x - 1.1 * r * Math.sin(d2r(nxt.azDeg));
      var by = c.y - 1.1 * r * Math.cos(d2r(nxt.azDeg));
      if (obj.kind === "reference") {
        ctx.strokeStyle = obj.color;
        ctx.lineWidth = 1.5;
        ctx.strokeRect(bx - 3.5, by - 3.5, 7, 7);
      } else {
        ctx.fillStyle = obj.color;
        ctx.beginPath();
        ctx.arc(bx, by, 4, 0, 2 * Math.PI);
        ctx.fill();
      }
      ctx.textAlign = "left";
      ctx.fillText(name, bx + 7, by - 7);
      ctx.globalAlpha = 1;
    }
  }
  // the Sun and the Moon, each on while its own option is on
  if (state.options.skySun) {
    var sun2 = sunRaDec(jd);
    var sp2 = skyPointRaHours(sun2.raH, sun2.dec, jd, lat, lon, c, r);
    if (sp2.alt >= 0) drawSunSymbol(ctx, sp2.x, sp2.y);
  }
  if (state.options.skyMoon) {
    var mo = moonTopocentric(jd, lat, lon,
                             state.observatory.elevation_m);
    var mp = skyPointRaHours(mo.raH, mo.dec, jd, lat, lon, c, r);
    if (mp.alt >= 0)
      drawMoonGlyph(ctx, mp.x, mp.y, 6,
                    moonPhaseInfo(jd).elongDeg);
  }
  // Earth's orbit around the Sun: the small top-left corner inset
  drawEarthOrbitInset(ctx, jd);
  if (__skyMouse) updateSkyStarTip(__skyMouse.x, __skyMouse.y);
}
// The solar radius and the parsec, m, for the radius the fit
// derives from the parallax (astropy constants).
var SED_R_SUN_M = 6.957e8;
var SED_PC_M = 3.085677581e16;

/**
 * The Vega zero-point flux per band, in W m^-2 um^-1.
 *
 * F_lambda,0 = F_nu,0 c / lambda_p^2, with lambda_p the band's
 * pivot wavelength in SED_VEGA_ZEROPOINTS and F_nu,0 its Vega zero
 * point in W m^-2 Hz^-1: for U-I, the AB anchor
 * (SED_AB_ANCHOR_JY, 3631 Jy) scaled by 10^(-0.4 * (the AB_nu
 * offset plus Vega's own V magnitude, SED_VEGA_V_MAG)); for J-H-K,
 * the 2MASS zero point in Jy (1 Jy = 1e-26 W m^-2 Hz^-1).
 *
 * @param {string} band - Band name.
 * @returns {?number} The zero-point flux density in W m^-2 um^-1, or
 *     null when the band has no Vega zero point listed (every band
 *     other than U, B, V, R, I, J, H, K).
 */
function sedFluxZeroUm(band) {
  var z = SED_VEGA_ZEROPOINTS[band];
  if (!z) return null;
  var jy = (z.jy != null)
      ? z.jy
      : SED_AB_ANCHOR_JY *
        Math.pow(10, -0.4 * (z.zp + SED_VEGA_V_MAG));
  var lam = z.um * 1e-6;  // m
  return jy * 1e-26 * SED_C_MS / (lam * lam) * 1e-6;
}

/**
 * The SED plot's y value for one band in the given units.
 *
 * In the magnitude units this is the magnitude itself; in the flux
 * units it is the band's Vega zero point scaled by 10^(-0.4 * mag),
 * in W m^-2 um^-1 for "flux" (F_lambda) and W m^-2 for "fluxlam"
 * (lambda F_lambda, multiplied by the effective wavelength).
 *
 * @param {{band: string, um: ?number, mag: number}} b - A row from
 *     sedBands.
 * @param {string} units - "mag", "flux", or "fluxlam".
 * @param {number} [mag] - The magnitude to convert; defaults to the
 *     row's own (used for the error-bar ends at mag +/- err).
 * @returns {number} The plotted y value.
 */
function sedYVal(b, units, mag) {
  mag = (mag === undefined) ? b.mag : mag;
  if (units === "mag") return mag;
  var f = sedFluxZeroUm(b.band) * Math.pow(10, -0.4 * mag);
  return (units === "fluxlam") ? f * b.um : f;
}

/**
 * The SED axis title for the given units.
 *
 * @param {string} units - "mag", "flux", or "fluxlam".
 * @returns {string} "Magnitude", "F_lambda (W m^-2 um^-1)", or
 *     "lambda F_lambda (W m^-2)", with the Greek letters and
 *     superscripts.
 */
function sedUnitsYLabel(units) {
  if (units === "flux")
    return "F\u03bb (W m\u207b\u00b2 \u00b5m\u207b\u00b9)";
  if (units === "fluxlam") return "\u03bbF\u03bb (W m\u207b\u00b2)";
  return "Magnitude";
}

// Superscript glyphs for the 10^e part of the flux grid labels.
var SED_SUP = { 0: "\u2070", 1: "\u00b9", 2: "\u00b2", 3: "\u00b3",
                4: "\u2074", 5: "\u2075", 6: "\u2076", 7: "\u2077",
                8: "\u2078", 9: "\u2079", "-": "\u207b" };

/**
 * The scientific label of one flux grid tick.
 *
 * @param {number} mantissa - Mantissa digit (1, 2, or 5).
 * @param {number} exp - Exponent of the power of ten.
 * @returns {string} The mantissa, the multiplication sign, "10", and
 *     the exponent as superscripts.
 */
function sedSciLabel(mantissa, exp) {
  var out = mantissa + "\u00d710";
  String(exp).split("").forEach(function (ch) { out += SED_SUP[ch]; });
  return out;
}

/**
 * Sort a Simbad photometry map into SED rows by wavelength.
 *
 * @param {Object} fluxes - The record's fluxes: band name to an
 *     object {value: number, err: ?number, ref: ?string} whose value
 *     is the magnitude, err the magnitude uncertainty, and ref the
 *     bibliography code after the error brackets and quality letter
 *     (null where the record lacks one); value or err may be null
 *     (a band without a magnitude is skipped).
 * @returns {Array} One {band, um, mag, err, ref} per band, sorted by um
 *     ascending; um is the effective wavelength in um from
 *     SED_BAND_WAVELENGTHS or null for a band it lacks, which sorts
 *     after the known bands, alphabetically.
 */
function sedBands(fluxes) {
  var out = [];
  for (var band in fluxes) {
    var f = fluxes[band];
    if (!isFinite(f.value)) continue;
    out.push({ band: band,
      um: (band in SED_BAND_WAVELENGTHS) ? SED_BAND_WAVELENGTHS[band] : null,
      mag: f.value, err: f.err,
      ref: f.ref != null ? f.ref : null });
  }
  out.sort(function (a, b) {
    if (a.um == null && b.um == null) return a.band < b.band ? -1 : 1;
    if (a.um == null) return 1;
    if (b.um == null) return -1;
    return a.um - b.um;
  });
  return out;
}

/**
 * The least-squares scaling of one grid model to the target's
 * usable bands.
 *
 * The scaling N = (R/d)^2 minimizing chi^2 = sum w (F - N M)^2
 * over the usable bands (sedModelFit's filter), each weight, band
 * flux, and model flux as there; a band with a stated positive
 * error carries the weight 1/sigma_F^2, sigma_F = ln(10) * 0.4 *
 * F * sigma_mag, and the equal weight 1 otherwise, the only
 * weight in play where eqWeight is true (the single-error
 * fallback) or none of the usable bands states an error; sigmaN
 * is its standard deviation, 1/sqrt(sum w M^2).
 *
 * @param {string} key - The grid model key ("TeffK-logg").
 * @param {Array} usable - The target's usable U-K bands
 *     (sedModelFit).
 * @param {boolean} eqWeight - Fit every usable band at the equal
 *     weight 1, ignoring the stated errors (sedModelFit's
 *     single-error fallback).
 * @returns {{N: number, sigmaN: number, chi2: number}} The
 *     scaling, its standard deviation, and the chi^2 at the
 *     minimum.
 */
function sedFitKey(key, usable, eqWeight) {
  var model = SED_MODEL_GRID.models[key];
  var nF = 0, nM = 0;
  usable.forEach(function (b) {
    var f = sedFluxZeroUm(b.band) * Math.pow(10, -0.4 * b.mag);
    var m = model.band_flux["UBVRIJHK".indexOf(b.band)];
    var sf = Math.LN10 * 0.4 * f * b.err;
    var w = (eqWeight || b.err == null || !isFinite(b.err)
             || b.err <= 0) ? 1 : 1 / (sf * sf);
    nF += w * f * m; nM += w * m * m;
  });
  var n = nF / nM, sigmaN = Math.sqrt(1 / nM);
  var chi2 = 0;
  usable.forEach(function (b) {
    var f = sedFluxZeroUm(b.band) * Math.pow(10, -0.4 * b.mag);
    var m = model.band_flux["UBVRIJHK".indexOf(b.band)];
    var sf = Math.LN10 * 0.4 * f * b.err;
    var w = (eqWeight || b.err == null || !isFinite(b.err)
             || b.err <= 0) ? 1 : 1 / (sf * sf);
    chi2 += w * Math.pow(f - n * m, 2);
  });
  return { N: n, sigmaN: sigmaN, chi2: chi2 };
}

/**
 * Fit a scaled model spectrum to a target's U-K photometry.
 *
 * The fit finds the one scaling N = (R/d)^2 minimizing
 * chi^2 = sum w (F - N M)^2 over the target's U-K bands: those
 * with a stated positive magnitude error, weighted by their
 * error, where two or more state one; where one or none does,
 * all of them equally weighted (the single stated error
 * ignored), with the observed band flux F
 * the band's Vega zero point (sedFluxZeroUm) scaled by
 * 10^(-0.4 * mag) and the weight w = 1/sigma_F^2, sigma_F =
 * ln(10) * 0.4 * F * sigma_mag (sedFitKey). The model is the one of
 * every SED_MODEL_GRID model minimizing that chi^2 (the grid
 * search, run cool to hot and low to high log g, a tie keeping the
 * cooler, lower log g model). With a stated parallax the distance
 * d = 1000/plx (pc) and the stellar radius R = d sqrt(N) are
 * derived, the radius error combining the N and distance errors.
 *
 * @param {Array} bands - Rows from sedBands.
 * @param {?number} plxMas - The parallax in mas (obj.plx), or null.
 * @param {?number} plxErrMas - The parallax error in mas
 *     (obj.plxErr), or null.
 * @returns {{ok: boolean, ...}} ok true with the fit: key (the
 *     grid model key "TeffK-logg"), family, teffK (K), logg,
 *     bandsUsed (band letters, wavelength order), dof (n-1), N and
 *     sigmaN, chi2, and dPc (pc) plus sigmaDPc, rSun (solar radii)
 *     plus sigmaRSun, each null where no parallax / no parallax
 *     error is stated; ok false with the explanation text otherwise
 *     (no U-K photometry at all, a single U-K magnitude, or the
 *     model grid not yet loaded; sedModelGrid).
 */
function sedModelFit(bands, plxMas, plxErrMas) {
  if (!SED_MODEL_GRID)
    return { ok: false, text: "Model grid unavailable." };
  var uk = bands.filter(function (b) {
    return "UBVRIJHK".indexOf(b.band) >= 0 && isFinite(b.mag);
  }).sort(function (a, b) { return a.um - b.um; });
  var withErr = uk.filter(function (b) {
    return b.err != null && isFinite(b.err) && b.err > 0;
  });
  var usable = (withErr.length >= 2) ? withErr : uk;
  var eqWeight = (withErr.length < 2);
  if (!uk.length)
    return { ok: false,
             text: "No U\u2013K photometry; no fit." };
  if (usable.length === 1)
    return { ok: false,
             text: "Only one U\u2013K magnitude; need at least "
                   + "two for a fit." };
  var keys = Object.keys(SED_MODEL_GRID.models).sort(function (a, b) {
    var pa = a.split("-"), pb = b.split("-");
    var ta = parseInt(pa[0], 10) - parseInt(pb[0], 10);
    return (ta !== 0) ? ta
        : parseFloat(pa[1]) - parseFloat(pb[1]);
  });
  var best = null, bestChi2 = Infinity;
  keys.forEach(function (k) {
    var c = sedFitKey(k, usable, eqWeight);
    if (c.chi2 < bestChi2) { bestChi2 = c.chi2; best = k; }
  });
  var c = sedFitKey(best, usable, eqWeight);
  var model = SED_MODEL_GRID.models[best];
  var out = { ok: true, key: best,
              family: model.family,
              teffK: model.teff_k, logg: model.logg,
              bandsUsed: usable.map(function (b) { return b.band; }),
              dof: usable.length - 1,
              N: c.N, sigmaN: c.sigmaN, chi2: c.chi2 };
  if (isFinite(plxMas) && plxMas > 0) {
    var dPc = 1000 / plxMas;
    var sigmaDPc = (isFinite(plxErrMas) && plxErrMas > 0)
        ? dPc * plxErrMas / plxMas : null;
    var rSun = dPc * SED_PC_M * Math.sqrt(c.N) / SED_R_SUN_M;
    var varR = 0.25 * Math.pow(c.sigmaN / c.N, 2);
    if (sigmaDPc != null) varR += Math.pow(sigmaDPc / dPc, 2);
    out.dPc = dPc;
    out.sigmaDPc = sigmaDPc;
    out.rSun = rSun;
    out.sigmaRSun = rSun * Math.sqrt(varR);
  }
  return out;
}

/**
 * The fitted model spectrum of one target, or null.
 *
 * The fit (sedModelFit) on the target's stored record and the
 * model's flux curve; null when the target's U-K photometry gives
 * no usable fit.
 *
 * @param {Object} obj - A state target (fluxes, plx, plxErr).
 * @returns {?{fit: Object, curve: Array}} The fit result and the
 *     model curve (41 [um, flux] pairs), or null.
 */
function sedModelForObj(obj) {
  if (!obj) return null;
  var fit = sedModelFit(sedBands(obj.fluxes),
                        obj.plx, obj.plxErr);
  if (!fit.ok) return null;
  return { fit: fit, curve: SED_MODEL_GRID.models[fit.key].curve };
}

/**
 * The fitted model's synthetic photometry per band, in magnitudes.
 *
 * For each of the eight U-K bands, the model magnitude
 * -2.5 log10(N * M_band / F_band): the fit scaling N (fit.N,
 * N = (R/d)^2) times the grid model's per-band flux M_band (the
 * model's band_flux, W m^-2 um^-1 per unit stellar surface area),
 * over the band's Vega zero-point flux density F_band
 * (sedFluxZeroUm), so the values are in the same Vega system as
 * the record's magnitudes.
 *
 * @param {?{fit: Object, curve: Array}} model - The result of
 *     sedModelForObj for one target, or null when its photometry
 *     gives no usable fit.
 * @returns {Object} The band letters U, B, V, R, I, J, H, K
 *     mapped to the model's magnitude in each band, empty when
 *     model is null.
 */
function sedModelMags(model) {
  var out = {};
  if (!model) return out;
  var bands = "UBVRIJHK";
  var flux = SED_MODEL_GRID.models[model.fit.key].band_flux;
  for (var i = 0; i < bands.length; i++) {
    out[bands.charAt(i)] = -2.5 * Math.log10(
        model.fit.N * flux[i] / sedFluxZeroUm(bands.charAt(i)));
  }
  return out;
}

/**
 * The fitted grid model's per-band flux density for one band.
 *
 * The model's band_flux entry for a U-K band, in W m^-2 um^-1
 * per unit stellar surface area; multiply by the fit scaling N
 * to reach the target's system (as the point hover's flux lines
 * do, sedTooltipText).
 *
 * @param {string} key - The grid model key ("TeffK-logg").
 * @param {string} band - A band letter.
 * @returns {?number} The model flux in W m^-2 um^-1 per unit
 *     stellar surface area, or null when the band is not one of
 *     U, B, V, R, I, J, H, K.
 */
function sedModelBandFlux(key, band) {
  var i = "UBVRIJHK".indexOf(band);
  if (i < 0) return null;
  return SED_MODEL_GRID.models[key].band_flux[i];
}

/**
 * The fitted model curve of one target, or null.
 *
 * Convenience wrapper over sedModelForObj for callers that only
 * draw the curve.
 *
 * @param {Object} obj - A state target (fluxes, plx, plxErr).
 * @returns {?Array} The model curve ([um, flux] pairs; um in um,
 *     flux in W m^-2 um^-1 per unit stellar surface area), or null.
 */
function sedModelCurve(obj) {
  var m = sedModelForObj(obj);
  return m ? m.curve : null;
}

/**
 * The one-line reason a target with photometry carries no model
 * curve.
 *
 * Empty when the target has no stored photometry or its fit is
 * available (sedModelForObj); otherwise the fit's own explanation
 * (sedModelFit).
 *
 * @param {Object} obj - A state target (fluxes, plx, plxErr).
 * @returns {string} The note, or "" when nothing to say.
 */
function sedModelNoteForObj(obj) {
  if (!obj || !(obj.fluxes && Object.keys(obj.fluxes).length))
    return "";
  if (sedModelForObj(obj)) return "";
  return sedModelFit(sedBands(obj.fluxes), obj.plx,
                     obj.plxErr).text;
}

/**
 * The one-line status of the model fit for the SED panel.
 *
 * ok false gives the fit's explanation. ok true names the model and
 * the fit (chi^2/dof, the bands used, N) and, where a parallax was
 * used, the derived radius with its error and the distance; the
 * prefix is "Model spectrum (Teff, log g fitted):". The line is
 * identical in every plot unit (the model plots in the panel's
 * units; sedModelStatusText's callers no longer pass one).
 *
 * @param {Object} fit - A sedModelFit result.
 * @returns {string} The status line.
 */
function sedModelStatusText(fit) {
  if (!fit.ok) return fit.text;
  var t = ("Model spectrum (Teff, log g fitted): " + fit.family +
      " " + fit.teffK + " K (log g " + fit.logg.toFixed(1) +
      ", [Fe/H] 0.0); \u03c7\u00b2/dof " +
      (fit.chi2 / fit.dof).toFixed(2) + "/" + fit.dof +
      " over " + fit.bandsUsed.join(", ") +
      "; N = (R/d)\u00b2 = " + fit.N.toExponential(3));
  if (fit.rSun != null) {
    t += "; R = " + fit.rSun.toFixed(2) + " \u00b1 " +
        fit.sigmaRSun.toFixed(2) + " R\u2299 (d = " +
        fit.dPc.toFixed(2) +
        (fit.sigmaDPc != null
           ? " \u00b1 " + fit.sigmaDPc.toFixed(2) : "") +
        " pc)";
  }
  return t;
}

/**
 * The target-detail rows the model fit adds after the SpT row.
 *
 * A fit: Model (the grid model), Fit (chi^2/dof and the bands
 * used), and, with a parallax, Radius (model) rows. A failed fit
 * with no stored photometry and no stated type: no rows; a failed
 * fit otherwise: one Model row with the explanation.
 *
 * @param {Object} obj - A state target (fluxes, plx, plxErr).
 * @returns {Array} One [label, text] row per entry.
 */
function sedModelDetailRows(obj) {
  if (!obj) return [];
  var fit = sedModelFit(sedBands(obj.fluxes),
                        obj.plx, obj.plxErr);
  if (fit.ok) {
    var rows = [
      ["Model", fit.family + " " + fit.teffK +
                " K (log g " + fit.logg.toFixed(1) +
                ", [Fe/H] 0.0)"],
      ["Fit", "\u03c7\u00b2/dof = " +
        (fit.chi2 / fit.dof).toFixed(2) + "/" + fit.dof +
        " over " + fit.bandsUsed.join(", ")]
    ];
    if (fit.rSun != null) {
      rows.push(["Radius (model)",
        fit.rSun.toFixed(2) + " \u00b1 " +
        fit.sigmaRSun.toFixed(2) + " R\u2299 (d = " +
        fit.dPc.toFixed(2) +
        (fit.sigmaDPc != null
           ? " \u00b1 " + fit.sigmaDPc.toFixed(2) : "") +
        " pc)"]);
    }
    return rows;
  }
  var hasFluxes = !!(obj.fluxes && Object.keys(obj.fluxes).length);
  if (!hasFluxes && !obj.spec) return [];
  return [["Model", fit.text]];
}

// Manual height of the SED canvas in px; null means the
// proportional height (half the canvas width, clamped), mirroring
// the airmass plot's chartSizeH and proportional height.
var sedSizeH = null;
var SED_CHART_MIN_H = 160, SED_CHART_MAX_H = 560;  // bounds, px

/**
 * Prepare the SED canvas for drawing at the device pixel ratio.
 *
 * Mirrors sizeCanvas for the airmass plot: the canvas height is the
 * manual height when set (a drag on the SED window's bottom edge or
 * corner, or on the strip under the plot, sets it), else half the
 * canvas width clamped to the
 * proportional bounds; the canvas's height style is written to
 * match, the backing store is set to the width and height times the
 * device pixel ratio (600 by 300 when the pane is hidden), the
 * canvas cleared to the background, and the 2D context scaled so one
 * CSS pixel is one unit.
 *
 * @param {CanvasElement} [canvas] - The canvas to size; defaults to
 *     #sed-chart.
 * @param {number} [manualH] - A manual height in px that
 *     overrides the stored manual height (sedSizeH) for this
 *     sizing; the per-target canvases in the All targets
 *     (separate) view pass their section's own height (sedSizeH
 *     stores only the single-target plot's). null or omitted
 *     uses sedSizeH, then the proportional height.
 * @returns {CanvasRenderingContext2D} The cleared, scaled context.
 */
function sizeSedCanvas(canvas, manualH) {
  canvas = canvas || $("sed-chart");
  var dpr = window.devicePixelRatio || 1;
  var w = canvas.clientWidth || 600;
  var mh = (manualH != null) ? manualH : sedSizeH;
  var h = (mh != null) ? mh
    : Math.round(Math.min(SED_CHART_MAX_H,
                          Math.max(SED_CHART_MIN_H, w * 0.5)));
  canvas.style.height = h + "px";
  canvas.width = Math.max(1, Math.round(w * dpr));
  canvas.height = Math.max(1, Math.round(h * dpr));
  var ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.fillStyle = THEME.bg;
  ctx.fillRect(0, 0, w, h);
  return ctx;
}

/**
 * The canvas whose client height is the baseline for a manual SED
 * resize.
 *
 * The All targets (separate) choice hides the main canvas, so the
 * baseline is the first per-target canvas instead.
 *
 * @returns {CanvasElement} The main canvas, or the first
 *     separate-view canvas when that choice is active.
 */
function sedResizeBase() {
  if (state.options.sedTarget === "separate" && sedSeparateSections.length)
    return sedSeparateSections[0].canvas;
  return $("sed-chart");
}

/**
 * Fit the SED axis ranges to the plotted bands in the given units.
 *
 * The wavelength (log) range runs from 0.8x to 1.2x of the plotted
 * wavelengths. In the magnitude units the magnitude range is widened
 * by a fifth of its span on each side; a span under 0.5 mag is first
 * widened to 0.5, so a single plotted point still has room. In the
 * flux units only the Vega-calibrated bands set the range (the others
 * do not plot), and the flux range gets the same 0.8x to 1.2x
 * headroom, multiplicatively.
 *
 * @param {Array} plot - Bands with a known effective wavelength,
 *     rows from sedBands.
 * @param {string} [units] - "mag" (the default), "flux", or
 *     "fluxlam".
 * @param {Array} [modelSeries] - Fitted models, one
 *     {curve, N, mags} per target (curve the model's [um, flux]
 *     pairs, N the fitted scaling, mags the model's synthetic
 *     magnitudes, sedModelMags); in the magnitude units all of a
 *     model's synthetic magnitudes extend the y bounds (the model
 *     diamonds plot only at the target's own bands), while in the
 *     flux units the model's y values (N times the flux, times um
 *     for "fluxlam") do; the wavelength bounds stay data-based in
 *     either case.
 * @returns {{umin: number, umax: number, gmin: number,
 *            gmax: number}|null} Wavelength bounds in um and y
 *     bounds (magnitude or flux) with the padding above; null in the
 *     flux units when no band has a Vega zero point.
 */
function sedPlotRange(plot, units, modelSeries) {
  units = units || "mag";
  if (units !== "mag")
    plot = plot.filter(function (b) {
      return sedFluxZeroUm(b.band) != null; });
  if (!plot.length) return null;
  var umin = Infinity, umax = -Infinity, gmin = Infinity, gmax = -Infinity;
  plot.forEach(function (b) {
    umin = Math.min(umin, b.um); umax = Math.max(umax, b.um);
    var y = (units === "mag") ? b.mag : sedYVal(b, units);
    gmin = Math.min(gmin, y); gmax = Math.max(gmax, y);
  });
  if (modelSeries) {
    modelSeries.forEach(function (ms) {
      if (units === "mag") {
        var mags = ms.mags || {};
        Object.keys(mags).forEach(function (b) {
          gmin = Math.min(gmin, mags[b]);
          gmax = Math.max(gmax, mags[b]);
        });
      } else {
        ms.curve.forEach(function (pt) {
          var y = (units === "fluxlam") ? ms.N * pt[1] * pt[0]
                                         : ms.N * pt[1];
          gmin = Math.min(gmin, y); gmax = Math.max(gmax, y);
        });
      }
    });
  }
  umin *= 0.8; umax *= 1.2;
  if (units === "mag") {
    var span = gmax - gmin;
    if (span < 0.5) span = 0.5;
    gmin -= 0.2 * span;
    gmax += 0.2 * span;
  } else {
    gmin *= 0.8;
    gmax *= 1.2;
  }
  return { umin: umin, umax: umax, gmin: gmin, gmax: gmax };
}

/**
 * Draw the SED plot's frame, grid, and tick labels.
 *
 * The frame is the plot rectangle; the magnitude grid uses steps of
 * 0.1, 0.2, 0.5, 1, 2, or 5 (the largest that keeps six or fewer
 * lines); in the log mode the grid is a mantissa set per decade
 * (1-2-5, then 1-5, then 1 alone, taking the first set that keeps
 * six or fewer lines, else the last), labeled in scientific
 * notation (sedSciLabel); the wavelength ticks are the 0.3-20 um
 * series that fall inside the range (the range itself when fewer
 * than two of the series fall in); the bottom title is
 * "Wavelength (um)" and the rotated left title is yLabel.
 *
 * @param {CanvasRenderingContext2D} ctx - The 2D context to draw on.
 * @param {number} w - Canvas width, CSS px.
 * @param {number} h - Canvas height, CSS px.
 * @param {Object} m - Margins {l, r, t, b}, CSS px.
 * @param {{umin: number, umax: number, gmin: number,
 *          gmax: number}} r - Bounds from sedPlotRange.
 * @param {string} yLabel - Rotated title of the left axis.
 * @param {boolean} [logY] - Plot the left axis logarithmically with
 *     the mantissa grid (the flux units); the default is the linear
 *     magnitude axis.
 * @returns {{X: function, Y: function}} Coordinate maps from um to
 *     px and from magnitude (or flux in the log mode) to px inside
 *     the plot rectangle.
 */
function sedAxes(ctx, w, h, m, r, yLabel, logY) {
  var pw = w - m.l - m.r, ph = h - m.t - m.b;
  var lmin = Math.log(r.umin), lmax = Math.log(r.umax);
  var X = function (um) {
    return m.l + (Math.log(um) - lmin) / (lmax - lmin) * pw;
  };
  var Y = logY ? function (g) {
      var lg = Math.log(g);
      return m.t + (Math.log(r.gmax) - lg) /
          (Math.log(r.gmax) - Math.log(r.gmin)) * ph;
    } : function (g) {
      return m.t + (r.gmax - g) / (r.gmax - r.gmin) * ph;
    };
  ctx.strokeStyle = THEME.border;
  ctx.strokeRect(m.l, m.t, pw, ph);
  ctx.fillStyle = THEME.fg_dim;
  ctx.textAlign = "right";
  if (logY) {
    var mants = [[1, 2, 5], [1, 5], [1]];
    var kmin = Math.floor(Math.log(r.gmin) / Math.LN10);
    var kmax = Math.ceil(Math.log(r.gmax) / Math.LN10);
    var ticks = [];
    for (var mi = 0; mi < mants.length; mi++) {
      ticks = [];
      for (var k = kmin; k <= kmax; k++)
        mants[mi].forEach(function (mn) {
          var t = mn * Math.pow(10, k);
          if (t >= r.gmin && t <= r.gmax)
            ticks.push({ v: t, l: sedSciLabel(mn, k) });
        });
      if (ticks.length <= 6) break;
    }
    ticks.forEach(function (t) {
      var gy = Y(t.v);
      ctx.beginPath();
      ctx.moveTo(m.l, gy);
      ctx.lineTo(m.l + pw, gy);
      ctx.stroke();
      ctx.fillText(t.l, m.l - 4, gy + 4);
    });
  } else {
    var span = r.gmax - r.gmin;
    var step = [0.1, 0.2, 0.5, 1, 2, 5]
        .filter(function (st) { return span / st <= 6; })[0];
    if (step === undefined) step = 5;
    for (var g = Math.ceil(r.gmin / step) * step;
         g <= r.gmax + 1e-9; g += step) {
      var gy = Y(g);
      ctx.beginPath();
      ctx.moveTo(m.l, gy);
      ctx.lineTo(m.l + pw, gy);
      ctx.stroke();
      ctx.fillText(g.toFixed(step < 1 ? 1 : 0), m.l - 4, gy + 4);
    }
  }
  var ticks = [0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 1, 2, 3, 5, 10, 20]
      .filter(function (t) { return t >= r.umin && t <= r.umax; });
  if (ticks.length < 2) ticks = [r.umin, r.umax];
  ctx.textAlign = "center";
  ticks.forEach(function (t) {
    var tx = X(t);
    ctx.beginPath();
    ctx.moveTo(tx, m.t + ph);
    ctx.lineTo(tx, m.t + ph - 4);
    ctx.stroke();
    ctx.fillText(t < 1 ? t.toFixed(1) : String(t), tx, m.t + ph + 14);
  });
  ctx.fillStyle = THEME.fg;
  ctx.fillText("Wavelength (\u00b5m)", m.l + pw / 2, h - 6);
  ctx.save();
  ctx.translate(12, m.t + ph / 2);
  ctx.rotate(-Math.PI / 2);
  ctx.fillText(yLabel, 0, 0);
  ctx.restore();
  return { X: X, Y: Y };
}

/**
 * Draw the SED plot of the given bands on the SED canvas.
 *
 * Each band with a known effective wavelength is a filled circle in
 * the target's color at its wavelength (logarithmic axis) and
 * magnitude (inverted, brighter up), with its uncertainty as a
 * vertical error bar when the record has one and the band name to
 * the right of the point. When the Lines option is on
 * (state.options.sedLines) and two or more points plot, a dashed
 * line in the target's color connects the points in wavelength
 * order, drawn under the points. In the flux units
 * (state.options.sedUnits "flux" or "fluxlam") only the
 * Vega-calibrated bands (U, B, V, R, I, J, H, K) plot, on the
 * logarithmic axis, and a band set without one shows the note
 * naming the eight; where the target carries a fitted model
 * spectrum (model) and the Model fit option (state.options.sedModel)
 * is on, the model plots under the points: faint diamonds at the
 * plotted bands' model magnitudes (joined by a dashed connector) in
 * the magnitude units, its scaled curve in the flux units.
 *
 * The plotted points' canvas coordinates are recorded on the canvas
 * as __sedPts (an empty array when nothing plots), where the point
 * hover tooltip (sedPointAt) reads them.
 *
 * Outputs: the plot on the canvas, and the canvas's __sedPts.
 *
 * @param {Array} bands - Rows from sedBands.
 * @param {string} color - CSS color of the selected target.
 * @param {CanvasElement} [canvas] - The canvas to draw on; defaults
 *     to #sed-chart.
 * @param {{fit: Object, curve: Array}|null} [model] - The target's
 *     sedModelForObj result (or null); while the Model fit option
 *     (state.options.sedModel, or the section's own via opts) is
 *     on, the model plots under the points, clipped to the plot
 *     rectangle, at 45% opacity in the target's color: in the
 *     magnitude units as faint diamonds at the plotted bands' model
 *     magnitudes (sedModelMags), joined by a dashed connector the
 *     Lines option does not gate, and in the flux units as its
 *     scaled curve (N times the model flux per unit surface area);
 *     in the magnitude units its diamonds are also recorded in
 *     __sedPts after the observed points, flagged model, with the
 *     fit's key, family, Teff, log g, and N.
 * @param {{lines: boolean, model: boolean, h: ?number}} [opts] -
 *     Per-section overrides (the All targets (separate) view
 *     passes sedSectionOpts): lines and model gate the dashed
 *     connector and the model curve in place of the panel's
 *     state.options.sedLines / state.options.sedModel, and h is
 *     a manual canvas height (px) that overrides the stored
 *     manual height for this canvas. Omitted uses the panel's
 *     options and the stored manual height.
 * @returns {number} The number of points drawn; 0 when no band has
 *     a known effective wavelength (the canvas then shows a note
 *     when the bands exist but none plots, nothing when they are
 *     empty).
 */
function drawSedCanvas(bands, color, canvas, model, opts) {
  canvas = canvas || $("sed-chart");
  var o = opts || { lines: state.options.sedLines,
                    model: state.options.sedModel, h: null };
  var ctx = sizeSedCanvas(canvas, o.h);
  var w = canvas.clientWidth || 600, h = canvas.clientHeight || 200;
  var units = state.options.sedUnits;
  var fluxMode = units !== "mag";
  var plot = bands.filter(function (b) {
    return b.um != null &&
      (!fluxMode || sedFluxZeroUm(b.band) != null);
  });
  var modelSeries = (model && o.model)
      ? [{ curve: model.curve, N: model.fit.N,
           mags: sedModelMags(model) }] : null;
  var m = { l: 46, r: 14, t: 12, b: 34 };
  var pw = w - m.l - m.r, ph = h - m.t - m.b;
  ctx.font = "11px sans-serif";
  canvas.__sedPts = [];
  if (plot.length === 0) {
    if (bands.length) {
      ctx.fillStyle = THEME.fg_dim;
      ctx.textAlign = "center";
      ctx.fillText(fluxMode
        ? "No Vega-calibrated bands (U, B, V, R, I, J, H, K) to plot"
        : "No bands with a known effective wavelength",
                   m.l + pw / 2, m.t + ph / 2);
      ctx.textAlign = "left";
    }
    return 0;
  }
  var a = sedAxes(ctx, w, h, m,
      sedPlotRange(plot, units, modelSeries),
      sedUnitsYLabel(units), fluxMode);
  if (modelSeries) {
    ctx.save();
    ctx.beginPath();
    ctx.rect(m.l, m.t, pw, ph);
    ctx.clip();
    ctx.globalAlpha = 0.45;
    if (units === "mag") {
      var mpts = plot.filter(function (b) {
        return modelSeries[0].mags[b.band] != null; });
      if (mpts.length >= 2) {
        ctx.strokeStyle = color;
        ctx.lineWidth = 1;
        ctx.setLineDash([5, 4]);
        ctx.beginPath();
        mpts.forEach(function (b, i) {
          var x = a.X(b.um), y = a.Y(modelSeries[0].mags[b.band]);
          if (i) ctx.lineTo(x, y);
          else ctx.moveTo(x, y);
        });
        ctx.stroke();
        ctx.setLineDash([]);
      }
      mpts.forEach(function (b) {
        var x = a.X(b.um), y = a.Y(modelSeries[0].mags[b.band]);
        ctx.fillStyle = color;
        ctx.beginPath();
        ctx.moveTo(x, y - 2.5);
        ctx.lineTo(x + 2.5, y);
        ctx.lineTo(x, y + 2.5);
        ctx.lineTo(x - 2.5, y);
        ctx.closePath();
        ctx.fill();
      });
    } else {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      modelSeries[0].curve.forEach(function (pt, i) {
        var yv = (units === "fluxlam")
            ? modelSeries[0].N * pt[1] * pt[0]
            : modelSeries[0].N * pt[1];
        if (i) ctx.lineTo(a.X(pt[0]), a.Y(yv));
        else ctx.moveTo(a.X(pt[0]), a.Y(yv));
      });
      ctx.stroke();
    }
    ctx.restore();
  }
  if (o.lines && plot.length >= 2) {
    ctx.strokeStyle = color;
    ctx.lineWidth = 1;
    ctx.setLineDash([5, 4]);
    ctx.beginPath();
    plot.forEach(function (b, i) {
      var x = a.X(b.um), y = a.Y(sedYVal(b, units));
      if (i) ctx.lineTo(x, y);
      else ctx.moveTo(x, y);
    });
    ctx.stroke();
    ctx.setLineDash([]);
  }
  var pts = [];
  plot.forEach(function (b) {
    var px = a.X(b.um), py = a.Y(sedYVal(b, units));
    if (b.err != null) {
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      var y1 = a.Y(sedYVal(b, units, b.mag - b.err)),
          y2 = a.Y(sedYVal(b, units, b.mag + b.err));
      ctx.beginPath();
      ctx.moveTo(px, y1);
      ctx.lineTo(px, y2);
      ctx.moveTo(px - 3, y1);
      ctx.lineTo(px + 3, y1);
      ctx.moveTo(px - 3, y2);
      ctx.lineTo(px + 3, y2);
      ctx.stroke();
    }
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(px, py, 3.5, 0, 2 * Math.PI);
    ctx.fill();
    ctx.fillStyle = THEME.fg;
    ctx.textAlign = "left";
    ctx.fillText(b.band, px + 6, py + 3);
    pts.push({ x: px, y: py, band: b.band, um: b.um, mag: b.mag,
               err: b.err, ref: b.ref, yval: sedYVal(b, units) });
  });
  if (units === "mag" && modelSeries) {
    plot.forEach(function (b) {
      var mm = modelSeries[0].mags[b.band];
      if (mm != null)
        pts.push({ x: a.X(b.um), y: a.Y(mm), band: b.band, um: b.um,
                   mag: mm, model: true,
                   modelKey: model.fit.key,
                   family: model.fit.family,
                   teffK: model.fit.teffK,
                   logg: model.fit.logg, N: model.fit.N });
    });
  }
  canvas.__sedPts = pts;
  return plot.length;
}

/**
 * Draw several targets' SED plots on the SED canvas.
 *
 * Every plotted band of every series is a filled circle in that
 * series' color at its wavelength and magnitude (no per-point band
 * labels), and the axis ranges fit all series together. When the
 * Lines option is on (state.options.sedLines), each series' points
 * are connected with a dashed line in that series' color (a series
 * with fewer than two plotted bands draws none), under the points.
 * A legend lists each series' label with a color swatch at the top
 * right of the plot. In the flux units (state.options.sedUnits
 * "flux" or "fluxlam") only the Vega-calibrated bands (U, B, V, R,
 * I, J, H, K) plot, on the logarithmic axis. While the Model fit
 * option (state.options.sedModel) is on, each series' fitted model
 * plots under the points at 45% opacity in the series' color:
 * faint diamonds at the series' plotted bands' model magnitudes
 * (joined by a dashed connector) in the magnitude units, its
 * scaled curve in the flux units; in the magnitude units its
 * diamonds also record in __sedPts, flagged model, with the fit's
 * key, family, Teff, log g, N, and the series' label.
 *
 * The plotted points' canvas coordinates are recorded on the canvas
 * as __sedPts (each record carrying its series' label, which the
 * tooltip shows before the band), where the point hover tooltip
 * (sedPointAt) reads them.
 *
 * Outputs: the plot on the canvas, and the canvas's __sedPts.
 *
 * @param {Array} series - One {bands, color, label, modelCurve} per
 *     target; bands are rows from sedBands; modelCurve the target's
 *     sedModelForObj result (null where unavailable), which plots
 *     under the points while the Model fit option
 *     (state.options.sedModel) is on, in the panel's units as
 *     described above.
 * @returns {number} The number of points drawn; 0 when no band has
 *     a known effective wavelength (the canvas then shows a note).
 */
function drawSedMulti(series) {
  var canvas = $("sed-chart");
  var ctx = sizeSedCanvas(canvas);
  var w = canvas.clientWidth || 600, h = canvas.clientHeight || 200;
  var m = { l: 46, r: 14, t: 12, b: 34 };
  var pw = w - m.l - m.r, ph = h - m.t - m.b;
  ctx.font = "11px sans-serif";
  var units = state.options.sedUnits;
  var fluxMode = units !== "mag";
  var plot = [];
  series.forEach(function (sr) {
    sr.bands.forEach(function (b) {
      if (b.um != null &&
          (!fluxMode || sedFluxZeroUm(b.band) != null))
        plot.push({ b: b, color: sr.color, label: sr.label });
    });
  });
  var modelPlot = [];
  series.forEach(function (sr, i) {
    if (sr.modelCurve)
      modelPlot.push({ curve: sr.modelCurve.curve,
                       N: sr.modelCurve.fit.N, color: sr.color,
                       mags: sedModelMags(sr.modelCurve),
                       key: sr.modelCurve.fit.key,
                       family: sr.modelCurve.fit.family,
                       teffK: sr.modelCurve.fit.teffK,
                       logg: sr.modelCurve.fit.logg,
                       label: sr.label, idx: i });
  });
  modelPlot = (modelPlot.length && state.options.sedModel)
      ? modelPlot : null;
  canvas.__sedPts = [];
  if (plot.length === 0) {
    ctx.fillStyle = THEME.fg_dim;
    ctx.textAlign = "center";
    ctx.fillText(fluxMode
      ? "No Vega-calibrated bands (U, B, V, R, I, J, H, K) to plot"
      : "No bands with a known effective wavelength",
                 m.l + pw / 2, m.t + ph / 2);
    ctx.textAlign = "left";
    return 0;
  }
  var a = sedAxes(ctx, w, h, m,
      sedPlotRange(plot.map(function (p) { return p.b; }), units,
                   modelPlot),
      sedUnitsYLabel(units), fluxMode);
  if (modelPlot) {
    ctx.save();
    ctx.beginPath();
    ctx.rect(m.l, m.t, pw, ph);
    ctx.clip();
    ctx.globalAlpha = 0.45;
    modelPlot.forEach(function (ms) {
      if (units === "mag") {
        var mbands = series[ms.idx].bands.filter(function (b) {
          return b.um != null && ms.mags[b.band] != null; });
        if (mbands.length >= 2) {
          ctx.strokeStyle = ms.color;
          ctx.lineWidth = 1;
          ctx.setLineDash([5, 4]);
          ctx.beginPath();
          mbands.forEach(function (b, i) {
            var x = a.X(b.um), y = a.Y(ms.mags[b.band]);
            if (i) ctx.lineTo(x, y);
            else ctx.moveTo(x, y);
          });
          ctx.stroke();
          ctx.setLineDash([]);
        }
        mbands.forEach(function (b) {
          var x = a.X(b.um), y = a.Y(ms.mags[b.band]);
          ctx.fillStyle = ms.color;
          ctx.beginPath();
          ctx.moveTo(x, y - 2.5);
          ctx.lineTo(x + 2.5, y);
          ctx.lineTo(x, y + 2.5);
          ctx.lineTo(x - 2.5, y);
          ctx.closePath();
          ctx.fill();
        });
      } else {
        ctx.strokeStyle = ms.color;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ms.curve.forEach(function (pt, i) {
          var yv = (units === "fluxlam")
              ? ms.N * pt[1] * pt[0] : ms.N * pt[1];
          if (i) ctx.lineTo(a.X(pt[0]), a.Y(yv));
          else ctx.moveTo(a.X(pt[0]), a.Y(yv));
        });
        ctx.stroke();
      }
    });
    ctx.restore();
  }
  if (state.options.sedLines) {
    series.forEach(function (sr) {
      var pts = sr.bands.filter(function (b) { return b.um != null; });
      if (pts.length < 2) return;
      ctx.strokeStyle = sr.color;
      ctx.lineWidth = 1;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      pts.forEach(function (b, i) {
        var x = a.X(b.um), y = a.Y(sedYVal(b, units));
        if (i) ctx.lineTo(x, y);
        else ctx.moveTo(x, y);
      });
      ctx.stroke();
    });
    ctx.setLineDash([]);
  }
  var pts = [];
  plot.forEach(function (p) {
    var b = p.b, px = a.X(b.um), py = a.Y(sedYVal(b, units));
    if (b.err != null) {
      ctx.strokeStyle = p.color;
      ctx.lineWidth = 1;
      var y1 = a.Y(sedYVal(b, units, b.mag - b.err)),
          y2 = a.Y(sedYVal(b, units, b.mag + b.err));
      ctx.beginPath();
      ctx.moveTo(px, y1);
      ctx.lineTo(px, y2);
      ctx.moveTo(px - 3, y1);
      ctx.lineTo(px + 3, y1);
      ctx.moveTo(px - 3, y2);
      ctx.lineTo(px + 3, y2);
      ctx.stroke();
    }
    ctx.fillStyle = p.color;
    ctx.beginPath();
    ctx.arc(px, py, 3.5, 0, 2 * Math.PI);
    ctx.fill();
    pts.push({ x: px, y: py, band: b.band, um: b.um, mag: b.mag,
               err: b.err, ref: b.ref, yval: sedYVal(b, units), label: p.label });
  });
  if (units === "mag" && modelPlot) {
    modelPlot.forEach(function (ms) {
      series[ms.idx].bands.forEach(function (b) {
        var mm = ms.mags[b.band];
        if (b.um != null && mm != null)
          pts.push({ x: a.X(b.um), y: a.Y(mm), band: b.band, um: b.um,
                     mag: mm, model: true, modelKey: ms.key,
                     family: ms.family, teffK: ms.teffK,
                     logg: ms.logg, N: ms.N, label: ms.label });
      });
    });
  }
  if (series.length > 1) {
    var lh = 14, sw = 10;
    var maxw = 0;
    series.forEach(function (sr) {
      maxw = Math.max(maxw, ctx.measureText(sr.label).width);
    });
    var boxW = maxw + sw + 11, boxH = series.length * lh + 6;
    var bx = w - m.r - boxW - 4, by = m.t + 4;
    ctx.globalAlpha = 0.88;
    ctx.fillStyle = THEME.bg;
    ctx.fillRect(bx, by, boxW, boxH);
    ctx.globalAlpha = 1;
    series.forEach(function (sr, i) {
      var ly = by + 3 + i * lh;
      ctx.fillStyle = sr.color;
      ctx.fillRect(bx + 3, ly + 2, sw, 8);
      ctx.fillStyle = THEME.fg;
      ctx.textAlign = "left";
      ctx.fillText(sr.label, bx + sw + 11, ly + 2 + 8);
    });
  }
  canvas.__sedPts = pts;
  return plot.length;
}

/**
 * The SED panel's units note: the flux-unit bands that do not plot.
 *
 * Empty in the magnitude units (every band with a known wavelength
 * plots) and for an empty band set. In the flux units it names the
 * bands that do not plot, each followed by its target's name in
 * parentheses where a parallel labels array is given (the All
 * targets choices, one entry per band row): none of them is
 * Vega-calibrated (the note names U, B, V, R, I, J, H, K), or some
 * are not (the note lists them). The note shows in the line at the
 * panel's bottom (sed-units-note), not in the status line.
 * The omitted bands stay in the table and the CSV export.
 *
 * @param {Array} bands - Rows from sedBands.
 * @param {Array} [labels] - Parallel to bands (bands is sorted by
 *     wavelength, so the entries must follow that order): each
 *     band's target name, shown in parentheses after the band; the
 *     single-target choice gives every entry that one target's
 *     name. Omitted only when no target name is available.
 * @returns {string} The note, or "" when nothing needs saying.
 */
function sedUnitsNote(bands, labels) {
  if ((state.options.sedUnits || "mag") === "mag" || !bands.length)
    return "";
  var omitted = [];
  for (var i = 0; i < bands.length; i++)
    if (sedFluxZeroUm(bands[i].band) == null)
      omitted.push(bands[i].band +
          (labels && labels[i] ? " (" + labels[i] + ")" : ""));
  if (omitted.length === bands.length)
    return "No Vega-calibrated bands (U, B, V, R, I, J, H, K) to "
      + "plot; the bands stay in the table and the CSV export.";
  if (!omitted.length) return "";
  return "No Vega zero point for " + omitted.join(", ") + ".";
}

/**
 * Build the SED table with one row per band.
 *
 * Cells show a dash where the record lacks a wavelength, a model
 * magnitude or flux, or an uncertainty. The flux cells show, in
 * three-significant-figure scientific notation, the record's own
 * F_lambda and lambda F_lambda (sedYVal, a dash where the band has
 * no Vega zero point, or no effective wavelength for lambda
 * F_lambda) and the fitted model's: the fit scaling N times the
 * model's per-band flux (sedModelBandFlux) for F_lambda, times the
 * band's Vega zero-point pivot for lambda F_lambda (a dash where
 * the band is outside U-K or the target has no usable fit). The
 * Reference cell of a named target is a link to the target's CDS
 * Simbad name-search page (new tab), its text the band's reference
 * where the record states one and the word Simbad where it does
 * not; a nameless target's cell is a plain dash.
 *
 * @param {Array} bands - Rows from sedBands.
 * @param {string} name - The target's name, or null or an empty
 *     string when it has none.
 * @param {?{fit: Object, curve: Array}} [model] - The result of
 *     sedModelForObj for the target; omitted or null shows dashes
 *     in the model columns.
 * @returns {HTMLElement} The <table> element, ready to be inserted.
 */
function sedTableEl(bands, name, model) {
  var table = document.createElement("table");
  table.className = "sed-table";
  var head = document.createElement("tr");
  ["Band", "Wavelength (\u00b5m)", "Magnitude", "Model magnitude",
   sedUnitsYLabel("flux"), "Model " + sedUnitsYLabel("flux"),
   sedUnitsYLabel("fluxlam"), "Model " + sedUnitsYLabel("fluxlam"),
   "Uncertainty", "Reference"].forEach(function (text) {
    var th = document.createElement("th");
    th.textContent = text;
    head.appendChild(th);
  });
  table.appendChild(head);
  var mags = sedModelMags(model);
  bands.forEach(function (b) {
    var tr = document.createElement("tr");
    var zf = sedFluxZeroUm(b.band);
    var mbf = model ? sedModelBandFlux(model.fit.key, b.band) : null;
    var mflux = mbf == null ? null : model.fit.N * mbf;
    [b.band, b.um == null ? "-" : String(b.um), String(b.mag),
     mags[b.band] != null ? mags[b.band].toFixed(3) : "-",
     zf == null ? "-" : sedYVal(b, "flux").toExponential(3),
     mflux == null ? "-" : mflux.toExponential(3),
     zf == null || b.um == null ? "-"
         : sedYVal(b, "fluxlam").toExponential(3),
     mflux == null ? "-"
         : (mflux * SED_VEGA_ZEROPOINTS[b.band].um).toExponential(3),
     b.err == null ? "-" : String(b.err)].forEach(function (text) {
      var td = document.createElement("td");
      td.textContent = text;
      tr.appendChild(td);
    });
    var tdRef = document.createElement("td");
    if (name) {
      var a = document.createElement("a");
      a.href = simbadNameUrl(name);
      a.target = "_blank";
      a.rel = "noopener";
      a.textContent = b.ref != null ? b.ref : "Simbad";
      tdRef.appendChild(a);
    } else {
      tdRef.textContent = b.ref != null ? b.ref : "-";
    }
    tr.appendChild(tdRef);
    table.appendChild(tr);
  });
  table.style.display = state.options.sedInfo ? "" : "none";
  sedTables.push(table);
  return table;
}

/**
 * Show or hide the rendered band tables.
 *
 * Every table built since the last panel rebuild (sedTables)
 * takes the checkbox's state (sed-info-chk) without a rebuild,
 * so the toggle never restarts a lookup; the plots are
 * untouched.
 *
 * @param {boolean} on - Show the tables when true, hide them
 *     when false.
 * @returns {undefined} Nothing returned.
 *
 * Outputs: the display style of each table in sedTables.
 */
function sedTablesVisible(on) {
  sedTables.forEach(function (t) {
    t.style.display = on ? "" : "none";
  });
}

/**
 * Fill the SED table area with one row per band.
 *
 * The table is rebuilt from scratch under #sed-table-wrap each call;
 * an empty band list removes it. The table's reference column
 * links to the target's Simbad page when the name is given, and
 * its model columns carry the fitted model's synthetic photometry
 * where model is given.
 *
 * @param {Array} bands - Rows from sedBands.
 * @param {string} name - The target's name, or null or an empty
 *     string when it has none.
 * @param {?{fit: Object, curve: Array}} [model] - The result of
 *     sedModelForObj for the target; omitted or null shows dashes
 *     in the model columns.
 */
function renderSedTable(bands, name, model) {
  var wrap = $("sed-table-wrap");
  while (wrap.children.length) wrap.removeChild(wrap.children[0]);
  sedTables.length = 0;
  if (!bands.length) return;
  wrap.appendChild(sedTableEl(bands, name, model));
}

/**
 * Build the CSV download of a target's photometry.
 *
 * The header lines carry the target name, its coordinates as the
 * page shows them, the photometry source, the fitted model where
 * the target has a usable fit (a # Model: line: sedModelStatusText
 * with the prefix renamed, naming the model, chi^2/dof, the bands
 * used, N, and the derived radius where a parallax is stated), and
 * the UTC generation time; the body lists band, wavelength_um,
 * magnitude, magnitude_err, model_magnitude, flux_wm2_um,
 * model_flux_wm2_um, fluxlam_wm2, and model_fluxlam_wm2 (three-
 * significant-figure scientific; the observed fluxes from the
 * band's Vega zero point scaled by 10^(-0.4 * magnitude) and the
 * model's from the fit scaling N times the model's per-band flux,
 * the lambda F_lambda values at the record's effective wavelength
 * and the zero-point pivot), with empty cells where the record
 * lacks a value, the band has no Vega zero point, or the target
 * has no usable fit.
 *
 * @param {Object} obj - The workspace target whose stored fluxes to
 *     export.
 * @param {number} idx - Its row in state.objects, used only for the
 *     name when the target is nameless.
 * @param {?{fit: Object, curve: Array}} [model] - The result of
 *     sedModelForObj for the target, or null when its photometry
 *     gives no usable fit.
 * @returns {string|null} The CSV text (newline-terminated), or null
 *     when the target has no stored photometry.
 */
function sedCsv(obj, idx, model) {
  var fluxes = obj.fluxes;
  if (!fluxes || Object.keys(fluxes).length === 0) return null;
  var bands = sedBands(fluxes);
  if (!bands.length) return null;
  var c = objCoords(obj, Date.now());
  var ra = sexagesimalString(wrap360(c.raDeg) / 15, 2);
  var dec = (c.dec < 0 ? "-" : "+") + sexagesimalString(Math.abs(c.dec), 2);
  var lines = [
    "# Target: " + (obj.name || "Target " + (idx + 1)),
    "# Coordinates: " + ra + " / " + dec +
      " (ICRS J2000, or of date with a stored ephemeris)",
    "# Photometry: CDS Simbad (lookup for " +
    (obj.name || "Target " + (idx + 1)) + ")"
  ];
  if (model)
    lines.push("# " + sedModelStatusText(model.fit)
               .replace("Model spectrum", "Model"));
  lines.push("# Generated: " + utcStamp(Date.now()) + " UTC");
  lines.push("band,wavelength_um,magnitude,magnitude_err,"
             + "model_magnitude,flux_wm2_um,model_flux_wm2_um,"
             + "fluxlam_wm2,model_fluxlam_wm2");
  var mags = sedModelMags(model);
  bands.forEach(function (b) {
    var zf = sedFluxZeroUm(b.band);
    var mbf = model ? sedModelBandFlux(model.fit.key, b.band) : null;
    var mflux = mbf == null ? null : model.fit.N * mbf;
    lines.push([csvEsc(b.band), b.um == null ? "" : String(b.um),
      String(b.mag), b.err == null ? "" : String(b.err),
      mags[b.band] != null ? mags[b.band].toFixed(3) : "",
      zf == null ? "" : sedYVal(b, "flux").toExponential(3),
      mflux == null ? "" : mflux.toExponential(3),
      zf == null || b.um == null ? ""
          : sedYVal(b, "fluxlam").toExponential(3),
      mflux == null ? ""
          : (mflux * SED_VEGA_ZEROPOINTS[b.band].um)
              .toExponential(3)].join(","));
  });
  return lines.join("\n") + "\n";
}

// Per-name cache of Simbad lookup results for the SED panel; a
// failed lookup is remembered (ok false) so a name is not retried.
var sedRecordCache = {};
var sedSeq = 0;  // invalidates in-flight lookups on target changes
var sedTimer = null;  // scheduleSed's debounce handle
var sedSeparateSections = [];  // per-target sections in the All targets (separate) view
var sedTables = [];  // the rendered band tables, the Info checkbox's targets
var sedSeparateOpts = [];  // per-section Lines/Model-fit/height (separate view); not workspace state

/**
 * Fill the SED target dropdown with one option per target and the
 * two All targets choices.
 *
 * Each visible target is an option (hidden targets stay out), then
 * "separate" (All targets, each with its own chart and table) and
 * "together" (all on one chart). The current selection is kept when
 * it still points at a visible target or is one of the All targets
 * choices, otherwise the dropdown shows the first visible target (or
 * "together" when none is visible). The dropdown is sized to fit its
 * longest option via fitSelectToOptions.
 */
function refreshSedTargets() {
  var sel = $("sed-target");
  sel.innerHTML = "";
  var visible = [];
  state.objects.forEach(function (obj, i) {
    if (obj.hidden === true) return;  // hidden targets stay out of the dropdown
    visible.push(i);
    var opt = document.createElement("option");
    opt.value = String(i);
    opt.textContent = (obj.name || "Target " + (i + 1)) +
      (obj.kind === "reference" ? " (ref)" : "");
    sel.appendChild(opt);
  });
  ["separate", "together"].forEach(function (value) {
    var opt = document.createElement("option");
    opt.value = value;
    opt.textContent = value === "separate"
      ? "All targets (separate)" : "All targets (together)";
    sel.appendChild(opt);
  });
  var cur = state.options.sedTarget;
  var keep = parseInt(cur, 10);
  sel.value = (cur === "separate" || cur === "together" ||
               (isFinite(keep) && visible.indexOf(keep) !== -1))
    ? cur : (visible.length ? String(visible[0]) : "together");
  fitSelectToOptions(sel);
}

/**
 * Look up a target's full Simbad record, once per name.
 *
 * Serves a stored record from sedRecordCache when one exists (a
 * success, or a remembered failure); otherwise looks the name up
 * with simbadLookup and caches the outcome.
 *
 * @param {string} name - The Simbad name to look up.
 * @returns {Promise} A simbadParseRecord result; rejects when the
 *     lookup fails.
 */
function sedFetchRecord(name) {
  var cached = sedRecordCache[name];
  var promise;
  if (cached && cached.ok) {
    promise = Promise.resolve(cached.record);
  } else if (cached) {
    promise = Promise.reject(cached.error);
  } else {
    promise = simbadLookup(name).then(function (record) {
      sedRecordCache[name] = { ok: true, record: record };
      return record;
    }, function (error) {
      sedRecordCache[name] = { ok: false, error: error };
      throw error;
    });
  }
  return promise;
}

/**
 * Look up a target's photometry from CDS Simbad, once per name.
 *
 * A thin wrapper over sedFetchRecord: a record with no photometry
 * resolves to null.
 *
 * @param {string} name - The Simbad name to look up.
 * @returns {Promise} The record's fluxes object, or null when it has
 *     none; rejects when the lookup fails.
 */
function sedFetchFluxes(name) {
  return sedFetchRecord(name).then(function (record) {
    var fluxes = record.fluxes;
    return (fluxes && Object.keys(fluxes).length) ? fluxes : null;
  });
}

/**
 * Store a fetched record's metadata on a target.
 *
 * Set-or-delete semantics (mirroring the row's Simbad refresh
 * button): the spectral type and the parallax with its error are
 * taken from the record, each deleted where the record lacks it.
 *
 * Outputs: obj.spec, obj.plx, obj.plxErr.
 *
 * @param {Object} obj - A state target.
 * @param {Object} record - A simbadParseRecord result.
 */
function sedStoreRecordMeta(obj, record) {
  if (record.spec) obj.spec = record.spec;
  else delete obj.spec;
  if (record.plx != null && isFinite(record.plx)) {
    obj.plx = record.plx;
    if (record.plxErr != null && isFinite(record.plxErr)) obj.plxErr = record.plxErr;
    else delete obj.plxErr;
  } else {
    delete obj.plx;
    delete obj.plxErr;
  }
}

/**
 * One line's worth of a separate-view section's plot options,
 * resolved against the panel's global options.
 *
 * Each option (the dashed-line connectors, the model-spectrum
 * curve, and the manual height) is the section's own stored
 * choice when the user has touched it, else the panel's global
 * option (state.options.sedLines, state.options.sedModel), so an
 * untouched section follows the panel. The height is the
 * section's manual height from a drag on its own strip (sedSizeH
 * stores only the single-target plot's), null when not set.
 *
 * @param {number} i - The section's index into
 *     sedSeparateSections / sedSeparateOpts.
 * @returns {{lines: boolean, model: boolean, h: ?number}} The
 *     resolved lines and model-plot booleans and manual height
 *     (null when the section has none).
 */
function sedSectionOpts(i) {
  var o = sedSeparateOpts[i] || {};
  return {
    lines: (o.lines != null) ? o.lines : state.options.sedLines,
    model: (o.model != null) ? o.model : state.options.sedModel,
    h: o.sizeH
  };
}

/**
 * Build one labeled checkbox for a separate-view section's plot
 * options.
 *
 * A label element styled like the panel's own option checkboxes
 * (a field with a caption span and a checked checkbox), carrying
 * the given caption and tooltip.
 *
 * @param {string} text - The checkbox's caption.
 * @param {string} title - The checkbox's tooltip.
 * @returns {{label: HTMLElement, chk: HTMLInputElement}} The
 *     label and its checkbox.
 */
function __sedOptCheckbox(text, title) {
  var label = document.createElement("label");
  label.className = "field";
  var span = document.createElement("span");
  span.textContent = text;
  var input = document.createElement("input");
  input.type = "checkbox";
  input.checked = true;
  input.title = title;
  label.appendChild(span);
  label.appendChild(input);
  return { label: label, chk: input };
}

/**
 * Build one target's section for the All targets SED views.
 *
 * A div with the target's name as a heading and a status line under
 * it; the caller appends the target's canvas (separate view) and/or
 * table. In the separate view (separate true) a controls row with a
 * Lines and a Model fit checkbox sits under the heading; the caller
 * wires their change handlers (sedSeparateOpts carries the section's
 * choices) and appends the drag strip after the canvas.
 *
 * @param {string} label - The target's name (or its row name).
 * @param {string} [objName] - The target's own name; when set, the
 *     heading renders the name as a link to the object's CDS Simbad
 *     page (simbadNameUrl, new tab).
 * @param {boolean} [separate] - Add the per-section plot controls
 *     (the All targets (separate) view); omitted or false leaves
 *     just the heading and status line.
 * @returns {{el: HTMLElement, status: HTMLElement,
 *     linesChk: ?HTMLInputElement, modelChk: ?HTMLInputElement}} The
 *     section div, its status element, and its two checkboxes (null
 *     when separate is false).
 */
function sedTargetSection(label, objName, separate) {
  var el = document.createElement("div");
  el.className = "sed-target-section";
  var h3 = document.createElement("h3");
  var onm = objName ? String(objName).trim() : "";
  if (onm) {
    var a = document.createElement("a");
    a.href = simbadNameUrl(onm);
    a.target = "_blank";
    a.rel = "noopener";
    a.title = "Open in CDS Simbad (new tab)";
    a.textContent = label;
    h3.appendChild(a);
  } else {
    h3.textContent = label;
  }
  el.appendChild(h3);
  var linesChk = null, modelChk = null;
  if (separate) {
    var controls = document.createElement("div");
    controls.className = "sed-target-controls";
    var lc = __sedOptCheckbox("Lines",
      "Connect this target's points with dashed lines");
    var mc = __sedOptCheckbox("Model fit",
      "Plot this target's fitted model spectrum (faint diamonds in the magnitude units, its scaled curve in the flux units)");
    linesChk = lc.chk; modelChk = mc.chk;
    controls.appendChild(lc.label);
    controls.appendChild(mc.label);
    el.appendChild(controls);
  }
  var status = document.createElement("div");
  status.className = "sed-target-status";
  el.appendChild(status);
  return { el: el, status: status, linesChk: linesChk,
            modelChk: modelChk };
}

/**
 * Show the SED panel for the current target selection.
 *
 * A no-op while the SED checkbox is off. Every call increments
 * sedSeq, so a draw pending from an earlier view (a single target,
 * together, or separate) is discarded when the panel re-renders. A
 * single numeric target is drawn from its stored photometry; a named
 * target without is looked up in CDS Simbad once per name
 * (sedFetchRecord) and its photometry and record metadata (the
 * spectral type and parallax the model-spectrum fit uses,
 * sedStoreRecordMeta) stored on the target (saveState); a nameless
 * target, a record with no photometry, or a failed lookup leaves an
 * explanatory status line and clears the plot and table; a selection
 * pointing at a hidden target falls back to the first visible one,
 * and with every target hidden an all-hidden note clears the plot and
 * table. The draw
 * waits for the model-spectrum grid to load (sedModelGrid); while it
 * loads, and when the grid is unavailable, the plot has no model
 * curve and the fit's note says so (sedModelNoteForObj). The All
 * targets choices route to updateSedTogether (every visible target
 * on the one main canvas with a legend) or updateSedSeparate (a
 * canvas and table per visible target, the main canvas hidden). In
 * the flux units
 * (state.options.sedUnits) the line at the panel's bottom
 * (sed-units-note) shows sedUnitsNote's note naming the bands without
 * a Vega zero point, the target in parentheses after it, and the
 * status line carries the model-spectrum fit's status
 * (sedModelStatusText) where the record gives a usable fit, while a
 * target whose record gives no usable fit carries sedModelNoteForObj's
 * note instead. Any hover tooltip over the plot is hidden first.
 */
function updateSedPanel() {
  var seq = ++sedSeq;
  if (sedTooltip) sedTooltip.style.display = "none";
  if (!state.options.sed) return;
  $("sed-units-note").textContent = "";
  var nobj = state.objects.length;
  if (!nobj) {
    sedSeparateSections = [];
    sedSeparateOpts = [];
    renderSedTable([]);
    $("sed-chart").style.display = "";
    $("sed-status").textContent = "Add a target to plot its SED.";
    return;
  }
  var vis = visibleTargetIdx();
  if (!vis.length) {
    sedSeparateSections = [];
    sedSeparateOpts = [];
    renderSedTable([]);
    $("sed-chart").style.display = "";
    $("sed-status").textContent =
      "All targets are hidden \u2014 untick the box in their Targets row.";
    return;
  }
  var sel = clampPanelTarget(state.options.sedTarget, nobj,
                             ["separate", "together"]);
  if (sel === "separate") { updateSedSeparate(); return; }
  if (sel === "together") { updateSedTogether(); return; }
  var idx = parseInt(sel, 10);
  if (vis.indexOf(idx) < 0) idx = vis[0];
  var obj = state.objects[idx];
  var label = obj.name || "Target " + (idx + 1);
  var color = obj.color || PALETTE[idx % PALETTE.length];
  $("sed-chart").style.display = "";
  var draw = function (model) {
    var bands = sedBands(obj.fluxes);
    renderSedTable(bands, obj.name, model);
    drawSedCanvas(bands, color, null, model);
    $("sed-units-note").textContent = sedUnitsNote(
        bands, bands.map(function () { return label; }));
    $("sed-status").textContent = model
        ? sedModelStatusText(model.fit)
        : sedModelNoteForObj(obj);
  };
  var clear = function () {
    renderSedTable([]);
    drawSedCanvas([], color);
  };
  if (obj.fluxes && Object.keys(obj.fluxes).length) {
    sedModelGrid().then(function () {
      if (seq !== sedSeq) return;
      draw(sedModelForObj(obj));
    }, function () {
      if (seq !== sedSeq) return;
      draw(null);
    });
    return;
  }
  if (!obj.name) {
    clear();
    $("sed-status").textContent =
      "Give the target a name to look up its photometry.";
    return;
  }
  $("sed-status").textContent =
    "Querying Simbad for photometry of \u201c" + label + "\u201d\u2026";
  sedFetchRecord(obj.name).then(function (record) {
    if (seq !== sedSeq) return;
    var fluxes = (record.fluxes && Object.keys(record.fluxes).length)
        ? record.fluxes : null;
    if (fluxes) {
      obj.fluxes = fluxes;
      sedStoreRecordMeta(obj, record);
      saveState();
      sedModelGrid().then(function () {
        if (seq !== sedSeq) return;
        draw(sedModelForObj(obj));
      }, function () {
        if (seq !== sedSeq) return;
        draw(null);
      });
    } else {
      clear();
      $("sed-status").textContent =
        "No photometry in the Simbad record for \u201c" + label + "\u201d.";
    }
  }, function (error) {
    if (seq !== sedSeq) return;
    clear();
    $("sed-status").textContent = error.message;
  });
}

/**
 * Show every target on the one SED canvas.
 *
 * Each target's stored photometry is drawn in its own color with a
 * legend naming the targets (drawSedMulti); the table area holds a
 * section per target with its band table. A named target without
 * stored photometry is looked up once per name and stored on the
 * target (saveState); a nameless target, a record with no
 * photometry, or a failed lookup leaves a note in that target's
 * section instead. Each target's section and table wait for the
 * model-spectrum grid to load (sedModelGrid) before its model curve
 * draws; while it loads, and when the grid is unavailable, the
 * curve is absent and the section's note says so
 * (sedModelNoteForObj). The main status line shows a querying
 * message while any lookup is in flight, then clears; the line at
 * the panel's bottom (sed-units-note) names the bands without a Vega
 * zero point, each with its target (sedUnitsNote), in the flux
 * units (state.options.sedUnits); a target's section also carries
 * the model-spectrum fit's status (sedModelStatusText) where it
 * has a usable fit, and a target whose record gives no usable fit
 * carries sedModelNoteForObj's note instead.
 */
function updateSedTogether() {
  var seq = ++sedSeq;
  var wrap = $("sed-table-wrap");
  while (wrap.children.length) wrap.removeChild(wrap.children[0]);
  sedSeparateSections = [];
  sedSeparateOpts = [];
  sedTables.length = 0;
  $("sed-chart").style.display = "";
  var series = [], ps = [], querying = 0;
  state.objects.forEach(function (obj, i) {
    if (obj.hidden === true) return;  // hidden targets are out of the panel
    var label = obj.name || "Target " + (i + 1);
    var color = obj.color || PALETTE[i % PALETTE.length];
    var sec = sedTargetSection(label, obj.name, false);
    var ready;
    if (obj.fluxes && Object.keys(obj.fluxes).length) {
      ready = Promise.resolve({ fluxes: obj.fluxes, note: "" });
    } else if (!obj.name) {
      ready = Promise.resolve({
        fluxes: null,
        note: "Give the target " + label +
              " a name to look up its photometry."
      });
    } else {
      querying++;
      ready = sedFetchRecord(obj.name).then(function (record) {
        var fluxes = (record.fluxes && Object.keys(record.fluxes).length)
            ? record.fluxes : null;
        if (fluxes) {
          obj.fluxes = fluxes;
          sedStoreRecordMeta(obj, record);
          saveState();
          return { fluxes: fluxes, note: "" };
        }
        return { fluxes: null,
          note: "No photometry in the Simbad record for \u201c" +
                label + "\u201d." };
      }, function (error) {
        return { fluxes: null, note: label + ": " + error.message };
      });
    }
    var gridded = ready.then(function (res) {
      if (!res.fluxes) return res;
      return sedModelGrid().then(function () { return res; },
                                 function () { return res; });
    });
    gridded.then(function (res) {
      if (seq !== sedSeq) return;
      var bands = res.fluxes ? sedBands(res.fluxes) : [];
      var model = sedModelForObj(obj);
      sec.status.textContent = res.note ||
        (model ? sedModelStatusText(model.fit)
               : sedModelNoteForObj(obj));
      if (res.fluxes) {
        series.push({ bands: bands, color: color, label: label,
                      modelCurve: model });
        sec.el.appendChild(sedTableEl(bands, obj.name, model));
      }
      wrap.appendChild(sec.el);
    });
    ps.push(gridded);
  });
  $("sed-status").textContent = querying
    ? "Querying Simbad for photometry\u2026" : "";
  Promise.all(ps).then(function () {
    if (seq !== sedSeq) return;
    drawSedMulti(series);
    var all = [], labels = [];
    series.forEach(function (sr) {
      all = all.concat(sr.bands);
      labels = labels.concat(sr.bands.map(function () {
        return sr.label;
      }));
    });
    $("sed-status").textContent = "";
    $("sed-units-note").textContent = sedUnitsNote(all, labels);
  });
}

/**
 * Show each target with its own SED canvas and table.
 *
 * The main canvas is hidden; the table area holds a section per
 * target with its name, a status line, its own canvas (drawn with
 * drawSedCanvas on that canvas), and its band table; each section
 * is appended to the panel before its canvas draws, so the canvas
 * reads the panel's width and takes the same proportional height
 * as the single-target plot (the panel grows to fit and scrolls
 * when it has a manual height). A named target
 * without stored photometry is looked up once per name and stored
 * on the target (saveState); a nameless target, a record with no
 * photometry, or a failed lookup leaves a note in its section
 * instead. Each section's canvas and table wait for the
 * model-spectrum grid to load (sedModelGrid) before its model curve
 * draws; while it loads, and when the grid is unavailable, the
 * curve is absent and the section's note says so
 * (sedModelNoteForObj). In the flux units (state.options.sedUnits)
 * the line at
 * the panel's bottom (sed-units-note) names the bands without a
 * Vega zero point, each with its target (sedUnitsNote); a target's
 * section also carries the model-spectrum fit's status
 * (sedModelStatusText) where it has a usable fit, and a target
 * whose record gives no usable fit carries sedModelNoteForObj's
 * note instead. Each per-target canvas also receives the point
 * tooltip's hover and leave handlers (sedCanvasHover,
 * sedCanvasLeave).
 *
 * Each section also carries its own Lines and Model fit
 * checkboxes (sedTargetSection) wired to the section's entry in
 * sedSeparateOpts, and a drag strip under its canvas (a
 * sed-sep-edge drag) that sets that section's manual height;
 * the choices are per section and are not workspace state.
 *
 * Outputs: sedSeparateSections, the per-target sections the live
 *     resize redraws (redrawSedCanvas), and sedSeparateOpts, the
 *     parallel per-section Lines/Model-fit/height choices.
 */
function updateSedSeparate() {
  var seq = ++sedSeq;
  var wrap = $("sed-table-wrap");
  while (wrap.children.length) wrap.removeChild(wrap.children[0]);
  sedTables.length = 0;
  $("sed-chart").style.display = "none";
  $("sed-status").textContent = "";
  var secs = [];
  var opts = [];
  var ps = [];
  var nvis = 0;
  state.objects.forEach(function (obj, i) {
    if (obj.hidden === true) return;  // hidden targets are out of the panel
    var idx = nvis++;
    opts.push({ lines: null, model: null, sizeH: null });
    var label = obj.name || "Target " + (i + 1);
    var color = obj.color || PALETTE[i % PALETTE.length];
    var sec = sedTargetSection(label, obj.name, true);
    var canvas = document.createElement("canvas");
    canvas.className = "sed-target-chart";
    canvas.addEventListener("mousemove", sedCanvasHover);
    canvas.addEventListener("mouseleave", sedCanvasLeave);
    sec.el.appendChild(canvas);
    var edge = document.createElement("div");
    edge.className = "sed-target-edge";
    edge.title = "Drag to resize this plot";
    edge.addEventListener("mousedown", function (e) {
      if (e.button !== 0) return;
      dragState = { kind: "sed-sep-edge", idx: idx,
                    y0: e.clientY, h0: canvas.clientHeight };
      e.preventDefault();
    });
    sec.el.appendChild(edge);
    var s = { el: sec.el, status: sec.status, canvas: canvas,
              color: color, bands: [], obj: obj, label: label,
              linesChk: sec.linesChk, modelChk: sec.modelChk };
    (function (idx) {
      sec.linesChk.checked = !!state.options.sedLines;
      sec.linesChk.addEventListener("change", function () {
        sedSeparateOpts[idx].lines = this.checked;
        redrawSedCanvas();
      });
      sec.modelChk.checked = !!state.options.sedModel;
      sec.modelChk.addEventListener("change", function () {
        sedSeparateOpts[idx].model = this.checked;
        redrawSedCanvas();
      });
    })(idx);
    var ready;
    if (obj.fluxes && Object.keys(obj.fluxes).length) {
      ready = Promise.resolve({ fluxes: obj.fluxes, note: "" });
    } else if (!obj.name) {
      ready = Promise.resolve({
        fluxes: null,
        note: "Give the target " + label +
              " a name to look up its photometry."
      });
    } else {
      sec.status.textContent =
        "Querying Simbad for photometry of \u201c" + label + "\u201d\u2026";
      ready = sedFetchRecord(obj.name).then(function (record) {
        var fluxes = (record.fluxes && Object.keys(record.fluxes).length)
            ? record.fluxes : null;
        if (fluxes) {
          obj.fluxes = fluxes;
          sedStoreRecordMeta(obj, record);
          saveState();
          return { fluxes: fluxes, note: "" };
        }
        return { fluxes: null,
          note: "No photometry in the Simbad record for \u201c" +
                label + "\u201d." };
      }, function (error) {
        return { fluxes: null, note: label + ": " + error.message };
      });
    }
    var gridded = ready.then(function (res) {
      if (!res.fluxes) return res;
      return sedModelGrid().then(function () { return res; },
                                 function () { return res; });
    });
    gridded.then(function (res) {
      if (seq !== sedSeq) return;
      s.bands = res.fluxes ? sedBands(res.fluxes) : [];
      var model = sedModelForObj(obj);
      s.status.textContent = res.note ||
        (model ? sedModelStatusText(model.fit)
               : sedModelNoteForObj(obj));
      if (s.bands.length) sec.el.appendChild(sedTableEl(s.bands, obj.name, model));
      wrap.appendChild(sec.el);
      drawSedCanvas(s.bands, s.color, canvas, model);
    });
    secs.push(s);
    ps.push(gridded);
  });
  sedSeparateSections = secs;
  sedSeparateOpts = opts;
  Promise.all(ps).then(function () {
    if (seq !== sedSeq) return;
    var all = [], labels = [];
    secs.forEach(function (s) {
      all = all.concat(s.bands);
      labels = labels.concat(s.bands.map(function () {
        return s.label;
      }));
    });
    $("sed-units-note").textContent = sedUnitsNote(all, labels);
  });
}

/**
 * Redraw the SED plot from the stored photometry of the selection.
 *
 * The SED window's manual resize (the window's bottom edge or
 * corner, or the strip under the plot) re-lays the canvases live on
 * every pointer move, and this is that live redraw: a single-target
 * selection redraws the main canvas from that target's stored
 * fluxes; the All targets (separate) choice resizes and redraws each
 * per-target canvas from its stored bands with that section's own
 * Lines/Model-fit/height (sedSectionOpts), re-syncing a section's
 * checkboxes to the panel's options while it still follows them; the
 * All targets
 * (together) choice redraws the main canvas with every visible
 * target that has stored fluxes (hidden targets are out). Where a
 * target's stored record carries a
 * usable fit, its fitted model curve (sedModelForObj) plots with
 * the bands. No Simbad lookup is ever issued (an empty plot when
 * nothing is stored); when the model-spectrum grid is not yet
 * loaded, the redraw fetches it (sedModelGrid, the in-flight fetch
 * shared) and redraws once it arrives, so the model curves appear on
 * that second pass. A no-op while the SED checkbox is off.
 *
 * The point hover tooltip is hidden on entry, since the canvases'
 * points move with the new layout.
 *
 * Outputs: the #sed-chart canvas, the per-target canvases in
 *     sedSeparateSections (separate choice), and the hover tooltip
 *     (hidden).
 */
function redrawSedCanvas() {
  if (sedTooltip) sedTooltip.style.display = "none";
  if (!state.options.sed) return;
  if (!SED_MODEL_GRID)
    sedModelGrid().then(function () {
      if (state.options.sed) redrawSedCanvas();
    }, function () {});
  var nobj = state.objects.length;
  var sel = clampPanelTarget(state.options.sedTarget, nobj,
                             ["separate", "together"]);
  if (sel === "separate") {
    sedSeparateSections.forEach(function (s, i) {
      var o = sedSeparateOpts[i] || {};
      if (o.lines == null && s.linesChk)
        s.linesChk.checked = !!state.options.sedLines;
      if (o.model == null && s.modelChk)
        s.modelChk.checked = !!state.options.sedModel;
      drawSedCanvas(s.bands, s.color, s.canvas, sedModelForObj(s.obj),
                    sedSectionOpts(i));
    });
    return;
  }
  if (sel === "together") {
    var series = [];
    state.objects.forEach(function (obj, i) {
      if (obj.hidden === true) return;  // hidden targets are out of the panel
      series.push({
        bands: obj.fluxes ? sedBands(obj.fluxes) : [],
        color: obj.color || PALETTE[i % PALETTE.length],
        label: obj.name || "Target " + (i + 1),
        modelCurve: sedModelForObj(obj)
      });
    });
    drawSedMulti(series);
    return;
  }
  var idx = parseInt(sel, 10);
  var obj = state.objects[idx] || null;
  if (obj && obj.hidden === true) {
    var visIdx = visibleTargetIdx();
    if (visIdx.length) { idx = visIdx[0]; obj = state.objects[idx]; }
    else obj = null;
  }
  var color = obj ? (obj.color || PALETTE[idx % PALETTE.length]) : PALETTE[0];
  var bands = obj && obj.fluxes ? sedBands(obj.fluxes) : [];
  drawSedCanvas(bands, color, null, obj ? sedModelForObj(obj) : null);
}

/**
 * Redraw the SED panel 400 ms after a state change, if it is on.
 */
function scheduleSed() {
  if (!state.options.sed) return;
  if (sedTimer != null) clearTimeout(sedTimer);
  sedTimer = setTimeout(function () {
    sedTimer = null;
    updateSedPanel();
  }, 400);
}


/**
 * Draw a rain teardrop symbol at a point on the chart.
 *
 * A downward teardrop in THEME.rain, with a one-pixel halo in the plot
 * background so it stays legible over the curves.
 *
 * @param {number} x - Symbol center x, canvas px.
 * @param {number} y - Symbol top edge, canvas px.
 */
function drawRainSymbol(x, y) {
  ctx.beginPath();
  ctx.moveTo(x, y - 5);
  ctx.quadraticCurveTo(x + 3.4, y - 0.2, x + 3, y + 1.6);
  ctx.arc(x, y + 1.6, 3, 0, Math.PI, false);
  ctx.quadraticCurveTo(x - 3.4, y - 0.2, x, y - 5);
  ctx.closePath();
  ctx.fillStyle = THEME.rain;
  ctx.fill();
  ctx.lineWidth = 1;
  ctx.strokeStyle = THEME.bg;
  ctx.stroke();
}

/**
 * Draw a lightning-bolt symbol at a point on the chart.
 *
 * A bolt polygon in THEME.storm, with a one-pixel halo in the plot
 * background, marking thunderstorm hours.
 *
 * @param {number} x - Symbol center x, canvas px.
 * @param {number} y - Symbol top edge, canvas px.
 */
function drawStormSymbol(x, y) {
  ctx.beginPath();
  ctx.moveTo(x + 1.2, y - 5);
  ctx.lineTo(x - 2.8, y + 1.4);
  ctx.lineTo(x - 0.6, y + 1.4);
  ctx.lineTo(x - 1.6, y + 5);
  ctx.lineTo(x + 2.6, y - 1.2);
  ctx.lineTo(x + 0.4, y - 1.2);
  ctx.closePath();
  ctx.fillStyle = THEME.storm;
  ctx.fill();
  ctx.lineWidth = 1;
  ctx.strokeStyle = THEME.bg;
  ctx.stroke();
}

/**
 * Draw a small moon-phase glyph.
 *
 * A circle outline in THEME.fg_dim with the illuminated fraction
 * filled: the lit limb is the right semicircle while the Moon waxes
 * (elongation < 180 deg) and the left while it wanes, and the
 * terminator is an elliptical arc whose minor axis is |cos
 * (elongation)| times the radius, bulging toward the lit side for
 * crescents and away for gibbous phases.
 *
 * @param {CanvasRenderingContext2D} ctx - The canvas's 2d context.
 * @param {number} x - Glyph center x, canvas px.
 * @param {number} y - Glyph center y, canvas px.
 * @param {number} r - Radius in px.
 * @param {number} elongDeg - Solar-Moon ecliptic elongation in
 *     degrees, 0 new to 360 back to new, 180 full.
 */
function drawMoonGlyph(ctx, x, y, r, elongDeg) {
  var k = Math.cos(d2r(elongDeg));
  var waxing = elongDeg < 180;
  ctx.beginPath();
  ctx.arc(x, y, r, 0, Math.PI * 2, false);
  ctx.lineWidth = 1;
  ctx.strokeStyle = THEME.fg_dim;
  ctx.stroke();
  ctx.beginPath();
  ctx.arc(x, y, r, -Math.PI / 2, Math.PI / 2, !waxing);
  ctx.ellipse(x, y, Math.abs(k) * r, r, 0, Math.PI / 2, -Math.PI / 2,
              waxing === (k > 0));
  ctx.closePath();
  ctx.fillStyle = THEME.fg_dim;
  ctx.fill();
}

// -------------------------------------------------------------------
// Shared astronomy grid
// The chart, the summary list and the calendar all need the same
// astronomy; recomputing it on every redraw dominated draw time for
// long ranges. astroGrid computes it once per state over the full
// range, at grid times one minute apart (capped at 8784 points, one
// per hour): each target's exact alt/az, the topocentric Moon's
// alt/az, and the Sun's 0/-6/-12/-18 deg crossings. Views wider than
// 64 grid steps read the grid (draw, summaryData); narrower views
// stay exact.

var astroGrid = null;

/**
 * Identity of the shared astronomy grid.
 *
 * @returns {?string} null when the time range is invalid, else a
 *     string joining the range ends, the observatory's lat, lon and
 *     elevation, and each target's ra, dec and ephemeris rows, so
 *     that any change of these invalidates the grid.
 */
function astroGridKey() {
  var startMs = startUtcMs(), endMs = endUtcMs();
  if (startMs == null || endMs == null || !(endMs > startMs)) return null;
  var obs = state.observatory;
  var parts = [startMs, endMs, obs.lat, obs.lon, obs.elevation_m];
  state.objects.forEach(function (obj) {
    parts.push(obj.ra, obj.dec, (obj.ephemeris || []).join("\u0001"));
  });
  return parts.join("\u0002");
}

/**
 * Compute the shared astronomy grid for the current state.
 *
 * One grid covers the full time range: each target's altitude,
 * azimuth and parallactic angle at every grid time (objCoords,
 * precessIcrsToTete, horizonCoords and parallacticAngle, so
 * ephemeris targets move), the topocentric Moon's
 * (moonTopocentric) altitude, azimuth and parallactic angle, and
 * the Sun's 0/-6/-12/-18 deg crossings (gridSunEventsFull). Grid times run
 * one minute apart, capped at 8784 points, i.e. one per hour. The
 * grid is rebuilt only when astroGridKey changes; an invalid range
 * clears it.
 *
 * @returns {?Object} null when the time range is invalid, else
 *     {key (the astroGridKey value), t (grid times, epoch ms), n,
 *     stepMs (grid spacing in ms), targets (one row per
 *     state.objects entry: null when the target is unparseable,
 *     else {alt, az, pa (arrays of n, degrees: altitude,
 *     azimuth, parallactic angle), maxAlt (maximum grid altitude,
 *     degrees)}), moon ({alt, az, pa}, arrays of n, degrees:
 *     altitude, azimuth, parallactic angle), sun (the
 *     gridSunEventsFull rows for the full range)}.
 */
function ensureAstroGrid() {
  var key = astroGridKey();
  if (key == null) { astroGrid = null; return null; }
  if (astroGrid != null && astroGrid.key === key) return astroGrid;
  var startMs = startUtcMs(), endMs = endUtcMs();
  var obs = state.observatory;
  var range = endMs - startMs;
  var n = Math.max(3, Math.min(8784, Math.floor(range / 60000) + 1));
  var stepMs = range / (n - 1);
  var t = new Array(n);
  for (var i = 0; i < n; i++)
    t[i] = i === n - 1 ? endMs : startMs + i * stepMs;
  var targets = [];
  state.objects.forEach(function (obj) {
    try { parseRa(obj.ra); parseDec(obj.dec); }
    catch (e) { targets.push(null); return; }
    var alt = new Array(n), az = new Array(n), pa = new Array(n), maxAlt = -90;
    for (var i = 0; i < n; i++) {
      var jd = jdFromUtcMs(t[i]);
      var c = objCoords(obj, t[i]);
      var tt = precessIcrsToTete(c.raDeg, c.dec, jd);
      var hd = horizonCoords(tt.raDeg / 15, tt.dec, jd, obs.lat, obs.lon);
      alt[i] = hd.alt;
      az[i] = hd.az;
      pa[i] = parallacticAngle(tt.raDeg / 15, tt.dec, jd, obs.lat, obs.lon);
      if (hd.alt > maxAlt) maxAlt = hd.alt;
    }
    targets.push({ alt: alt, az: az, pa: pa, maxAlt: maxAlt });
  });
  var moonAlt = new Array(n), moonAz = new Array(n), moonPa = new Array(n);
  for (var j = 0; j < n; j++) {
    var mjd = jdFromUtcMs(t[j]);
    var m = moonTopocentric(mjd, obs.lat, obs.lon, obs.elevation_m);
    var mhd = horizonCoords(m.raH, m.dec, mjd, obs.lat, obs.lon);
    moonAlt[j] = mhd.alt;
    moonAz[j] = mhd.az;
    moonPa[j] = parallacticAngle(m.raH, m.dec, mjd, obs.lat, obs.lon);
  }
  astroGrid = { key: key, t: t, n: n, stepMs: stepMs, targets: targets,
                moon: { alt: moonAlt, az: moonAz, pa: moonPa },
                sun: gridSunEventsFull(startMs, endMs, obs.lat, obs.lon) };
  return astroGrid;
}

/**
 * Sample a grid array at a time by linear interpolation.
 *
 * @param {?Object} grid - The grid from ensureAstroGrid.
 * @param {number[]} arr - One of the grid's arrays, length grid.n.
 * @param {number} ms - Time in epoch ms; times outside the grid
 *     clamp to the nearest end.
 * @returns {number} The interpolated value.
 */
function gridArrSample(grid, arr, ms) {
  var t0 = grid.t[0], step = grid.stepMs;
  if (ms <= t0) return arr[0];
  var last = grid.n - 1;
  if (ms >= grid.t[last]) return arr[last];
  var i = Math.floor((ms - t0) / step);
  if (i < 0) i = 0; else if (i > last - 1) i = last - 1;
  var f = (ms - grid.t[i]) / step;
  return arr[i] * (1 - f) + arr[i + 1] * f;
}

/**
 * Solar shading over a view, from the grid's sun events.
 *
 * Takes the full-range 0/-6/-12/-18 deg crossings of
 * gridSunEventsFull (bisection-refined to under half a second)
 * inside the view and, as in sunShading, classes each interval by
 * the exact sunAltitude at its midpoint.
 *
 * @param {number} v0 - View start, epoch ms.
 * @param {number} v1 - View end, epoch ms.
 * @returns {number[][]} Rows [startMs, endMs, kind], kind per
 *     classifySunAlt.
 */
function gridSunShading(v0, v1) {
  var evs = [];
  for (var i = 0; i < astroGrid.sun.length; i++) {
    var ev = astroGrid.sun[i];
    if (ev.ms < v0) continue;
    if (ev.ms >= v1) break;
    evs.push(ev.ms);
  }
  var bounds = [v0].concat(evs, [v1]);
  var obs = state.observatory;
  var out = [];
  for (var k = 0; k < bounds.length - 1; k++) {
    var a = bounds[k], b = bounds[k + 1];
    if (b - a < 86.4) continue;
    out.push([a, b,
              classifySunAlt(sunAltitude(jdFromUtcMs(0.5 * (a + b)),
                                         obs.lat, obs.lon))]);
  }
  return out;
}

/**
 * One threshold's Sun crossings in a view, from the grid.
 *
 * @param {number} v0 - View start, epoch ms.
 * @param {number} v1 - View end, epoch ms.
 * @param {number} altThreshold - Threshold solar altitude in
 *     degrees, one of 0, -6, -12, -18.
 * @returns {number[]} Crossing times in epoch ms.
 */
function gridTwilightEvents(v0, v1, altThreshold) {
  var out = [];
  for (var i = 0; i < astroGrid.sun.length; i++) {
    var ev = astroGrid.sun[i];
    if (ev.ms < v0 || ev.ms >= v1) continue;
    if (ev.alt === altThreshold) out.push(ev.ms);
  }
  return out;
}

/**
 * The grid's sun events inside a view.
 *
 * @param {number} v0 - View start, epoch ms.
 * @param {number} v1 - View end, epoch ms.
 * @returns {Object[]} Rows {ms (epoch ms), alt (the threshold in
 *     degrees), dir (+1 rising, -1 setting)}, the sunEvents shape.
 */
function gridSunEventsView(v0, v1) {
  var out = [];
  for (var i = 0; i < astroGrid.sun.length; i++) {
    var ev = astroGrid.sun[i];
    if (ev.ms < v0 || ev.ms >= v1) continue;
    out.push(ev);
  }
  return out;
}

/**
 * The Sun's 0/-6/-12/-18 deg crossings over a span, in one scan.
 *
 * One altitude sample per grid point brackets every threshold
 * crossing; bisection then refines each bracket to under half a
 * second. The crossing direction is from the exact altitude five
 * minutes either side, as in sunEvents.
 *
 * @param {number} startMs - Span start, epoch ms.
 * @param {number} endMs - Span end, epoch ms.
 * @param {number} latDeg - Observer latitude in degrees.
 * @param {number} lonDeg - Observer longitude in degrees, positive
 *     east.
 * @returns {Object[]} Crossings sorted by time; each entry is
 *     {ms (epoch ms), alt (the threshold in degrees), dir (+1 or
 *     -1)}.
 */
function gridSunEventsFull(startMs, endMs, latDeg, lonDeg) {
  var step = Math.max(600000, (endMs - startMs) / 43200);
  var n = Math.ceil((endMs - startMs) / step) + 1;
  var t = new Array(n), alt = new Array(n);
  for (var i = 0; i < n; i++) {
    t[i] = Math.min(startMs + i * step, endMs);
    alt[i] = sunAltitude(jdFromUtcMs(t[i]), latDeg, lonDeg);
  }
  var thresholds = [0, -6, -12, -18];
  var crossings = [];
  for (var thI = 0; thI < thresholds.length; thI++) {
    var th = thresholds[thI];
    var prev = alt[0] - th;
    for (var j = 1; j < n; j++) {
      var a = alt[j] - th;
      if ((prev < 0 && a >= 0) || (prev > 0 && a <= 0)) {
        var lo = t[j - 1], hi = t[j], fLo = prev;
        for (var it = 0; it < 50 && (hi - lo) > 500; it++) {
          var mid = 0.5 * (lo + hi);
          var fMid = sunAltitude(jdFromUtcMs(mid), latDeg, lonDeg) - th;
          if ((fLo < 0 && fMid > 0) || (fLo > 0 && fMid < 0)) hi = mid;
          else { lo = mid; fLo = fMid; }
        }
        crossings.push({ ms: 0.5 * (lo + hi), alt: th });
      }
      prev = a;
    }
  }
  var out = [];
  for (var c = 0; c < crossings.length; c++) {
    var ms = crossings[c].ms;
    var a0 = sunAltitude(jdFromUtcMs(ms - 300000), latDeg, lonDeg);
    var b0 = sunAltitude(jdFromUtcMs(ms + 300000), latDeg, lonDeg);
    out.push({ ms: ms, alt: crossings[c].alt, dir: b0 > a0 ? 1 : -1 });
  }
  out.sort(function (p, q) { return p.ms - q.ms; });
  return out;
}

/**
 * The Moon's horizon crossings in a span, from the grid.
 *
 * Scans the grid's topocentric Moon altitude for the first rising
 * and setting crossing and refines each by bisection with the exact
 * moonTopocentric altitude, as moonRiseSet does at five-minute
 * spacing; a final exact bracket covers the gap between the last
 * grid sample and the span end.
 * The grid is refreshed with ensureAstroGrid first, so a call outside
 * draw() (for example after a state change) always sees the grid for
 * the current state.
 *
 * @param {number} d0 - Span start, epoch ms.
 * @param {number} d1 - Span end, epoch ms.
 * @returns {{rise: ?number, set: ?number, upAll: boolean,
 *     downAll: boolean}} The first rising and setting crossings in
 *     epoch ms, or null when that crossing does not occur in the
 *     span; upAll is true when the Moon is above the horizon for
 *     the whole span, downAll when it is below for the whole span.
 */
function gridMoonRiseSet(d0, d1) {
  var grid = ensureAstroGrid();
  var obs = state.observatory;
  var altAt = function (ms) {
    var jd = jdFromUtcMs(ms);
    var m = moonTopocentric(jd, obs.lat, obs.lon, obs.elevation_m);
    return horizonCoords(m.raH, m.dec, jd, obs.lat, obs.lon).alt;
  };
  var rise = null, set = null;
  var prevMs = d0, prevAlt = altAt(d0);
  var t = grid.t, n = grid.n, stepMs = grid.stepMs;
  var k0 = Math.max(0, Math.floor((d0 - t[0]) / stepMs));
  var k1 = Math.min(n - 1, Math.ceil((d1 - t[0]) / stepMs));
  for (var k = k0; k <= k1; k++) {
    var ms = t[k];
    if (ms <= prevMs) continue;
    if (ms > d1) break;
    var alt = grid.moon.alt[k];
    if (prevAlt < 0 && alt >= 0 && rise == null)
      rise = _moonCrossTime(altAt, prevMs, ms, true);
    else if (prevAlt > 0 && alt <= 0 && set == null)
      set = _moonCrossTime(altAt, prevMs, ms, false);
    prevMs = ms;
    prevAlt = alt;
  }
  var lastAlt = altAt(d1);
  if (rise == null && prevAlt < 0 && lastAlt >= 0)
    rise = _moonCrossTime(altAt, prevMs, d1, true);
  else if (set == null && prevAlt > 0 && lastAlt <= 0)
    set = _moonCrossTime(altAt, prevMs, d1, false);
  var still = rise == null && set == null;
  return { rise: rise, set: set,
           upAll: still && lastAlt > 0,
           downAll: still && lastAlt <= 0 };
}

/**
 * Render the chart for the current state.
 *
 * Draws the twilight shading, the optional open-meteo cloud-cover band
 * (fill height encodes the hourly percentage, capped at 30% of the
 * plot height) and twilight-line overlays, the grid and axis labels of
 * the selected curve
 * (state.options.curve: "airmass", "altitude", "azimuth", or
 * "pa", the parallactic angle on its own -180 to +180 degree
 * left axis, with the right axis and its labels omitted), one curve
 * per target (interpolated from objCoords for moving targets, with
 * segments below the horizon omitted; the azimuth and pa curves are
 * drawn over the whole window and break where their value wraps), an
 * optional dashed Moon curve,
 * and, in airmass mode only, the threshold
 * line, the X = 2 reference, and, when state.options.bands is set, the
 * per-target usable-window bands with transit ticks, a red now marker
 * (a vertical line with a filled circle at the top of the plot, shown when
 * the current time lies in the view window, kept live by the now tick, a
 * fast redraw that fires once a second while the current time lies in the
 * window, at most once a minute while it lies before the window, and not at
 * all once it is past the window's end), and a dashed sky-time line
 * (a vertical at the sky view's shown time, labeled with the mean local
 * sidereal time at that instant, the RA transiting there, shown when the
 * sky view is on with its Chart line option and the time lies in the
 * view window). The bottom time axis is
 * labeled in the observatory's time zone, or in local sidereal time
 * (round sidereal hours) when state.options.lstAxis is set; the top
 * axis shows the same ticks in UTC either way.
 *
 * The target curves, the Moon curve, and the usable-window bands are
 * read from the shared astronomy grid (ensureAstroGrid) when the
 * visible window spans at least 64 grid steps, and computed exactly
 * when it is narrower; the twilight shading, the twilight marker
 * lines, and the Sun's dusk events come from the grid in either case,
 * and the transit ticks are always computed exactly.
 *
 * @returns {undefined} Nothing returned.
 *
 * @param {boolean} [fast] - When true, skip re-rendering the summary
 *     and calendar panels, which do not depend on the view window;
 *     used for live redraws while dragging.
 *
 * Outputs: the canvas contents, lastPlot (plot rectangle), lastCurve
 *     (curve mode used), the status bar (empty on success), the now
 *     tick's timer (armed or cleared to match the view window), and —
 *     unless fast — the summary and calendar panels.
 */
function draw(fast) {
  var size = sizeCanvas();
  var w = size.w, h = size.h;
  var obs = state.observatory;

  ctx.clearRect(0, 0, w, h);
  ctx.fillStyle = THEME.bg;
  ctx.fillRect(0, 0, w, h);

  ctx.textAlign = "center";
  ctx.textBaseline = "alphabetic";
  ctx.fillStyle = THEME.fg;
  ctx.font = "500 13px " + FONT;
  ctx.fillText("Airmass chart \u2014 " + (obs.name || "Custom observatory"), w / 2, 20);

  var tz = resolveTz(obs.timezone);
  var badTz = tz !== (obs.timezone || "").trim();
  var startMs = startUtcMs();
  var endMs = endUtcMs();
  var msg = null;
  if (badTz) msg = "Time zone '" + obs.timezone + "' not recognized \u2014 using UTC.";
  if (startMs == null) msg = "Start time is not parseable (expected YYYY-MM-DD HH:MM).";
  else if (!isFinite(state.time_range.days) || state.time_range.days <= 0) {
    msg = "Duration must be a positive number of days.";
  }

  ctx.font = "11px " + FONT;
  ctx.fillStyle = THEME.fg_dim;
  if (startMs != null && msg === null) {
    var vrSub = viewRange();
    var zoomed = vrSub.t0 !== startMs || vrSub.t1 !== endMs;
    ctx.fillText(localStamp(vrSub.t0) + " \u2192 " + localStamp(vrSub.t1) + " local" +
                 (zoomed ? "  \u00b7  zoomed (double-click to reset)" : ""), w / 2, 36);
  } else {
    ctx.fillText("Fix the time range to draw the chart", w / 2, 36);
  }
  setStatus(msg);
  if (msg !== null) {
    nowTickStop();
    clearSummary();
    ctx.fillStyle = THEME.error;
    ctx.font = "13px " + FONT;
    ctx.fillText(msg, w / 2, h / 2);
    return;
  }

  var M = { l: 56, r: 52, t: 72, b: 58 };
  var plot = { x: M.l, y: M.t, w: w - M.l - M.r, h: h - M.t - M.b };
  lastPlot = plot;
  updateHScroll();
  var vr = viewRange();
  var v0 = vr.t0, v1 = vr.t1;
  var grid = ensureAstroGrid();
  var wide = (v1 - v0) >= grid.stepMs * 64;
  var gk0 = Math.max(0, Math.floor((v0 - grid.t[0]) / grid.stepMs));
  var gk1 = Math.min(grid.n - 1, Math.ceil((v1 - grid.t[0]) / grid.stepMs));
  var curve = state.options.curve;
  var yMin = curve === "pa" ? -180 : 0;
  var ySpan = curve === "pa" ? 360 : curve === "azimuth" ? 360 : 90;
  var lstMode = state.options.lstAxis;
  lastCurve = curve;
  function X(ms) { return plot.x + ((ms - v0) / (v1 - v0)) * plot.w; }
  /** Map a curve value (altitude for the airmass and altitude curves, azimuth for the azimuth curve, parallactic angle for the pa curve) to pixel y. */
  function Y(v) { return plot.y + (1 - (v - yMin) / ySpan) * plot.h; }

  // axis background + twilight shading
  ctx.fillStyle = THEME.axes_bg;
  ctx.fillRect(plot.x, plot.y, plot.w, plot.h);
  var shading = gridSunShading(v0, v1);
  for (var si = 0; si < shading.length; si++) {
    var iv = shading[si];
    ctx.fillStyle = THEME.shade[iv[2]];
    ctx.fillRect(X(iv[0]), plot.y, X(iv[1]) - X(iv[0]), plot.h);
  }

  // cloud-cover band from the open-meteo forecast (behind grid and curves)
  var wxShown = false;
  if (state.options.weather) {
    weatherRefresh();
    var wx = weatherHours();
    if (wx) {
      ctx.save();
      ctx.beginPath();
      ctx.rect(plot.x, plot.y, plot.w, plot.h);
      ctx.clip();
      var wpts = [];
      for (var wpi = 0; wpi < wx.length; wpi++) {
        if (wx[wpi].ms >= v0 - 3600000 && wx[wpi].ms <= v1 + 3600000)
          wpts.push(wx[wpi]);
      }
      if (wpts.length > 1) {
        ctx.globalAlpha = 0.15;
        ctx.fillStyle = "rgb(185, 195, 215)";
        ctx.beginPath();
        ctx.moveTo(X(wpts[0].ms), plot.y + plot.h);
        for (var wqi = 0; wqi < wpts.length; wqi++) {
          var wcc = Math.max(0, Math.min(100, wpts[wqi].cc));
          ctx.lineTo(X(wpts[wqi].ms),
                     plot.y + plot.h - (wcc / 100) * plot.h * 0.3);
        }
        ctx.lineTo(X(wpts[wpts.length - 1].ms), plot.y + plot.h);
        ctx.closePath();
        ctx.fill();
        wxShown = true;
      }
      ctx.restore();
    }
  }

  // rain / storm symbols along the plot top, one per forecast-hour bucket
  if (state.options.weather) {
    var wxSyms = weatherHours();
    if (wxSyms) {
      var spacing = 3600000 * plot.w / (v1 - v0);
      var gk = Math.max(1, Math.ceil(14 / spacing));
      var wsSlots = {};
      for (var wsi = 0; wsi < wxSyms.length; wsi++) {
        var wh = wxSyms[wsi];
        if (wh.ms < v0 || wh.ms >= v1) continue;
        var wkind = weatherSymbolKind(wh);
        if (!wkind) continue;
        var wsSlot = Math.floor((wh.ms - v0) / (gk * 3600000));
        if (wkind === "storm" || !wsSlots[wsSlot])
          wsSlots[wsSlot] = wkind;
      }
      for (var wsKey in wsSlots) {
        var wsx = X(v0 + (Number(wsKey) + 0.5) * gk * 3600000);
        if (wsx < plot.x + 6 || wsx > plot.x + plot.w - 6) continue;
        if (wsSlots[wsKey] === "storm") drawStormSymbol(wsx, plot.y + 9);
        else drawRainSymbol(wsx, plot.y + 9);
      }
    }
  }

  // moon-phase glyph at each local midnight, with its illuminated
  // fraction in percent beside it (always shown)
  var mnSpPx = 86400000 * plot.w / (v1 - v0);
  var mnMs = nextLocalMidnight(tz, v0);
  while (mnMs < v1) {
    var mni = moonPhaseInfo(jdFromUtcMs(mnMs));
    var mnx = X(mnMs);
    drawMoonGlyph(ctx, mnx, plot.y + 26, 8, mni.elongDeg);
    if (mnSpPx > 46 && mnx + 36 < plot.x + plot.w) {
      ctx.font = "10px " + FONT;
      ctx.textAlign = "left";
      ctx.fillStyle = THEME.fg_dim;
      ctx.fillText(Math.round(mni.illum * 100) + "%", mnx + 10, plot.y + 30);
    }
    mnMs = nextLocalMidnight(tz, mnMs + 1);
  }

  // twilight marker lines: thin verticals at the sun's -6 / -12 deg crossings
  if (state.options.civil || state.options.nautical) {
    var twSpecs = [];
    if (state.options.civil) twSpecs.push({ alt: -6, color: "#ffd966" });
    if (state.options.nautical) twSpecs.push({ alt: -12, color: "#89b4d6" });
    for (var twi = 0; twi < twSpecs.length; twi++) {
      var twEvs = gridTwilightEvents(v0, v1, twSpecs[twi].alt);
      ctx.strokeStyle = twSpecs[twi].color;
      ctx.lineWidth = 1;
      for (var evi = 0; evi < twEvs.length; evi++) {
        var ex = X(twEvs[evi]);
        ctx.beginPath(); ctx.moveTo(ex, plot.y); ctx.lineTo(ex, plot.y + plot.h); ctx.stroke();
      }
    }
  }

  var ticks = lstMode ? lstTimeTicks(v0, v1, obs.lon)
    : timeTicks(v0, v1, tz);

  // grid
  ctx.strokeStyle = "rgba(69, 71, 90, 0.6)";
  ctx.lineWidth = 1;
  var altTicks = [0, 15, 30, 45, 60, 75, 90];
  var airTicks = [1, 1.5, 2, 4, 8, 20];
  var azTicks = [0, 45, 90, 135, 180, 225, 270, 315, 360];
  var paTicks = [-180, -90, 0, 90, 180];
  var gridVals, leftVals, leftF, leftFmt, rightVals = null, rightF = null, rightFmt = null;
  if (curve === "pa") {
    gridVals = paTicks;
    leftVals = paTicks;
    leftF = function (v) { return Y(v); };
    leftFmt = function (v) { return v + "\u00b0"; };
  } else if (curve === "azimuth") {
    gridVals = azTicks;
    leftVals = azTicks;
    leftF = function (v) { return Y(v); };
    leftFmt = function (v) { return v + "\u00b0"; };
  } else if (curve === "altitude") {
    gridVals = altTicks;
    leftVals = altTicks;
    leftF = function (v) { return Y(v); };
    leftFmt = function (v) { return v + "\u00b0"; };
    rightVals = airTicks;
    rightF = function (v) { return Y(altFromAirmass(v)); };
    rightFmt = function (v) { return String(v); };
  } else {
    gridVals = airTicks;
    leftVals = airTicks;
    leftF = function (v) { return Y(altFromAirmass(v)); };
    leftFmt = function (v) { return String(v); };
    rightVals = altTicks;
    rightF = function (v) { return Y(v); };
    rightFmt = function (v) { return v + "\u00b0"; };
  }
  for (var gi = 0; gi < gridVals.length; gi++) {
    var gy = leftF(gridVals[gi]);
    ctx.beginPath(); ctx.moveTo(plot.x, gy); ctx.lineTo(plot.x + plot.w, gy); ctx.stroke();
  }
  for (var gi2 = 0; gi2 < ticks.length; gi2++) {
    var gx = X(lstMode ? ticks[gi2].ms : ticks[gi2]);
    ctx.beginPath(); ctx.moveTo(gx, plot.y); ctx.lineTo(gx, plot.y + plot.h); ctx.stroke();
  }

  // X = 2 reference line (airmass curve only)
  if (curve === "airmass") {
  var y2 = Y(altFromAirmass(2));
  ctx.save();
  ctx.setLineDash([3, 3]);
  ctx.strokeStyle = THEME.fg_dim;
  ctx.beginPath(); ctx.moveTo(plot.x, y2); ctx.lineTo(plot.x + plot.w, y2); ctx.stroke();
  ctx.restore();
  ctx.fillStyle = THEME.fg_dim;
  ctx.font = "11px " + FONT;
  ctx.textAlign = "right";
  ctx.fillText("X = 2", plot.x + plot.w - 4, y2 + 13);
  }

  // parse all targets up front (shared by window bands, curves, and summary)
  var errors = [], below = [], legend = [];
  var targets = [];
  state.objects.forEach(function (obj, oi) {
    if (obj.hidden === true) return;  // hidden targets don't draw
    var name = obj.name || "Target " + (oi + 1);
    var color = obj.color || PALETTE[0];
    try {
      parseRa(obj.ra); parseDec(obj.dec);  // validate
      targets.push({ name: name, color: color, obj: obj, oi: oi });
    } catch (e) {
      errors.push(name + ": " + e.message);
    }
  });

  // airmass threshold line + per-target usable-window bands (behind curves)
  if (state.options.windows && curve === "airmass") {
    var thrAlt = altFromAirmass(state.options.threshold);
    var yt = Y(thrAlt);
    ctx.save();
    ctx.setLineDash([5, 4]);
    ctx.strokeStyle = THEME.fg_dim;
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(plot.x, yt); ctx.lineTo(plot.x + plot.w, yt); ctx.stroke();
    ctx.restore();
    ctx.fillStyle = THEME.fg_dim;
    ctx.font = "11px " + FONT;
    ctx.textAlign = "right";
    ctx.fillText("X = " + state.options.threshold.toFixed(2), plot.x + plot.w - 4, yt - 5);

    if (state.options.bands) {
      var bstep = Math.max(60000, (v1 - v0) / 800);
      var bn = Math.ceil((v1 - v0) / bstep) + 1;
      ctx.save();
      ctx.globalAlpha = 0.12;
      targets.forEach(function (tg) {
        var ok, runs, grow = wide ? grid.targets[tg.oi] : null;
        if (grow != null) {
          ok = [];
          for (var gk = gk0; gk <= gk1; gk++)
            ok.push(grow.alt[gk] >= thrAlt);
          runs = trueRuns(ok, grid.t[gk0], grid.stepMs);
        } else {
          ok = [];
          for (var k = 0; k < bn; k++) {
            var ms = v0 + k * bstep;
            if (ms > v1) break;
            var jd = jdFromUtcMs(ms);
            var c = objCoords(tg.obj, ms);
            var tt = precessIcrsToTete(c.raDeg, c.dec, jd);
            ok.push(altitude(tt.raDeg / 15, tt.dec, jd, obs.lat, obs.lon) >= thrAlt);
          }
          runs = trueRuns(ok, v0, bstep);
        }
        ctx.fillStyle = tg.color;
        for (var ri = 0; ri < runs.length; ri++) {
          var xa = X(Math.max(runs[ri][0], v0));
          var xb = X(Math.min(runs[ri][1], v1));
          if (xb > xa) ctx.fillRect(xa, plot.y, xb - xa, plot.h);
        }
      });
      ctx.restore();
    }

    // transit ticks on the time axis, colored per target
    targets.forEach(function (tg) {
      var mid = objCoords(tg.obj, 0.5 * (v0 + v1));
      var trs = transitTimes(precessIcrsToTete(mid.raDeg, mid.dec, jdFromUtcMs(v0)).raDeg / 15, v0, v1, obs.lon);
      ctx.fillStyle = tg.color;
      for (var tti = 0; tti < trs.length; tti++) {
        ctx.fillRect(X(trs[tti]) - 1.5, plot.y + plot.h - 8, 3, 8);
      }
    });
  }

  // target curves
  var step = Math.min(5 * 60 * 1000, Math.max(1000, (v1 - v0) / 400));
  var n = Math.ceil((v1 - v0) / step) + 1;
  targets.forEach(function (tg) {
    var name = tg.name, color = tg.color, tobj = tg.obj;
    var grow = wide ? grid.targets[tg.oi] : null;
    var pts = [];
    if (grow != null) {
      for (var gk = gk0; gk <= gk1; gk++)
        pts.push([grid.t[gk], grow.alt[gk], grow.az[gk], airmass(grow.alt[gk]), grow.pa[gk]]);
    } else {
      for (var k = 0; k < n; k++) {
        var ms = v0 + k * step;
        if (ms > v1) break;
        var jd = jdFromUtcMs(ms);
        var c = objCoords(tobj, ms);
        var tt = precessIcrsToTete(c.raDeg, c.dec, jd);
        var hd = horizonCoords(tt.raDeg / 15, tt.dec, jd, obs.lat, obs.lon);
        pts.push([ms, hd.alt, hd.az, airmass(hd.alt),
                  parallacticAngle(tt.raDeg / 15, tt.dec, jd, obs.lat, obs.lon)]);
      }
    }
    var vi = curve === "azimuth" ? 2 : (curve === "airmass" ? 3 : (curve === "pa" ? 4 : 1));
    var finite = pts.filter(function (p) {
      return isFinite(p[vi]) && p[0] >= v0 && p[0] <= v1; });
    if (finite.length === 0) return;
    var rises = false;
    if (grow != null) {
      rises = grow.maxAlt > 0;
    } else {
      var cstep = Math.max(15 * 60 * 1000, (endMs - startMs) / 400);
      for (var ck = 0; ck <= Math.ceil((endMs - startMs) / cstep); ck++) {
        var cjd = jdFromUtcMs(startMs + ck * cstep);
        var cc = objCoords(tobj, startMs + ck * cstep);
        var ctt = precessIcrsToTete(cc.raDeg, cc.dec, cjd);
        if (altitude(ctt.raDeg / 15, ctt.dec, cjd, obs.lat, obs.lon) > 0) { rises = true; break; }
      }
    }
    if (!rises) below.push(name);
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.6;
    ctx.setLineDash(tobj.kind === "reference" ? [5, 4] : []);
    ctx.save();
    ctx.beginPath();
    ctx.rect(plot.x, plot.y, plot.w, plot.h);
    ctx.clip();
    ctx.beginPath();
    var open = false, prevVal = null;
    for (var pi = 0; pi < pts.length; pi++) {
      var val = pts[pi][vi];
      if (!isFinite(val) || (curve === "altitude" && val <= 0)) {
        open = false; prevVal = null; continue;
      }
      if (open && (curve === "azimuth" || curve === "pa") &&
          prevVal !== null && Math.abs(val - prevVal) > 180) open = false;
      var px = X(pts[pi][0]), py = curve === "airmass" ? Y(altFromAirmass(val)) : Y(val);
      if (!open) { ctx.moveTo(px, py); open = true; } else ctx.lineTo(px, py);
      prevVal = val;
    }
    ctx.stroke();
    ctx.restore();
    legend.push({ name: tobj.kind === "reference" ? name + " (ref)" : name,
                  color: color, objName: tobj.name || "" });
  });

  // Moon curve (dashed, desaturated) + legend entry
  if (state.options.moon) {
    var mpts = [];
    if (wide) {
      for (var mgk = gk0; mgk <= gk1; mgk++)
        mpts.push([grid.t[mgk], grid.moon.alt[mgk], grid.moon.az[mgk], grid.moon.pa[mgk]]);
    } else {
      for (var mk = 0; mk < n; mk++) {
        var ms = v0 + mk * step;
        if (ms > v1) break;
        var jd = jdFromUtcMs(ms);
        var mr = moonTopocentric(jd, obs.lat, obs.lon, obs.elevation_m);
        var mhd = horizonCoords(mr.raH, m.dec, jd, obs.lat, obs.lon);
        mpts.push([ms, mhd.alt, mhd.az,
                   parallacticAngle(mr.raH, m.dec, jd, obs.lat, obs.lon)]);
      }
    }
    ctx.save();
    ctx.beginPath();
    ctx.rect(plot.x, plot.y, plot.w, plot.h);
    ctx.clip();
    ctx.setLineDash([6, 4]);
    ctx.strokeStyle = "#9aa5c4";
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    var moonOpen = false;
    var mprev = null;
    for (var mpi = 0; mpi < mpts.length; mpi++) {
      var mval = curve === "azimuth" ? mpts[mpi][2]
                 : (curve === "airmass" ? airmass(mpts[mpi][1]) : (curve === "pa" ? mpts[mpi][3] : mpts[mpi][1]));
      if (!isFinite(mval) || (curve === "altitude" && mval <= 0)) {
        moonOpen = false; mprev = null; continue;
      }
      if (moonOpen && (curve === "azimuth" || curve === "pa") &&
          mprev !== null && Math.abs(mval - mprev) > 180) moonOpen = false;
      var mpx = X(mpts[mpi][0]), mpy = curve === "airmass" ? Y(altFromAirmass(mval)) : Y(mval);
      if (!moonOpen) { ctx.moveTo(mpx, mpy); moonOpen = true; } else ctx.lineTo(mpx, mpy);
      mprev = mval;
    }
    ctx.stroke();
    ctx.restore();
    legend.push({ name: "Moon", color: "#9aa5c4" });
  }

  // Cloud-cover band entry; the swatch uses a higher alpha than the
  // band itself so it reads at legend size.
  if (wxShown)
    legend.push({ name: "Cloud cover (fill height = %)",
                  color: "rgb(185, 195, 215)", alpha: 0.45 });

  // plot border
  ctx.strokeStyle = THEME.border;
  ctx.lineWidth = 1;
  ctx.strokeRect(plot.x, plot.y, plot.w, plot.h);

  // Now marker: a red vertical line with a filled circle at the top of
  // the plot, drawn when the current time lies in the view window.
  var nowMs = Date.now();
  if (nowMs >= v0 && nowMs <= v1) {
    var nx = X(nowMs);
    ctx.strokeStyle = "#ef4444";
    ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.moveTo(nx, plot.y); ctx.lineTo(nx, plot.y + plot.h); ctx.stroke();
    ctx.fillStyle = "#ef4444";
    ctx.beginPath(); ctx.arc(nx, plot.y, 4.5, 0, 2 * Math.PI); ctx.fill();
  }
  // Keep the marker live with the current time: one fast redraw a second
  // while it lies in the window, a wake at most once a minute before it
  // (left off while the chart is hidden).
  if (state.options.chart) nowTickArm(nowMs, v0, v1);

  // Sky-time line: a dashed vertical at the sky view's shown time,
  // labeled with the mean local sidereal time at that instant (the
  // RA transiting there), drawn when the sky view is on with its
  // Chart line option and the time lies in the view window.
  if (state.options.sky && state.options.skySync) {
    var skt = skyTimeMs();
    if (skt != null && skt >= v0 && skt <= v1) {
      var skx = X(skt);
      ctx.strokeStyle = "#38bdf8";
      ctx.lineWidth = 1.5;
      ctx.setLineDash([6, 4]);
      ctx.beginPath(); ctx.moveTo(skx, plot.y); ctx.lineTo(skx, plot.y + plot.h); ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = "#38bdf8";
      ctx.beginPath(); ctx.arc(skx, plot.y, 3.5, 0, 2 * Math.PI); ctx.fill();
      var skLst = lstDeg(jdFromUtcMs(skt), obs.lon) / 15;
      ctx.font = "10px " + FONT;
      ctx.textAlign = "center";
      ctx.fillText("LST " + pad2(Math.floor(skLst)) + ":" +
        pad2(Math.floor((skLst - Math.floor(skLst)) * 60)),
        Math.min(Math.max(skx, plot.x + 32), plot.x + plot.w - 32),
        plot.y + 13);
      legend.push({ name: "Sky view time", color: "#38bdf8" });
    }
  }

  // tick marks + labels
  ctx.font = "11px " + FONT;
  ctx.strokeStyle = THEME.fg;
  ctx.fillStyle = THEME.fg;
  ctx.textAlign = "right";
  for (var li = 0; li < leftVals.length; li++) {
    var ly = leftF(leftVals[li]);
    ctx.fillText(leftFmt(leftVals[li]), plot.x - 6, ly + 3.5);
    ctx.beginPath(); ctx.moveTo(plot.x - 4, ly); ctx.lineTo(plot.x, ly); ctx.stroke();
  }
  if (rightVals) {
    ctx.textAlign = "left";
    for (var ai = 0; ai < rightVals.length; ai++) {
      var ay = rightF(rightVals[ai]);
      ctx.fillText(rightFmt(rightVals[ai]), plot.x + plot.w + 6, ay + 3.5);
      ctx.beginPath(); ctx.moveTo(plot.x + plot.w, ay); ctx.lineTo(plot.x + plot.w + 4, ay); ctx.stroke();
    }
  }
  var fmt = fmtLabel(tz);
  var fmtUtc = fmtLabel("UTC");
  var lastRight = -Infinity;
  var topLabels = [];
  ctx.textAlign = "center";
  for (var ti = 0; ti < ticks.length; ti++) {
    var tickMs = lstMode ? ticks[ti].ms : ticks[ti];
    var tx = X(tickMs);
    ctx.beginPath(); ctx.moveTo(tx, plot.y + plot.h); ctx.lineTo(tx, plot.y + plot.h + 4); ctx.stroke();
    ctx.beginPath(); ctx.moveTo(tx, plot.y); ctx.lineTo(tx, plot.y - 4); ctx.stroke();
    var label = lstMode ? ticks[ti].h + "h" : fmt.format(new Date(tickMs));
    var tw = ctx.measureText(label).width;
    if (tx - tw / 2 >= lastRight + 4) {
      ctx.fillText(label, tx, plot.y + plot.h + 17);
      lastRight = tx + tw / 2;
      topLabels.push([tx, fmtUtc.format(new Date(tickMs))]);
    }
  }
  for (var tl = 0; tl < topLabels.length; tl++)
    ctx.fillText(topLabels[tl][1], topLabels[tl][0], plot.y - 8);
  ctx.font = "10px " + FONT;
  ctx.fillStyle = THEME.fg_dim;
  ctx.fillText("UTC", plot.x + plot.w / 2, plot.y - 22);
  ctx.font = "11px " + FONT;
  ctx.fillStyle = THEME.fg;

  // Dawn/dusk ticks: rising/setting arrows under the axis, each
  // centered on its twilight shading band's edge, the S/C/N/A
  // letter to the arrow's left; omitted when the range exceeds
  // two weeks, when the events crowd the axis beyond readability
  if (state.options.dusk && v1 - v0 <= 2 * 7 * 86400000) {
    var duskSpecs = [
      { alt: 0, letter: "S", color: THEME.fg },
      { alt: -6, letter: "C", color: "#ffd966" },
      { alt: -12, letter: "N", color: "#89b4d6" },
      { alt: -18, letter: "A", color: "#55779f" }
    ];
    var duskEvs = gridSunEventsView(v0, v1);
    var lastLx = -Infinity;
    ctx.font = "10px " + FONT;
    for (var de = 0; de < duskEvs.length; de++) {
      var ev = duskEvs[de];
      var spec = null;
      for (var ds = 0; ds < duskSpecs.length; ds++) {
        if (duskSpecs[ds].alt === ev.alt) spec = duskSpecs[ds];
      }
      var dx = X(ev.ms);
      if (dx - lastLx < 16) continue; // keep the letters readable when events crowd
      lastLx = dx;
      ctx.fillStyle = spec.color;
      ctx.textAlign = "center";
      ctx.fillText(spec.letter, dx - 7, plot.y + plot.h + 31);
      var axx = dx, ayy = plot.y + plot.h + 22, ah = 12;
      ctx.strokeStyle = spec.color;
      ctx.lineWidth = 1.25;
      ctx.beginPath();
      ctx.moveTo(axx, ev.dir > 0 ? ayy + ah : ayy);
      ctx.lineTo(axx, ev.dir > 0 ? ayy : ayy + ah);
      ctx.stroke();
      ctx.beginPath();
      if (ev.dir > 0) {
        ctx.moveTo(axx - 4, ayy + 6); ctx.lineTo(axx, ayy); ctx.lineTo(axx + 4, ayy + 6);
      } else {
        ctx.moveTo(axx - 4, ayy + ah - 6); ctx.lineTo(axx, ayy + ah); ctx.lineTo(axx + 4, ayy + ah - 6);
      }
      ctx.stroke();
    }
  }

  // axis labels
  ctx.textAlign = "center";
  ctx.fillText(lstMode ? "Local sidereal time (LST)"
    : "Local time (" + (obs.timezone || "UTC") + ")",
    plot.x + plot.w / 2, h - 8);
  var leftAxis = curve === "azimuth" ? "Azimuth" : curve === "pa" ? "Parallactic angle" : curve === "altitude" ? "Altitude" : "Airmass X";
  var rightAxis = curve === "altitude" ? "Airmass X" : "Altitude";
  ctx.save();
  ctx.translate(12, plot.y + plot.h / 2);
  ctx.rotate(-Math.PI / 2);
  ctx.fillText(leftAxis, 0, 0);
  ctx.restore();
  if (curve !== "azimuth" && curve !== "pa") {
    ctx.save();
    ctx.translate(w - 8, plot.y + plot.h / 2);
    ctx.rotate(Math.PI / 2);
    ctx.fillText(rightAxis, 0, 0);
    ctx.restore();
  }

  // parse errors (lower left)
  ctx.textAlign = "left";
  ctx.fillStyle = THEME.error;
  for (var ei = 0; ei < errors.length; ei++) {
    ctx.fillText(errors[ei], plot.x + 8,
                 plot.y + plot.h - 10 - (errors.length - 1 - ei) * 14);
  }

  // below horizon for whole range (upper right)
  ctx.textAlign = "right";
  ctx.fillStyle = THEME.fg_dim;
  for (var bi = 0; bi < below.length; bi++) {
    ctx.fillText(below[bi] + ": below horizon for whole range",
                 plot.x + plot.w - 8, plot.y + 16 + bi * 14);
  }

  if (!fast) {
    renderSummary();
    renderCalendar();
    renderLegend(legend);
    renderWxReport();
    if (state.options.wxReport) {
      wxReportRefresh();
      nwsReportRefresh();
    }
    if (state.options.sky) drawSky();
  }
  refreshPanelOrderButtons();
}

// --------------------------------------------------------- view interaction
// Minimum zoomed span (ms) and pixel width of the resizable plot edges.
var MIN_WINDOW_MS = 10 * 60 * 1000;
var EDGE_PX = 8;
var MIN_CHART_H = 240, MAX_CHART_H = 1600;  // manual chart height bounds (px)
var MIN_CHART_W = 340;  // manual chart box width bound (px), canvas min + padding
var BOTTOM_PX = 8, CORNER_PX = 14;  // resize hit zones on the chart box
var tooltipEl = $("tooltip");
var xhairEl = $("xhair");

/**
 * Time span currently shown, clamped to the range.
 *
 * @returns {{t0: ?number, t1: ?number}} Span in epoch ms, or {null, null}
 *     when the range is invalid.
 */
function viewRange() {
  var s = startUtcMs(), e = endUtcMs();
  if (s == null || e == null || !(e > s)) return { t0: null, t1: null };
  if (view == null) return { t0: s, t1: e };
  var t0 = Math.max(s, view.t0), t1 = Math.min(e, view.t1);
  if (t1 - t0 < MIN_WINDOW_MS) {
    var mid = 0.5 * (t0 + t1);
    var nt0 = mid - MIN_WINDOW_MS / 2, nt1 = mid + MIN_WINDOW_MS / 2;
    if (nt0 < s) { nt0 = s; nt1 = s + MIN_WINDOW_MS; }
    else if (nt1 > e) { nt1 = e; nt0 = e - MIN_WINDOW_MS; }
    t0 = Math.max(s, nt0); t1 = Math.min(e, nt1);
  }
  return { t0: t0, t1: t1 };
}

/**
 * Reset the zoomed view to the full range.
 */
function invalidateView() { view = null; hideTooltip(); }

/**
 * Clamp a proposed time span into the range at the minimum width.
 *
 * @param {number} t0 - Proposed start, epoch ms.
 * @param {number} t1 - Proposed end, epoch ms.
 * @returns {?{t0: number, t1: number}} The clamped span, or null when it
 *     already is the full range.
 */
function clampWindow(t0, t1) {
  var s = startUtcMs(), e = endUtcMs();
  if (t0 < s) { t1 += s - t0; t0 = s; }
  if (t1 > e) { t0 -= t1 - e; t1 = e; }
  t0 = Math.max(s, t0); t1 = Math.min(e, t1);
  if (t1 - t0 < MIN_WINDOW_MS) {
    var mid = 0.5 * (t0 + t1);
    var nt0 = mid - MIN_WINDOW_MS / 2, nt1 = mid + MIN_WINDOW_MS / 2;
    if (nt0 < s) { nt0 = s; nt1 = s + MIN_WINDOW_MS; }
    else if (nt1 > e) { nt1 = e; nt0 = e - MIN_WINDOW_MS; }
    t0 = Math.max(s, nt0); t1 = Math.min(e, nt1);
  }
  if (t0 === s && t1 === e) return null;
  return { t0: t0, t1: t1 };
}

/**
 * Hide the hover tooltip and crosshair.
 */
function hideTooltip() {
  tooltipEl.style.display = "none";
  xhairEl.style.display = "none";
}

/**
 * Pointer position relative to the canvas.
 *
 * @param {MouseEvent|Touch} e - Mouse or touch event.
 * @returns {{x: number, y: number}}
 */
function canvasPos(e) {
  var rect = canvas.getBoundingClientRect();
  return { x: e.clientX - rect.left, y: e.clientY - rect.top };
}

/**
 * Fill and position the hover tooltip for a pointer event.
 *
 * The thin vertical crosshair line follows the cursor over the plot
 * always; while the Hover text option (state.options.hoverText,
 * default on) is set, the tooltip lists the local time with its UTC
 * equivalent, then per target the altitude, azimuth, airmass,
 * parallactic angle, its rate of change in degrees per minute, and
 * (with the moon curve on) the Moon separation; the Moon line adds
 * its altitude, illuminated fraction, and phase name.
 *
 * @param {MouseEvent|{clientX: number, clientY: number}} e - Pointer
 *     event; client coordinates position the hover.
 */
function updateTooltip(e) {
  var plot = lastPlot;
  var vr = viewRange();
  var pos = canvasPos(e);
  if (!plot || vr.t0 == null ||
      pos.x < plot.x || pos.x > plot.x + plot.w ||
      pos.y < plot.y || pos.y > plot.y + plot.h) { hideTooltip(); return; }
  var boxRect = canvas.parentElement.getBoundingClientRect();
  var relX = e.clientX - boxRect.left, relY = e.clientY - boxRect.top;
  var canvasTop = canvas.getBoundingClientRect().top - boxRect.top;
  xhairEl.style.display = "block";
  xhairEl.style.left = relX + "px";
  xhairEl.style.top = canvasTop + plot.y + "px";
  xhairEl.style.height = plot.h + "px";
  if (!state.options.hoverText) return;
  var obs = state.observatory;
  var ms = vr.t0 + (pos.x - plot.x) / plot.w * (vr.t1 - vr.t0);
  var jd = jdFromUtcMs(ms);
  var moon = state.options.moon ? moonTopocentric(jd, obs.lat, obs.lon, obs.elevation_m) : null;
  var lines = [localStamp(ms) + " local  (" + utcStamp(ms) + " UTC)"];
  state.objects.forEach(function (obj, oi) {
    if (obj.hidden === true) return;  // hidden targets get no hover line
    var name = obj.name || "Target " + (oi + 1);
    if (obj.kind === "reference") name += " (ref)";
    var c;
    try {
      c = objCoords(obj, ms);
    } catch (err) {
      lines.push(name + ":  (unparseable coordinates)");
      return;
    }
    var tt = precessIcrsToTete(c.raDeg, c.dec, jd);
    var hd = horizonCoords(tt.raDeg / 15, tt.dec, jd, obs.lat, obs.lon);
    var info = targetInfoText(obj);
    if (hd.alt <= 0) {
      lines.push(name + ":  alt " + hd.alt.toFixed(1) + "\u00b0  (below horizon)" +
                 (info ? "  " + info : ""));
      return;
    }
    var q = parallacticAngle(tt.raDeg / 15, tt.dec, jd, obs.lat, obs.lon);
    var rate = parallacticAngleRate(tt.raDeg / 15, tt.dec, jd, obs.lat, obs.lon);
    var line = name + ":  alt " + hd.alt.toFixed(1) + "\u00b0  az " + hd.az.toFixed(1) +
               "\u00b0  X " + airmass(hd.alt).toFixed(2) +
               "  PA " + (isFinite(q) ? q.toFixed(1) + "\u00b0" : "\u2014") +
               "  dPA/min " + (isFinite(rate) ?
                 (rate >= 0 ? "+" : "") + rate.toFixed(2) + "\u00b0" : "\u2014");
    if (moon) {
      line += "  moon " + angularSep(tt.raDeg / 15, tt.dec, moon.raH, moon.dec).toFixed(1) + "\u00b0";
    }
    line += info ? "  " + info : "";
    lines.push(line);
  });
  if (moon) {
    var mAlt = altitude(moon.raH, moon.dec, jd, obs.lat, obs.lon);
    var mpi = moonPhaseInfo(jd);
    lines.push("Moon:  alt " + mAlt.toFixed(1) + "\u00b0  " +
               Math.round(mpi.illum * 100) + "% lit \u00b7 " + mpi.name);
  }
  tooltipEl.textContent = lines.join("\n");
  tooltipEl.style.display = "block";
  var tw = tooltipEl.offsetWidth, th = tooltipEl.offsetHeight;
  var left = relX + 14;
  if (left + tw > boxRect.width - 4) left = relX - tw - 14;
  tooltipEl.style.left = Math.max(4, left) + "px";
  tooltipEl.style.top = Math.max(4, Math.min(relY + 14, boxRect.height - th - 4)) + "px";
}

// Wheel over the chart box: a plain wheel is left alone so the page
// scrolls normally; ctrl/meta zooms about the cursor.
chartBox.addEventListener("wheel", function (e) {
  if (!e.ctrlKey && !e.metaKey) return;
  var vr = viewRange();
  if (vr.t0 == null || !lastPlot) return;
  e.preventDefault();
  var f = Math.max(0, Math.min(1, (canvasPos(e).x - lastPlot.x) / lastPlot.w));
  var anchor = vr.t0 + f * (vr.t1 - vr.t0);
  var factor = Math.exp(e.deltaY * 0.003);
  view = clampWindow(anchor - (anchor - vr.t0) * factor, anchor + (vr.t1 - anchor) * factor);
  hideTooltip();
  scheduleRedraw();
}, { passive: false });

// Mouse down: start an edge-resize or pan drag.
canvas.addEventListener("mousedown", function (e) {
  if (e.button !== 0) return;
  var vr = viewRange();
  if (vr.t0 == null || !lastPlot || lastPlot.w < 40) return;
  var pos = canvasPos(e);
  var inY = pos.y >= lastPlot.y && pos.y <= lastPlot.y + lastPlot.h;
  var mode;
  if (inY && pos.x < lastPlot.x + EDGE_PX) mode = "left";
  else if (inY && pos.x > lastPlot.x + lastPlot.w - EDGE_PX) mode = "right";
  else if (pos.x >= lastPlot.x && pos.x <= lastPlot.x + lastPlot.w && inY) mode = "pan";
  else return;
  dragState = { kind: "plot", mode: mode, x0: pos.x, t0: vr.t0, t1: vr.t1 };
  canvas.style.cursor = mode === "pan" ? "grabbing" : "ew-resize";
  hideTooltip();
  e.preventDefault();
});

// Mouse move: continue the in-progress drag, redrawing live. A pan
// moves the window against the drag, like grabbing the plot.
window.addEventListener("mousemove", function (e) {
  if (!dragState) return;
  if (dragState.kind === "sidebar") {
    sidebarW = Math.round(Math.max(SIDEBAR_MIN_W,
       Math.min(SIDEBAR_MAX_W, dragState.w0 + e.clientX - dragState.x0)));
    applySidebarW();
    return;
  }
  if (dragState.kind === "chart") {
    applyChartResize(dragState, e.clientX, e.clientY);
    return;
  }
  if (dragState.kind === "panel") {
    applyPanelResize(dragState.el, dragState, e.clientX, e.clientY);
    return;
  }
  if (dragState.kind === "sed-edge") {
    sedSizeH = Math.round(Math.max(SED_CHART_MIN_H,
       Math.min(SED_CHART_MAX_H, dragState.h0 + e.clientY - dragState.y0)));
    redrawSedCanvas();
    return;
  }
  if (dragState.kind === "sed-sep-edge") {
    var __ss = sedSeparateSections[dragState.idx];
    if (__ss) {
      var __so = sedSeparateOpts[dragState.idx];
      __so.sizeH = Math.round(Math.max(SED_CHART_MIN_H,
        Math.min(SED_CHART_MAX_H,
                 dragState.h0 + e.clientY - dragState.y0)));
      drawSedCanvas(__ss.bands, __ss.color, __ss.canvas,
                    sedModelForObj(__ss.obj), sedSectionOpts(dragState.idx));
    }
    return;
  }
  if (!lastPlot) return;
  var scale = (dragState.t1 - dragState.t0) / lastPlot.w;
  var dx = canvasPos(e).x - dragState.x0;
  if (dragState.mode === "pan") {
    view = clampWindow(dragState.t0 - dx * scale, dragState.t1 - dx * scale);
  } else if (dragState.mode === "left") {
    view = clampWindow(
      Math.min(dragState.t0 + dx * scale, dragState.t1 - MIN_WINDOW_MS), dragState.t1);
  } else {
    view = clampWindow(
      dragState.t0, Math.max(dragState.t1 + dx * scale, dragState.t0 + MIN_WINDOW_MS));
  }
  drawNow();
});

// Mouse up: end the drag.
window.addEventListener("mouseup", function () {
  if (dragState) {
    if (dragState.kind === "panel") finishPanelResize(dragState.el);
    if (dragState.kind === "sidebar") {
      try { localStorage.setItem(SIDEBAR_W_KEY, String(sidebarW)); }
      catch (e) { /* private mode */ }
    }
    dragState = null;
    canvas.style.cursor = "";
    chartBox.style.cursor = "";
  }
});

// Mouse move (no drag): set the cursor and update the tooltip.
canvas.addEventListener("mousemove", function (e) {
  if (dragState) return;
  var pos = canvasPos(e);
  var vr = viewRange();
  if (lastPlot && vr.t0 != null &&
      pos.x >= lastPlot.x && pos.x <= lastPlot.x + lastPlot.w &&
      pos.y >= lastPlot.y && pos.y <= lastPlot.y + lastPlot.h) {
    var atEdge = pos.x < lastPlot.x + EDGE_PX || pos.x > lastPlot.x + lastPlot.w - EDGE_PX;
    canvas.style.cursor = atEdge ? "ew-resize" : "crosshair";
    updateTooltip(e);
  } else {
    canvas.style.cursor = "";
    hideTooltip();
  }
});

canvas.addEventListener("mouseleave", hideTooltip);

// Double click: reset zoom to the full range.
canvas.addEventListener("dblclick", function () {
  if (view != null) { view = null; hideTooltip(); scheduleRedraw(); }
});

/**
 * Apply one step of a manual chart-box resize.
 *
 * Sets the manual canvas height and the box width for the active
 * edge, then resizes and redraws the chart.
 *
 * @param {{mode: string, x0: number, y0: number, w0: number,
 *          h0: number}} st - Resize state captured at drag start;
 *     h0 is the canvas height and w0 the box width, in CSS px.
 * @param {number} x - Current pointer clientX, px.
 * @param {number} y - Current pointer clientY, px.
 *
 * Outputs: chartSizeH, chartBox.style.width, the canvas element size,
 *     and the chart on screen.
 */
function applyChartResize(st, x, y) {
  if (st.mode === "bottom" || st.mode === "corner")
    chartSizeH = Math.round(Math.max(MIN_CHART_H,
                       Math.min(MAX_CHART_H, st.h0 + y - st.y0)));
  if (st.mode === "right" || st.mode === "corner")
    chartBox.style.width = Math.round(Math.max(MIN_CHART_W,
       Math.min(chartBox.parentElement.clientWidth, st.w0 + x - st.x0))) + "px";
  sizeCanvas();
  drawNow();
}

// ---------------------------------------------------- panel resize
// Every rounded panel carries the same manual resize as the chart
// box: drag its right edge (width), bottom edge (height), or its
// bottom-right corner (both); the manual size persists for the session.
var PANEL_MIN_W = 220, PANEL_MIN_H = 96;  // panel resize bounds (px)
var RESIZABLE_PANELS = ["panel-observatory", "panel-time", "panel-display",
                        "panel-targets", "panel-workspace",
                        "summary-panel", "calendar-panel",
                        "finding-panel", "sed-panel", "sky-panel"];

/**
 * Apply one step of a manual panel resize.
 *
 * @param {HTMLElement} el - Panel element being resized.
 * @param {{mode: string, x0: number, y0: number, w0: number,
 *          h0: number}} st - Resize state captured at drag start, in
 *     CSS px.
 * @param {number} x - Current pointer clientX, px.
 * @param {number} y - Current pointer clientY, px.
 *
 * Outputs: el.style.height and/or el.style.width, clamped to the
 *     panel's parent element width; for #sed-panel, the canvases'
 *     manual height (from the vertical drag delta, clamped to the
 *     proportional bounds) and the plot redrawn live.
 */
function applyPanelResize(el, st, x, y) {
  if (st.mode === "bottom" || st.mode === "corner")
    el.style.height = Math.round(Math.max(PANEL_MIN_H, st.h0 + y - st.y0)) + "px";
  if (st.mode === "right" || st.mode === "corner")
    el.style.width = Math.round(Math.max(PANEL_MIN_W,
       Math.min(el.parentElement ? el.parentElement.clientWidth : 99999,
                st.w0 + x - st.x0))) + "px";
  if (el.id === "sed-panel") {
    if ((st.mode === "bottom" || st.mode === "corner") &&
        st.ch0 != null)
      sedSizeH = Math.max(SED_CHART_MIN_H,
                          Math.min(SED_CHART_MAX_H, st.ch0 + y - st.y0));
    if (state.options.sed) {
      if (state.options.sedTarget !== "separate") sizeSedCanvas();
      redrawSedCanvas();
    }
  }
  if (el.id === "sky-panel" && state.options.sky) drawSky();
}

/**
 * Finish a manual panel resize.
 *
 * The panel's content reflows only once the drag ends, so a layout
 * that reads the panel's inner width (findingCanvasSize) first sees
 * the new size here; the finding window re-runs its shared square
 * layout on the release, not at the next target change.
 *
 * @param {HTMLElement} el - Panel the resize drag ended on.
 *
 * Outputs: el's resize cursor cleared; for #finding-panel,
 *     updateFindingChart re-runs, re-sizing the star chart, the sky
 *     image and both panes to the new shared square; for #sed-panel
 *     with the SED on, the canvas redrawn at its final size.
 */
function finishPanelResize(el) {
  el.style.cursor = "";
  if (el.id === "finding-panel") updateFindingChart();
  if (el.id === "sed-panel" && state.options.sed) redrawSedCanvas();
  if (el.id === "sky-panel" && state.options.sky) drawSky();
}

/**
 * Pointer position relative to a panel.
 *
 * @param {HTMLElement} el - Panel element.
 * @param {{clientX: number, clientY: number}} e - Pointer event part.
 * @returns {{x: number, y: number}} CSS px position inside the panel.
 */
function panelPos(el, e) {
  var rect = el.getBoundingClientRect();
  return { x: e.clientX - rect.left, y: e.clientY - rect.top };
}

/**
 * Resize hit test on a panel.
 *
 * @param {HTMLElement} el - Panel element.
 * @param {{x: number, y: number}} pos - panelPos of the pointer.
 * @returns {?string} "corner", "right", or "bottom" when the pointer
 *     is in the corresponding zone, null otherwise.
 */
function panelResizeMode(el, pos) {
  if (pos.x > el.clientWidth - CORNER_PX &&
      pos.y > el.clientHeight - CORNER_PX) return "corner";
  if (pos.x > el.clientWidth - BOTTOM_PX) return "right";
  if (pos.y > el.clientHeight - BOTTOM_PX) return "bottom";
  return null;
}

/**
 * Attach the manual resize handles to one panel.
 *
 * Mouse and single-finger touch drag the panel's right edge, bottom
 * edge, or bottom-right corner; hovering sets the matching resize
 * cursor. Drags continue in the window mousemove handler and end on
 * mouseup or touchend, which run finishPanelResize (re-laying out
 * the finding window).
 *
 * @param {string} id - Element id of the panel.
 *
 * Outputs: mousedown, mousemove, touchstart, touchmove and touchend
 *     listeners on the panel; for #sed-panel the drag state also
 *     records the canvas height at drag start (ch0).
 */
function makePanelResizable(id) {
  var el = $(id);
  el.addEventListener("mousedown", function (e) {
    if (e.button !== 0) return;
    var mode = panelResizeMode(el, panelPos(el, e));
    if (!mode) return;
    dragState = { kind: "panel", el: el, mode: mode,
                  x0: e.clientX, y0: e.clientY,
                  w0: el.clientWidth, h0: el.clientHeight };
    if (el.id === "sed-panel")
      dragState.ch0 = sedResizeBase().clientHeight;
    el.style.cursor = mode === "corner" ? "nwse-resize" :
                      (mode === "right" ? "ew-resize" : "ns-resize");
    e.preventDefault();
  });
  el.addEventListener("mousemove", function (e) {
    if (dragState) return;
    var mode = panelResizeMode(el, panelPos(el, e));
    el.style.cursor = mode === "corner" ? "nwse-resize" :
                      (mode === "right" ? "ew-resize" :
                       (mode === "bottom" ? "ns-resize" : ""));
  });
  el.addEventListener("touchstart", function (e) {
    if (e.touches.length !== 1) return;
    var mode = panelResizeMode(el, panelPos(el, e.touches[0]));
    if (!mode) return;
    touchState = { kind: "panel", el: el, mode: mode,
                   x0: e.touches[0].clientX, y0: e.touches[0].clientY,
                   w0: el.clientWidth, h0: el.clientHeight };
    if (el.id === "sed-panel")
      touchState.ch0 = sedResizeBase().clientHeight;
    e.preventDefault();
  }, { passive: false });
  el.addEventListener("touchmove", function (e) {
    if (!touchState || touchState.kind !== "panel" ||
        touchState.el !== el) return;
    applyPanelResize(el, touchState, e.touches[0].clientX,
                     e.touches[0].clientY);
    e.preventDefault();
  }, { passive: false });
  el.addEventListener("touchend", function (e) {
    if (e.touches.length === 0 && touchState &&
        touchState.kind === "panel" && touchState.el === el) {
      touchState = null;
      finishPanelResize(el);
    }
  });
}
RESIZABLE_PANELS.forEach(makePanelResizable);

// -------------------------------------------------- SED plot bottom edge
// Drag the strip under the SED plot to set the plot's manual
// height, clamped to the plot's proportional bounds, without
// resizing the panel; the same sedSizeH the panel's bottom-edge
// drag uses, so the two agree, and the plot re-lays live on
// every move (redrawSedCanvas sizes and redraws the shown
// canvas or canvases).
$("sed-edge").addEventListener("mousedown", function (e) {
  if (e.button !== 0) return;
  dragState = { kind: "sed-edge",
                y0: e.clientY, h0: sedResizeBase().clientHeight };
  e.preventDefault();
});

// -------------------------------------------------- SED point hover
// The canvases record their plotted points' canvas coordinates on
// each draw (drawSedCanvas, drawSedMulti); hovering within 8 px of
// a point shows a tooltip in the SED panel anchored 12 px below the
// point with the band (and the target's name in the together view),
// the effective wavelength, and the magnitude or the plotted flux
// value with its error; it hides when the pointer moves away from
// the point or leaves the canvas, when the panel updates or the
// canvases redraw, and a drag in progress (dragState) never raises
// it.
var sedTooltip = null;

/**
 * Return the SED point tooltip element, creating it on first use.
 *
 * The tooltip is an absolutely-positioned child of the SED panel
 * (the panel's position: relative anchors it) and stays hidden
 * until a point is hovered.
 *
 * Outputs: the tooltip element as a child of the SED panel, on
 *     first use.
 *
 * @returns {HTMLDivElement} The tooltip element.
 */
function sedTooltipEl() {
  if (!sedTooltip) {
    sedTooltip = document.createElement("div");
    sedTooltip.className = "sed-tooltip";
    $("sed-panel").appendChild(sedTooltip);
  }
  return sedTooltip;
}

/**
 * Find the plotted point nearest a canvas position, within 8 px.
 *
 * The canvases record their points' canvas coordinates on each draw
 * (drawSedCanvas, drawSedMulti); this returns the first recorded
 * point within 8 px of (x, y), in plot order, or null when none is
 * that close.
 *
 * @param {HTMLCanvasElement} canvas - The canvas holding __sedPts.
 * @param {number} x - Position x in canvas coordinates, CSS px.
 * @param {number} y - Position y in canvas coordinates, CSS px.
 * @returns {Object|null} The nearest point record, or null.
 */
function sedPointAt(canvas, x, y) {
  var pts = canvas.__sedPts || [];
  for (var i = 0; i < pts.length; i++) {
    var dx = pts[i].x - x, dy = pts[i].y - y;
    if (dx * dx + dy * dy <= 64) return pts[i];
  }
  return null;
}

/**
 * Build the tooltip text for one plotted point.
 *
 * An observed point's lines are the band (the target's name plus
 * two spaces in the together view), the effective wavelength in
 * micrometers to three decimals, and the magnitude with its error
 * when the record states one; for the Vega-calibrated bands (U, B,
 * V, R, I, J, H, K) two more lines give both flux values, F_lambda
 * in W m^-2 um^-1 and lambda F_lambda in W m^-2, under their axis
 * labels, in three-decimal exponential notation (other bands show
 * no flux lines); a final line gives the reference where the record
 * states one. A model point (flagged model, magnitude units only)
 * instead lists the band with a "(model)" suffix, the wavelength,
 * the model magnitude, both flux values where the band is
 * Vega-calibrated (the fit scaling N times the model's per-band
 * flux, sedModelBandFlux), and a final line naming the model's
 * family, Teff, log g, and N.
 *
 * @param {Object} pt - A point record from a canvas's __sedPts: an
 *     observed point's band, um, mag, err, ref, yval (and label in
 *     the together view), or a model point's band, um, mag, model,
 *     modelKey, family, teffK, logg, N (and label in the together
 *     view).
 * @returns {string} The tooltip text, lines joined with newlines.
 */
function sedTooltipText(pt) {
  if (pt.model) {
    var mlines = [(pt.label ? pt.label + "  " : "") + pt.band
                   + " (model)",
                   "\u03bb = " + pt.um.toFixed(3) + " \u00b5m",
                   "mag = " + pt.mag.toFixed(3)];
    if (sedFluxZeroUm(pt.band) != null) {
      var mf = sedModelBandFlux(pt.modelKey, pt.band);
      mlines.push(sedUnitsYLabel("flux") + " = "
                  + (pt.N * mf).toExponential(3));
      mlines.push(sedUnitsYLabel("fluxlam") + " = "
                  + (pt.N * mf * pt.um).toExponential(3));
    }
    mlines.push("model: " + pt.family + " " + pt.teffK + " K (log g "
                + pt.logg.toFixed(1) + "), N = "
                + pt.N.toExponential(3));
    return mlines.join("\n");
  }
  var lines = [(pt.label ? pt.label + "  " : "") + pt.band,
               "\u03bb = " + pt.um.toFixed(3) + " \u00b5m",
               "mag = " + pt.mag
                 + (pt.err != null ? " \u00b1 " + pt.err : "")];
  if (sedFluxZeroUm(pt.band) != null) {
    var row = { band: pt.band, um: pt.um, mag: pt.mag };
    lines.push(sedUnitsYLabel("flux") + " = "
               + sedYVal(row, "flux").toExponential(3));
    lines.push(sedUnitsYLabel("fluxlam") + " = "
               + sedYVal(row, "fluxlam").toExponential(3));
  }
  if (pt.ref != null) lines.push("ref = " + pt.ref);
  return lines.join("\n");
}

/**
 * Show the tooltip anchored 12 px below a plotted point, or hide it.
 *
 * The anchor is the point's canvas position translated into panel
 * coordinates (the canvas rect minus the panel rect, so a per-target
 * canvas in the separate view places the tooltip over that canvas);
 * the tooltip's left edge is flipped to the point's left side when
 * it would overflow the panel's right edge. A null point hides it.
 *
 * @param {HTMLCanvasElement} canvas - The canvas the point was on.
 * @param {Object|null} pt - The point record, or null to hide.
 *
 * Outputs: the tooltip's text, position, and display.
 */
function showSedTooltip(canvas, pt) {
  var tip = sedTooltipEl();
  if (!pt) { tip.style.display = "none"; return; }
  var cr = canvas.getBoundingClientRect(),
      pr = $("sed-panel").getBoundingClientRect();
  var base = cr.left - pr.left;
  var left = base + pt.x;
  var pw = $("sed-panel").clientWidth;
  if (pw && left + (tip.offsetWidth || 0) > pw)
    left = base + pt.x - (tip.offsetWidth || 0) - 4;
  tip.style.left = left + "px";
  tip.style.top = (cr.top - pr.top + pt.y + 12) + "px";
  tip.textContent = sedTooltipText(pt);
  tip.style.display = "block";
}

/**
 * Hover handler for the SED canvases: show the hovered point's
 * tooltip, or hide it when no point is within 8 px.
 *
 * A panel or plot drag in progress (dragState) is left alone, so a
 * drag over the plot never raises the tooltip.
 *
 * @param {MouseEvent} e - The mousemove event; the pointer is
 *     translated into the canvas's own coordinates.
 */
function sedCanvasHover(e) {
  if (dragState) return;
  var r = this.getBoundingClientRect();
  showSedTooltip(this,
      sedPointAt(this, e.clientX - r.left, e.clientY - r.top));
}

/**
 * Hide the SED tooltip when the pointer leaves its canvas.
 *
 * @param {MouseEvent} e - The mouseleave event; the canvas itself is
 *     the event target.
 *
 * Outputs: the tooltip's display (hidden).
 */
function sedCanvasLeave(e) {
  showSedTooltip(this, null);
}

$("sed-chart").addEventListener("mousemove", sedCanvasHover);
$("sed-chart").addEventListener("mouseleave", sedCanvasLeave);

// ------------------------------------------------ sidebar column resize
// Drag the strip at the right edge of the left column to resize the
// whole sidebar; the width persists in browser storage.
var SIDEBAR_MIN_W = 240, SIDEBAR_MAX_W = 900;  // sidebar bounds (px)
var SIDEBAR_W_KEY = "airmass-gui:sidebar-w";
var sidebarW = 340;  // current sidebar width, px; default matches the CSS

/**
 * Whether the two-column layout is active.
 *
 * @returns {boolean} True when the viewport is wider than 900 px, the
 *     break where the media query collapses the layout to one column.
 */
function sidebarWide() {
  return (window.innerWidth || 1200) > 900;
}

/**
 * Apply the sidebar width to the layout grid.
 *
 * Sets the first grid track to the sidebar width in CSS px when the
 * wide layout is active; below the 900 px break the media query owns
 * the single-column layout, so the inline style is cleared instead.
 *
 * Outputs: the layout grid template, the canvas element size, and the
 *     chart on screen.
 */
function applySidebarW() {
  $("layout").style.gridTemplateColumns =
    sidebarWide() ? sidebarW + "px 1fr" : "";
  sizeCanvas();
  drawNow();
}

try {
  var storedSidebarW = parseInt(localStorage.getItem(SIDEBAR_W_KEY), 10);
  if (isFinite(storedSidebarW)) sidebarW = storedSidebarW;
} catch (e) { /* private mode */ }
sidebarW = Math.round(Math.max(SIDEBAR_MIN_W, Math.min(SIDEBAR_MAX_W, sidebarW)));
$("layout").style.gridTemplateColumns =
  sidebarWide() ? sidebarW + "px 1fr" : "";

// Mouse: start a column resize on the strip; the window mousemove
// handler continues it and mouseup stores the width.
$("sidebar-strip").addEventListener("mousedown", function (e) {
  if (e.button !== 0) return;
  dragState = { kind: "sidebar", x0: e.clientX, w0: sidebarW };
  e.preventDefault();
});

// Touch: one finger on the strip resizes the column, like the panels.
$("sidebar-strip").addEventListener("touchstart", function (e) {
  if (e.touches.length !== 1) return;
  touchState = { kind: "sidebar", x0: e.touches[0].clientX, w0: sidebarW };
  e.preventDefault();
}, { passive: false });
$("sidebar-strip").addEventListener("touchmove", function (e) {
  if (!touchState || touchState.kind !== "sidebar") return;
  sidebarW = Math.round(Math.max(SIDEBAR_MIN_W,
     Math.min(SIDEBAR_MAX_W, touchState.w0 + e.touches[0].clientX - touchState.x0)));
  applySidebarW();
  e.preventDefault();
}, { passive: false });
$("sidebar-strip").addEventListener("touchend", function (e) {
  if (e.touches.length === 0 && touchState &&
      touchState.kind === "sidebar") {
    touchState = null;
    try { localStorage.setItem(SIDEBAR_W_KEY, String(sidebarW)); }
    catch (err) { /* private mode */ }
  }
});

// -------------------------------------------------------- chart box resize
// Drag the chart box's right edge (width), bottom edge (height), or
// bottom-right corner (width and height); the manual size persists
// for the session.

/**
 * Pointer position relative to the chart box.
 *
 * @param {{clientX: number, clientY: number}} e - Pointer event part.
 * @returns {{x: number, y: number}} CSS px position inside the box.
 */
function boxPos(e) {
  var rect = chartBox.getBoundingClientRect();
  return { x: e.clientX - rect.left, y: e.clientY - rect.top };
}

/**
 * Resize hit test on the chart box.
 *
 * @param {{x: number, y: number}} pos - boxPos of the pointer.
 * @returns {?string} "corner", "right", or "bottom" when the pointer
 *     is in the corresponding zone, null otherwise.
 */
function chartResizeMode(pos) {
  if (pos.x > chartBox.clientWidth - CORNER_PX &&
      pos.y > chartBox.clientHeight - CORNER_PX) return "corner";
  if (pos.x > chartBox.clientWidth - BOTTOM_PX) return "right";
  if (pos.y > chartBox.clientHeight - BOTTOM_PX) return "bottom";
  return null;
}

// Mouse down on the bottom edge or corner: start a resize drag.
chartBox.addEventListener("mousedown", function (e) {
  if (e.button !== 0) return;
  var mode = chartResizeMode(boxPos(e));
  if (!mode) return;
  dragState = { kind: "chart", mode: mode, x0: e.clientX, y0: e.clientY,
                w0: chartBox.clientWidth, h0: canvas.clientHeight };
  chartBox.style.cursor = mode === "corner" ? "nwse-resize" :
                          (mode === "right" ? "ew-resize" : "ns-resize");
  e.preventDefault();
});

// Mouse move (no drag): resize cursors over the hit zones.
chartBox.addEventListener("mousemove", function (e) {
  if (dragState) return;
  var mode = chartResizeMode(boxPos(e));
  chartBox.style.cursor = mode === "corner" ? "nwse-resize" :
                          (mode === "right" ? "ew-resize" :
                           (mode === "bottom" ? "ns-resize" : ""));
});

// Touch: same zones with one finger.
chartBox.addEventListener("touchstart", function (e) {
  if (e.touches.length !== 1) return;
  var mode = chartResizeMode(boxPos(e.touches[0]));
  if (!mode) return;
  touchState = { kind: "chart", mode: mode,
                 x0: e.touches[0].clientX, y0: e.touches[0].clientY,
                 w0: chartBox.clientWidth, h0: canvas.clientHeight };
  e.preventDefault();
}, { passive: false });

chartBox.addEventListener("touchmove", function (e) {
  if (!touchState || touchState.kind !== "chart") return;
  var t = e.touches[0];
  applyChartResize(touchState, t.clientX, t.clientY);
  e.preventDefault();
}, { passive: false });

chartBox.addEventListener("touchend", function (e) {
  if (e.touches.length === 0) touchState = null;
});

// ---------------------------------------------------- horizontal scrollbar
// Visible scrollbar for the time window, plus a row of zoom buttons.
var scrollEl = $("hscroll");       // scrollbar track
var thumbEl = $("hscroll-thumb");  // scrollbar thumb
var scrollDrag = null;  // in-progress thumb drag
var MIN_THUMB_PX = 16;

/**
 * Position the scrollbar thumb to match the current time window.
 *
 * The thumb spans viewRange() as a fraction of the full range
 * (startUtcMs() to endUtcMs()); a window narrower than MIN_THUMB_PX
 * becomes a fixed-width thumb centered on the window midpoint.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: the thumb's left and width styles.
 */
function updateHScroll() {
  var s = startUtcMs(), e = endUtcMs();
  var vr = viewRange();
  if (vr.t0 == null || !(e > s)) { thumbEl.style.width = "0px"; return; }
  var track = scrollEl.clientWidth || 800;
  var left = (vr.t0 - s) / (e - s) * track;
  var width = (vr.t1 - vr.t0) / (e - s) * track;
  if (width < MIN_THUMB_PX) {
    left = left + width / 2 - MIN_THUMB_PX / 2;
    width = MIN_THUMB_PX;
    if (left < 0) left = 0;
    if (left > track - MIN_THUMB_PX) left = track - MIN_THUMB_PX;
  }
  thumbEl.style.left = Math.round(left * 10) / 10 + "px";
  thumbEl.style.width = Math.round(width * 10) / 10 + "px";
}

/**
 * Zoom the time window about its center.
 *
 * @param {number} factor - Multiplier for the new span; less than 1
 *     zooms in.
 * @returns {undefined} Nothing returned.
 *
 * Outputs: view and a scheduled redraw.
 */
function zoomBy(factor) {
  var vr = viewRange();
  if (vr.t0 == null) return;
  var anchor = 0.5 * (vr.t0 + vr.t1);
  view = clampWindow(anchor - (anchor - vr.t0) * factor,
                     anchor + (vr.t1 - anchor) * factor);
  scheduleRedraw();
}

// Zoom buttons, using the same factors as the + and - keys.
$("zoom-in").addEventListener("click", function () { zoomBy(0.8); });
$("zoom-out").addEventListener("click", function () { zoomBy(1.25); });
$("zoom-reset").addEventListener("click", function () {
  if (view != null) { view = null; hideTooltip(); scheduleRedraw(); }
});

/**
 * Center the time range on the current time.
 *
 * Expands the time range symmetrically about the current time, the
 * red now marker: the longer of the before-now and after-now
 * portions is kept and mirrored onto the shorter side, so the
 * current time sits exactly at the middle of the range. When the
 * current time lies outside the range, the range expands until it
 * is contained, mirrored the same way. The zoomed view is
 * discarded and the range is committed and saved like typing into
 * the Start field.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: state.time_range, the Start and End fields, a
 * saved state, and a scheduled redraw.
 */
function centerNow() {
  var s = startUtcMs(), e = endUtcMs();
  if (s == null || e == null || !(e > s)) return;
  var now = Date.now();
  var L = Math.max(Math.abs(now - s), Math.abs(now - e));
  state.time_range.start = localStamp(now - L);
  state.time_range.days = Math.round(2 * L / 86400000 * 10000) / 10000;
  syncAllControls();
  invalidateView();
  saveState();
  scheduleRedraw();
}

// Center button: expand the time range so the current time sits at its middle.
$("center-now").addEventListener("click", function () { centerNow(); });

// Scrollbar: dragging the thumb pans the window; clicking the track
// jumps the window to that position.
scrollEl.addEventListener("mousedown", function (e) {
  if (e.button !== 0) return;
  var vr = viewRange();
  if (vr.t0 == null) return;
  var s = startUtcMs(), full = endUtcMs() - s;
  var track = scrollEl.clientWidth || 800;
  var rect = scrollEl.getBoundingClientRect();
  var x = e.clientX - rect.left;
  var left = parseFloat(thumbEl.style.left) || 0;
  var width = parseFloat(thumbEl.style.width) || 0;
  if (e.target === thumbEl || (x >= left && x <= left + width)) {
    scrollDrag = { x0: e.clientX, t0: vr.t0, t1: vr.t1,
                   track: track, full: full };
  } else {
    var span = vr.t1 - vr.t0;
    var center = s + (x / track) * full;
    view = clampWindow(center - span / 2, center + span / 2);
    scheduleRedraw();
  }
  hideTooltip();
  e.preventDefault();
});
window.addEventListener("mousemove", function (e) {
  if (!scrollDrag) return;
  var dMs = (e.clientX - scrollDrag.x0) / scrollDrag.track * scrollDrag.full;
  view = clampWindow(scrollDrag.t0 + dMs, scrollDrag.t1 + dMs);
  drawNow();
});
window.addEventListener("mouseup", function () {
  if (scrollDrag) scrollDrag = null;
});

var touchState = null;
/**
 * Compute the distance between the two touches of a pinch gesture.
 *
 * @param {TouchEvent} e - The two-finger touch event.
 * @returns {number} Distance in CSS px.
 */
function touchDist(e) {
  var dx = e.touches[0].clientX - e.touches[1].clientX;
  var dy = e.touches[0].clientY - e.touches[1].clientY;
  return Math.sqrt(dx * dx + dy * dy);
}
// Touch start: begin a one-finger pan or a two-finger pinch.
canvas.addEventListener("touchstart", function (e) {
  var vr = viewRange();
  if (vr.t0 == null || !lastPlot || lastPlot.w < 40) return;
  if (e.touches.length === 2) {
    var rect = canvas.getBoundingClientRect();
    var midFrac = (0.5 * (e.touches[0].clientX + e.touches[1].clientX) - rect.left - lastPlot.x) / lastPlot.w;
    touchState = { kind: "plot", mode: "pinch", d0: Math.max(1, touchDist(e)),
                   f0: Math.max(0, Math.min(1, midFrac)), t0: vr.t0, t1: vr.t1 };
    hideTooltip();
    e.preventDefault();
  } else if (e.touches.length === 1) {
    var pos = canvasPos(e.touches[0]);
    if (pos.x < lastPlot.x || pos.x > lastPlot.x + lastPlot.w ||
        pos.y < lastPlot.y || pos.y > lastPlot.y + lastPlot.h) return;
    touchState = { kind: "plot", mode: "pan", x0: pos.x, t0: vr.t0,
                   t1: vr.t1, moved: false, clientX: e.touches[0].clientX,
                   clientY: e.touches[0].clientY };
    hideTooltip();
    e.preventDefault();
  }
}, { passive: false });

// Touch move: pan or pinch-zoom the view, redrawing live. A pan
// moves the window against the drag, like grabbing the plot.
canvas.addEventListener("touchmove", function (e) {
  if (!touchState || touchState.kind !== "plot" || !lastPlot) return;
  if (touchState.mode === "pan" && e.touches.length === 1) {
    touchState.moved = true;
    var scale = (touchState.t1 - touchState.t0) / lastPlot.w;
    var dx = canvasPos(e.touches[0]).x - touchState.x0;
    view = clampWindow(touchState.t0 - dx * scale, touchState.t1 - dx * scale);
  } else if (touchState.mode === "pinch" && e.touches.length === 2) {
    var ratio = Math.max(0.2, Math.min(5, touchDist(e) / touchState.d0));
    var anchor = touchState.t0 + touchState.f0 * (touchState.t1 - touchState.t0);
    view = clampWindow(anchor - (anchor - touchState.t0) / ratio,
                       anchor + (touchState.t1 - anchor) / ratio);
  }
  hideTooltip();
  drawNow();
  e.preventDefault();
}, { passive: false });

// Touch end: a tap shows the tooltip; pinch-to-one-finger continues as a pan.
canvas.addEventListener("touchend", function (e) {
  if (touchState && touchState.mode === "pan" && !touchState.moved &&
      e.touches.length === 0) {
    updateTooltip({ clientX: touchState.clientX, clientY: touchState.clientY });
  }
  if (e.touches.length === 0) {
    touchState = null;
  } else if (e.touches.length === 1 && touchState && touchState.mode === "pinch") {
    var vr2 = viewRange();
    var pos2 = canvasPos(e.touches[0]);
    touchState = { kind: "plot", mode: "pan", x0: pos2.x, t0: vr2.t0,
                   t1: vr2.t1, moved: true };
  }
  e.preventDefault();
}, { passive: false });

// Keys: arrows pan, +/- zoom about the center, 0/r reset.
window.addEventListener("keydown", function (e) {
  var tag = e.target && e.target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
  var vr = viewRange();
  var span = vr.t0 != null ? vr.t1 - vr.t0 : 0;
  var handled = true;
  if (e.key === "ArrowLeft") {
    if (vr.t0 != null) view = clampWindow(vr.t0 - 0.1 * span, vr.t1 - 0.1 * span);
  } else if (e.key === "ArrowRight") {
    if (vr.t0 != null) view = clampWindow(vr.t0 + 0.1 * span, vr.t1 + 0.1 * span);
  } else if (e.key === "+" || e.key === "=") {
    if (vr.t0 != null) {
      var anchor = 0.5 * (vr.t0 + vr.t1);
      view = clampWindow(anchor - (anchor - vr.t0) * 0.8, anchor + (vr.t1 - anchor) * 0.8);
    }
  } else if (e.key === "-" || e.key === "_") {
    if (vr.t0 != null) {
      var anchor2 = 0.5 * (vr.t0 + vr.t1);
      view = clampWindow(anchor2 - (anchor2 - vr.t0) * 1.25, anchor2 + (vr.t1 - anchor2) * 1.25);
    }
  } else if (e.key === "0" || e.key === "r" || e.key === "R") {
    view = null;
  } else {
    handled = false;
  }
  if (handled) { e.preventDefault(); hideTooltip(); drawNow(); }
});

// ------------------------------------------------------------- panel order
/**
 * True when the element is a visible panel window.
 *
 * A panel window is an element whose class list contains
 * "panel" and whose display is not "none". The reorder arrows
 * only ever move a panel past visible panels, so a hidden panel
 * is skipped and acts as if it were not in the column.
 *
 * @param {?Object} el - Element to test, or null.
 * @returns {boolean} True when el is a visible panel window.
 */
function panelIsVisible(el) {
  return !!el &&
      String(el.className || "").split(/\s+/).indexOf("panel") >= 0 &&
      el.style.display !== "none";
}

/**
 * Move a panel window one visible slot up or down in its column.
 *
 * The panel swaps with the nearest visible panel in the given
 * direction within its parent (the sidebar column or the main
 * column). Hidden panels are skipped, and the non-panel siblings
 * (the chart box, the sidebar strip) bound the column, so there
 * is nothing to swap with at the ends. The up/down arrows are
 * refreshed afterwards. The order is per-page only: it is not
 * part of the saved state, and a reload or Reset restores the
 * built-in layout.
 *
 * @param {Object} panel - The panel window to move.
 * @param {number} dir - -1 to move the panel up (toward the top
 *     of its column), +1 to move it down.
 */
function movePanel(panel, dir) {
  var parent = panel.parentElement;
  if (!parent) return;
  var kids = parent.children;
  var n = kids.length;
  var idx = -1;
  for (var i = 0; i < n; i++)
    if (kids[i] === panel) { idx = i; break; }
  if (idx < 0) return;
  var j = idx + dir;
  while (j >= 0 && j < n && !panelIsVisible(kids[j])) j += dir;
  if (j < 0 || j >= n) return;
  if (dir > 0) parent.insertBefore(kids[j], panel);
  else parent.insertBefore(panel, kids[j]);
  refreshPanelOrderButtons();
}

/**
 * Refresh the disabled state of every panel's up/down arrows.
 *
 * An arrow is disabled when there is no visible panel in that
 * direction in the panel's column, so a click is only possible
 * when the move it performs exists. Called after a move and at
 * the end of every redraw, which is where the optional panels
 * (the summary, the weather report, the finding chart, the
 * annual calendar) are shown and hidden.
 *
 * @returns {void} No value; updates the arrows' disabled state.
 */
function refreshPanelOrderButtons() {
  var panels = document.querySelectorAll(".panel");
  for (var p = 0; p < panels.length; p++) {
    var panel = panels[p];
    var parent = panel.parentElement;
    if (!parent) continue;
    var kids = parent.children;
    var n = kids.length;
    var idx = -1;
    for (var i = 0; i < n; i++)
      if (kids[i] === panel) { idx = i; break; }
    if (idx < 0) continue;
    var up = false, down = false;
    for (var j = idx - 1; j >= 0 && !up; j--)
      if (panelIsVisible(kids[j])) up = true;
    for (var k = idx + 1; k < n && !down; k++)
      if (panelIsVisible(kids[k])) down = true;
    var h2 = panel.children[0];
    if (!h2 || h2.tagName !== "H2") continue;
    var hc = h2.children;
    for (var b = 0; b < hc.length; b++) {
      var cls = String(hc[b].className || "");
      if (cls === "pu") hc[b].disabled = !up;
      else if (cls === "pd") hc[b].disabled = !down;
    }
  }
}

/**
 * Add up/down order arrows to every panel window's header.
 *
 * Each panel window whose first child is an <h2> gets two small
 * arrows at the right end of the header, stacked one above the
 * other; clicking one moves the panel one visible slot in that
 * direction within its column. The arrows are disabled at the
 * ends of a column and are refreshed by refreshPanelOrderButtons
 * whenever a panel is shown or hidden. Called once at startup;
 * the panel order itself is not part of the state.
 *
 * @returns {void} No value; appends the arrow buttons to the
 *     panel headers.
 */
function addPanelOrderButtons() {
  var panels = document.querySelectorAll(".panel");
  for (var p = 0; p < panels.length; p++) {
    var panel = panels[p];
    var h2 = panel.children[0];
    if (!h2 || h2.tagName !== "H2") continue;
    var dirs = [-1, 1];
    for (var d = 0; d < 2; d++) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = dirs[d] < 0 ? "pu" : "pd";
      btn.textContent = dirs[d] < 0 ? "\u25b2" : "\u25bc";
      btn.title = dirs[d] < 0 ? "Move this panel up" : "Move this panel down";
      btn.addEventListener("click",
          (function (el, dir) {
            return function () { movePanel(el, dir); };
          })(panel, dirs[d]));
      h2.appendChild(btn);
    }
  }
  refreshPanelOrderButtons();
}

// ------------------------------------------------------------------ wiring
var redrawTimer = null;
/**
 * Schedule a chart redraw 150 ms from now, replacing any pending one.
 */
function scheduleRedraw() {
  if (redrawTimer) clearTimeout(redrawTimer);
  redrawTimer = setTimeout(function () { redrawTimer = null; draw(); }, 150);
}

/**
 * Redraw the chart immediately, cancelling any pending debounced
 * redraw. Used for continuous input (drags, touches, key presses) so
 * the chart follows the pointer with no 150 ms delay; the summary and
 * calendar panels are skipped because they do not depend on the view
 * window.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: the canvas contents and a fresh lastPlot.
 */
function drawNow() {
  if (redrawTimer) { clearTimeout(redrawTimer); redrawTimer = null; }
  draw(true);
}

// Live now marker: while the current time lies in the view window, the
// chart redraws (fast) once a second so the red marker tracks real time
// without any interaction; while it lies before the window, a wake fires
// at most once a minute until it enters. Every draw (re)arms the timer,
// so no stale one ever outlives a redraw.
var nowTickTimer = null;
/**
 * Clear any pending now-tick redraw.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: nowTickTimer (cleared).
 */
function nowTickStop() {
  if (nowTickTimer != null) {
    clearTimeout(nowTickTimer);
    nowTickTimer = null;
  }
}

/**
 * Arm the next now-tick: one second from now while the current time
 * lies in the view window, at most one minute away while it lies
 * before it, and none once it is past the window's end (the next draw
 * re-arms it).
 *
 * @param {number} nowMs - The current time in epoch ms, as read by
 *     draw, so the schedule lines up with the marker it drew.
 * @param {number} v0 - The view window's start, in epoch ms.
 * @param {number} v1 - The view window's end, in epoch ms.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: nowTickTimer.
 */
function nowTickArm(nowMs, v0, v1) {
  nowTickStop();
  if (nowMs > v1) return;
  nowTickTimer = setTimeout(nowTick,
      (nowMs >= v0) ? 1000 : Math.min(v0 - nowMs, 60000));
}

/**
 * Fire the now tick: a fast chart redraw, which re-arms or stops the
 * tick to match the window. A pending debounced full redraw already
 * covers the redraw, so the tick yields to it.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: the canvas contents, via draw.
 */
function nowTick() {
  nowTickTimer = null;
  if (redrawTimer != null) return;
  draw(true);
}

// Preset change: swap in a preset's observatory, or clear the preset key for Custom.
$("preset").addEventListener("change", function () {
  var name = this.value;
  if (name !== "Custom") {
    for (var i = 0; i < OBSERVATORIES.length; i++) {
      if (OBSERVATORIES[i].name === name) {
        state.observatory = {
          name: name,
          lat: OBSERVATORIES[i].lat,
          lon: OBSERVATORIES[i].lon,
          elevation_m: OBSERVATORIES[i].elevation_m,
          timezone: OBSERVATORIES[i].timezone,
          preset: name,
        };
        break;
      }
    }
    syncAllControls();
  } else {
    state.observatory.preset = null;
  }
  commitObsFields();
  saveState();
  scheduleRedraw();
});
["lat", "lon", "elev"].forEach(function (id) {
  $(id).addEventListener("input", onObsField);
});
// The time zone is a dropdown: commit on change, like the other fields.
$("tz").addEventListener("change", onObsField);
// Start stamp: parseStamp normalizes the text (a bare date completes
// to local midnight); unusable text is not committed, the last
// usable range is kept, and the status line says what the field
// wants.
$("start").addEventListener("input", function () {
  var st = parseStamp(this.value);
  if (st === null) {
    setStatus("Start needs YYYY-MM-DD HH:MM (or YYYY-MM-DD).");
    return;
  }
  state.time_range.start = st;
  if (this.value !== st) this.value = st;
  var e = endUtcMs();
  $("end").value = e == null ? "" : localStamp(e);
  setStatus("");
  invalidateView();
  saveState();
  scheduleRedraw();
});
// End stamp: parseStamp normalizes the text (a bare date completes
// to local midnight); commits as a new duration (end minus start);
// an end at or before the start is ignored, and unusable text is
// not committed, with the status line saying what the field wants.
$("end").addEventListener("input", function () {
  var st = parseStamp(this.value);
  var s = startUtcMs();
  if (st === null || s == null) {
    setStatus("End needs YYYY-MM-DD HH:MM (or YYYY-MM-DD).");
    return;
  }
  var p = st.split(" "), d = p[0].split("-"), tm = p[1].split(":");
  var e = wallToUtc(resolveTz(state.observatory.timezone),
                    +d[0], +d[1], +d[2], +tm[0], +tm[1], 0);
  if (e <= s) {
    setStatus("End is at or before the start; ignored.");
    return;
  }
  state.time_range.days = Math.round((e - s) / 86400000 * 10000) / 10000;
  if (this.value !== st) this.value = st;
  setStatus("");
  invalidateView();
  saveState();
  scheduleRedraw();
});
// Today button: a one-day range centered on tonight's midpoint in
// the observatory's time zone - the night's closing local midnight -
// running from the current local noon to the next local noon
// (todayStart with the duration set to one day first).
$("today-btn").addEventListener("click", function () {
  state.time_range.days = 1;
  state.time_range.start = todayStart(state);
  syncAllControls();
  invalidateView();
  saveState();
  scheduleRedraw();
});
// Night-of dropdown: set the range to the chosen local night, one
// day long starting at its local midnight.
$("night-of").addEventListener("change", function () {
  var v = this.value;
  if (!v) return;
  var m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(v);
  if (!m) return;
  var tz = resolveTz(state.observatory.timezone);
  state.time_range.start = localStamp(
      wallToUtc(tz, +m[1], +m[2], +m[3], 0, 0, 0));
  state.time_range.days = 1;
  syncAllControls();
  invalidateView();
  saveState();
  scheduleRedraw();
});

/**
 * Set the window duration from the 1 / 2 / 3 preset buttons.
 *
 * Writes the duration in days to the state (the start is kept, so the
 * end moves), invalidates the zoomed view, saves the state, and
 * schedules a redraw.
 *
 * @param {number} n - Duration in days.
 */
function setDurationDays(n) {
  state.time_range.days = n;
  syncAllControls();
  invalidateView();
  saveState();
  scheduleRedraw();
}
[1, 2, 3].forEach(function (n) {
  $("days-" + n).addEventListener("click", function () {
    setDurationDays(n);
  });
});

/**
 * Number of days in a calendar month.
 *
 * @param {number} y - Year.
 * @param {number} mo - Month, 1-12.
 * @returns {number} Days in that month (28-31).
 */
function monthLen(y, mo) {
  return new Date(Date.UTC(y, mo, 0)).getUTCDate();
}

/**
 * Shift the whole time range, keeping its duration.
 *
 * With a nonzero month count the start moves by that many local
 * calendar months, clamping the day of month to the shorter month
 * (January 31 becomes February 28); otherwise it moves by whole
 * 24-hour blocks. The end follows the start; the zoomed view is
 * discarded and the range is committed and saved.
 *
 * @param {number} months - Calendar months to move the start by (0, +1, or -1).
 * @param {number} days - 24-hour blocks to move the start by (0, +1, or +7).
 * @returns {undefined} Nothing returned.
 *
 * Outputs: state.time_range, the Start and End fields, a saved state,
 * and a scheduled redraw.
 */
function shiftRange(months, days) {
  var s = startUtcMs();
  if (s == null) return;
  var tz = resolveTz(state.observatory.timezone);
  var ns;
  if (months) {
    var p = tzParts(tz, s);
    var total = p.year * 12 + (p.month - 1) + months;
    var y = Math.floor(total / 12);
    var mo = total - y * 12 + 1;
    ns = wallToUtc(tz, y, mo, Math.min(p.day, monthLen(y, mo)),
                   p.hour, p.minute, 0);
  } else {
    ns = s + days * 86400000;
  }
  state.time_range.start = localStamp(ns);
  syncAllControls();
  invalidateView();
  saveState();
  scheduleRedraw();
}
[["shift-pd", 0, 1], ["shift-nd", 0, -1], ["shift-pwk", 0, 7],
 ["shift-nwk", 0, -7], ["shift-pmo", 1, 0], ["shift-nmo", -1, 0]]
.forEach(function (b) {
  $(b[0]).addEventListener("click", function () {
    shiftRange(b[1], b[2]);
  });
});
// The Display item names (the panel-jump spans) jump to their
// panels: the span's data-panel attribute names the panel, and
// JUMP_CHECKBOX names the checkbox that shows it.
var JUMP_CHECKBOX = {
  "chart-box": "chart-chk",
  "summary-panel": "windows-chk",
  "wxreport-panel": "wxreport-chk",
  "calendar-panel": "calendar-chk",
  "finding-panel": "finding-chk",
  "sed-panel": "sed-chk",
  "sky-panel": "sky-chk",
  "notes-panel": "notes-chk"
};

/**
 * Scroll the page to a Display panel, turning it on first if hidden.
 *
 * The name's click stops the label's default toggle, so this runs in
 * its place: a hidden panel is shown first (its display checkbox
 * checked and its change handler run, so the panel's content
 * refreshes and the state stays consistent), then the page scrolls
 * to it.
 *
 * @param {string} panelId - The panel's id, a key of JUMP_CHECKBOX.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: the panel shown and the page scrolled to it, smooth, at
 * the top of the view.
 */
function jumpToPanel(panelId) {
  var panel = $(panelId);
  if (panel.style.display === "none") panel.style.display = "";
  var chk = $(JUMP_CHECKBOX[panelId]);
  if (chk && !chk.checked) {
    chk.checked = true;
    chk.dispatchEvent({ type: "change" });
  }
  panel.scrollIntoView({ behavior: "smooth", block: "start" });
}

/**
 * Click a Display name to jump to its panel.
 *
 * Attaches a click handler to each name span in the Display panel;
 * the handler stops the label's default behavior (which would
 * toggle the span's checkbox) and jumps to the span's data-panel
 * instead.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: a click handler on every name span with the panel-jump
 * class.
 */
function wireDisplayJumps() {
  var spans = document.querySelectorAll(".panel-jump");
  for (var i = 0; i < spans.length; i++) {
    (function (span) {
      span.addEventListener("click", function (ev) {
        ev.preventDefault();
        ev.stopPropagation();
        jumpToPanel(span.getAttribute("data-panel"));
      });
    })(spans[i]);
  }
}
wireDisplayJumps();

$("chart-chk").addEventListener("change", function () {
  state.options.chart = this.checked;
  chartBox.style.display = this.checked ? "" : "none";
  if (!this.checked) {
    hideTooltip();
    nowTickStop();
  }
  saveState();
  scheduleRedraw();
});
$("windows-chk").addEventListener("change", function () {
  state.options.windows = this.checked;
  saveState();
  scheduleRedraw();
});
$("bands-chk").addEventListener("change", function () {
  state.options.bands = this.checked;
  saveState();
  scheduleRedraw();
});
$("windows-target").addEventListener("change", function () {
  state.options.windowsTarget = this.value;
  saveState();
  scheduleRedraw();
});
$("calendar-target").addEventListener("change", function () {
  state.options.calendarTarget = this.value;
  saveState();
  scheduleRedraw();
});
$("moon-chk").addEventListener("change", function () {
  state.options.moon = this.checked;
  saveState();
  scheduleRedraw();
});
$("civil-chk").addEventListener("change", function () {
  state.options.civil = this.checked;
  saveState();
  scheduleRedraw();
});
$("nautical-chk").addEventListener("change", function () {
  state.options.nautical = this.checked;
  saveState();
  scheduleRedraw();
});
$("dusk-chk").addEventListener("change", function () {
  state.options.dusk = this.checked;
  saveState();
  scheduleRedraw();
});
$("weather-chk").addEventListener("change", function () {
  state.options.weather = this.checked;
  saveState();
  scheduleRedraw();
});
$("hover-chk").addEventListener("change", function () {
  state.options.hoverText = this.checked;
  saveState();
  if (!this.checked) hideTooltip();
});
$("wxreport-chk").addEventListener("change", function () {
  state.options.wxReport = this.checked;
  saveState();
  scheduleRedraw();
});
$("wx-units").addEventListener("change", function () {
  state.options.wxUnits = this.value;
  saveState();
  renderWxReport();
});
$("wx-timeframe").addEventListener("change", function () {
  state.options.wxTimeframe = this.value;
  saveState();
  renderWxReport();
});
$("calendar-chk").addEventListener("change", function () {
  state.options.calendar = this.checked;
  saveState();
  scheduleRedraw();
});
$("extra-chk").addEventListener("change", function () {
  state.options.extraInfo = this.checked;
  renderTargets();
  saveState();
});
$("curve-sel").addEventListener("change", function () {
  state.options.curve = this.value;
  saveState();
  scheduleRedraw();
});
$("lst-axis-chk").addEventListener("change", function () {
  state.options.lstAxis = this.checked;
  saveState();
  scheduleRedraw();
});
// Threshold: enforce the 1.05 airmass minimum.
$("threshold").addEventListener("input", function () {
  var v = parseFloat(this.value);
  if (isFinite(v) && v >= 1.05) {
    state.options.threshold = v;
    saveState();
    scheduleRedraw();
  }
});
// Add target: validate RA/Dec, append the object, clear the form.
$("add-btn").addEventListener("click", function () {
  var name = $("new-name").value.trim();
  var ra = $("new-ra").value.trim();
  var dec = $("new-dec").value.trim();
  try {
    parseRa(ra);
    parseDec(dec);
  } catch (e) {
    setTargetsStatus(e.message);
    return;
  }
  var newObj = {
    name: name || "Target " + (state.objects.length + 1),
    ra: ra,
    dec: dec,
    color: nextColor(),
  };
  if ($("new-kind").value === "reference") newObj.kind = "reference";
  state.objects.push(newObj);
  $("new-name").value = "";
  $("new-ra").value = "";
  $("new-dec").value = "";
  $("new-kind").value = "target";
  renderTargets();
  setTargetsStatus("");
  afterTargetChange();
});

// Last online check per mirror: "unknown" until checked, "up" when
// the probe got a 2xx reply, "down" otherwise.
var simbadStatus = SIMBAD_ENDPOINTS.map(function () { return "unknown"; });

/**
 * Short host label for a SIMBAD mirror URL.
 *
 * @param {string} url - A SIMBAD_ENDPOINTS entry.
 * @returns {string} The hostname (e.g. "simbad.cfa.harvard.edu").
 */
function simbadMirrorHost(url) {
  return String(url).replace(/^https:\/\//, "").replace(/\/.*$/, "");
}

/**
 * First mirror that answered the last online check.
 *
 * @returns {number} The lowest index whose status is "up", else 0.
 */
function simbadBestIndex() {
  for (var i = 0; i < simbadStatus.length; i++)
    if (simbadStatus[i] === "up") return i;
  return 0;
}

/**
 * The SIMBAD mirror the page's links and lookups use.
 *
 * The Workspace panel's selection (state.options.simbadMirror) while
 * its mirror is not down by the last online check; else the first
 * mirror that answered (simbadBestIndex), so both a fresh page and
 * a stale choice use the best mirror up.
 *
 * @returns {number} An index into SIMBAD_ENDPOINTS.
 */
function simbadMirrorIndex() {
  var m = state && state.options ? state.options.simbadMirror : null;
  if (typeof m !== "number" || m < 0 || m >= SIMBAD_ENDPOINTS.length)
    return simbadBestIndex();
  m = m | 0;
  if (simbadStatus[m] !== "down")
    return m;
  var best = simbadBestIndex();
  return simbadStatus[best] === "up" ? best : m;
}

/**
 * Mirror indices in lookup order.
 *
 * Starts at the mirror in use (simbadMirrorIndex) and wraps through
 * the rest, so a lookup tries the chosen mirror first and fails over
 * to the others.
 *
 * @returns {Array<number>} Indices into SIMBAD_ENDPOINTS, the
 *     preferred mirror first.
 */
function simbadMirrorOrder() {
  var start = simbadMirrorIndex();
  var order = [];
  for (var i = 0; i < SIMBAD_ENDPOINTS.length; i++)
    order.push((start + i) % SIMBAD_ENDPOINTS.length);
  return order;
}

/**
 * Probe one SIMBAD mirror for a 2xx reply.
 *
 * A bare GET of the mirror's sim-id path with a 6 s timeout; no
 * loading badge is shown, so the connectivity check stays quiet
 * while the page's other fetches run.
 *
 * @param {string} url - A SIMBAD_ENDPOINTS entry.
 * @returns {Promise<boolean>} True when the mirror answered with a
 *     2xx status, false on timeout, network failure, or non-2xx.
 */
function simbadMirrorProbe(url) {
  var controller = new AbortController();
  var timer = setTimeout(function () { controller.abort(); }, 6000);
  return fetch(url, { signal: controller.signal })
    .then(function (response) { return !!(response && response.ok); })
    .catch(function () { return false; })
    .finally(function () { clearTimeout(timer); });
}

/**
 * Check every SIMBAD mirror and record the results.
 *
 * Probes the mirrors in parallel (simbadMirrorProbe), stores each
 * outcome in simbadStatus, and re-renders the Workspace panel's
 * mirror dropdown and dots (renderSimbadMirror), so an unchosen
 * default follows the first mirror that answers.
 *
 * @returns {Promise<Array<string>>} The resulting simbadStatus
 *     ("up" or "down" per mirror).
 */
function checkSimbadMirrors() {
  var probes = SIMBAD_ENDPOINTS.map(function (url, i) {
    return simbadMirrorProbe(url).then(function (up) {
      simbadStatus[i] = up ? "up" : "down";
    });
  });
  return Promise.all(probes).then(function () {
    renderSimbadMirror();
    return simbadStatus.slice();
  });
}

/**
 * Render the Simbad mirror dropdown and the online-check dots.
 *
 * Builds the dropdown's options from SIMBAD_ENDPOINTS (the host
 * labels, once) and selects the mirror in use (simbadMirrorIndex);
 * the dots are rebuilt from simbadStatus, green for a mirror that
 * answered, red for one that did not, faint while still unchecked.
 *
 * @returns {void} Nothing returned.
 *
 * Outputs: the #simbad-mirror options and selection, and the
 *     #simbad-lights dots (rebuilt with the mirror's host and its
 *     status word in the title).
 */
function renderSimbadMirror() {
  var sel = $("simbad-mirror");
  if (!sel) return;
  if (sel.children.length === 0) {
    for (var i = 0; i < SIMBAD_ENDPOINTS.length; i++) {
      var opt = document.createElement("option");
      opt.value = String(i);
      opt.textContent = simbadMirrorHost(SIMBAD_ENDPOINTS[i]);
      sel.appendChild(opt);
    }
  }
  sel.value = String(simbadMirrorIndex());
  var lights = $("simbad-lights");
  if (!lights) return;
  lights.innerHTML = "";
  for (var j = 0; j < SIMBAD_ENDPOINTS.length; j++) {
    var host = simbadMirrorHost(SIMBAD_ENDPOINTS[j]);
    var span = document.createElement("span");
    span.className = "simbad-light " + simbadStatus[j];
    span.title = host + ": " +
      (simbadStatus[j] === "up" ? "online"
       : simbadStatus[j] === "down" ? "unreachable"
       : "not checked yet");
    var dot = document.createElement("span");
    dot.className = "simbad-dot";
    span.appendChild(dot);
    var label = document.createElement("span");
    label.textContent = host;
    span.appendChild(label);
    lights.appendChild(span);
  }
}

/**
 * CDS Simbad name-search page URL for a target name.
 *
 * The mirror in use (simbadMirrorIndex) with sim-basic in place of
 * its sim-id path and the name as the Ident parameter; sim-basic
 * lists every object whose name matches, so an ambiguous name still
 * lands on its results page. The URL shape was verified against the
 * live service on 2026-11-27 (HTTP 200 results pages for
 * Ident=VEGA and Ident=M%2031).
 *
 * @param {string} name - Target name, trimmed by the caller.
 * @returns {string} Fully formed name-search URL.
 */
function simbadNameUrl(name) {
  return SIMBAD_ENDPOINTS[simbadMirrorIndex()].replace("/sim-id", "/sim-basic") +
         "?Ident=" + encodeURIComponent(name);
}

/**
 * CDS Simbad object page URL for a Hipparcos id.
 *
 * The mirror in use (simbadMirrorIndex) with the Hipparcos
 * catalogue name as the Ident parameter; sim-id takes an exact
 * identifier, so the reply is the object's page, not a name-search
 * results page. The URL shape was verified against the live service
 * on 2026-11-30 (HTTP 200 object page for Ident=HIP+91262, via the
 * simbad.idia.ac.za mirror; the other two mirrors were unreachable
 * from here at the time).
 *
 * @param {string} hip - Hipparcos id, digits only.
 * @returns {string} Fully formed object-page URL.
 */
function simbadHipUrl(hip) {
  return SIMBAD_ENDPOINTS[simbadMirrorIndex()] + "?Ident=HIP+" + hip;
}

/**
 * Fetch a SIMBAD mirror response as text, with a 10 s timeout.
 *
 * @param {string} url - Fully formed SIMBAD query URL.
 * @returns {Promise<string>} Response body.
 * @throws {Error} On timeout, network failure, or non-2xx status.
 *
 * Outputs: the header's loading badge (shown as "Simbad" while the
 *     reply is in flight, hidden once it settles).
 */
function simbadFetchText(url) {
  beginLoad("Simbad");
  var controller = new AbortController();
  var timer = setTimeout(function () { controller.abort(); }, 10000);
  return fetch(url, { signal: controller.signal })
    .catch(function (error) {
      throw new Error(error && error.name === "AbortError" ? "timed out" : error.message);
    })
    .then(function (response) {
      if (!response.ok) throw new Error("HTTP " + response.status);
      return response.text();
    })
    .finally(function () { clearTimeout(timer); endLoad("Simbad"); });
}

/**
 * Build an open-meteo hourly forecast request for an observatory.
 *
 * Requests cloud_cover, precipitation_probability, precipitation, and
 * weather_code hourly in the observatory's time zone over the union of
 * the workspace window and
 * the five days before today (for nowcast), clipped to open-meteo's
 * forecast coverage: up to 16 days back and roughly 15 days forward.
 * The forward clip leaves a one-day safety margin, because open-meteo
 * computes its horizon from its own UTC clock, which is always at or
 * ahead of the local clock of the supported (west-of-UTC) observatories.
 *
 * @param {Object} obs - Observatory with lat, lon, and timezone.
 * @returns {?{url: string, start: string, end: string}} The query URL
 *     plus the requested local date range as 'YYYY-MM-DD' strings, or
 *     null when the clipped range is empty.
 */
function weatherRequest(obs) {
  var tz = resolveTz(obs.timezone);
  var DAY = 86400000;
  var p = tzParts(tz, Date.now());
  var today0 = wallToUtc(tz, p.year, p.month, p.day, 0, 0, 0);
  var coverLo = today0 - 16 * DAY;
  var coverHi = today0 + 14 * DAY;
  var wsStart = startUtcMs(), wsEnd = endUtcMs();
  if (wsStart == null) wsStart = today0;
  if (wsEnd == null) wsEnd = today0;
  var lo = Math.max(coverLo, Math.min(today0 - 5 * DAY, wsStart));
  var hi = Math.min(coverHi, wsEnd);
  if (hi <= lo) return null;
  var date = function (q) {
    return q.year + "-" + pad2(q.month) + "-" + pad2(q.day);
  };
  var s = date(tzParts(tz, lo)), e = date(tzParts(tz, hi));
  return {
    url: "https://api.open-meteo.com/v1/forecast?latitude=" + obs.lat +
         "&longitude=" + obs.lon +
         "&hourly=cloud_cover,precipitation_probability,precipitation,weather_code" +
         "&timezone=" + encodeURIComponent(tz) +
         "&start_date=" + s + "&end_date=" + e,
    start: s,
    end: e
  };
}

/**
 * Build an open-meteo forecast request for the report panel.
 *
 * Requests the current conditions, a daily summary (min and max
 * temperature, maximum rain chance, mean cloud cover, maximum wind,
 * WMO code), and hourly values (temperature, WMO code, rain chance,
 * cloud cover, wind) in the observatory's time zone, from the local
 * day through the seven days after it (eight local days total, the
 * hourly block for the same span). The end date is found by
 * stepping seven local days ahead from local midnight, so the range
 * stays inside open-meteo's forecast coverage; the hourly window
 * the report renders (the next 48 hours) lies inside it.
 *
 * @param {Object} obs - Observatory with lat, lon, and timezone.
 * @returns {{url: string, start: string, end: string}} The query
 *     URL plus the requested local date range as 'YYYY-MM-DD'
 *     strings.
 */
function wxDailyRequest(obs) {
  var tz = resolveTz(obs.timezone);
  var p = tzParts(tz, Date.now());
  var day0 = wallToUtc(tz, p.year, p.month, p.day, 0, 0, 0);
  var e = tzParts(tz, day0 + 7 * 86400000 + 43200000);
  var date = function (q) {
    return q.year + "-" + pad2(q.month) + "-" + pad2(q.day);
  };
  var s = date(p), ed = date(e);
  return {
    url: "https://api.open-meteo.com/v1/forecast?latitude=" + obs.lat +
         "&longitude=" + obs.lon +
         "&current=temperature_2m,wind_speed_10m,cloud_cover," +
         "precipitation_probability,weather_code" +
         "&daily=temperature_2m_max,temperature_2m_min," +
         "precipitation_probability_max,cloudcover_mean," +
         "wind_speed_10m_max,weather_code" +
         "&hourly=temperature_2m,weather_code,precipitation_" +
         "probability,cloud_cover,wind_speed_10m" +
         "&timezone=" + encodeURIComponent(tz) +
         "&start_date=" + s + "&end_date=" + ed,
    start: s,
    end: ed
  };
}

/**
 * Fetch an open-meteo forecast response as JSON, with a 30 s timeout.
 *
 * @param {string} url - Fully formed open-meteo query URL.
 * @returns {Promise<Object>} Parsed JSON body.
 * @throws {Error} On timeout, network failure, or a body without a
 *     usable hourly block. For a non-2xx response, the open-meteo error
 *     reason (e.g. a date range outside its coverage) is surfaced when
 *     the error body carries one, otherwise the HTTP status code.
 *
 * Outputs: the header's loading badge (shown as "weather" while the
 *     reply is in flight, hidden once it settles).
 */
function fetchWeather(url) {
  beginLoad("weather");
  var controller = new AbortController();
  var timer = setTimeout(function () { controller.abort(); }, 30000);
  return fetch(url, { signal: controller.signal })
    .catch(function (error) {
      throw new Error(error && error.name === "AbortError" ? "timed out" : error.message);
    })
    .then(function (response) {
      var status = response.status;
      return response.text().then(function (text) {
        var body = null;
        try { body = JSON.parse(text); } catch (err) { body = null; }
        if (!response.ok)
          throw new Error(body && body.error && body.reason
              ? body.reason : "HTTP " + status);
        if (!body || !body.hourly || !Array.isArray(body.hourly.time))
          throw new Error("unexpected response shape");
        return body;
      });
    })
    .finally(function () { clearTimeout(timer); endLoad("weather"); });
}

/**
 * Fetch an open-meteo daily forecast response as JSON, with a 30 s
 * timeout.
 *
 * @param {string} url - Fully formed open-meteo query URL.
 * @returns {Promise<Object>} Parsed JSON body with current and
 *     daily blocks.
 * @throws {Error} On timeout, network failure, or a non-2xx status;
 *     for the latter, the open-meteo error reason is surfaced when
 *     the error body carries one, otherwise the HTTP status code. A
 *     body without a usable daily block also throws.
 *
 * Outputs: the header's loading badge (shown as "weather report"
 *     while the reply is in flight, hidden once it settles).
 */
function fetchWxDaily(url) {
  beginLoad("weather report");
  var controller = new AbortController();
  var timer = setTimeout(function () { controller.abort(); }, 30000);
  return fetch(url, { signal: controller.signal })
    .catch(function (error) {
      throw new Error(error && error.name === "AbortError" ? "timed out" : error.message);
    })
    .then(function (response) {
      var status = response.status;
      return response.text().then(function (text) {
        var body = null;
        try { body = JSON.parse(text); } catch (err) { body = null; }
        if (!response.ok)
          throw new Error(body && body.error && body.reason
              ? body.reason : "HTTP " + status);
        if (!body || !body.daily || !Array.isArray(body.daily.time))
          throw new Error("unexpected response shape");
        return body;
      });
    })
    .finally(function () { clearTimeout(timer); endLoad("weather report"); });
}

/**
 * Whether the NWS point forecast covers the observatory.
 *
 * The NWS (api.weather.gov) point forecast covers the United
 * States and its territories: the contiguous box, Alaska, the
 * Hawaiian islands, and the Puerto Rico / U.S. Virgin Islands
 * box. Sites outside every box get no NWS section (the
 * open-meteo table is unaffected).
 *
 * @param {number} lat - Latitude in degrees.
 * @param {number} lon - Longitude in degrees.
 * @returns {boolean} True when the NWS point forecast can be
 *     requested for the site.
 */
function nwsUsSite(lat, lon) {
  var inBox = function (latLo, latHi, lonLo, lonHi) {
    return lat >= latLo && lat <= latHi && lon >= lonLo && lon <= lonHi;
  };
  return inBox(24.4, 49.4, -125.0, -66.9) ||    // contiguous US
         inBox(51.0, 71.5, -180.0, -129.0) ||   // Alaska
         inBox(18.9, 22.4, -160.5, -154.5) ||   // Hawaii
         inBox(17.8, 18.6, -67.5, -64.4);       // Puerto Rico / USVI
}

/**
 * Build the NWS point-lookup request for an observatory.
 *
 * The NWS API answers in two steps: this points query names
 * the site's forecast grid, and the forecast URL it carries is
 * then fetched with the SI units (nwsParseDays normalizes the
 * values to Celsius and km/h).
 *
 * @param {Object} obs - Observatory with lat and lon.
 * @returns {string} The points query URL.
 */
function nwsPointsUrl(obs) {
  return "https://api.weather.gov/points/" + obs.lat + "," + obs.lon;
}

/**
 * Reduce an NWS forecast reply to per-day values.
 *
 * Each period's local calendar day comes from its start time;
 * per day the parser keeps the min and max temperature in
 * degrees Celsius, the maximum precipitation-probability
 * percent, the maximum wind speed in km/h, and the
 * deduplicated short-forecast texts in period order. A missing
 * value is simply absent (tmin/tmax stay null). Fahrenheit
 * temperatures are converted, and wind speeds parsed from
 * their unit suffix (or units field).
 *
 * @param {Object} fc - Parsed NWS forecast body.
 * @returns {Object} Map of 'YYYY-MM-DD' to
 *     {tmin: ?number, tmax: ?number, pop: number, wind: number,
 *     texts: string[]}.
 */
function nwsParseDays(fc) {
  var days = {};
  var periods = fc && fc.properties && fc.properties.periods;
  if (!Array.isArray(periods)) return days;
  for (var i = 0; i < periods.length; i++) {
    var p = periods[i] || {};
    var m = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(p.startTime || ""));
    if (!m) continue;
    var key = m[1] + "-" + m[2] + "-" + m[3];
    var e = days[key] || (days[key] =
        { tmin: null, tmax: null, pop: 0, wind: 0, texts: [] });
    var t = p.temperature;
    if (t != null && typeof t === "object") t = t.value;
    if (t != null && isFinite(+t)) {
      t = +t;
      var tu = p.temperatureUnit;
      if (tu != null && typeof tu === "object") tu = tu.units;
      if (String(tu).toUpperCase().indexOf("F") === 0)
        t = (t - 32) * 5 / 9;
      e.tmin = e.tmin == null ? t : Math.min(e.tmin, t);
      e.tmax = e.tmax == null ? t : Math.max(e.tmax, t);
    }
    var pop = p.probabilityOfPrecipitation;
    if (pop != null && typeof pop === "object") pop = pop.value;
    if (pop != null && isFinite(+pop)) e.pop = Math.max(e.pop, +pop);
    var w = p.windSpeed;
    var miles = false;
    if (w != null && typeof w === "object") {
      miles = String(w.units || "").indexOf("mile") !== -1;
      w = w.value;
    }
    if (typeof w === "string") {
      miles = /mi[\s/]*h/i.test(w);
      var wm = /^([0-9]+(?:\.[0-9]+)?)/.exec(w.trim());
      w = wm ? +wm[1] : null;
    } else if (w != null && !isFinite(+w)) {
      w = null;
    }
    if (w != null) e.wind = Math.max(e.wind, miles ? w * 1.60934 : w);
    var text = p.shortForecast != null ? String(p.shortForecast) : "";
    if (text && e.texts[e.texts.length - 1] !== text)
      e.texts.push(text);
  }
  return days;
}

/**
 * Fetch and parse the NWS point forecast for an observatory,
 * with a 30 s timeout spanning both requests.
 *
 * @param {Object} obs - Observatory with lat and lon.
 * @returns {Promise<Object>} The nwsParseDays day map.
 * @throws {Error} On timeout, network failure, a non-2xx
 *     status, or a reply without a forecast grid or periods.
 *
 * Outputs: the header's loading badge (shown as "weather
 *     report" while the reply is in flight, hidden once it
 *     settles).
 */
function fetchNwsReport(obs) {
  beginLoad("weather report");
  var controller = new AbortController();
  var timer = setTimeout(function () { controller.abort(); }, 30000);
  var fail = function (error) {
    throw new Error(error && error.name === "AbortError"
        ? "timed out" : error.message);
  };
  return fetch(nwsPointsUrl(obs), { signal: controller.signal })
    .catch(fail)
    .then(function (response) {
      var status = response.status;
      return response.text().then(function (text) {
        var body = null;
        try { body = JSON.parse(text); } catch (err) { body = null; }
        if (!response.ok) throw new Error("HTTP " + status);
        var url = body && body.properties && body.properties.forecast;
        if (!url) throw new Error("no forecast grid in reply");
        return fetch(url + "?units=si", { signal: controller.signal });
      });
    })
    .catch(fail)
    .then(function (response) {
      var status = response.status;
      return response.text().then(function (text) {
        var body = null;
        try { body = JSON.parse(text); } catch (err) { body = null; }
        if (!response.ok) throw new Error("HTTP " + status);
        if (!body || !body.properties ||
            !Array.isArray(body.properties.periods))
          throw new Error("unexpected response shape");
        return nwsParseDays(body);
      });
    })
    .catch(fail)
    .finally(function () { clearTimeout(timer); endLoad("weather report"); });
}

var __wxCache = { key: null, fetchedMs: 0, hours: null };
var __wxFlight = null;

/**
 * Fetch (or reuse) the hourly cloud cover, rain chance, precipitation,
 * and weather code for the current observatory.
 *
 * The response is cached per observatory and request window and reused
 * for one hour. Each hourly local time is converted to UTC epoch ms;
 * the sorted hours are exposed through weatherHours(). When the request
 * window does not overlap open-meteo's coverage, no request is made.
 *
 * @returns {?Promise<void>} The in-flight request, or null when the
 *     cache is current. A failed request reports "Weather unavailable"
 *     in the status bar; the chart still draws without the cloud band.
 */
function weatherRefresh() {
  var obs = state.observatory;
  var req = weatherRequest(obs);
  if (!req) return null;
  var key = obs.lat + "|" + obs.lon + "|" + resolveTz(obs.timezone) +
            "|" + req.start + "|" + req.end;
  var now = Date.now();
  if (__wxCache.key === key && now - __wxCache.fetchedMs < 3600000) return null;
  if (__wxFlight) return __wxFlight;
  __wxFlight = fetchWeather(req.url)
    .then(function (body) {
      var tz = resolveTz(obs.timezone);
      var times = body.hourly.time;
      var hours = [];
      for (var i = 0; i < times.length; i++) {
        var m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(String(times[i]));
        if (!m) continue;
        var ms = wallToUtc(tz, +m[1], +m[2], +m[3], +m[4], +m[5], 0);
        var cc = body.hourly.cloud_cover ? body.hourly.cloud_cover[i] : null;
        var pp = body.hourly.precipitation_probability
                 ? body.hourly.precipitation_probability[i] : null;
        var prec = body.hourly.precipitation
                   ? body.hourly.precipitation[i] : null;
        var wc = body.hourly.weather_code ? body.hourly.weather_code[i] : null;
        if (cc == null || pp == null) continue;
        hours.push({ ms: ms, cc: +cc, pp: +pp,
                     prec: prec == null ? null : +prec,
                     wc: wc == null ? null : +wc });
      }
      hours.sort(function (a, b) { return a.ms - b.ms; });
      __wxCache = { key: key, fetchedMs: now, hours: hours };
      scheduleRedraw();
    })
    .catch(function (error) {
      setStatus("Weather unavailable: " + error.message);
    })
    .then(function () { __wxFlight = null; });
  return __wxFlight;
}

/**
 * Cached hourly weather for the chart, or null when nothing is cached.
 *
 * @returns {?Array<{ms: number, cc: number, pp: number, prec: ?number,
 *     wc: ?number}>} Hours sorted by time, where ms is the UTC epoch ms
 *     of the local hour, cc is cloud cover in percent, pp is
 *     precipitation probability in percent, prec is precipitation in
 *     mm (null when absent), and wc is the WMO weather code (null when
 *     absent).
 */
function weatherHours() {
  return __wxCache.hours;
}

var __wxReportCache = { key: null, fetchedMs: 0, body: null };
var __wxReportFlight = null;
var __wxReportError = null;

/**
 * Fetch (or reuse) the daily weather report for the current
 * observatory.
 *
 * The reply is cached per request URL and reused for one hour. On
 * success the panel re-renders with the new data; on failure the
 * panel shows the error (the cache keeps its last good body, but
 * the error note takes over the rendering until the next
 * successful fetch).
 *
 * @returns {?Promise<void>} The in-flight request, or null when the
 *     cache is current.
 */
function wxReportRefresh() {
  var req = wxDailyRequest(state.observatory);
  var key = req.url;
  var now = Date.now();
  if (__wxReportCache.key === key && now - __wxReportCache.fetchedMs < 3600000)
    return null;
  if (__wxReportFlight) return __wxReportFlight;
  __wxReportFlight = fetchWxDaily(key)
    .then(function (body) {
      __wxReportCache = { key: key, fetchedMs: now, body: body };
      __wxReportError = null;
      renderWxReport();
    })
    .catch(function (error) {
      __wxReportError = "Weather report unavailable: " + error.message;
      renderWxReport();
    })
    .then(function () { __wxReportFlight = null; });
  return __wxReportFlight;
}

var __nwsReportCache = { key: null, fetchedMs: 0, days: null };
var __nwsReportFlight = null;
var __nwsReportError = null;

/**
 * Fetch (or reuse) the NWS point forecast for the current
 * observatory.
 *
 * Sites outside NWS coverage (nwsUsSite) request nothing. The
 * reply is cached per site and reused for one hour. On success
 * the panel re-renders with the new days; on failure the panel
 * shows the error note (the cache keeps its last good days).
 *
 * @returns {?Promise<void>} The in-flight request, or null when
 *     the cache is current or the site is outside NWS coverage.
 */
function nwsReportRefresh() {
  var obs = state.observatory;
  if (!nwsUsSite(obs.lat, obs.lon)) return null;
  var key = "nws|" + obs.lat + "|" + obs.lon;
  var now = Date.now();
  if (__nwsReportCache.key === key &&
      now - __nwsReportCache.fetchedMs < 3600000)
    return null;
  if (__nwsReportFlight) return __nwsReportFlight;
  __nwsReportFlight = fetchNwsReport(obs)
    .then(function (days) {
      __nwsReportCache = { key: key, fetchedMs: now, days: days };
      __nwsReportError = null;
      renderWxReport();
    })
    .catch(function (error) {
      __nwsReportError = "NWS forecast unavailable: " + error.message;
      renderWxReport();
    })
    .then(function () { __nwsReportFlight = null; });
  return __nwsReportFlight;
}

/**
 * Look up a target name in SIMBAD, trying the mirrors in lookup order.
 *
 * The mirror in use (simbadMirrorOrder) is tried first, then the
 * remaining mirrors, so a chosen mirror that is down fails over
 * without losing the lookup.
 *
 * @param {string} name - Object name or identifier.
 * @returns {Promise<Object>} Record per simbadParseRecord.
 * @throws {Error} When every mirror fails.
 */
async function simbadLookup(name) {
  var errors = [];
  var order = simbadMirrorOrder();
  for (var i = 0; i < order.length; i++) {
    var endpoint = SIMBAD_ENDPOINTS[order[i]];
    try {
      var text = await simbadFetchText(
        endpoint + "?Ident=" + encodeURIComponent(name) +
        "&output.service=bibformat&output.format=ASCII"
      );
      var record = simbadParseRecord(text);
      if (record) return record;
      errors.push("no coordinates in response");
    } catch (error) {
      errors.push(error.message);
    }
  }
  throw new Error("Simbad lookup failed for \u201c" + name + "\u201d: " + errors.join("; "));
}

/**
 * Format an epoch as a UTC 'YYYY-MM-DD HH:MM:SS' string.
 *
 * @param {number} ms - Epoch ms.
 * @returns {string} e.g. '2026-02-02 05:00:00'.
 */
function utcStamp(ms) {
  var d = new Date(ms);
  var q = function (n) { return (n < 10 ? "0" : "") + n; };
  return d.getUTCFullYear() + "-" + q(d.getUTCMonth() + 1) + "-" +
         q(d.getUTCDate()) + " " + q(d.getUTCHours()) + ":" +
         q(d.getUTCMinutes()) + ":" + q(d.getUTCSeconds());
}

/**
 * Format non-negative hours or degrees as 'H:MM:SS.ss'.
 *
 * @param {number} value - Hours or degrees, >= 0.
 * @param {number} fracDigits - Fractional digits for the seconds field.
 * @returns {string} e.g. '18:36:56.30'.
 */
function sexagesimalString(value, fracDigits) {
  var top = Math.floor(value);
  var mid = Math.floor((value - top) * 60);
  var secText = ((value - top) * 3600 - mid * 60).toFixed(fracDigits);
  if (parseFloat(secText) >= 60) { secText = (0).toFixed(fracDigits); mid += 1; }
  if (mid === 60) { mid = 0; top += 1; }
  return top + ":" + String(mid).padStart(2, "0") + ":" + secText.padStart(5, "0");
}

// Simbad lookup: fill the form from the record, then add the target.
$("simbad-btn").addEventListener("click", function () {
  var name = $("new-name").value.trim();
  if (!name) {
    setTargetsStatus("Enter a name to look up in Simbad");
    return;
  }
  setTargetsStatus("Looking up \u201c" + name + "\u201d in Simbad\u2026");
  simbadLookup(name)
    .then(function (record) {
      $("new-name").value = record.name;
      $("new-ra").value = sexagesimalString(wrap360(record.raDeg) / 15, 2);
      $("new-dec").value = (record.dec < 0 ? "-" : "+") + sexagesimalString(Math.abs(record.dec), 2);
      var before = state.objects.length;
      $("add-btn").click();
      var added = state.objects[before];
      if (added) {
        if (record.mag != null && isFinite(record.mag)) added.mag = record.mag;
        if (record.spec) added.spec = record.spec;
        if (record.plx != null && isFinite(record.plx)) added.plx = record.plx;
        if (record.plxErr != null && isFinite(record.plxErr)) added.plxErr = record.plxErr;
        if (record.pmRa != null && isFinite(record.pmRa)
            && record.pmDec != null && isFinite(record.pmDec)) {
          added.pmRa = record.pmRa;
          added.pmDec = record.pmDec;
          if (record.pmRaErr != null && isFinite(record.pmRaErr)) added.pmRaErr = record.pmRaErr;
          if (record.pmDecErr != null && isFinite(record.pmDecErr)) added.pmDecErr = record.pmDecErr;
        }
        if (record.rv != null && isFinite(record.rv)) added.rv = record.rv;
        if (record.fluxes && Object.keys(record.fluxes).length > 0)
          added.fluxes = record.fluxes;
        if (record.idents && record.idents.length > 0) {
          added.idents = record.idents.slice(0, 12);
          added.idTotal = record.idTotal != null ? record.idTotal
                                                 : record.idents.length;
        }
        saveState();
      }
      setTargetsStatus("Added \u201c" + record.name + "\u201d from Simbad");
    })
    .catch(function (error) {
      setTargetsStatus(error.message);
    });
});
// --------------------------------------------------------------- finding chart
var FINDING_DRAW_CAP = 400;   // max stars with a known V magnitude drawn
var FINDING_NOV_CAP = 100;    // max stars without a V magnitude drawn
var findingCache = {};       // (center, radius) key -> parsed sim-coo table
var findingSeq = 0;          // token that invalidates stale in-flight queries
var FINDING_SLOT = {         // the fixed single-target row, built from ids
  panes: $("finding-panes"),
  chartPane: $("finding-chart-pane"),
  imgPane: $("finding-img-pane"),
  chart: $("finding-chart"),
  img: $("finding-img"),
  overlay: $("finding-img-overlay"),
  scale: $("finding-scale"),
  scaleLabel: $("finding-scale-label"),
  scaleBar: $("finding-scale-bar"),
  imgStatus: $("finding-img-status"),
  nearest: $("finding-nearest"),
  details: $("finding-details"),
  status: $("finding-status"),
  simlink: $("finding-simlink"),
  hover: null,               // {center, rows, radiusArcmin, label, centerIdx}
  chartHighlightPt: null,    // canvas px of this row's encircled crosshair
  imgHighlightPt: null,      // css px of this row's image crosshair
  seq: 0                     // this row's in-flight query token
};
var findingRowSlots = [];    // one such row per target, All targets choice
var findingHover = null;  // mirror of FINDING_SLOT.hover, single-target only
var findingTimer = null;     // pending debounced refresh
var findingDetailsCache = {}; // object name -> {ok, record} or {ok:false, failUntil}
var findingDetailsPending = {}; // object name -> true while its sim-id query is in flight
var findingLastHover = null;  // {pos, name, pane, slot} of the last chart hover
var findingChartHighlight = null;  // row shown in the encircled crosshair
var findingChartHighlightKey = null; // "name|raDeg|dec" of that row
var findingChartHighlightSlot = null; // row whose encircled crosshair is drawn
var lastDetailQueryAt = 0;    // Date.now() of the last detail-query start
var DETAIL_THROTTLE_MS = 1500;      // min gap between detail queries, ms
var DETAIL_FAIL_TTL_MS = 10 * 60000; // retry a failed lookup after this, ms

/**
 * Build a Simbad sim-coo coordinate-query URL.
 *
 * @param {string} endpoint - Simbad mirror base URL ending in
 *     '/sim-id'; replaced by '/sim-coo'.
 * @param {number} raDeg - RA of the chart center, degrees.
 * @param {number} decDeg - Dec of the chart center, degrees.
 * @param {number} radiusArcmin - Search radius, arcmin.
 * @returns {string} ICRS J2000 coordinate-search query URL asking for
 *     the default ASCII table (identifier, coordinates, U-I
 *     magnitudes, spectral type, object type, and per-object offset);
 *     the coordinate is space-separated sexagesimal ('+'-encoded).
 */
function findingQueryUrl(endpoint, raDeg, decDeg, radiusArcmin) {
  var coord = sexagesimalString(wrap360(raDeg) / 15, 2).replace(/:/g, "+");
  coord += (decDeg < 0 ? "-" : "+") +
           sexagesimalString(Math.abs(decDeg), 2).replace(/:/g, "+");
  return endpoint.replace("/sim-id", "/sim-coo") +
         "?Coord=" + coord +
         "&CoordinateSystem=ICRS&Radius=" + radiusArcmin +
         "&AngleUnits=arcmin&output.format=ASCII";
}

/**
 * Query Simbad for the objects inside a radius of a sky position.
 *
 * Tries the SIMBAD mirrors in lookup order (simbadMirrorOrder: the
 * mirror in use first, then the others) and returns the first
 * response that yields a non-empty coordinate table.
 *
 * @param {number} raDeg - RA of the chart center, degrees.
 * @param {number} decDeg - Dec of the chart center, degrees.
 * @param {number} radiusArcmin - Search radius, arcmin.
 * @returns {Promise<{rows: Array, count: ?number}>} Parsed table per
 *     simbadCooParse.
 * @throws {Error} When every mirror fails or yields no objects.
 */
async function simbadCooLookup(raDeg, decDeg, radiusArcmin) {
  var errors = [];
  var order = simbadMirrorOrder();
  for (var i = 0; i < order.length; i++) {
    try {
      var text = await simbadFetchText(
        findingQueryUrl(SIMBAD_ENDPOINTS[order[i]], raDeg, decDeg,
                       radiusArcmin));
      var parsed = simbadCooParse(text);
      if (parsed.rows.length > 0) return parsed;
      errors.push("no objects in response");
    } catch (error) {
      errors.push(error.message);
    }
  }
  throw new Error("Simbad star query failed: " + errors.join("; "));
}

/**
/**
 * Size the finding chart and sky image for the current layout.
 *
 * Both squares sit side by side in one row, one 0.6rem gap between
 * the panes, so each is the row's width minus the gap, halved,
 * clamped to [220, 480] px. Normally that row is the fixed
 * #finding-panes; with the All targets choice it is hidden, so the
 * first built row's panes measure instead. A 900 px window is
 * assumed when the measurement is 0. The size is fixed while the
 * info tables below the squares grow: the tables push the pane's
 * height, never the squares (layoutSlotPanes pins the widths).
 *
 * @returns {number} Shared chart/image square side, px.
 */
function findingCanvasSize() {
  var panes = $("finding-panes");
  var cw = panes ? panes.clientWidth : 0;
  if (!cw && findingRowSlots.length > 0)
    cw = findingRowSlots[0].panes.clientWidth;
  return Math.min(480, Math.max(220, Math.floor(((cw || 900) - 10) / 2)));
}

/**
 * Give a row's two finding panes the shared square's width.
 *
 * The pane width follows the canvas size, not the info tables, so a
 * growing table pushes the window down (the pane's height is
 * content-driven) instead of resizing the chart or image.
 *
 * @param {Object} slot - Row to size (FINDING_SLOT or one of
 *     findingRowSlots); needs chartPane and imgPane.
 * @param {number} size - Shared square side, px (findingCanvasSize).
 * @returns {void} Sets both of the row's panes' style width.
 */
function layoutSlotPanes(slot, size) {
  slot.chartPane.style.width = size + "px";
  slot.imgPane.style.width = size + "px";
}

/**
 * Size a row's star chart canvas to the shared finding square.
 *
 * The canvas, the sky image and the two panes must stay the same
 * size in every state (findingCanvasSize), so updateFindingSlot
 * calls this before it knows whether the star query is cached: the
 * cache key includes the canvas size, a resize colds the cache, and
 * the canvas must not wait for the re-query to be re-sized.
 * drawFindingChart calls it again right before drawing.
 *
 * @param {Object} [slot] - Row to size (FINDING_SLOT when omitted).
 * @returns {number} The shared square side, px.
 */
function sizeFindingCanvas(slot) {
  var canvas = (slot || FINDING_SLOT).chart;
  var size = findingCanvasSize();
  canvas.width = size * 2;
  canvas.height = size * 2;
  canvas.style.width = size + "px";
  canvas.style.height = size + "px";
  var ctx = canvas.getContext("2d");
  ctx.setTransform(2, 0, 0, 2, 0, 0);
  ctx.fillStyle = THEME.bg;
  ctx.fillRect(0, 0, size, size);
  return size;
}

/**
 * Draw the finding chart: stars and target markers.
 *
 * A gnomonic projection centered on the target, north up and east
 * left (the sky's apparent orientation), clipped to the square
 * canvas, which the queried circle circumscribes (findingQueryRadius).
 * Stars are sized by V magnitude (up to FINDING_DRAW_CAP with a
 * magnitude, then FINDING_NOV_CAP faint dots without); the center
 * target and other workspace targets inside the chart get crosses,
 * with names starting to the left of the cross; N / E arrows mark
 * the orientation. Each row is tagged __drawn: true when its star
 * is drawn, false when the canvas clip or the caps skip it, so the
 * chart hover (updateFindingInfoAt) excludes the undrawn rows.
 *
 * @param {Object} center - Chart center {raDeg, dec} in degrees.
 * @param {number} radiusArcmin - Angular radius of the drawn circle,
 *     arcmin.
 * @param {Array} rows - Objects per simbadCooParse, sorted by angular
 *     distance from the center.
 * @param {string} label - Name of the center target.
 * @param {number} centerIdx - Index of the center target in
 *     state.objects; the other workspace targets inside the field
 *     get dim crosses.
 * @param {Object} [highlight] - sim-coo row to mark with an encircled
 *     crosshair in THEME.highlight (the object whose details the hover
 *     panel shows); null or omitted for no mark.
 * @param {Object} [slot] - Row to draw on (FINDING_SLOT when omitted).
 *
 * @returns {void} Draws the row's star chart canvas and sets
 *     slot.chartHighlightPt to the crosshair's canvas position (null
 *     when the mark is off or out of field) for the canvas click
 *     handler.
 */
function drawFindingChart(center, radiusArcmin, rows, label, centerIdx,
                          highlight, slot) {
  var s = slot || FINDING_SLOT;
  var canvas = s.chart;
  var size = sizeFindingCanvas(s);
  var ctx = canvas.getContext("2d");
  var cx = size / 2, cy = size / 2, R = size / 2 - 8;
  var scale = R / d2r(radiusArcmin / 60);
  var proj = function (raDeg, dec) {
    var p = gnomonicProject(raDeg, dec, center.raDeg, center.dec);
    return p ? { x: cx - p.x * scale, y: cy - p.y * scale } : null;
  };
  var inside = function (pt) {
    var dx = Math.abs(pt.x - cx), dy = Math.abs(pt.y - cy);
    return dx <= size / 2 && dy <= size / 2;
  };
  // Stars: magnitude-scaled first, then faint dots for unknown V.
  var withV = 0, withoutV = 0;
  for (var si = 0; si < rows.length; si++) {
    var st = rows[si];
    st.__drawn = false;
    var pt = proj(st.raDeg, st.dec);
    if (!pt || !inside(pt)) continue;
    if (st.v != null) {
      if (withV >= FINDING_DRAW_CAP) continue;
      withV++;
      ctx.globalAlpha = 1;
    } else {
      if (withoutV >= FINDING_NOV_CAP) continue;
      withoutV++;
      ctx.globalAlpha = 0.35;
    }
    ctx.fillStyle = THEME.fg;
    ctx.beginPath();
    ctx.arc(pt.x, pt.y, findingStarSize(st.v),
            0, 2 * Math.PI);
    ctx.fill();
    st.__drawn = true;
  }
  ctx.globalAlpha = 1;
  // Crosses and names: the center and other workspace targets.
  var cross = function (pt, color) {
    ctx.strokeStyle = color;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pt.x - 6, pt.y); ctx.lineTo(pt.x + 6, pt.y);
    ctx.moveTo(pt.x, pt.y - 6); ctx.lineTo(pt.x, pt.y + 6);
    ctx.stroke();
  };
  ctx.font = "11px " + FONT;
  ctx.textAlign = "right";
  cross({ x: cx, y: cy }, THEME.fg);
  ctx.fillStyle = THEME.fg;
  ctx.fillText(label, cx - 9, cy - 9);
  state.objects.forEach(function (obj, idx) {
    if (idx === centerIdx) return;
    if (obj.hidden === true) return;  // hidden targets stay out of the chart
    var c2;
    try { c2 = objCoords(obj, Date.now()); } catch (e) { return; }
    var pt = proj(c2.raDeg, c2.dec);
    if (!pt || !inside(pt)) return;
    cross(pt, THEME.fg_dim);
    ctx.fillStyle = THEME.fg_dim;
    ctx.fillText(obj.name || "Target " + (idx + 1), pt.x - 9, pt.y - 9);
  });
  ctx.textAlign = "left";
  // N / E arrows (north up, east left).
  var arrow = function (x1, y1, x2, y2, text, tx, ty) {
    var ang = Math.atan2(y2 - y1, x2 - x1);
    ctx.strokeStyle = THEME.fg_dim;
    ctx.lineWidth = 1.5;
    ctx.beginPath();
    ctx.moveTo(x1, y1);
    ctx.lineTo(x2, y2);
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - 7 * Math.cos(ang - 0.4), y2 - 7 * Math.sin(ang - 0.4));
    ctx.moveTo(x2, y2);
    ctx.lineTo(x2 - 7 * Math.cos(ang + 0.4), y2 - 7 * Math.sin(ang + 0.4));
    ctx.stroke();
    ctx.fillStyle = THEME.fg_dim;
    ctx.font = "11px " + FONT;
    ctx.fillText(text, tx, ty);
  };
  arrow(cx, cy - R + 22, cx, cy - R + 6, "N", cx + 8, cy - R + 10);
  arrow(cx - R + 22, cy, cx - R + 6, cy, "E", cx - R + 4, cy + 14);
  // Encircled crosshair on the hovered object (in the field only).
  s.chartHighlightPt = null;
  if (highlight) {
    var hp = proj(highlight.raDeg, highlight.dec);
    if (hp && inside(hp)) {
      s.chartHighlightPt = hp;
      ctx.strokeStyle = THEME.highlight;
      ctx.lineWidth = 1.25;
      ctx.beginPath();
      ctx.arc(hp.x, hp.y, 9, 0, 2 * Math.PI);
      ctx.moveTo(hp.x - 15, hp.y); ctx.lineTo(hp.x - 9, hp.y);
      ctx.moveTo(hp.x + 9, hp.y); ctx.lineTo(hp.x + 15, hp.y);
      ctx.moveTo(hp.x, hp.y - 15); ctx.lineTo(hp.x, hp.y - 9);
      ctx.moveTo(hp.x, hp.y + 9); ctx.lineTo(hp.x, hp.y + 15);
      ctx.stroke();
    }
  }
}

/**
 * Draw the hover crosshair on a row's sky image overlay.
 *
 * The transparent canvas over the row's image marks the object whose
 * details the hover panel shows (findingChartHighlight, while it
 * belongs to this row), so the mark appears on the row's star chart
 * and sky image at once. The cutout
 * maps its square field of twice the display radius linearly around
 * the target's J2000 position (north up, east left,
 * hips2fitsImageUrl; the image's own mousemove uses the same
 * mapping), so the object's pixel position follows from its angular
 * offset from the center. The RA offset is signed, west negative
 * (signedDeltaDeg), so a star on either side of the target maps to
 * the right side of the cutout. The mark is drawn only while the
 * image is shown and the object is inside the square field; the
 * overlay is cleared otherwise.
 *
 * @param {Object} [slot] - Row to mark (FINDING_SLOT when omitted,
 *     which also reads the global findingHover).
 * @returns {void} Draws or clears the row's overlay canvas and sets
 *     slot.imgHighlightPt to the crosshair's position in CSS px
 *     (null when cleared) for the image's click handler.
 */
function drawFindingImageOverlay(slot) {
  var s = slot || FINDING_SLOT;
  var canvas = s.overlay;
  var size = findingCanvasSize();
  canvas.width = size * 2;
  canvas.height = size * 2;
  canvas.style.width = size + "px";
  canvas.style.height = size + "px";
  var ctx = canvas.getContext("2d");
  ctx.setTransform(2, 0, 0, 2, 0, 0);
  var hover = slot ? s.hover : findingHover;
  var highlight = (s === findingChartHighlightSlot)
                 ? findingChartHighlight : null;
  if (!hover || !highlight ||
      s.img.style.display === "none") {
    s.imgHighlightPt = null;
    ctx.clearRect(0, 0, size, size);
    return;
  }
  var fovDeg = hover.radiusArcmin / 30;
  var dRa = signedDeltaDeg(highlight.raDeg, hover.center.raDeg) *
            Math.cos(d2r(hover.center.dec));
  var dDec = highlight.dec - hover.center.dec;
  var x = size / 2 - dRa / fovDeg * size;
  var y = size / 2 - dDec / fovDeg * size;
  if (x < 0 || x > size || y < 0 || y > size) {
    s.imgHighlightPt = null;
    ctx.clearRect(0, 0, size, size);
    return;
  }
  s.imgHighlightPt = { x: x, y: y };
  ctx.strokeStyle = THEME.highlight;
  ctx.lineWidth = 1.25;
  ctx.beginPath();
  ctx.arc(x, y, 9, 0, 2 * Math.PI);
  ctx.moveTo(x - 15, y); ctx.lineTo(x - 9, y);
  ctx.moveTo(x + 9, y); ctx.lineTo(x + 15, y);
  ctx.moveTo(x, y - 15); ctx.lineTo(x, y - 9);
  ctx.moveTo(x, y + 9); ctx.lineTo(x, y + 15);
  ctx.stroke();
}
/**
 * Size a target dropdown to its longest option.
 *
 * Measures each option's text in a hidden span at the dropdown's
 * font size and sets the select's width to the widest measurement
 * plus 72 px, which covers the select's padding, its drop-down
 * arrow, and slack for long names. Long target names and the SED
 * dropdown's All targets (separate) and All targets (together)
 * labels then show in full instead of being cut off.
 *
 * @param {Object} sel - The <select> to size (any of the panel
 *     target dropdowns).
 * @returns {void} Sets sel's width style.
 */
function fitSelectToOptions(sel) {
  var probe = document.createElement("span");
  probe.style.cssText = "position:absolute;visibility:hidden;" +
    "white-space:pre;font-size:0.83rem;";
  document.body.appendChild(probe);
  var max = 0;
  for (var i = 0; i < sel.children.length; i++) {
    probe.textContent = sel.children[i].textContent;
    if (probe.offsetWidth > max) max = probe.offsetWidth;
  }
  document.body.removeChild(probe);
  sel.style.width = (Math.ceil(max) + 72) + "px";
}

/**
 * Rebuild a panel's target combobox.
 *
 * One option per visible target (value = its index, label = the name
 * or "Target n"; a hidden target has no option), followed by an All
 * targets option (value all), read by the finding chart, the
 * observing-windows panel, and the annual calendar as every target.
 * The previous choice is kept when it is still a visible index or
 * all; otherwise the first visible target is selected (with no
 * visible target, the All targets option is the only match). The
 * dropdown is sized to fit its longest option via
 * fitSelectToOptions.
 *
 * @param {Object} sel - The <select> to rebuild (#finding-target,
 *     #windows-target, or #calendar-target).
 * @param {string} current - The choice to keep when still valid: a
 *     target index as a string, or "all".
 * @returns {void} Sets sel's options, value, and width.
 */
function refreshTargetSelect(sel, current) {
  sel.innerHTML = "";
  var visible = [];
  state.objects.forEach(function (obj, i) {
    if (obj.hidden === true) return;  // hidden targets stay out of the dropdown
    visible.push(i);
    var opt = document.createElement("option");
    opt.value = String(i);
    opt.textContent = (obj.name || "Target " + (i + 1)) +
      (obj.kind === "reference" ? " (ref)" : "");
    sel.appendChild(opt);
  });
  var allOpt = document.createElement("option");
  allOpt.value = "all";
  allOpt.textContent = "All targets";
  sel.appendChild(allOpt);
  var want = String(current == null ? "" : current);
  if (want === "all") {
    sel.value = "all";
  } else {
    var keep = parseInt(want, 10);
    sel.value = (isFinite(keep) && visible.indexOf(keep) !== -1)
               ? String(keep)
               : (visible.length ? String(visible[0]) : "all");
  }
  fitSelectToOptions(sel);
}

/**
 * Rebuild the finding chart's target combobox.
 *
 * @returns {void} Sets <select id="finding-target"> options via
 *     refreshTargetSelect, keeping its current value (a target index
 *     or all) when it is still valid and defaulting to the first
 *     visible target (or the All targets choice when none is
 *     visible).
 */
function refreshFindingTargets() {
  refreshTargetSelect($("finding-target"), $("finding-target").value);
}

/**
 * Start a background sim-id lookup for a finding-chart object.
 *
 * Skips when the name is empty, already cached successfully, cached as
 * a failure within its retry window (DETAIL_FAIL_TTL_MS), already in
 * flight, or started within DETAIL_THROTTLE_MS of the previous query.
 * On success the parsed record lands in findingDetailsCache; on
 * failure a failUntil marker does; either way the hover panel is
 * re-rendered when this name is still the nearest object.
 *
 * @param {string} name - Object identifier (a sim-coo row name).
 * @returns {boolean} True when a query was started, false when skipped.
 */
function maybeFetchFindingDetail(name) {
  if (!name) return false;
  var now = Date.now();
  var cached = findingDetailsCache[name];
  if (cached && cached.ok) return false;
  if (cached && cached.failUntil > now) return false;
  if (findingDetailsPending[name]) return false;
  if (now - lastDetailQueryAt < DETAIL_THROTTLE_MS) return false;
  lastDetailQueryAt = now;
  findingDetailsPending[name] = true;
  simbadLookup(name)
    .then(function (record) {
      delete findingDetailsPending[name];
      findingDetailsCache[name] = { ok: true, record: record };
      refreshFindingDetail();
    })
    .catch(function () {
      delete findingDetailsPending[name];
      findingDetailsCache[name] = { ok: false,
                                    failUntil: Date.now() + DETAIL_FAIL_TTL_MS };
    });
  return true;
}

/**
 * Re-render the finding-chart hover panel after a detail lookup ends.
 *
 * No-op when the chart has no hover state or the cursor has since
 * moved to another object, so a late response never overwrites a
 * newer hover.
 *
 * @returns {void} Re-runs updateFindingInfoAt at the last hover
 *     position, pane and row; no-op when no row shows an object.
 */
function refreshFindingDetail() {
  if (findingLastHover && findingLastHover.name)
    updateFindingInfoAt(findingLastHover.pos, findingLastHover.pane,
                        findingLastHover.slot);
}

/**
 * Render the finding-chart hover panel at a sky position.
 *
 * Finds the Simbad row nearest to pos (angularSep) and writes
 * the cursor position and, when a row is available, the nearest
 * object's name, angular offset from the cursor, and
 * findingBasicTable's basic-field table into #finding-nearest, below
 * the star chart, with findingDetailTable's record-expansion table in
 * #finding-details, below the sky image. The sim-id detail record
 * for the nearest object (parallax, distance, proper motion, radial
 * velocity, identifiers) comes from findingDetailsCache; when it is
 * absent, maybeFetchFindingDetail starts it in the background and the
 * right table shows a "querying" row. While a coordinate query is in
 * flight (no rows yet) only the cursor position shows and
 * #finding-details stays empty.
 *
 * The coordinate query reaches past both panes' fields to the canvas
 * half-diagonal (findingQueryRadius), so "nearest" is restricted to
 * the rows drawn in pane when one is given: "chart" the rows drawn
 * on the canvas square (drawFindingChart tags each row __drawn, and
 * a row its caps left undrawn is excluded, so an invisible row under
 * the cursor cannot win), "image" the sky image's square field
 * (twice the display radius across, the RA offset signed
 * (signedDeltaDeg) so stars west of the center are not read as a
 * half-turn away. Without a pane every queried row is eligible.
 *
 * @param {Object} pos - Sky position {raDeg, dec} in degrees.
 * @param {string} [pane] - Pane the cursor is in, "chart" or
 *     "image"; the nearest row is then restricted to rows drawn
 *     there (see above).
 * @param {Object} [slot] - Row being hovered (FINDING_SLOT when
 *     omitted, which reads and writes the global findingHover).
 * @returns {void} Updates the row's nearest-object and record
 *     elements and, when the nearest row changed, re-draws the row's
 *     star chart with the encircled crosshair on that row
 *     (drawFindingChart), clearing it on the row that lost it; the
 *     row's sky image overlay is re-drawn
 *     (drawFindingImageOverlay) on every call.
 */
function updateFindingInfoAt(pos, pane, slot) {
  var s = slot || FINDING_SLOT;
  var hover = slot ? (s.hover || findingHover) : findingHover;
  if (!hover) return;
  var left = "Cursor: " + formatRaDecHms(pos.raDeg, pos.dec);
  var size = findingCanvasSize();
  var cx = size / 2, cy = size / 2, R = size / 2 - 8;
  var scale = R / d2r(hover.radiusArcmin / 60);
  var eligible = null;
  if (pane === "chart") {
    eligible = function (row) {
      if (row.__drawn === false) return false;
      var p = gnomonicProject(row.raDeg, row.dec,
                              hover.center.raDeg, hover.center.dec);
      if (!p) return false;
      var x = cx - p.x * scale, y = cy - p.y * scale;
      return Math.abs(x - cx) <= size / 2 && Math.abs(y - cy) <= size / 2;
    };
  } else if (pane === "image") {
    var fovDeg = hover.radiusArcmin / 30;
    eligible = function (row) {
      var dRa = signedDeltaDeg(row.raDeg, hover.center.raDeg) *
                Math.cos(d2r(hover.center.dec));
      var dDec = row.dec - hover.center.dec;
      return Math.abs(dRa) <= fovDeg / 2 && Math.abs(dDec) <= fovDeg / 2;
    };
  }
  var best = null, bestSep = Infinity;
  hover.rows.forEach(function (row) {
    if (eligible && !eligible(row)) return;
    var s = angularSep(pos.raDeg / 15, pos.dec, row.raDeg / 15, row.dec);
    if (s < bestSep) { bestSep = s; best = row; }
  });
  var right = "";
  if (best) {
    var dist = bestSep < 1 / 60
      ? (bestSep * 3600).toFixed(1) + "\u2033"
      : (bestSep * 60).toFixed(1) + "\u2032";
    var extra = null, pending = false;
    var cached = best.name ? findingDetailsCache[best.name] : null;
    if (cached && cached.ok) extra = cached.record;
    else if (!cached || cached.failUntil <= Date.now()) {
      pending = findingDetailsPending[best.name] !== undefined
               || maybeFetchFindingDetail(best.name);
    }
    left += "<br>Nearest: " + htmlEscape(best.name || "unnamed") +
            "  " + dist + " from cursor";
    left += findingBasicTable(best, extra);
    right = findingDetailTable(extra, pending);
  }
  s.nearest.innerHTML = left;
  s.details.innerHTML = right;
  findingLastHover = { pos: pos, name: best ? best.name : null,
                       pane: pane || null, slot: s };
  // Keep the encircled crosshair on the object whose details are shown.
  var markKey = best ? (best.name + "|" + best.raDeg + "|" + best.dec)
                     : null;
  if (markKey !== findingChartHighlightKey) {
    var prev = findingChartHighlightSlot;
    findingChartHighlight = best;
    findingChartHighlightKey = markKey;
    findingChartHighlightSlot = best ? s : null;
    if (prev && prev !== s) {
      if (prev.hover)
        drawFindingChart(prev.hover.center, prev.hover.radiusArcmin,
                         prev.hover.rows, prev.hover.label,
                         prev.hover.centerIdx, null, prev);
      drawFindingImageOverlay(prev);
    }
    if (best || prev === s)
      drawFindingChart(hover.center, hover.radiusArcmin, hover.rows,
                       hover.label, hover.centerIdx, best, s);
  }
  drawFindingImageOverlay(slot);
}

/**
 * Show hover info for the finding chart at a canvas cursor position.
 *
 * Inverts drawFindingChart's gnomonic mapping (gnomonicUnproject with
 * the canvas center and pixel scale) to a sky position, then hands
 * off to updateFindingInfoAt with pane "chart", so the nearest row
 * is one drawn on the canvas.
 *
 * @param {number} px - Cursor x within the canvas, CSS px.
 * @param {number} py - Cursor y within the canvas, CSS px.
 * @param {Object} [slot] - Row being hovered (FINDING_SLOT when
 *     omitted, which reads the global findingHover).
 * @returns {void} Updates the row's nearest-object and record
 *     elements via updateFindingInfoAt.
 */
function updateFindingInfo(px, py, slot) {
  var hover = slot ? slot.hover : findingHover;
  if (!hover) return;
  var size = findingCanvasSize();
  var cx = size / 2, cy = size / 2, R = size / 2 - 8;
  var scale = R / d2r(hover.radiusArcmin / 60);
  updateFindingInfoAt(gnomonicUnproject((cx - px) / scale,
                                        (cy - py) / scale,
                                        hover.center.raDeg,
                                        hover.center.dec),
                     "chart", slot);
}

/**
 * Point the star chart caption's Simbad link at a target name.
 *
 * @param {string} name - Trimmed target name; empty string clears the
 *     link (the href attribute is removed, so a click does nothing).
 * @param {Object} [link] - The caption link element (#finding-simlink
 *     when omitted; each All targets row has its own).
 * @returns {void} Sets the link's text, href, target and rel.
 */
function setFindingSimLink(name, link) {
  var l = link || $("finding-simlink");
  l.target = "_blank";
  l.rel = "noopener";
  l.textContent = name || "";
  if (name) l.href = simbadNameUrl(name);
  else l.removeAttribute("href");
}

/**
 * Reset a finding row's hover info to its placeholder text.
 *
 * Also removes the encircled crosshair when one is shown on this
 * row: the row's chart is re-drawn without it, and the overlay is
 * always cleared.
 *
 * @param {Object} [slot] - Row to reset (FINDING_SLOT when omitted,
 *     which reads the global findingHover).
 * @returns {void} Restores the row's nearest-object placeholder,
 *     empties its record table, re-draws its star chart without the
 *     crosshair when one is shown on this row, and clears its image
 *     overlay.
 */
function clearFindingInfo(slot) {
  var s = slot || FINDING_SLOT;
  if (findingChartHighlightSlot === s) {
    findingChartHighlight = null;
    findingChartHighlightKey = null;
    findingChartHighlightSlot = null;
    var hover = slot ? s.hover : findingHover;
    if (hover)
      drawFindingChart(hover.center, hover.radiusArcmin, hover.rows,
                       hover.label, hover.centerIdx, null, s);
  }
  s.nearest.innerHTML =
    '<span class="finding-dim">Hover the star chart or the sky image for object info</span>';
  s.details.innerHTML = "";
  drawFindingImageOverlay(slot);
}

/**
 * Drop the per-target finding rows.
 *
 * Removes every row from #finding-rows, clears findingRowSlots, and
 * forgets any hover or crosshair mark that lived on a row.
 *
 * @returns {void} Clears #finding-rows and findingRowSlots; no-op
 *     when no rows are shown.
 */
function dropFindingRows() {
  if (findingRowSlots.length === 0) return;
  var container = $("finding-rows");
  for (var i = 0; i < findingRowSlots.length; i++) {
    var s = findingRowSlots[i];
    if (findingChartHighlightSlot === s) {
      findingChartHighlight = null;
      findingChartHighlightKey = null;
      findingChartHighlightSlot = null;
    }
    if (findingLastHover && findingLastHover.slot === s)
      findingLastHover = null;
  }
  while (container.children.length > 0)
    container.removeChild(container.children[0]);
  findingRowSlots = [];
}

/**
 * Build one finding-chart row per workspace target.
 *
 * Each row is a full slot of the same shape and classes as the fixed
 * row (#finding-panes), created with document.createElement and
 * wired to the same hover, crosshair-click and image-error handlers
 * as the fixed row: the star chart pane (caption with its own Simbad
 * link, canvas, nearest-object line) and the sky image pane
 * (caption, image with its overlay canvas, scale bar, status line,
 * record table) are assembled in the same order, so a row is sized
 * and drawn exactly like the fixed row.
 *
 * @returns {void} Fills #finding-rows with one row per workspace
 *     target and sets findingRowSlots to the matching slots
 *     (dropFindingRows first).
 */
function buildFindingRows() {
  dropFindingRows();
  var container = $("finding-rows");
  var mk = function (tag, cls) {
    var el = document.createElement(tag);
    if (cls) el.className = cls;
    return el;
  };
  state.objects.forEach(function (obj, idx) {
    if (obj.hidden === true) return;  // one row per visible target
    var caption = mk("div", "finding-caption");
    caption.textContent = "Star chart ";
    var simlink = mk("a");
    simlink.target = "_blank";
    simlink.rel = "noopener";
    caption.appendChild(simlink);
    var chart = mk("canvas");
    var nearest = mk("div", "finding-nearest");
    nearest.innerHTML =
      '<span class="finding-dim">Hover the star chart or the sky image for object info</span>';
    var chartPane = mk("div", "finding-pane");
    chartPane.appendChild(caption);
    chartPane.appendChild(chart);
    chartPane.appendChild(nearest);
    var imgCaption = mk("div", "finding-caption");
    imgCaption.textContent = "Sky image (DSS2 color, CDS)";
    var img = mk("img", "finding-img");
    img.alt = "DSS2 color sky image";
    var overlay = mk("canvas", "finding-img-overlay");
    var imgWrap = mk("div", "finding-img-wrap");
    imgWrap.appendChild(img);
    imgWrap.appendChild(overlay);
    var scaleLabel = mk("span", "finding-scale-label");
    var scaleBar = mk("div", "finding-scale-bar");
    var scale = mk("div", "finding-scale");
    scale.appendChild(scaleLabel);
    scale.appendChild(scaleBar);
    var imgStatus = mk("div", "finding-caption");
    var details = mk("div", "finding-details");
    var imgPane = mk("div", "finding-pane");
    imgPane.appendChild(imgCaption);
    imgPane.appendChild(imgWrap);
    imgPane.appendChild(scale);
    imgPane.appendChild(imgStatus);
    imgPane.appendChild(details);
    var panes = mk("div", "finding-panes");
    panes.appendChild(chartPane);
    panes.appendChild(imgPane);
    var status = mk("div", "finding-status");
    var rowEl = mk("div", "finding-slot");
    rowEl.appendChild(panes);
    rowEl.appendChild(status);
    var slot = {
      panes: panes,
      chartPane: chartPane,
      imgPane: imgPane,
      chart: chart,
      img: img,
      overlay: overlay,
      scale: scale,
      scaleLabel: scaleLabel,
      scaleBar: scaleBar,
      imgStatus: imgStatus,
      nearest: nearest,
      details: details,
      status: status,
      simlink: simlink,
      hover: null,
      chartHighlightPt: null,
      imgHighlightPt: null,
      seq: 0
    };
    var slotRef = slot;
    chart.addEventListener("mousemove", function (e) {
      var r = this.getBoundingClientRect();
      updateFindingInfo(e.clientX - r.left, e.clientY - r.top, slotRef);
    });
    chart.addEventListener("mouseleave", function () {
      clearFindingInfo(slotRef);
    });
    chart.addEventListener("click", function (e) {
      var pt = slotRef.chartHighlightPt;
      var row = slotRef === findingChartHighlightSlot
               ? findingChartHighlight : null;
      if (!pt || !row || !row.name) return;
      var r = this.getBoundingClientRect();
      var dx = e.clientX - r.left - pt.x, dy = e.clientY - r.top - pt.y;
      if (dx * dx + dy * dy <= 225)
        window.open(simbadNameUrl(String(row.name).trim()),
                    "_blank", "noopener");
    });
    img.addEventListener("mousemove", function (e) {
      var hover = slotRef.hover;
      if (!hover) return;
      var r = this.getBoundingClientRect();
      if (!r.width || !r.height) return;
      var fovDeg = hover.radiusArcmin / 30;
      updateFindingInfoAt({
        raDeg: wrap360(hover.center.raDeg +
          (r.width / 2 - (e.clientX - r.left)) / r.width * fovDeg),
        dec: hover.center.dec -
          (e.clientY - r.top - r.height / 2) / r.height * fovDeg
      }, "image", slotRef);
    });
    img.addEventListener("mouseleave", function () {
      clearFindingInfo(slotRef);
    });
    img.addEventListener("click", function (e) {
      var pt = slotRef.imgHighlightPt;
      var row = slotRef === findingChartHighlightSlot
               ? findingChartHighlight : null;
      if (!pt || !row || !row.name) return;
      var r = this.getBoundingClientRect();
      var dx = e.clientX - r.left - pt.x, dy = e.clientY - r.top - pt.y;
      if (dx * dx + dy * dy <= 225)
        window.open(simbadNameUrl(String(row.name).trim()),
                    "_blank", "noopener");
    });
    img.addEventListener("load", function () {
      endLoad("sky image");
    });
    img.addEventListener("error", function () {
      endLoad("sky image");
      this.style.display = "none";
      slotRef.scale.style.display = "none";
      slotRef.imgStatus.textContent =
        "Sky image unavailable \u2014 the CDS service did not reply with one";
      drawFindingImageOverlay(slotRef);
    });
    container.appendChild(rowEl);
    findingRowSlots.push(slot);
  });
}

/**
 * Refresh one finding row for a single target.
 *
 * Uses a cached Simbad query per (center, query radius); the query
 * radius is findingQueryRadius, the display radius padded to the
 * square canvas's half-diagonal so the stars fill the whole canvas,
 * while the status line keeps the display radius. On a cache miss it
 * queries in the background; each row owns a seq token (served by the
 * shared findingSeq counter) so a stale response is dropped when the
 * row is re-filled.
 *
 * @param {Object} slot - The row to fill: FINDING_SLOT (the fixed
 *     row, whose hover is mirrored in the global findingHover) or a
 *     findingRowSlots row.
 * @param {number} idx - The target's index in state.objects.
 * @returns {void} Draws the row's star chart (J2000), points its
 *     inline sky image (hips2fitsImageUrl at twice the radius) and
 *     caption link (simbadNameUrl) at the target's J2000 position and
 *     name, fixes the row's panes, canvas and image to the shared
 *     square (findingCanvasSize, layoutSlotPanes,
 *     sizeFindingCanvas), sizes its scale bar to the cutout's field,
 *     updates its status line, re-draws its sky image overlay
 *     (drawFindingImageOverlay), and sets its hover source
 *     (slot.hover; the global findingHover mirrors FINDING_SLOT).
 */
function updateFindingSlot(slot, idx) {
  var s = slot;
  var status = s.status;
  var obj = state.objects[idx];
  var label = obj.name || "Target " + (idx + 1);
  var zoom = parseInt($("finding-zoom").value, 10);
  var c;
  try { c = objCoords(obj, Date.now()); }
  catch (err) {
    status.textContent = "Target has no usable coordinates";
    s.hover = null;
    if (s === FINDING_SLOT) findingHover = null;
    setFindingSimLink("", s.simlink);
    s.scale.style.display = "none";
    drawFindingImageOverlay(s);
    return;
  }
  var radiusArcmin = findingRadiusFromZoom(zoom);
  var size = findingCanvasSize();
  var queryRadius = findingQueryRadius(radiusArcmin, size);
  layoutSlotPanes(s, size);
  sizeFindingCanvas(s);
  s.img.style.width = size + "px";
  s.img.style.height = size + "px";
  var imgUrl = hips2fitsImageUrl(c.raDeg, c.dec, radiusArcmin / 30.0);
  if (s.img.src !== imgUrl) {
    s.img.style.display = "";
    s.imgStatus.textContent = "";
    s.img.src = imgUrl;
    beginLoad("sky image");
  }
  var fovArcmin = radiusArcmin * 2.0;
  var scaleArcmin = findingScaleArcmin(fovArcmin);
  s.scaleLabel.textContent = scaleArcmin + "\u2032";
  s.scaleBar.style.width =
    (scaleArcmin / fovArcmin * 100.0).toFixed(2) + "%";
  s.scale.style.display = "";
  var rText = findingRadiusText(radiusArcmin);
  setFindingSimLink(obj.name ? String(obj.name).trim() : "", s.simlink);
  var key = c.raDeg.toFixed(4) + "," + c.dec.toFixed(4) + "," + queryRadius.toFixed(1);
  var seq = ++findingSeq;
  s.seq = seq;
  if (findingCache[key]) {
    var tab = findingCache[key];
    s.hover = {center: c, rows: tab.rows, radiusArcmin: radiusArcmin,
               label: label, centerIdx: idx};
    if (s === FINDING_SLOT) findingHover = s.hover;
    drawFindingChart(c, radiusArcmin, tab.rows, label, idx,
                     (s === findingChartHighlightSlot) ? findingChartHighlight : null,
                     s);
    drawFindingImageOverlay(s);
    status.textContent = (tab.count != null ? tab.count : tab.rows.length) +
      " objects within " + rText + " of " + label;
    return;
  }
  s.hover = {center: c, rows: [], radiusArcmin: radiusArcmin,
             label: label, centerIdx: idx};
  if (s === FINDING_SLOT) findingHover = s.hover;
  drawFindingImageOverlay(s);
  status.textContent = "Querying Simbad for stars within " + rText +
    " of " + label + "\u2026";
  simbadCooLookup(c.raDeg, c.dec, queryRadius)
    .then(function (tab) {
      if (s.seq !== seq) return;
      findingCache[key] = tab;
      s.hover = {center: c, rows: tab.rows, radiusArcmin: radiusArcmin,
                 label: label, centerIdx: idx};
      if (s === FINDING_SLOT) findingHover = s.hover;
      drawFindingChart(c, radiusArcmin, tab.rows, label, idx,
                       (s === findingChartHighlightSlot) ? findingChartHighlight : null,
                       s);
      drawFindingImageOverlay(s);
      status.textContent = (tab.count != null ? tab.count : tab.rows.length) +
        " objects within " + rText + " of " + label;
    })
    .catch(function (error) {
      if (s.seq !== seq) return;
      status.textContent = error.message;
    });
}

/**
 * Refresh the finding chart for the current target choice and radius.
 *
 * No-op while the option is off. With one target chosen, the fixed
 * row (#finding-panes) is filled through updateFindingSlot (a choice
 * pointing at a hidden target falls back to the first visible one);
 * with the All targets choice the fixed row is hidden and one row per
 * visible target is built into #finding-rows (buildFindingRows) and
 * filled, each centered on its own target at the zoom slider's
 * radius; with every target hidden the row list and panes stay
 * hidden and the status line shows an all-hidden note.
 *
 * @returns {void} See updateFindingSlot for what a filled row
 *     carries; also toggles the display of #finding-panes and
 *     #finding-rows, and clears the global findingHover while the
 *     rows are shown (row hovers live on the slots).
 */
function updateFindingChart() {
  var status = $("finding-status");
  if (!state.options.finding) return;
  if (state.objects.length === 0) {
    dropFindingRows();
    $("finding-rows").style.display = "none";
    $("finding-panes").style.display = "";
    status.textContent = "Add a target to draw a finding chart";
    FINDING_SLOT.hover = null;
    findingHover = null;
    setFindingSimLink("");
    FINDING_SLOT.scale.style.display = "none";
    drawFindingImageOverlay();
    return;
  }
  var vis = visibleTargetIdx();
  if (!vis.length) {
    dropFindingRows();
    $("finding-rows").style.display = "none";
    $("finding-panes").style.display = "";
    status.textContent =
      "All targets are hidden \u2014 untick the box in their Targets row.";
    FINDING_SLOT.hover = null;
    findingHover = null;
    setFindingSimLink("");
    FINDING_SLOT.scale.style.display = "none";
    drawFindingImageOverlay();
    return;
  }
  var sel = $("finding-target");
  if (sel.value === "all") {
    $("finding-panes").style.display = "none";
    status.textContent = "";
    setFindingSimLink("");
    $("finding-rows").style.display = "";
    if (findingRowSlots.length !== vis.length)
      buildFindingRows();
    findingHover = null;
    for (var i = 0; i < findingRowSlots.length; i++)
      updateFindingSlot(findingRowSlots[i], vis[i]);
    return;
  }
  var idx = Math.min(parseInt(sel.value, 10) || 0,
                     state.objects.length - 1);
  if (state.objects[idx].hidden === true) idx = vis[0];
  dropFindingRows();
  $("finding-rows").style.display = "none";
  $("finding-panes").style.display = "";
  updateFindingSlot(FINDING_SLOT, idx);
}

/**
 * Debounce the finding chart refresh after a target edit.
 *
 * @returns {void} Redraws once 400 ms have passed without another
 *     edit; no-op while the option is off.
 */
function scheduleFinding() {
  if (!state.options.finding) return;
  if (findingTimer != null) clearTimeout(findingTimer);
  findingTimer = setTimeout(function () {
    findingTimer = null;
    updateFindingChart();
  }, 400);
}

$("finding-chk").addEventListener("change", function () {
  state.options.finding = this.checked;
  $("finding-panel").style.display = this.checked ? "" : "none";
  if (this.checked) updateFindingChart();
  saveState();
});
$("sed-chk").addEventListener("change", function () {
  state.options.sed = this.checked;
  $("sed-panel").style.display = this.checked ? "" : "none";
  if (this.checked) updateSedPanel();
  saveState();
});
$("sky-chk").addEventListener("change", function () {
  state.options.sky = this.checked;
  $("sky-panel").style.display = this.checked ? "" : "none";
  skyStopPlay();
  skyStopLive();
  if (this.checked) drawSky();
  saveState();
  scheduleRedraw();
});
$("sky-shade-chk").addEventListener("change", function () {
  state.options.skyShade = this.checked;
  saveState();
  if (state.options.sky) drawSky();
});
$("sky-cons-chk").addEventListener("change", function () {
  state.options.skyCons = this.checked;
  saveState();
  if (state.options.sky) drawSky();
});
$("sky-sync-chk").addEventListener("change", function () {
  state.options.skySync = this.checked;
  saveState();
  scheduleRedraw();
});
$("sky-meridian-chk").addEventListener("change", function () {
  state.options.skyMeridian = this.checked;
  saveState();
  if (state.options.sky) drawSky();
});
$("sky-zenith-chk").addEventListener("change", function () {
  state.options.skyZenith = this.checked;
  saveState();
  if (state.options.sky) drawSky();
});
$("sky-sun-chk").addEventListener("change", function () {
  state.options.skySun = this.checked;
  saveState();
  if (state.options.sky) drawSky();
});
$("sky-moon-chk").addEventListener("change", function () {
  state.options.skyMoon = this.checked;
  saveState();
  if (state.options.sky) drawSky();
});
$("sky-day-chk").addEventListener("change", function () {
  state.options.skyDay = this.checked;
  saveState();
  if (state.options.sky) drawSky();
});
var __skySlider = $("sky-slider");
__skySlider.addEventListener("input", function () {
  setSkyTime(Number(this.value));
});
// Now: set the range to the day/night containing now (skyNowStart,
// local noon to local noon), the view time to now (setSkyTime
// clamps; it is inside the new range), and persist both.
$("sky-now-btn").addEventListener("click", function () {
  var startMs = skyNowStart();
  state.options.skyStart = localStamp(startMs);
  state.options.skyDays = 1;
  var r = skyRange();
  $("sky-start").value = localStamp(startMs);
  $("sky-end").value = r == null ? "" : localStamp(r[1]);
  setSkyTime(Date.now());
  saveState();
});
// Today: restore the sky range to its default, the chart's range
// (clearing the sky's own Start and End), resyncing both fields to
// the new range; the view time is kept, clamped to the new range
// (setSkyTime), and the live follow is stopped.
$("sky-today-btn").addEventListener("click", function () {
  skyStopLive();
  state.options.skyStart = null;
  state.options.skyDays = null;
  var r = skyRange();
  $("sky-start").value = r == null ? "" : localStamp(r[0]);
  $("sky-end").value = r == null ? "" : localStamp(r[1]);
  if (r != null && state.options.skyTime != null)
    setSkyTime(state.options.skyTime);
  saveState();
  scheduleRedraw();
});
$("sky-play-btn").addEventListener("click", skyPlayToggle);
// Speed: the play sweep's multiple of real time; a change takes
// effect from the sweep's next tick.
$("sky-speed").addEventListener("change", function () {
  state.options.skySpeed = Number(this.value);
  saveState();
});
// Live: keep the range at the current day/night and the view time
// at now, one tick per second (skyLiveToggle); click again to stop.
$("sky-live-btn").addEventListener("click", skyLiveToggle);
// Sky Start stamp: the sky view's own range. While the view follows
// the chart's range, the first edit materializes an own range from
// the displayed (start, duration); afterwards the sky range is
// independent of the chart's. parseStamp normalizes the text (a
// bare date completes to local midnight); unusable text is not
// committed, and the status line says what the field wants.
$("sky-start").addEventListener("input", function () {
  var st = parseStamp(this.value);
  var stEl = $("sky-status");
  if (st === null) {
    if (stEl) stEl.textContent =
      "Start needs YYYY-MM-DD HH:MM (or YYYY-MM-DD).";
    return;
  }
  var s = stampToUtc(st);
  if (state.options.skyStart == null) {
    var ce = endUtcMs();
    var dur = (ce == null) ? null : Math.round((ce - s) / 86400000 * 10000)
        / 10000;
    if (dur == null || dur <= 0) {
      if (stEl) stEl.textContent =
        "End is at or before the start; ignored.";
      return;
    }
    state.options.skyDays = dur;
  }
  skyStopLive();
  state.options.skyStart = st;
  if (this.value !== st) this.value = st;
  if (stEl) stEl.textContent = "";
  var r = skyRange();
  $("sky-end").value = r == null ? "" : localStamp(r[1]);
  saveState();
  scheduleRedraw();
});
// Sky End stamp: commits as a new duration (end minus the sky
// start), materializing the own range from the displayed start when
// the view still follows the chart's range; an end at or before the
// start is not committed, and unusable text is not committed either
// (the status line says what the field wants).
$("sky-end").addEventListener("input", function () {
  var st = parseStamp(this.value);
  var stEl = $("sky-status");
  if (st === null) {
    if (stEl) stEl.textContent =
      "End needs YYYY-MM-DD HH:MM (or YYYY-MM-DD).";
    return;
  }
  var e = stampToUtc(st);
  var s = (state.options.skyStart != null)
    ? stampToUtc(state.options.skyStart)
    : startUtcMs();
  if (s == null || e <= s) {
    if (stEl) stEl.textContent =
      "End is at or before the start; ignored.";
    return;
  }
  skyStopLive();
  if (state.options.skyStart == null)
    state.options.skyStart = localStamp(s);
  state.options.skyDays = Math.round((e - s) / 86400000 * 10000) / 10000;
  if (this.value !== st) this.value = st;
  if (stEl) stEl.textContent = "";
  var r = skyRange();
  $("sky-start").value = r == null ? "" : localStamp(r[0]);
  saveState();
  scheduleRedraw();
});
// Wheel over the sky view: a plain wheel is left alone so the page
// scrolls normally; ctrl/meta steps the sky time by 15 minutes.
$("sky-canvas").addEventListener("wheel", function (e) {
  if (!e.ctrlKey && !e.metaKey) return;
  if (!state.options.sky) return;
  var r = skyRange();
  if (r == null) return;
  var s = r[0];
  var en = r[1];
  e.preventDefault();
  setSkyTime(skyTimeMs() - Math.sign(e.deltaY) * 15 * 60 * 1000);
}, { passive: false });
// The sky view's star tooltip: hovering a figure star shows its
// name (proper, then Bayer/Flamsteed, then Hipparcos id) and V
// magnitude beside the cursor.
var __skyTip = document.createElement("div");
__skyTip.id = "sky-star-tip";
__skyTip.style.display = "none";
__skyTip.style.pointerEvents = "none";
$("sky-panel").appendChild(__skyTip);
var __skyMouse = null;
$("sky-canvas").addEventListener("mousemove", function (e) {
  var rect = this.getBoundingClientRect();
  __skyMouse = { x: e.clientX - rect.left, y: e.clientY - rect.top };
  updateSkyStarTip(__skyMouse.x, __skyMouse.y);
});
$("sky-canvas").addEventListener("mouseleave", function () {
  __skyMouse = null;
  hideSkyStarTip();
});
// A click on a figure star (the same 8 px reach as the hover)
// opens its CDS Simbad object page in a new tab.
$("sky-canvas").addEventListener("click", function (e) {
  if (!SKY_VIEW) return;
  var rect = this.getBoundingClientRect();
  var hit = skyStarAt(e.clientX - rect.left, e.clientY - rect.top,
                      SKY_VIEW.c, SKY_VIEW.r, SKY_VIEW.jd,
                      SKY_VIEW.lat, SKY_VIEW.lon);
  if (hit) window.open(simbadHipUrl(hit.hip), "_blank", "noopener");
});
$("sed-target").addEventListener("change", function () {
  state.options.sedTarget = this.value;
  saveState();
  updateSedPanel();
});
$("sed-lines-chk").addEventListener("change", function () {
  state.options.sedLines = this.checked;
  saveState();
  redrawSedCanvas();
});
$("sed-model-chk").addEventListener("change", function () {
  state.options.sedModel = this.checked;
  saveState();
  redrawSedCanvas();
});
$("sed-info-chk").addEventListener("change", function () {
  state.options.sedInfo = this.checked;
  sedTablesVisible(this.checked);
  saveState();
});
var __unitsSel = $("sed-units");
__unitsSel.innerHTML = "";
SED_UNITS.forEach(function (u) {
  var opt = document.createElement("option");
  opt.value = u[0];
  opt.textContent = u[1];
  __unitsSel.appendChild(opt);
});
$("sed-units").addEventListener("change", function () {
  state.options.sedUnits = this.value;
  saveState();
  updateSedPanel();
});
/**
 * Download the SED CSV for the panel's target selection.
 *
 * One block per target with photometry (sedCsv); the blocks wait for
 * the model-spectrum grid to load (sedModelGrid) so the model
 * columns are present, and a target whose grid fetch fails exports
 * without its model columns. The file is named for the single
 * target or "all" in the All targets choices.
 *
 * @returns {void} Downloads the CSV file and reports via setStatus.
 */
$("sed-csv-btn").addEventListener("click", function () {
  var nobj = state.objects.length;
  if (!nobj) {
    setStatus("No photometry to export.");
    return;
  }
  var vis = visibleTargetIdx();
  if (!vis.length) {
    setStatus("No targets to export.");
    return;
  }
  var sel = clampPanelTarget(state.options.sedTarget, nobj,
                             ["separate", "together"]);
  var idxs = (sel === "separate" || sel === "together")
    ? vis.slice()
    : (vis.indexOf(parseInt(sel, 10)) !== -1
       ? [parseInt(sel, 10)] : [vis[0]]);
  Promise.all(idxs.map(function (idx) {
    return sedModelGrid().then(function () {
      var csv = sedCsv(state.objects[idx], idx,
                        sedModelForObj(state.objects[idx]));
      return csv !== null ? csv : null;
    }, function () {
      return null;
    });
  })).then(function (rows) {
    var csvs = [];
    rows.forEach(function (csv) {
      if (csv !== null) csvs.push(csv);
    });
    if (!csvs.length) {
      setStatus("No photometry to export.");
      return;
    }
    var slug;
    if (csvs.length > 1) {
      slug = "all";
    } else {
      slug = (state.objects[idxs[0]].name || "target").toLowerCase()
          .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "")
          || "target";
    }
    var blob = new Blob([csvs.join("\n")], { type: "text/csv" });
    var url = URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = url;
    a.download = "sed-" + slug + ".csv";
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    setStatus("SED CSV downloaded.");
  });
});

/**
 * Update the finding-chart zoom label.
 *
 * @returns {void} Sets #finding-zoom-label to the slider's radius in
 *     findingRadiusText form (e.g. "7.5\u2032").
 */
function updateFindingZoomLabel() {
  var zoom = parseInt($("finding-zoom").value, 10);
  $("finding-zoom-label").textContent =
    findingRadiusText(findingRadiusFromZoom(zoom));
}

/**
 * Redraw every shown finding row at the slider's radius without
 * querying.
 *
 * Re-scales each row's chart immediately with the Simbad rows from
 * its last query while the zoom slider moves; the debounced full
 * refresh (scheduleFinding) then fetches rows for the new radius.
 * No-op for a row with no hover state yet.
 *
 * @returns {void} Redraws each shown row's star chart and sky image
 *     overlay.
 */
function liveFindingZoom() {
  var slots = findingRowSlots.length > 0 ? findingRowSlots : [FINDING_SLOT];
  var zoom = parseInt($("finding-zoom").value, 10);
  for (var i = 0; i < slots.length; i++) {
    var s = slots[i];
    var hover = s.hover;
    if (!hover) continue;
    drawFindingChart(hover.center, findingRadiusFromZoom(zoom),
                     hover.rows, hover.label, hover.centerIdx,
                     (s === findingChartHighlightSlot)
                     ? findingChartHighlight : null, s);
    drawFindingImageOverlay(s);
  }
}

$("finding-target").addEventListener("change", updateFindingChart);
$("finding-zoom").addEventListener("input", function () {
  updateFindingZoomLabel();
  liveFindingZoom();
  scheduleFinding();
});
$("finding-img").addEventListener("load", function () {
  endLoad("sky image");
});
$("finding-img").addEventListener("error", function () {
  endLoad("sky image");
  this.style.display = "none";
  $("finding-scale").style.display = "none";
  $("finding-img-status").textContent =
    "Sky image unavailable \u2014 the CDS service did not reply with one";
  drawFindingImageOverlay();
});
$("finding-chart").addEventListener("mousemove", function (e) {
  var r = this.getBoundingClientRect();
  updateFindingInfo(e.clientX - r.left, e.clientY - r.top);
});
$("finding-chart").addEventListener("mouseleave", clearFindingInfo);
// A click on the encircled crosshair (15 px reach, its outer tick)
// opens that object's CDS Simbad name-search page in a new tab.
""
$("finding-chart").addEventListener("click", function (e) {
  var pt = FINDING_SLOT.chartHighlightPt;
  var row = findingChartHighlight;
  if (!pt || !row || !row.name) return;
  var r = this.getBoundingClientRect();
  var dx = e.clientX - r.left - pt.x, dy = e.clientY - r.top - pt.y;
  if (dx * dx + dy * dy <= 225) {
    window.open(simbadNameUrl(String(row.name).trim()), "_blank", "noopener");
  }
});
// The sky image shows the same north-up, east-left field as the
// chart: its field of view is twice the display radius
// (hips2fitsImageUrl), square. Map the cursor linearly over the
// image's bounding box to a sky position and reuse the hover panel
// with pane "image", so the nearest row is one inside the image's
// square field.
$("finding-img").addEventListener("mousemove", function (e) {
  var hover = findingHover;
  if (!hover) return;
  var r = this.getBoundingClientRect();
  if (!r.width || !r.height) return;
  var fovDeg = hover.radiusArcmin / 30;
  updateFindingInfoAt({
    raDeg: wrap360(hover.center.raDeg +
      (r.width / 2 - (e.clientX - r.left)) / r.width * fovDeg),
    dec: hover.center.dec -
      (e.clientY - r.top - r.height / 2) / r.height * fovDeg
  }, "image");
});
$("finding-img").addEventListener("mouseleave", clearFindingInfo);
// A click on the encircled crosshair (15 px reach, its outer tick)
// opens that object's CDS Simbad name-search page in a new tab, as
// on the star chart; the overlay is transparent to the mouse, so the
// click lands on the image itself.
""
$("finding-img").addEventListener("click", function (e) {
  var pt = FINDING_SLOT.imgHighlightPt;
  var row = findingChartHighlight;
  if (!pt || !row || !row.name) return;
  var r = this.getBoundingClientRect();
  var dx = e.clientX - r.left - pt.x, dy = e.clientY - r.top - pt.y;
  if (dx * dx + dy * dy <= 225) {
    window.open(simbadNameUrl(String(row.name).trim()), "_blank", "noopener");
  }
});

// Copy a shareable link encoding the current state in the URL fragment.
$("copylink-btn").addEventListener("click", function () {
  var url = window.location.href.split("#")[0] + encodeShareFragment(JSON.stringify(state));
  function done(ok) {
    setStatus(ok ? "Link copied"
                 : "Could not copy automatically \u2014 copy the address bar instead");
  }
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(url)
      .then(function () { done(true); }, function () { done(false); });
  } else {
    var ta = document.createElement("textarea");
    ta.value = url;
    document.body.appendChild(ta);
    ta.select();
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    ta.remove();
    done(ok);
  }
});
$("export-btn").addEventListener("click", exportWorkspace);
// Save the current state under a name in browser storage as
// {state, saved}, with saved the UTC wall time.
$("ws-save-btn").addEventListener("click", function () {
  var name = window.prompt("Save workspace as:");
  if (!name || !name.trim()) return;
  name = name.trim();
  var ws = readWorkspaces();
  ws[name] = {
    state: deepCopy(state),
    saved: new Date().toISOString().slice(0, 16).replace("T", " ")
           + " UTC",
  };
  writeWorkspaces(ws);
  refreshWsSelect();
  $("ws-select").value = name;
  setStatus("Saved \u201c" + name + "\u201d");
});
// Load the selected named workspace.
$("ws-load-btn").addEventListener("click", function () {
  var name = $("ws-select").value;
  if (!name) { setStatus("No workspace selected"); return; }
  var entry = readWorkspaces()[name];
  loadWorkspaceDoc(entry && entry.state ? entry.state : entry,
                   "\u201c" + name + "\u201d");
});
// Delete the selected named workspace after confirmation.
$("ws-delete-btn").addEventListener("click", function () {
  var name = $("ws-select").value;
  if (!name) { setStatus("No workspace selected"); return; }
  if (!window.confirm("Delete workspace \u201c" + name + "\u201d?")) return;
  var ws = readWorkspaces();
  delete ws[name];
  writeWorkspaces(ws);
  refreshWsSelect();
  setStatus("Deleted \u201c" + name + "\u201d");
});
// The Simbad mirror choice: store the selected index (null for the
// auto default, which follows the best mirror that answers), then
// re-render the mirror row and the static Simbad link lists (the
// targets, the observing windows, and the annual calendar). The
// finding chart's and sky view's links update on their next natural
// redraw, and the main chart's weather fetch is not restarted, so
// the choice changes nothing on the chart itself.
$("simbad-mirror").addEventListener("change", function () {
  var i = parseInt(this.value, 10);
  state.options.simbadMirror =
    (isFinite(i) && i >= 0 && i < SIMBAD_ENDPOINTS.length) ? i : null;
  saveState();
  renderSimbadMirror();
  renderTargets();
  if (state.options.windows) renderSummary();
  if (state.options.calendar) renderCalendar();
});
$("import-btn").addEventListener("click", function () { $("import-file").click(); });
// Import: parse the chosen JSON file and load it as the state.
$("import-file").addEventListener("change", function () {
  var file = this.files && this.files[0];
  this.value = "";
  if (!file) return;
  var reader = new FileReader();
  reader.onload = function () {
    var s;
    try { s = JSON.parse(String(reader.result)); }
    catch (e) { setStatus("Could not parse \u201c" + file.name + "\u201d as JSON"); return; }
    loadWorkspaceDoc(s, "\u201c" + file.name + "\u201d");
  };
  reader.onerror = function () { setStatus("Could not read \u201c" + file.name + "\u201d"); };
  reader.readAsText(file);
});
// PNG export: re-draw, then download the canvas as an image.
$("png-btn").addEventListener("click", function () {
  hideTooltip();
  draw();
  var obsName = (state.observatory.name || "chart").toLowerCase()
    .replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "");
  var stamp = String(state.time_range.start || "").replace(" ", "T").slice(0, 16);
  var a = document.createElement("a");
  a.href = canvas.toDataURL("image/png");
  a.download = "airmass-" + (obsName || "chart") + (stamp ? "-" + stamp : "") + ".png";
  document.body.appendChild(a);
  a.click();
  a.remove();
});
// PDF export: print the whole page through the browser's print dialog;
// choosing "Save as PDF" there saves the file.
/**
 * Open the browser's print dialog for the whole page (PDF export).
 *
 * Switch the page to the light theme so the chart canvas and the
 * surrounding text print black on white, open the print dialog, and
 * restore the previous theme when the browser fires afterprint, which
 * current Chrome and Firefox do when the dialog closes, including for
 * "Save as PDF" and for a canceled dialog. If the browser fires no
 * afterprint the page stays in the light theme until the theme is
 * changed again. The @media print rules stack the two columns, force
 * the light palette over any active theme, hide the screen-only
 * controls (the theme picker, the buttons, the resize edges, and the
 * footer's Instructions and Extra details), and keep rows, panels, and
 * canvases from splitting across pages; the layout grid and the chart
 * column are flattened to plain block boxes so the chart's
 * break-inside rule is honored, and a chart that does not fit in the
 * remaining space moves whole to the top of the next page.
 *
 * @returns {undefined} The effect is the open print dialog and the
 *     temporary switch to the light theme.
 */
$("pdf-btn").addEventListener("click", function () {
  var prev = $("theme-sel").value;
  var restore = function () {
    window.removeEventListener("afterprint", restore);
    if (prev !== "light") {
      $("theme-sel").value = prev;
      applyTheme(prev);
      draw();
      if (state.options.finding) updateFindingChart();
      if (state.options.sed) updateSedPanel();
    }
  };
  window.addEventListener("afterprint", restore);
  if (prev !== "light") {
    $("theme-sel").value = "light";
    applyTheme("light");
    draw();
    if (state.options.finding) updateFindingChart();
    if (state.options.sed) updateSedPanel();
  }
  window.print();
});
// Windows CSV: download the per-target observing windows as a CSV file.
$("csv-btn").addEventListener("click", function () {
  var csv = windowsCsv();
  if (csv === null) {
    setStatus("Fix the time range to export the windows.");
    return;
  }
  var blob = new Blob([csv], { type: "text/csv" });
  var url = URL.createObjectURL(blob);
  var a = document.createElement("a");
  a.href = url;
  a.download = "airmass-windows.csv";
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  setStatus("Windows CSV downloaded.");
});
// Notes: free text saved with the workspace state; the hidden copy in
// #notes-print takes the textarea's place in print (browsers clip
// textarea content to the visible box).
$("notes").addEventListener("input", function () {
  state.notes = this.value;
  $("notes-print").textContent = this.value;
  saveState();
});
// Notes: download the notes as a text file.
$("notes-txt-btn").addEventListener("click", function () {
  var text = $("notes").value;
  if (text === "") {
    setStatus("No notes to export.");
    return;
  }
  var blob = new Blob([text], { type: "text/plain" });
  var url = URL.createObjectURL(blob);
  var a = document.createElement("a");
  a.href = url;
  a.download = "notes.txt";
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  setStatus("Notes downloaded.");
});
// Notes: show or hide the panel; the text stays in the state
// either way, so re-enabling brings it back unchanged.
$("notes-chk").addEventListener("change", function () {
  state.options.notes = this.checked;
  $("notes-panel").style.display = this.checked ? "" : "none";
  saveState();
  refreshPanelOrderButtons();
});
// Reset: clear the saved state and return to the embedded workspace,
// recentering its range on tonight's local midnight.
$("reset-btn").addEventListener("click", function () {
  skyStopPlay();
  skyStopLive();
  try { localStorage.removeItem(STATE_KEY); } catch (e) { /* ignore */ }
  state = normalizeState(deepCopy(INITIAL));
  state.time_range.start = todayStart(state);
  view = null;
  hideTooltip();
  syncAllControls();
  setStatus("");
  draw();
});
window.addEventListener("resize", function () {
  var layoutEl = $("layout");
  if (sidebarWide() &&
      sidebarW > Math.floor(layoutEl.clientWidth * 0.6))
    sidebarW = Math.max(SIDEBAR_MIN_W,
                        Math.floor(layoutEl.clientWidth * 0.6));
  var wantGrid = sidebarWide() ? sidebarW + "px 1fr" : "";
  if (layoutEl.style.gridTemplateColumns !== wantGrid) applySidebarW();
  if (chartBox.style.width) {
    var colW = chartBox.parentElement.clientWidth;
    if (parseInt(chartBox.style.width, 10) > colW) chartBox.style.width = colW + "px";
  }
  RESIZABLE_PANELS.forEach(function (id) {
    var el = $(id);
    if (el.style.width && el.parentElement &&
        parseInt(el.style.width, 10) > el.parentElement.clientWidth)
      el.style.width = el.parentElement.clientWidth + "px";
  });
  scheduleFinding();
  scheduleRedraw();
  scheduleSed();
});

/**
 * Apply a color theme to the page and to the chart canvases.
 *
 * Sets the CSS custom properties on <html> from the THEMES entry for
 * name, rebuilds the canvas THEME from the same entry (blending the
 * twilight shading recipes over the theme's axis background at the
 * theme's shade opacity), and tags <html> with data-theme so the
 * single-color night themes can shift every color on the page into
 * their color family with a CSS filter (the colormap themes carry
 * their full palette and use none). The choice is a viewer
 * preference: it is stored in localStorage under airmass-gui-theme
 * and never enters the share fragment or the workspace state.
 *
 * @param {string} name - Theme name, a key of THEMES: "dark", "light",
 *     "sepia", "solarized", "nord", "contrast", "grayscale",
 *     "grayscale_full", "red", "green", "blue", "purple", "pink",
 *     "yellow", "orange", "viridis", "viridis_2", "inferno",
 *     "inferno_2", "plasma", "cotton_candy", "cotton_candy_dark",
 *     "rbg", or
 *     "red_white_blue".
 * @returns {object} The canvas THEME object built from the theme, with
 *     the blended twilight-shade colors and the rain and storm glyph
 *     colors.
 */
function applyTheme(name) {
  var t = THEMES[name] || THEMES.dark;
  var root = document.documentElement;
  root.setAttribute("data-theme", name);
  var map = {
    "--bg": t.bg,
    "--bg-alt": t.bg_alt,
    "--fg": t.fg,
    "--fg-dim": t.fg_dim,
    "--accent": t.accent,
    "--border": t.border,
    "--error": t.error,
    "--button": t.button,
    "--button-hover": t.button_hover
  };
  for (var k in map) root.style.setProperty(k, map[k]);
  var theme = {
    bg: t.bg,
    axes_bg: t.axes_bg,
    fg: t.fg,
    fg_dim: t.fg_dim,
    border: t.border,
    error: t.error,
    rain: t.rain,
    storm: t.storm,
    highlight: t.highlight,
    shade: {}
  };
  for (var kind in SHADE)
    theme.shade[kind] = blendHex(SHADE[kind][0], SHADE[kind][1] * t.shade,
                                 t.axes_bg);
  THEME = theme;
  return THEME;
}

var savedTheme = localStorage.getItem("airmass-gui-theme");
if (!THEMES[savedTheme]) savedTheme = "dark";
applyTheme(savedTheme);
$("theme-sel").value = savedTheme;
$("theme-sel").addEventListener("change", function () {
  applyTheme(this.value);
  localStorage.setItem("airmass-gui-theme", this.value);
  draw();
  if (state.options.finding) updateFindingChart();
  if (state.options.sed) updateSedPanel();
});

/**
 * Smooth-scroll the page back to its very top.
 *
 * The header stays pinned while the page scrolls, so a reader low
 * in the page returns to the top with one click instead of manual
 * scrolling; the scroll is smooth, so the travel is visible.
 *
 * @returns {undefined} Nothing returned.
 *
 * Outputs: the page's scroll position (scrolled to the top).
 */
function scrollToTop() {
  window.scrollTo({ top: 0, behavior: "smooth" });
}

// Top button in the header: smooth-scroll the page back to the top.
$("top-btn").addEventListener("click", function () { scrollToTop(); });

buildPresetSelect();
refreshWsSelect();
syncAllControls();
addPanelOrderButtons();
draw();
// Probe the Simbad mirrors for the online-check dots; the check is
// quiet (no loading badge) and runs after the first draw, so the
// chart never waits on it.
checkSimbadMirrors();
</script>
</body>
</html>
"""


def build_site(data: dict, out_path: str | Path) -> Path:
    """Write the workspace as an interactive single-file HTML page.

    The page carries the workspace as its initial state, plus the
    observatory presets, the package version in the footer credit, the
    palette, the color themes, and the twilight shading recipes, and
    embeds the whole chart engine as JavaScript. The SED panel fetches
    its model-spectrum grid (sed_model_grid.json, the BT-Settl /
    BT-NextGen grid) as a file beside the page on first use, so ship
    that file with the page. For a first visit and on Reset, the page centers that
    range on tonight's local midnight, keeping its duration; a state
    from a shared link or the browser's storage keeps its own start.

    Parameters
    ----------
    data : dict
        Workspace per the workspace module.
    out_path : str or Path
        Destination for the page; parent directories are created.

    Returns
    -------
    Path
        Path of the file written.
    """
    obs = from_dict(data.get("observatory", {}))
    page = _TEMPLATE
    page = page.replace("__OBS_NAME__", html.escape(str(obs.name)))
    page = page.replace("__VERSION__", __version__)
    page = page.replace("__GENERATED__", datetime.now().isoformat(timespec="seconds"))
    page = page.replace("__INITIAL__", _js_json(data))
    page = page.replace("__OBSERVATORIES__", _js_json([to_dict(p) for p in PRESETS.values()]))
    page = page.replace("__PRESET_RENAMES__", _js_json(RENAME_MAP))
    page = page.replace("__PALETTE__", _js_json(PALETTE))
    page = page.replace("__SHADE__", _js_json(SHADE))
    page = page.replace("__THEMES__", _js_json(THEMES))
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    return out
