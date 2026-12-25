# Airmass Charts

A tkinter GUI for creating airmass (X) charts of astronomical targets as seen from
an observatory. Default observatory: Mount Graham (LBT). Default demo target: Vega.

## Quick start

From the project directory, create the launcher's virtualenv (once):

```bash
python3 -m venv .venv
.venv/bin/pip install -e .
```

Then run the bundled launcher:

```bash
./airmass-gui             # open the GUI
./airmass-gui --site      # write the interactive page to site/index.html
```

The launcher runs the project's local virtualenv (`.venv/`) directly — no
`pip install` or `source activate` needed after that.

## Install

```bash
pip install .            # or: pip install -e . for development
```

Requires Python >= 3.10 and an X display for the GUI (`tkinter` is used; on Linux
install `python3-tk` if missing).

## Run

```bash
airmass-gui
```

Headless render (no display needed; uses the saved workspace):

```bash
airmass-gui --no-gui --out chart.png
```

## Interactive site

```bash
airmass-gui --site                  # writes site/index.html
airmass-gui --site out/page.html    # or anywhere else
airmass-gui --site --workspace FILE # embed FILE instead of the saved workspace
```

Writes a single HTML page plus the model-spectrum grid file it
fetches beside itself (sed_model_grid.json) and the sky view's
constellation file (constellations.json), no build step.
The embedded workspace is the saved one by default; the deployed page is
built with that option from `site/default_workspace.json`. A first visit
— and **Reset** — centers the embedded range on tonight's local midnight,
keeping its duration; a setup loaded from a `#w=` link or the browser's
storage keeps its own start.
All astronomy and rendering run locally in the browser; the page touches
the network only for the optional live services: open-meteo weather (the
hourly overlay when the Weather checkbox is on, and the Weather report
panel's daily and hourly tables when the Weather report checkbox is on), CDS Simbad name
lookups, finding-chart object queries, and the SED panel's Simbad
record (the photometry it plots, and the parallax its model-spectrum
fit uses for the radius), the SED model-spectrum grid file
(sed_model_grid.json) beside the page, fetched on first use of the
SED panel, the sky view's constellation file (constellations.json)
beside the page, fetched on first use of the sky view, the CDS
HiPS2FITS DSS2-color cutout shown inline in the
finding chart (with a scale bar), and the weather services behind the
Weather report. The Workspace panel's Simbad mirror dropdown picks
which of the three CDS mirrors (each probed on load, with a green or
red online dot) the Simbad links and lookups use; without a choice
the first mirror that answers is used, a saved choice on an
unreachable mirror yields to the first mirror that answers, a
choice is saved with the workspace, and the lookups fail over
through the other mirrors in order. Target names (in the Targets panel, the observing-windows panel, and
the annual calendar), the star chart's caption, and the encircled
crosshair on a hovered finding-chart object each open the object's
CDS Simbad name-search page in a new tab.
The Curve dropdown in the Display panel offers the airmass, altitude, azimuth, and parallactic-angle curves; the azimuth and parallactic-angle curves are drawn over the whole window, breaking where their value wraps, and the parallactic angle (0° on the meridian, positive west of it) carries its own -180° to +180° degree axis. The chart, calendar, and summary work offline. Open the page
directly in a browser or drop the file into a GitHub Pages repository.

The page is fully interactive: edit the observatory (preset or custom
coordinates/time zone), the start and end of the time range (or its
duration with the 1/2/3 buttons, shifted with the +/- day/week/month
buttons), and the target list,
pick which target the observing-windows and annual-calendar panels list
(the first by default, any target, or All targets in each panel's Target
dropdown), and reorder the panel windows with the up/down arrows in
their headers, with the chart re-rendering live; while a network reply is in flight (the weather, a Simbad record, the model-spectrum grid, a finding-chart sky image, or the sky view's constellation file), a badge in the header names what is being fetched. The LST axis, Moon,
Civil twilight, Nautical twilight, Dawn/dusk ticks, and Weather
checkboxes sit in a row above the main chart and toggle those
overlays (the LST axis relabels the chart's bottom time axis in local
sidereal time; the top axis keeps showing UTC), and the Usable bands
checkbox in the Observing windows panel toggles the shaded bands. Clicking a Display item's name (Airmass chart, Windows, Weather report, Annual calendar, Finding chart, SED, Sky view, Notes) jumps to its panel, turning it on first if it is off; clicking the item's checkbox toggles it. The Airmass chart checkbox in the Display panel shows or hides the main chart with its overlay row, legend, and zoom controls; the chart's range, zoom, and overlay choices are saved with the workspace and are kept while the chart is hidden. The Weather report panel's Units dropdown switches temperatures between degrees Celsius and Fahrenheit and wind between km/h and miles per hour (metric by default), and its Timeframe dropdown switches the table between the eight-day daily outlook (the default) and the next 48 hours, one row per hour (the NWS table, for United States sites, is shown with the daily outlook only). The Notes panel is
free text saved with the workspace state (the browser's storage, the
shared link, and the exported JSON), printed in PDFs, and downloadable
as notes.txt from its Text button. The Notes checkbox in the Display panel shows or hides it
without touching the text, which stays saved with the workspace. The finding chart's
Target dropdown adds an All targets option, which shows one finding
chart and sky image per workspace target, stacked in rows. The SED panel plots a target's photometry from its
Simbad record (fetched once per name, then stored with the target)
as magnitude points at each band's effective wavelength, or as
flux densities for the Vega-calibrated bands U, B, V, R, I, J, H, K
(the Units dropdown, F_lambda or lambda F_lambda on a logarithmic
axis; the other bands stay in the table and the CSV), with the axis
ranges giving the plotted data 20% headroom on each side, connected
by dashed lines when the panel's Lines checkbox is on (default),
and, with the panel's Model fit checkbox on (default), the fitted
BT-Settl / BT-NextGen model spectrum (the one scaling N = (R/d)^2
least-squares fit over the U-K bands with stated errors, where two or more state one (or, where one or none does, over all of them equally weighted, the single stated error ignored) to the
minimum-chi^2 model of the model-spectrum grid (sed_model_grid.json,
fetched beside the page on first use; the SVO grid, 2300–10000 K at
log g 4.0, 4.5, 5.0 (and log g 5.5 to 5000 K), [Fe/H] 0.0, Allard &
Homeier 2012, 2012RSPTA.370.2765A),
drawn faint under the points in the panel's units (faint diamonds at the plotted bands' model magnitudes, joined by a dashed connector, in magnitudes; the scaled curve in the flux units), with chi^2/dof, the
derived radius R = d*sqrt(N), and the distance in the status line
and the target details where the record states a parallax; a target
whose photometry gives no usable fit (no U-K photometry at all, or
a single U-K magnitude) carries the fit's one-line
status note,
with a table below the plot listing band, wavelength, magnitude, the model magnitude (the fitted model's synthetic photometry per band, a dash where no usable fit exists), F_lambda and lambda F_lambda (the record's fluxes in the Vega system, a dash where the band has no sourced zero point), the model F_lambda and model lambda F_lambda (the fit scaling times the model's per-band flux, a dash where no usable fit exists), uncertainty, and reference, and a CSV download with the same columns (band, wavelength_um, magnitude, magnitude_err, model_magnitude, flux_wm2_um, model_flux_wm2_um, fluxlam_wm2, model_fluxlam_wm2) plus a "# Model:" header line naming the fitted model and its statistics when a fit was made; its Target dropdown
picks one target or an All targets choice, together (every target on
the one chart in its own color with a legend, a connector per
series, and a table section per target) or separate (each target
with its own chart and table, each chart sized to the window's
width like the single-target plot, each section with its own Lines
and Model fit checkboxes defaulting to the panel's and a drag strip
under its plot that resizes only that plot), and the CSV in those
choices
concatenates one block per target with photometry; the plot resizes
with its window like the airmass chart (a manual height from a
bottom-edge or corner drag on the window, or from dragging the strip
under the plot, otherwise half the width,
both clamped) and follows the page theme. Hovering a plotted point shows its band, effective wavelength, and magnitude with its uncertainty (the target's name first in the All targets (together) view; both flux values, F_lambda and lambda F_lambda, for the Vega-calibrated bands U, B, V, R, I, J, H, K; the band's reference where the record states one) in a tooltip anchored below the point. The Sky view checkbox in the Display panel adds an orthographic view of the sky above the observatory (zenith at the center, north up, east left, the horizon as a circle with N, E, S, and W just outside it) with the 88 modern constellations' IAU stick figures and figure stars (from Stellarium's modern sky culture with Hipparcos J2000 coordinates, in constellations.json beside the page) and the targets (dimmed just outside the circle while below the horizon); the view has its own Start and End date fields (the chart's range while they are unset; the first edit to either makes the sky's range its own) and its sky time is scrolled with the slider, the ctrl/⌘ wheel (15-minute steps; a plain wheel scrolls the page), the Now button, the Today button (which restores the range to the chart's, the sky's default, keeping the view time, clamped to the new range), the Live button (which keeps the range at the current day/night and the view time at now, refreshed once a second, resetting the Speed to 1x on start, until clicked again or the range is edited), or the Play button's sweep (at the speed chosen in the Speed dropdown, a multiple of real time, 1x the default, up to 100000x - a day in about 1 s, looping back to the start at the range end), clamped to the range and shown with the date and seconds in the observatory's local time, the mean local sidereal time, and with the date in UT; a scale bar directly under the slider's track (the bar is inset by half the 14 px thumb width at each end, so each mark sits where the thumb is at that time) marks the sun's rise and set of the range, tiered by the range's length (within a day, one tick per 0 deg crossing, its label - above the tick - the local time plus an up- or down-arrow for rising or setting; under two weeks, the arrows alone, one per crossing, no ticks; beyond two weeks, non-overlapping dates at the local day boundaries inside the range, a boundary within 1.5 % of either end dropped so the labels stay in the bar); the Airmass shading checkbox (default on) shades the region beyond the max-airmass circle light gray, the Meridian checkbox (default on) draws a dashed line across the meridian (north through the zenith to south), the Zenith checkbox (default on) marks the zenith with an X, the Sun checkbox (default on) draws a disc-and-rays sun symbol at the Sun's position while it is above the horizon, the Moon checkbox (default on) draws a moon-phase glyph at the Moon's topocentric position while it is above the horizon, the Day background checkbox (default on) fills the circle with a day-sky tint - pale yellow in the light theme, light blue in the dark one - at up to 40% opacity (50% in the single-color night themes, two steps darker), so the stars show through it, that fades in through the morning civil twilight and out through the evening one (the other themes tint with their own day-shade color instead of either), a small inset in the top-left corner shows Earth's orbit around the Sun for the shown date (viewed from above the north ecliptic pole: the Sun at the center, the Earth a dot on the orbit at its position for the date, moving counterclockwise as the time advances, the four solstices and equinoxes ticked on the orbit with the month's name just inside), and the Constellations checkbox (default on) draws the stick figures and figure stars, and the Chart line checkbox (default on) marks the sky view's shown time on the airmass chart with a dashed line, labeled with the mean local sidereal time at that instant (the RA transiting there), with a legend entry; the panel starts 670 px tall (0.85 times the previous 788 px); hovering a figure star shows its name and V magnitude in a tooltip (the proper name where the common-name file lists one, its Bayer or Flamsteed designation where only a designation is listed, its Hipparcos id where neither); clicking a figure star opens its CDS Simbad object page in a new tab. The panel order is per-page only and is
not saved. Edits persist in the browser (localStorage) until
you click **Reset**; **Export JSON** downloads the workspace as a JSON file the
desktop app can open (`File -> Open...`).

**Copy link** shares the exact setup through the URL's `#w=` fragment; the
Workspace panel also keeps named workspaces in the browser (**Import JSON**
loads one back) and **PNG** downloads the current chart. **PDF** prints the
whole page through the browser's print dialog (choose **Save as PDF** to
save it; it prints in the light theme, which is restored when the dialog
closes). The **Windows**
option adds an airmass threshold line, transit ticks on the time axis,
and a per-night summary panel; **Usable bands** toggles the shaded
per-target usable-window bands; **Moon**
overlays the Moon's airmass as seen from the observatory (topocentric
position: the geocentric NAO 1954/ELP position, truncated at 105 terms,
agrees with astropy's geocentric ephemeris to ~0.015 deg, with diurnal
parallax added per Meeus) with illumination and per-target moon
separation in the hover tooltip (the Hover text checkbox, default on, shows that text; the thin vertical crosshair line follows the cursor either way); **Civil** / **Nautical twilight** mark the sun's -6 and -12
degree crossings as thin vertical lines. The chart is navigable by wheel and
drag or by touch (one finger pans, two fingers pinch to zoom, and a tap
shows the crosshair line and, with the Hover text checkbox, default on, the
tooltip); keyboard shortcuts: arrow keys pan, `+` / `-` zoom around the
center, `0` or `r` resets the window, and the ◎ button in the chart's
control row expands the time range symmetrically about the
current time, the red now marker, so that it sits exactly at the
range's center: the longer of the before-now and after-now
portions is mirrored onto the shorter side, and the range grows
until the current time is contained when it is not. The header bar stays pinned at the top of the page as it scrolls, and its **Top** button smooth-scrolls back to the very top. A **Theme** switch in the header
offers Dark, Light, a Sepia theme (warm paper tones for daylight),
Solarized and Nord (dark themes in their classic color schemes), and
High contrast (bold white on black), a Grayscale theme (a monochrome
palette in the dark theme's family, from a near-black background to
white), and Grayscale (full), the shared night palette with a
body-wide filter desaturating every color on the page to gray, plus
the night themes Red, Green, Blue, Purple, Pink, Yellow, and Orange
(night) — each
night mode shifts every color on the
page into its color family with a CSS filter for night vision and dims the
twilight bands — plus the Viridis, Inferno, and Plasma colormap
themes in full color and second variants of the first two (Viridis 2
and Inferno 2, the same colormap anchored on its other end:
greenish for Viridis 2, purplish for Inferno 2), plus the Cotton
Candy (a pastel pink-and-blue light theme) and Cotton Candy (Dark)
(near-black with pink and dodger-blue accents), RBG (a dark theme
built on the red, blue, and green primaries), and Red/White/Blue
(deep navy with white text, a blue accent, and red highlights)
themes; the choice persists
in the browser and never enters the
shared link.

The astronomy (sun position, precession, airmass) is computed in embedded
JavaScript: entered ICRS coordinates are precessed to the mean equator/equinox
of date (IAU 2006; nutation omitted) before altitudes are computed, so curves
agree with the desktop app to ~0.01 deg (the difference is the omitted
nutation). The **Simbad** button in the Targets panel looks a name up in CDS
Simbad (mirrors tried in order), fills in the coordinates, and adds the target;
that lookup needs internet access.
Target names are links to their CDS Simbad name-search pages (new tab);
double-click a name to rename it in place (Enter or blur saves, Esc cancels).

The Targets panel separates science targets from reference / calibrator
stars: each target row has a **ref** button that moves it to the
References & calibrators section (and each reference row a **target**
button back), a reference that calibrates a target shows a "for" chip
with the target's name, reference curves are dashed, their sky-view
markers are hollow squares, and their names carry a (ref) suffix in the
dropdowns, the chart legend, and the Target details. Each target row's
**Cal** button opens a picker under the row: one Simbad coordinate
search (20 arcmin radius, needs internet), ranked by separation, V
magnitude match, and spectral type, filtered by a 2-20 arcmin radius
slider; **Add** appends the star as a reference for that target (its V
magnitude and spectral type where Simbad gives them). The add-row form's
role choice makes a new row a Target (default) or a Reference.

## Update

Re-run the install after pulling changes:

```bash
pip install .
```

## Workspace

The workspace (observatory, targets, time range) auto-saves to
`~/.config/airmass-gui/workspace.json` on every change (targets added/removed/edited,
observatory or time range changed) and on exit. `File -> Open...` / `File -> Save As...`
work with any JSON workspace file.

## Targets

- RA: `HH:MM:SS.ss`, `HHhMMmSSs`, `HH MM SS` (space-separated), decimal hours,
  or decimal degrees (values > 24).
- Dec: `DD:MM:SS.ss`, `DDdMMmSSs`, `DD MM SS` (space-separated), or decimal
  degrees. A leading `-` signs the whole entry (Simbad prints decs between
  0 and -1 deg as `-00 MM SS`).
- Name lookup: type a name (e.g. `Vega`) and press **Lookup (Simbad)** — coordinates
  are fetched from CDS Simbad, filled in, and the target is added. Requires internet
  access to `simbad.u-strasbg.fr` (or `simbad.cds.unistra.fr`).
- Role: the Role combobox makes an entry a Target (default) or a Reference /
  calibrator star; references show a `[ref]` marker in the object list. On the
  interactive site, each target row's **Cal** button picks nearby calibrators
  from CDS Simbad (needs internet).

## Notes

- Chart axes: the vertical axis is altitude — 0° (horizon) at the bottom, 90°
  (zenith) at the top — and the right axis is labeled in degrees. The left axis
  shows airmass X at each value's true (nonlinear) altitude, so it reads inverted:
  X = 1 at the top, growing toward the horizon (ticks at 1, 1.5, 2, 4, 8, 20).
  Tick sets: `ALT_TICKS` / `AIRMASS_TICKS` in `src/airmass_gui/chart.py`.
- Airmass formula: Kasten & Young (1989), normalized so X(90°) = 1; curves are
  hidden below the horizon, and a dotted line marks X = 2.
- Coordinates and solar altitude via astropy; the x-axis is the observatory's
  local time (zoneinfo); twilight shading marks day / civil / nautical / astro / night.
- Dark theme: the window, controls, and chart all render in a dark color scheme
  (colors in `THEME` in `src/airmass_gui/app.py` and in `src/airmass_gui/chart.py`);
  the navigation toolbar icons lighten automatically on the dark background
  (matplotlib >= 3.9).
- LBT default: 32 deg 42' 05" N, 109 deg 53' 21" W, 3221 m, America/Phoenix.
- Tests: `pip install -e ".[dev]"` (adds pytest and dukpy; dukpy evaluates
  the page's embedded JavaScript in a JS engine), then
  `python -m unittest discover -s tests -v`.

## License

MIT — see [LICENSE](LICENSE).
