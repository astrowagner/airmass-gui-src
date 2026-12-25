"""Tests for the interactive single-file HTML site (airmass_gui.site).

The static checks always run. The numeric cross-checks evaluate the page's
embedded JS astronomy core in a real JS engine (dukpy / Duktape) and compare
against astropy, with tolerances chosen from the documented differences
(e.g. Meeus low-precision Sun vs. astropy: ~0.4 deg in RA).
"""
import calendar
import json
import math
import random
import re
import urllib.parse
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote
from pathlib import Path

import numpy as np

import html as html_mod
from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, SkyCoord, TETE, get_body, get_sun
from astropy.io import fits
from astropy.time import Time

from airmass_gui import __version__, astro, chart, lookup
from airmass_gui.observatories import PRESETS, RENAME_MAP, to_dict
from airmass_gui.site import THEMES, _blend_hex, build_site
from airmass_gui.workspace import load, new_workspace, save
from test_finding_details_live import VEGA_FIXTURE

try:
    import dukpy
except ImportError:  # pragma: no cover
    dukpy = None

try:
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None

LBT = PRESETS["Mount Graham (LBT)"]
VEGA = SkyCoord("18h36m56.30142s", "+38d47m01.4506s", frame="icrs")

ROOT = Path(__file__).resolve().parent.parent

CORE_BEGIN = "/*JS-CORE-BEGIN*/"
CORE_END = "/*JS-CORE-END*/"

CORE_FUNCTIONS = [
    "wrap360", "d2r", "r2d", "jdFromUtcMs", "gmstMeeus", "lstDeg", "lstTimeTicks", "altitude",
    "horizonCoords", "parallacticAngle", "parallacticAngleRate", "precessIcrsToTete", "kastyAir", "airmass", "horizonX", "altFromAirmass",
    "sunRaDec", "sunAltitude", "classifySunAlt", "sunShading", "parseRa",
    "parseDec", "simbadParseRecord", "parallaxDistance", "formatDistance", "pmText",
    "encodeShareFragment", "decodeShareFragment", "htmlEscape",
    "trueRuns", "transitTimes", "twilightEvents", "sunEvents",
    "moonRaDec", "moonTopocentric", "moonRiseSet", "moonPhase", "angularSep", "targetInfoText",
    "objCoords", "fieldRotationDeg",
    "gnomonicProject", "gnomonicUnproject", "formatRaDecHms",
    "simbadCooParse", "findingOffsetText", "findingMagList",
    "findingBasicTable", "findingDetailTable",
    "findingStarSize", "findingQueryRadius",
    "findingRadiusText", "findingRadiusFromZoom",
    "findingScaleArcmin", "hips2fitsImageUrl",
    "sunEclLonDeg", "moonElongationDeg", "moonPhaseInfo",
    "weatherSymbolKind", "wmoText", "wmoIcon",
    "blendHex",
]

RA_OK = ["18:36:56.30142", "18.616h", "279.2346", "0", "23:59:59.9", "7.5",
         "18 36 56.3", "5 55 40.8"]
RA_BAD = ["", "abc", "1:70:0", "2:0:70", "1 2 3 4", "12.5.7"]
DEC_OK = ["+38:47:01.4506", "-38:47:01", "45\u00b0 30\u2032 15\u2033", "-89.99", "0",
          "12d 30m 45s", "-00 17 57", "+38 47 01.28"]
DEC_BAD = ["", "abc", "91", "-95", "30:70", "1 2 3 4"]


def _extract_core(page: str) -> str:
    """Return the JS text between the JS-CORE markers."""
    begin = page.index(CORE_BEGIN) + len(CORE_BEGIN)
    return page[begin : page.index(CORE_END)]


def _extract_fn(page: str, name: str) -> str:
    """Return the text of the top-level function named ``name``.

    Braces inside string literals would break the count, so this is only
    for functions with no braces in their strings.
    """
    start = page.index("function " + name)
    depth = 0
    for i in range(page.index("{", start), len(page)):
        if page[i] == "{":
            depth += 1
        elif page[i] == "}":
            depth -= 1
            if depth == 0:
                return page[start : i + 1]
    raise LookupError(name)


def _strip_js_comments(code: str) -> str:
    """Remove // line comments; the core has no block comments or // in literals."""
    return re.sub(r"//[^\n]*", "", code)


def _embedded_json(page: str, name: str):
    """Extract the single-line JSON literal assigned to `var <name> =`."""
    marker = f"var {name} ="
    idx = page.index(marker) + len(marker)
    while page[idx] in " \t\r\n":
        idx += 1
    start = idx
    assert page[start] in "{[", f"{name} is not a JSON literal"
    depth = 0
    in_str = False
    escaped = False
    for i in range(start, len(page)):
        ch = page[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if depth == 0:
                return json.loads(page[start : i + 1])
    raise AssertionError(f"unbalanced JSON literal for {name}")


def _enu_parallactic_deg(hour_angle_rad: float, lat: float, dec: float) -> float:
    """Parallactic angle in degrees from the object's east-north-up frame.

    The angle at the object between the vertical circle and the hour
    circle, from east-north-up unit vectors: the object direction u, the
    zenith z, and the celestial pole pole = (0, cos lat, sin lat).
    q = atan2(u . (t_vert x t_hour), t_vert . t_hour), where t_vert and
    t_hour are the unit tangents of the vertical and hour circles at the
    object.

    Parameters
    ----------
    hour_angle_rad : float
        Hour angle H of the object, in radians.
    lat : float
        Observer latitude, in degrees.
    dec : float
        Object declination, in degrees.

    Returns
    -------
    float
        Parallactic angle q, in degrees.
    """
    H = hour_angle_rad
    phi = math.radians(lat)
    dec_r = math.radians(dec)
    cd, sd = math.cos(dec_r), math.sin(dec_r)
    sp, cp = math.sin(phi), math.cos(phi)
    ch, sh = math.cos(H), math.sin(H)
    u = np.array([-cd * sh, sd * cp - cd * sp * ch, sd * sp + cd * cp * ch])
    u /= np.linalg.norm(u)
    z = np.array([0.0, 0.0, 1.0])
    pole = np.array([0.0, cp, sp])
    t_vert = z - np.dot(z, u) * u
    t_vert /= np.linalg.norm(t_vert)
    t_hour = pole - np.dot(pole, u) * u
    t_hour /= np.linalg.norm(t_hour)
    return math.degrees(
        math.atan2(np.dot(u, np.cross(t_vert, t_hour)), np.dot(t_vert, t_hour))
    )


class SitePageTests(unittest.TestCase):
    """Static checks on the generated page (no JS engine needed)."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.data = new_workspace()
        cls.path = build_site(cls.data, Path(cls.dir.name) / "index.html")
        cls.page = cls.path.read_text(encoding="utf-8")
        cls.core = _extract_core(cls.page)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_writes_single_file(self):
        """build_site emits exactly one index.html, > 10 kB."""
        self.assertTrue(self.path.is_file())
        self.assertGreater(self.path.stat().st_size, 10_000)
        self.assertEqual([p.name for p in Path(self.dir.name).iterdir()], ["index.html"])

    def test_canvas_and_dark_theme(self):
        """The chart canvas and dark-theme CSS variables are present."""
        self.assertIn('<canvas id="chart">', self.page)
        self.assertIn(f"--bg: {chart.FIG_BG}", self.page)
        for color in (chart.AXES_BG, chart.FG, chart.FG_DIM, chart.BORDER, chart.ERROR_FG):
            self.assertIn(color, self.page)

    def test_layout_uses_full_width(self):
        """Content spans 95% of the window width; nothing caps it, so the
        chart column grows with the window."""
        self.assertIn(".wrap { width: 95%; margin: 0 auto;", self.page)
        self.assertNotIn("max-width: 1400px", self.page)

    def test_print_keeps_chart_whole(self):
        """The print rules flatten the layout grid and the chart column to
        plain block boxes, so the break-inside: avoid on .chart-box is
        honored and a chart that does not fit in the remaining space
        moves whole to the top of the next page."""
        m = re.search(r"@media print \{(.*?)\n}", self.page, re.S)
        self.assertIsNotNone(m, "no @media print block")
        block = m.group(1)
        self.assertIn(".layout { display: block; }", block)
        self.assertIn(".chart-col { display: block; }", block)
        self.assertRegex(block,
                         r"\.chart-box[^{]*\{[^}]*break-inside: avoid")

    def test_print_keeps_sed_sections_whole(self):
        """Each per-target SED section (the All targets choices: a
        name, a status line, its canvas and its table) avoids being
        split across pages in PDF export: break-inside: avoid on
        .sed-target-section in the print rules."""
        m = re.search(r"@media print \{(.*?)\n}", self.page, re.S)
        self.assertIsNotNone(m, "no @media print block")
        block = m.group(1)
        self.assertRegex(block,
                         r"\.sed-target-section[^{]*\{[^}]*break-inside: avoid")

    def test_no_horizons_feature_in_page(self):
        """The page carries no Horizons fetch feature: no button, no API
        URL, no parser name, in any letter case."""
        lowered = self.page.lower()
        self.assertNotIn("horizons", lowered)
        self.assertNotIn("jpl.nasa.gov", lowered)

    def test_tooltip_and_view_navigation(self):
        """Tooltip, crosshair, resize handle, and dblclick wiring are present."""
        self.assertIn('<div id="tooltip">', self.page)
        self.assertIn('<div id="xhair">', self.page)
        self.assertIn("position: relative", self.page)
        self.assertIn('"ew-resize"', self.page)
        self.assertIn("dblclick", self.page)
        self.assertIn("passive: false", self.page)

    def test_workspace_controls(self):
        """Workspace select, file import, and PNG/PDF/share buttons are present."""
        for token in ('id="ws-select"', 'id="import-file"', 'id="png-btn"',
                      'id="pdf-btn"', 'id="copylink-btn"',
                      'accept=".json,application/json"',
                      "@media print", "window.print()"):
            self.assertIn(token, self.page)
        self.assertIn("function htmlEscape(", self.core)

    def test_windows_ui(self):
        """Windows checkbox, threshold input, and summary div are present."""
        self.assertIn('<input id="windows-chk"', self.page)
        self.assertIn('<input id="threshold"', self.page)
        self.assertIn('<div id="summary">', self.page)
        self.assertIn("function renderSummary()", self.page)
        self.assertIn("sum-total", self.page)
        self.assertIn("any target", self.page)
        self.assertIn('<button id="csv-btn"', self.page)
        self.assertIn("function summaryData(", self.page)
        self.assertIn("function windowsCsv(", self.page)

    def test_moon_ui(self):
        """Moon checkbox and the three moon core functions are present."""
        self.assertIn('<input id="moon-chk"', self.page)
        self.assertIn("function moonRaDec(", self.core)
        self.assertIn("function moonPhase(", self.core)
        self.assertIn("function angularSep(", self.core)

    def test_twilight_lines_and_gestures_ui(self):
        """Civil/nautical checkboxes, touch, and key handlers are present."""
        self.assertIn('<input id="civil-chk"', self.page)
        self.assertIn('<input id="nautical-chk"', self.page)
        self.assertIn('"touchstart"', self.page)
        self.assertIn('"keydown"', self.page)

    def test_dawn_dusk_ticks(self):
        """Dawn/dusk ticks checkbox and the sunEvents core function are present."""
        self.assertIn('<input id="dusk-chk"', self.page)
        self.assertIn('id="dusk-chk" type="checkbox" checked title="', self.page)
        self.assertIn("state.options.dusk", self.page)
        self.assertIn("function sunEvents(", self.core)

    def test_hover_text_checkbox(self):
        """Hover text checkbox and its handler are present, checked by default."""
        self.assertIn(
            '<input id="hover-chk" type="checkbox" checked', self.page)
        self.assertIn("state.options.hoverText = this.checked",
                      self.page)

    def test_footer_credit_and_details(self):
        """Footer info lives in an 'Extra details' dropdown; the credit names author, site, source, and license."""
        self.assertIn('<details id="extra-details">\n<summary>Extra details</summary>\n<ul>', self.page)
        self.assertIn("</ul>\n</details>", self.page)
        self.assertIn('class="credit"', self.page)
        self.assertIn("K. Wagner (UArizona)", self.page)
        self.assertIn('<a href="http://kevinwagner.space">kevinwagner.space</a>', self.page)
        self.assertIn('href="https://github.com/astrowagner/airmass-gui-src"', self.page)
        self.assertIn("MIT", self.page)

    def test_footer_carries_version(self):
        """The footer credit carries the package's version.

        The version is airmass_gui.__version__, embedded at build
        time, so a rebuilt page always names the version it was
        built from.
        """
        self.assertIn("Airmass chart v%s by K. Wagner (UArizona)"
                      % __version__, self.page)

    def test_panel_links_use_theme_accent(self):
        """Links in the page's panels use the theme accent color.

        Without a global anchor rule, the Simbad name links in the
        observing-windows and calendar panels, the star chart's
        caption link, and the weather-report links fall back to the
        browser default (dark blue), which is dim on the dark theme.
        The page sets a global anchor color (var(--accent)), so every
        link takes the theme's accent; the footer's own rule keeps
        its no-underline style.
        """
        self.assertRegex(
            self.page,
            r"(?<=[{};])\s*a\s*\{\s*color:\s*var\(--accent\)\s*;\s*\}")

    def test_chart_navigation_controls(self):
        """The chart has a horizontal scrollbar, zoom buttons, a bottom-edge
        / bottom-right-corner resize, and an HTML legend row under the canvas."""
        self.assertIn('<div class="hscroll" id="hscroll"', self.page)
        self.assertIn('id="hscroll-thumb"', self.page)
        self.assertIn('<div id="legend"', self.page)
        self.assertIn("function renderLegend(", self.page)
        for btn in ("zoom-in", "zoom-out", "zoom-reset"):
            self.assertIn('id="%s"' % btn, self.page)
        self.assertIn("function updateHScroll(", self.page)
        self.assertIn("function zoomBy(", self.page)
        self.assertIn("function drawNow(", self.page)
        self.assertIn('chartBox.addEventListener("mousedown"', self.page)
        self.assertIn("function chartResizeMode(", self.page)
        self.assertIn('"nwse-resize"', self.page)
        self.assertIn('"ns-resize"', self.page)

    def test_panel_resize_handles(self):
        """Every rounded panel and the chart box expose the manual resize
        edges (right, bottom, corner) with matching cursors."""
        for pid in ("panel-observatory", "panel-time", "panel-display",
                    "panel-targets", "panel-workspace",
                    "summary-panel", "calendar-panel"):
            self.assertIn('id="%s"' % pid, self.page)
        self.assertIn("function makePanelResizable(", self.page)
        self.assertIn("function applyPanelResize(", self.page)
        self.assertIn("function applyChartResize(", self.page)
        self.assertIn("function panelResizeMode(", self.page)
        self.assertIn("overflow: auto", self.page)

    def test_sidebar_column_resize(self):
        """The left column resizes from its right-edge strip; the width
        persists in localStorage and re-clamps on window resize."""
        self.assertIn('<div class="layout" id="layout">', self.page)
        self.assertIn('<aside id="sidebar">', self.page)
        self.assertIn('id="sidebar-strip"', self.page)
        self.assertIn("function applySidebarW(", self.page)
        self.assertIn("function sidebarWide(", self.page)
        self.assertIn('kind: "sidebar"', self.page)
        self.assertIn('"airmass-gui:sidebar-w"', self.page)
        self.assertIn("SIDEBAR_MIN_W", self.page)

    def test_extra_target_info(self):
        """The Extra info checkbox toggles the Simbad info column on the
        target rows and lives in the shared state."""
        self.assertIn('id="extra-chk"', self.page)
        self.assertIn("extraInfo: false", self.page)
        self.assertIn('$("extra-chk").addEventListener("change"', self.page)
        self.assertIn("#targets.extra .target-row", self.page)
        self.assertIn("#targets:not(.extra) .target-row .info", self.page)

    def test_target_simbad_refresh(self):
        """Each target row can refresh its stored Simbad record."""
        self.assertIn('class="sb" title="Refresh this target', self.page)
        self.assertIn("Refreshing \\u201c", self.page)
        self.assertIn('16px 30px 1fr 1fr 1fr 44px auto auto auto auto auto 22px', self.page)
        self.assertIn('16px 30px 1fr 1fr 1fr 44px auto auto 1fr auto auto auto 22px', self.page)

    def test_reference_and_calibrator_ui(self):
        """The Targets panel carries the role toggle, the kind choice, and the calibrator picker."""
        self.assertIn('id="new-kind"', self.page)
        self.assertIn('value="reference"', self.page)
        self.assertIn('class="calbtn"', self.page)
        self.assertIn("toggleCalPick", self.page)
        self.assertIn("insertCalPick", self.page)
        self.assertIn("calPickScore", self.page)
        self.assertIn("calQueryCache", self.page)
        self.assertIn("References & calibrators", self.page)
        self.assertIn("delete o.kind", self.page)
        self.assertIn("delete o.calOf", self.page)

    def test_today_button(self):
        """The Start field is plain 24-hour text and Today centers the range on tonight."""
        self.assertIn('<input id="start" type="text"', self.page)
        self.assertIn('placeholder="YYYY-MM-DD HH:MM"', self.page)
        self.assertIn('<button id="today-btn"', self.page)
        self.assertIn('$("today-btn").addEventListener("click"', self.page)

    def test_shareable_url(self):
        """Share button and the encode/decode core functions are present."""
        self.assertIn('<button id="copylink-btn"', self.page)
        self.assertIn("function encodeShareFragment(", self.core)
        self.assertIn("function decodeShareFragment(", self.core)
        self.assertIn("history.replaceState", self.page)

    def test_title_uses_observatory_name(self):
        """The page title carries the observatory name."""
        name = html_mod.escape(self.data["observatory"]["name"])
        self.assertIn(f"<title>Airmass chart &mdash; {name}</title>", self.page)

    def test_no_external_asset_references(self):
        """No external scripts, styles, fonts, or images are referenced."""
        # The page must be self-contained: no external assets may be loaded.
        # (The Simbad mirror URLs are a runtime opt-in API call; the mirrors
        # send Access-Control-Allow-Origin: *, so nothing is embedded. The
        # finding chart's sky image is likewise a runtime opt-in: the CDS
        # HiPS2FITS cutout is requested only when the Finding chart
        # checkbox is on, and the page ships without an img src.)
        for token in ("<script src", "<link ", "@import", "url(",
                      "<iframe", "<object", "<embed"):
            self.assertNotIn(token, self.page)
        self.assertNotIn("<img src", self.page)

    def test_no_unreplaced_tokens(self):
        """No unfilled __TOKEN__ placeholders remain."""
        self.assertIsNone(re.search(r"__[A-Z_]+__", self.page))

    def test_embedded_data_round_trips(self):
        """INITIAL, OBSERVATORIES, and PALETTE round-trip as embedded JSON."""
        self.assertEqual(_embedded_json(self.page, "INITIAL"), self.data)
        self.assertEqual(
            _embedded_json(self.page, "OBSERVATORIES"),
            [to_dict(p) for p in PRESETS.values()],
        )
        self.assertEqual(_embedded_json(self.page, "PALETTE"), chart.PALETTE)

    def test_embedded_preset_renames(self):
        """PRESET_RENAMES embeds the old -> new preset rename map."""
        self.assertEqual(_embedded_json(self.page, "PRESET_RENAMES"), RENAME_MAP)

    def test_load_state_migrates_renames(self):
        """loadState runs the preset rename migration before normalizing."""
        self.assertIn("migratePresetRename(s);", self.page)

    def test_embedded_shade_colors(self):
        """SHADE maps each level to a [hex, alpha] blending recipe."""
        shade = _embedded_json(self.page, "SHADE")
        self.assertEqual(set(shade), set(chart.SHADE))
        for kind, (color, alpha) in chart.SHADE.items():
            self.assertEqual(shade[kind], [color, alpha])
            self.assertRegex(color, r"^#[0-9a-f]{6}$")

    def test_embedded_themes(self):
        """THEMES embeds every color theme (hex colors, shade scale)."""
        themes = _embedded_json(self.page, "THEMES")
        self.assertEqual(themes, THEMES)
        color_keys = ("bg", "bg_alt", "fg", "fg_dim", "accent", "border",
                      "error", "button", "button_hover", "axes_bg",
                      "highlight")
        for name, entry in themes.items():
            for key in color_keys:
                self.assertRegex(entry[key], r"^#[0-9a-f]{6}$", (name, key))
            self.assertIsInstance(entry["shade"], float)

    def test_theme_selector(self):
        """The header offers all twenty-four themes with a change handler."""
        self.assertIn('<select id="theme-sel">', self.page)
        for value, label in (
                ("dark", "Dark"), ("light", "Light"),
                ("sepia", "Sepia"), ("solarized", "Solarized"),
                ("nord", "Nord"), ("contrast", "High contrast"),
                ("grayscale", "Grayscale"),
                ("grayscale_full", "Grayscale (full)"),
                ("red", "Red (night)"), ("green", "Green (night)"),
                ("blue", "Blue (night)"), ("purple", "Purple (night)"),
                ("pink", "Pink (night)"), ("yellow", "Yellow (night)"),
                ("orange", "Orange (night)"),
                ("viridis", "Viridis"),
                ("viridis_2", "Viridis 2"),
                ("inferno", "Inferno"),
                ("inferno_2", "Inferno 2"),
                ("plasma", "Plasma"),
                ("cotton_candy", "Cotton Candy"),
                ("cotton_candy_dark", "Cotton Candy (Dark)"),
                ("rbg", "RBG"),
                ("red_white_blue", "Red/White/Blue")):
            self.assertIn(
                '<option value="%s">%s</option>' % (value, label), self.page)
        self.assertIn('$("theme-sel").addEventListener("change"', self.page)
        self.assertIn('html[data-theme="red"] body { filter:', self.page)
        self.assertIn('localStorage.getItem("airmass-gui-theme")', self.page)
        self.assertIn('localStorage.setItem("airmass-gui-theme"', self.page)

    def test_single_color_themes_share_the_red_palette(self):
        """The single-color night themes share red's palette, each with its own body filter (grayscale_full desaturates instead of shifting hue)."""
        angles = {"red": -38, "green": 116, "blue": 178, "purple": -127,
                  "pink": -44, "yellow": 16, "orange": -12}
        for name, angle in angles.items():
            self.assertEqual(THEMES[name], THEMES["red"], name)
            self.assertIn(
                'html[data-theme="%s"] body { filter: grayscale(1) sepia(1)'
                ' hue-rotate(%ddeg)' % (name, angle), self.page)
        self.assertEqual(THEMES["grayscale_full"], THEMES["red"])
        self.assertIn(
            'html[data-theme="grayscale_full"] body { filter: grayscale(1);',
            self.page)

    def test_colormap_themes_carry_full_palettes(self):
        """The colormap themes (and their second variants) are full palettes without a body-wide filter."""
        for name in ("viridis", "viridis_2", "inferno", "inferno_2",
                     "plasma"):
            self.assertNotEqual(THEMES[name], THEMES["red"])
            self.assertNotIn('html[data-theme="%s"] body' % name, self.page)
        self.assertNotEqual(THEMES["viridis"], THEMES["inferno"])
        self.assertNotEqual(THEMES["viridis_2"], THEMES["viridis"])
        self.assertNotEqual(THEMES["inferno_2"], THEMES["inferno"])
        self.assertNotEqual(THEMES["viridis_2"], THEMES["inferno_2"])
        self.assertNotEqual(THEMES["plasma"], THEMES["viridis"])
        self.assertNotEqual(THEMES["plasma"], THEMES["inferno"])
        # The second variants anchor the theme on the other end of
        # the same colormap: viridis_2 reads green, inferno_2 purple.
        for name, top in (("viridis_2", 1), ("inferno_2", 2)):
            for key in ("bg", "fg"):
                c = [int(THEMES[name][key][i:i + 2], 16)
                     for i in (1, 3, 5)]
                self.assertEqual(max(c), c[top], (name, key))
        self.assertNotEqual(THEMES["viridis_2"]["accent"],
                            THEMES["viridis"]["accent"])
        self.assertNotEqual(THEMES["inferno_2"]["accent"],
                            THEMES["inferno"]["accent"])

    def test_extra_full_palette_themes(self):
        """The Cotton Candy, Cotton Candy (Dark), RBG, and Red/White/Blue themes are full palettes without a body-wide filter, each distinct."""
        names = ("cotton_candy", "cotton_candy_dark", "rbg",
                 "red_white_blue")
        for name in names:
            self.assertNotEqual(THEMES[name], THEMES["red"], name)
            self.assertNotIn('html[data-theme="%s"] body' % name, self.page)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                self.assertNotEqual(THEMES[a], THEMES[b], (a, b))

    def test_grayscale_theme_is_achromatic(self):
        """The Grayscale theme is a monochrome dark palette, from near-black to white."""
        entry = THEMES["grayscale"]
        for key in ("bg", "bg_alt", "fg", "fg_dim", "accent", "border",
                    "error", "button", "button_hover", "axes_bg",
                    "rain", "storm", "highlight"):
            value = entry[key]
            self.assertEqual(value[1:3], value[3:5], (key, value))
            self.assertEqual(value[3:5], value[5:7], (key, value))
        gray = lambda key: int(entry[key][1:3], 16)
        self.assertLess(gray("bg"), gray("axes_bg"))
        self.assertLess(gray("axes_bg"), gray("bg_alt"))
        self.assertLess(gray("fg_dim"), gray("fg"))
        self.assertLess(gray("fg"), gray("accent"))
        self.assertLess(gray("accent"), gray("error"))
        self.assertLess(gray("error"), gray("highlight"))
        self.assertEqual(entry["highlight"], "#ffffff")

    def test_js_core_markers(self):
        """The JS-CORE BEGIN/END markers are present."""
        self.assertIn(CORE_BEGIN, self.page)
        self.assertIn(CORE_END, self.page)

    def test_js_core_is_pure(self):
        """The core references no DOM, storage, Intl, or window."""
        core = _strip_js_comments(self.core)
        for token in ("document", "localStorage", "new Intl", "window"):
            self.assertNotIn(token, core)

    def test_js_core_functions_present(self):
        """Every function in CORE_FUNCTIONS is defined in the core."""
        for name in CORE_FUNCTIONS:
            self.assertRegex(self.core, rf"function {name}\(")

    def test_curve_control_present(self):
        """The Display panel offers the four curve modes and a handler."""
        self.assertIn('<select id="curve-sel">', self.page)
        for mode, label in (("airmass", "Airmass"),
                            ("altitude", "Altitude"),
                            ("azimuth", "Azimuth"),
                            ("pa", "Parallactic angle")):
            self.assertIn('<option value="%s">%s</option>' % (mode, label), self.page)
        self.assertIn('$("curve-sel").addEventListener("change"', self.page)
        self.assertIn('state.options.curve = this.value', self.page)

    def test_sed_panel_ui(self):
        """The Display panel offers a target SED: checkbox, target
        dropdown, units dropdown, the Lines, Model fit and Info
        checkboxes and the CSV button - all on one line of the
        panel's control row, which wraps to a second line only when
        the panel is narrowed - plus the status line, plot canvas and
        table wrap, in a resizable panel, with its defaults in
        normalizeState."""
        self.assertIn('<input id="sed-chk" type="checkbox"', self.page)
        self.assertIn(
            '<div class="panel" id="sed-panel" style="display:none">',
            self.page)
        self.assertIn('<select id="sed-target">', self.page)
        self.assertIn('id="sed-status"', self.page)
        self.assertIn('id="sed-csv-btn"', self.page)
        self.assertIn('<canvas id="sed-chart"></canvas>', self.page)
        self.assertIn('id="sed-table-wrap"', self.page)
        self.assertIn('id="sed-units-note"', self.page)
        self.assertIn('"sed-panel"', self.page)
        self.assertIn("sed: false", self.page)
        self.assertIn('sedTarget: "0"', self.page)
        self.assertIn("function updateSedPanel(", self.page)
        self.assertIn("function sedCsv(", self.page)
        self.assertIn("function drawSedCanvas(", self.page)
        self.assertIn("var SED_BAND_WAVELENGTHS", self.page)
        # The control row is a dedicated class: content-sized fields
        # (flex: 1 1 auto) so the five controls and the CSV button sit
        # on one line at the panel's normal width, wrapping to a
        # second line only when the panel is narrowed.
        self.assertRegex(
            self.page,
            r'<div class="sed-row">\s*'
            r'<label class="field"><span>Target</span>'
            r'<select id="sed-target">')
        self.assertRegex(
            self.page,
            r"\.sed-row label\.field\s*{\s*flex: 1 1 auto;\s*margin: 0;\s*}")
        self.assertRegex(
            self.page,
            r"\.sed-row\s*{[^}]*flex-wrap: wrap;[^}]*}")

    def test_finding_chart_ui(self):
        """The Display panel offers a finding chart: checkbox, target,
        zoom slider, a star-chart canvas (its caption linking the
        selected target to CDS Simbad) with the hover's
        nearest-object line and basic-field table below it, the inline
        CDS DSS2 color sky image and the hover's record-expansion
        table below it, the Simbad coo
        lookup, and a resizable panel."""
        self.assertIn(
            '<input id="finding-chk" type="checkbox">', self.page)
        self.assertIn('<div class="panel" id="finding-panel"', self.page)
        self.assertIn('<select id="finding-target">', self.page)
        self.assertIn(
            '<input type="range" id="finding-zoom" min="0" max="1000"',
            self.page)
        self.assertIn('id="finding-zoom-label"', self.page)
        self.assertIn('<canvas id="finding-chart"></canvas>', self.page)
        self.assertIn('<img id="finding-img" class="finding-img" alt="DSS2 color sky image">',
                      self.page)
        self.assertIn('id="finding-img-status"', self.page)
        self.assertIn(
            '<a id="finding-simlink" target="_blank" rel="noopener">',
            self.page)
        self.assertNotIn('finding-cdslink', self.page)
        self.assertIn('id="finding-panes"', self.page)
        self.assertIn('flex: 1 1 180px', self.page)
        self.assertNotIn('<select id="finding-survey">', self.page)
        self.assertNotIn('<select id="finding-radius">', self.page)
        self.assertIn('function findingRadiusFromZoom(', self.page)
        self.assertIn('function updateFindingZoomLabel(', self.page)
        self.assertIn('function liveFindingZoom(', self.page)
        self.assertIn('$("finding-zoom").addEventListener("input"',
                      self.page)
        self.assertIn('function hips2fitsImageUrl(', self.page)
        self.assertIn('function findingScaleArcmin(', self.page)
        self.assertIn('var FINDING_FOV_MAX_DEG = 0.25', self.page)
        self.assertNotIn('finding-imgwrap', self.page)
        self.assertNotIn('findingGridStep', self.page)
        self.assertNotIn('ctx.arc(cx, cy, R, 0, 2 * Math.PI);',
                      self.page)
        self.assertNotIn('(R + 1) * (R + 1)', self.page)
        self.assertIn('Math.abs(pt.x - cx)', self.page)
        self.assertIn('ctx.textAlign = "right"', self.page)
        self.assertIn('<span id="finding-zoom-label">7.5&prime;</span>',
                      self.page)
        self.assertIn('<div id="finding-scale"', self.page)
        self.assertIn('id="finding-scale-bar"', self.page)
        self.assertIn('id="finding-scale-label"', self.page)
        self.assertIn('hips2fitsImageUrl(c.raDeg, c.dec, radiusArcmin / 30.0)',
                      self.page)
        self.assertIn('img.src = imgUrl', self.page)
        self.assertIn('$("finding-img").addEventListener("error"',
                      self.page)
        self.assertIn('function findingRadiusText(', self.page)
        self.assertIn('function updateFindingChart(', self.page)
        self.assertIn('id="finding-nearest"', self.page)
        self.assertIn('id="finding-details"', self.page)
        self.assertNotIn('id="finding-info"', self.page)
        self.assertNotIn('fi-wrap', self.page)
        self.assertIn(
            'id="finding-nearest" class="finding-nearest"><span class="finding-dim">Hover the'
            ' star chart or the sky image for object info</span></div>',
            self.page)
        self.assertIn('function updateFindingInfo(', self.page)
        self.assertIn('function clearFindingInfo(', self.page)
        self.assertIn('$("finding-chart").addEventListener("mousemove"',
                      self.page)
        self.assertIn('$("finding-img").addEventListener("mousemove"',
                      self.page)
        self.assertIn('$("finding-img").addEventListener("mouseleave"',
                      self.page)
        self.assertIn('function updateFindingInfoAt(', self.page)
        self.assertIn('findingQueryRadius(radiusArcmin, size)', self.page)
        self.assertIn('simbadCooLookup(c.raDeg, c.dec, queryRadius)',
                      self.page)
        self.assertIn('"mouseleave"', self.page)
        self.assertIn('justify-content: flex-start', self.page)
        self.assertIn('.finding-pane { position: relative; display: flex;\n'
                      '                flex-direction: column; min-width: 0;'
                      ' flex: 0 0 auto; }', self.page)
        self.assertNotIn('.finding-pane:first-child', self.page)
        self.assertNotIn('.finding-pane:last-child', self.page)
        self.assertIn('<div class="finding-pane" id="finding-chart-pane">',
                      self.page)
        self.assertIn('<div class="finding-pane" id="finding-img-pane">',
                      self.page)
        self.assertIn('.finding-img { display: block; }', self.page)
        self.assertIn('.finding-details { flex: 1 1 auto; min-height: 8.8rem;'
                      ' overflow-y: auto;', self.page)
        self.assertIn('.finding-details td { overflow-wrap: break-word; }',
                      self.page)
        self.assertNotIn('INFO_RESERVE_PX', self.page)
        self.assertIn('.finding-details table { border-collapse: collapse;',
                      self.page)
        self.assertIn('.finding-nearest table { border-collapse: collapse;',
                      self.page)
        # The collapsed line (cursor position, nearest name and offset)
        # sits in the left pane below the star chart; only the detail
        # table sits in the right pane below the sky image.
        chart = self.page.index('id="finding-chart"')
        nearest = self.page.index('id="finding-nearest"')
        img = self.page.index('id="finding-img"')
        details = self.page.index('id="finding-details"')
        self.assertLess(chart, nearest)
        self.assertLess(nearest, img)
        self.assertLess(img, details)
        # Both panes lead with their caption line, so the two
        # squares start on the same row and sit evenly side by side.
        star_caption = self.page.index('>Star chart <a id="finding-simlink"')
        sky_caption = self.page.index('Sky image (DSS2 color, CDS)')
        self.assertLess(star_caption, chart)
        self.assertLess(sky_caption, img)
        self.assertIn('function findingOffsetText(', self.page)
        self.assertIn('function findingMagList(', self.page)
        self.assertIn('function findingBasicTable(', self.page)
        self.assertIn('function findingDetailTable(', self.page)
        # The cutout is fetched at runtime: the page ships without an
        # img src, without a SkyView link, and without the survey option.
        self.assertNotIn('<img src', self.page)
        self.assertNotIn('src="https://alasky', self.page)
        self.assertNotIn('src="https://aladin', self.page)
        self.assertNotIn("skyview", self.page.lower())
        self.assertNotIn("findingSurvey", self.page)
        self.assertNotIn('function hpxHash(', self.page)
        self.assertNotIn('function updateFindingImage(', self.page)
        self.assertNotIn('function drawCutoutOverlay(', self.page)
        self.assertIn('function simbadCooLookup(', self.page)
        self.assertIn('function drawFindingChart(', self.page)
        self.assertIn('function findingQueryUrl(', self.page)
        self.assertIn('"finding-panel"', self.page)
        self.assertIn("finding: false", self.page)
        self.assertIn("Finding chart", self.page)
        self.assertIn(
            '<div id="target-details" style="display:none"></div>',
            self.page)
        self.assertIn("#target-details { margin-top: 0.6rem", self.page)
        self.assertNotIn('id="target-tip"', self.page)
        self.assertNotIn("function showTargetTip(", self.page)
        self.assertIn("function renderTargetDetails(", self.page)
        self.assertIn("var findingDetailsCache", self.page)
        self.assertIn("function maybeFetchFindingDetail(", self.page)
        self.assertIn("function targetDetailTable(", self.page)
        self.assertIn("function parallaxDistance(", self.page)

    def test_script_injection_is_neutralized(self):
        """A hostile object name cannot open a second script tag."""
        data = new_workspace()
        data["objects"][0]["name"] = "</script><img src=x onerror=alert(1)>"
        with tempfile.TemporaryDirectory() as scratch:
            page = build_site(data, Path(scratch) / "evil.html").read_text(encoding="utf-8")
        self.assertEqual(page.count("</script>"), 1)
        self.assertEqual(
            _embedded_json(page, "INITIAL")["objects"][0]["name"],
            data["objects"][0]["name"],
        )

    def test_embedded_initial_uses_preset_table(self):
        """The embedded workspace's preset row carries the table's numbers.

        The deployed page embeds whatever workspace.load returns, so a
        saved file with a preset name and stale site numbers must embed
        the reference table's row, not the file's numbers.
        """
        ws = new_workspace()
        ws["observatory"] = {
            "name": "Mount Graham (LBT)",
            "lat": 32.44278,
            "lon": -111.155,
            "elevation_m": 2400.0,
            "timezone": "America/Phoenix",
            "preset": "Mount Graham (LBT)",
        }
        ws["objects"] = []
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "workspace.json"
            save(path, ws)
            data = load(path)
            page = build_site(data, Path(scratch) / "index.html").read_text(
                encoding="utf-8")
        obs = _embedded_json(page, "INITIAL")["observatory"]
        self.assertAlmostEqual(obs["lat"], 32.70131, places=5)
        self.assertAlmostEqual(obs["lon"], -109.88906, places=5)
        self.assertAlmostEqual(obs["elevation_m"], 3221.0, places=4)


class DefaultWorkspaceBuildTests(unittest.TestCase):
    """The deployed page is a build of the repository's default workspace.

    ``--site`` without ``--workspace`` embeds the saved workspace of
    whoever runs it, so the page must be reproducible from the
    repository alone: ``site/default_workspace.json`` is the workspace
    the deployed page embeds, and the deployed page is that file's
    build apart from the build date.
    """

    def test_default_workspace_is_a_workspace(self):
        """site/default_workspace.json loads as a workspace document."""
        data = load(ROOT / "site" / "default_workspace.json")
        self.assertIn("observatory", data)
        self.assertIsInstance(data["objects"], list)
        self.assertIn("time_range", data)

    def test_site_index_matches_default_workspace_build(self):
        """site/index.html equals the build from site/default_workspace.json apart from the build date."""
        data = json.loads(
            (ROOT / "site" / "default_workspace.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as tmp:
            built = build_site(data, Path(tmp) / "page.html").read_text(
                encoding="utf-8")
        deployed = (ROOT / "site" / "index.html").read_text(encoding="utf-8")
        strip = lambda t: re.sub(r"generated by airmass-gui on \S+;",
                                 "generated by airmass-gui on X;", t)
        self.assertEqual(strip(built), strip(deployed))


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class PresetAuthorityPageTests(unittest.TestCase):
    """normalizeState on the page: a preset name is authoritative.

    Every load path (loadState, loadWorkspaceDoc, Reset) passes through
    normalizeState, so it must rename a stale preset and overwrite the
    saved numbers with the embedded table's row. A state without a
    preset keeps its saved numbers.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Denver": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        om_body = json.loads(json.dumps({
            "latitude": 32.44236, "longitude": -111.16411,
            "timezone": "America/Phoenix", "timezone_abbreviation": "MST",
            "utc_offset_seconds": -25200, "elevation": 645.0,
            "generationtime_ms": 0.1, "hourly_units": {},
            "hourly": {"time": [], "cloud_cover": [],
                       "precipitation_probability": []},
        }))
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__", json.dumps(json.dumps(om_body))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";\n0")
        cls.interp.evaljs(script + ";\n0")

    def _normalize_observatory(self, obs_obj):
        code = ("var s = { observatory: " + json.dumps(obs_obj) +
                ", objects: [], "
                "time_range: { start: '2026-11-25T00:00', days: 1.0 } };"
                "normalizeState(s);JSON.stringify(s.observatory);")
        return json.loads(self.interp.evaljs(code))

    def test_normalize_state_preset_authoritative(self):
        """A saved preset name overwrites the stored site numbers."""
        obs = self._normalize_observatory({
            "name": "Mount Graham (LBT)",
            "lat": 32.44278, "lon": -111.155, "elevation_m": 2400.0,
            "timezone": "America/Phoenix",
            "preset": "Mount Graham (LBT)",
        })
        self.assertAlmostEqual(obs["lat"], 32.70131, places=5)
        self.assertAlmostEqual(obs["lon"], -109.88906, places=5)
        self.assertAlmostEqual(obs["elevation_m"], 3221.0, places=4)
        self.assertEqual(obs["timezone"], "America/Phoenix")

    def test_normalize_state_renamed_preset_authoritative(self):
        """loadWorkspaceDoc renames nothing; normalizeState must do it.

        A state saved under the older name loads with the current
        preset and the table's numbers.
        """
        obs = self._normalize_observatory({
            "name": "LBT (Large Binocular Telescope)",
            "lat": 32.44278, "lon": -111.155, "elevation_m": 2400.0,
            "timezone": "America/Phoenix",
            "preset": "LBT (Large Binocular Telescope)",
        })
        self.assertEqual(obs["preset"], "Mount Graham (LBT)")
        self.assertEqual(obs["name"], "Mount Graham (LBT)")
        self.assertAlmostEqual(obs["lat"], 32.70131, places=5)
        self.assertAlmostEqual(obs["lon"], -109.88906, places=5)
        self.assertAlmostEqual(obs["elevation_m"], 3221.0, places=4)

    def test_normalize_state_no_preset_unchanged(self):
        """An observatory without a preset keeps its saved numbers."""
        obs = self._normalize_observatory({
            "name": "Custom site",
            "lat": 32.44278, "lon": -111.155, "elevation_m": 2400.0,
            "timezone": "America/Phoenix",
        })
        self.assertAlmostEqual(obs["lat"], 32.44278, places=5)
        self.assertAlmostEqual(obs["lon"], -111.155, places=5)
        self.assertAlmostEqual(obs["elevation_m"], 2400.0, places=4)


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class SecurityPageTests(unittest.TestCase):
    """Workspace data reaches the DOM as text, never as markup.

    A workspace can arrive in a #w= link or an imported file, so target
    colors and names are attacker-controllable: normalizeState must
    reduce every color to a palette hex, renderLegend must build its
    swatches with DOM calls instead of string markup, and the summary,
    calendar and target-details panels must escape target names.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Denver": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        om_body = json.loads(json.dumps({
            "latitude": 32.70131, "longitude": -109.88906,
            "timezone": "America/Phoenix", "timezone_abbreviation": "MST",
            "utc_offset_seconds": -25200, "elevation": 3221.0,
            "generationtime_ms": 0.1, "hourly_units": {},
            "hourly": {"time": [], "cloud_cover": [],
                       "precipitation_probability": []},
        }))
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__", json.dumps(json.dumps(om_body))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";\n0")
        cls.interp.evaljs(script + ";\n0")

    def _set_state(self, objects, options=None):
        """Load a one-observatory state with the given objects."""
        code = (
            "state = normalizeState({ observatory: { name: 'Mount Graham (LBT)',"
            " lat: 32.70131, lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps(objects) + ","
            " options: " + json.dumps(options or {}) + ","
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });"
        )
        self.interp.evaljs(code)

    def test_normalize_state_sanitizes_target_colors(self):
        """A color that is not a six-digit hex becomes the row's palette color.

        The color input accepts any string a link or file can carry
        (e.g. '#1f77b4" data-x="1'); only a palette hex may reach the
        chart or the legend.
        """
        self._set_state([
            {"name": "a", "ra": "18:36:56.3", "dec": "38:47:01.5",
             "color": "#1f77b4\" data-x=\"1"},
            {"name": "b", "ra": "18:36:56.3", "dec": "38:47:01.5"},
        ])
        colors = self.interp.evaljs("JSON.stringify(state.objects.map"
                                    "(function (o) { return o.color; }))")
        script = re.findall(r"<script>(.*?)</script>", self.page, re.S)[0]
        palette = json.loads(
            re.search(r"var PALETTE =\s*(\[.*?\]);",
                      re.search(r"<script>(.*?)</script>",
                                self.page, re.S).group(0),
                      re.S).group(1))
        self.assertEqual(json.loads(colors), [palette[0], palette[1]])

    def test_render_legend_builds_dom_not_markup(self):
        """renderLegend sets the swatch color as a style property.

        A color string with an embedded quote must not break out of
        the style attribute or add markup; the name must land as
        text content.
        """
        self._set_state([{"name": "a", "ra": "18:36:56.3",
                          "dec": "38:47:01.5"}])
        # The probe attribute is hyphen-free because the stub DOM's
        # attribute parser does not accept hyphenated names.
        self.interp.evaljs("renderLegend(" + json.dumps([
            {"name": "A", "color": '#1f77b4" x="1'},
            {"name": "B", "color": "blue", "alpha": 0.3},
        ]) + ");")
        out = self.interp.evaljs("""
(function () {
  var box = $("legend");
  var swatches = [], injected = [], texts = [];
  var walk = function (el) {
    var cls = el.className || el["class"] || "";
    if (cls === "sw") {
      swatches.push(el.style && el.style.background);
      if (el.getAttribute("x") !== null) injected.push(cls);
    }
    if (el.textContent) texts.push(el.textContent);
    (el.children || []).forEach(walk);
  };
  walk(box);
  return JSON.stringify({ swatches: swatches, injected: injected, texts: texts });
})()""")
        data = json.loads(out)
        self.assertEqual(data["injected"], [],
                         "legend markup carries an injected attribute")
        self.assertEqual(data["swatches"],
                         ['#1f77b4" x="1', "blue"])
        self.assertIn("A", data["texts"])
        self.assertIn("B", data["texts"])

    def test_target_name_escaped_in_panels(self):
        """A hostile target name stays inert in summary, calendar and details.

        The name is rendered through htmlEscape in all three panels; a
        raw '<b>' in any panel's markup would start a tag.
        """
        self._set_state(
            [{"name": "<b>x</b>\"'&", "ra": "18:36:56.3",
              "dec": "38:47:01.5"}],
            options={"extraInfo": True})
        for fn, box in (("renderSummary", "summary"),
                        ("renderCalendar", "calendar"),
                        ("renderTargetDetails", "target-details")):
            self.interp.evaljs(fn + "();")
            html = self.interp.evaljs(
                "JSON.stringify($(\'%s\').__innerHTML)" % box)
            self.assertIn("&lt;b&gt;x&lt;/b&gt;", html,
                          fn + " did not escape the name")
            self.assertNotIn("<b>x</b>", html,
                             fn + " contains raw markup in the name")

    def test_target_names_link_to_simbad_in_panels(self):
        """Target names link to CDS Simbad in the summary and calendar.

        The observing-windows panel (the cumulative header and each
        target block) and the annual calendar show the name as an
        anchor to simbadNameUrl, opening in a new tab; an unnamed
        target's "Target N" placeholder stays plain text, since there
        is no name to look up.
        """
        self._set_state(
            [{"name": "Vega", "ra": "18:36:56.3", "dec": "38:47:01.5"},
             {"ra": "17:44:00.0", "dec": "-29:00:28.0"}],
            options={"windows": True, "calendar": True})
        url = json.loads(self.interp.evaljs("JSON.stringify("
                                            "simbadNameUrl('Vega'))"))
        self.interp.evaljs("renderSummary();")
        summary = json.loads(self.interp.evaljs(
            "JSON.stringify($('summary').__innerHTML)"))
        self.assertIn('href="' + url + '"', summary)
        self.assertIn('target="_blank"', summary)
        self.interp.evaljs("renderCalendar();")
        calendar = json.loads(self.interp.evaljs(
            "JSON.stringify($('calendar').__innerHTML)"))
        self.assertIn('href="' + url + '"', calendar)
        self.assertIn('target="_blank"', calendar)
        placeholder = json.loads(self.interp.evaljs(
            "JSON.stringify(simbadNameUrl('Target 2'))"))
        self.assertNotIn(placeholder, summary)
        self.assertNotIn(placeholder, calendar)


class SimbadMirrorTests(unittest.TestCase):
    """The Simbad mirror dropdown picks the mirror links and lookups use.

    The Workspace panel's Simbad mirror dropdown (with a dot per CDS
    mirror: green when the last online check got an answer, red when
    it did not, faint while unchecked) sets
    state.options.simbadMirror; with no choice the first mirror that
    answers is used, and lookups fail over through the remaining
    mirrors in order; a choice on a mirror that is down yields to the
    first mirror that answers.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import (STUBS, sed_grid_stub_body,
                                       constellations_stub_body)
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        cls.script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      cls.script, re.S).group(1))
        tz_table = {"UTC": 0}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        om_body = json.dumps(json.dumps({
            "latitude": 32.70131, "longitude": -109.88906,
            "timezone": "America/Phoenix", "timezone_abbreviation": "MST",
            "utc_offset_seconds": -25200, "elevation": 3221.0,
            "generationtime_ms": 0.1, "hourly_units": {},
            "hourly": {"time": [], "cloud_cover": [],
                       "precipitation_probability": []},
        }))
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__",
                          constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__", om_body))
        cls.stubs = stubs
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";\n0")
        cls.interp.evaljs(cls.script + ";\n0")
        block = re.search(r"var SIMBAD_ENDPOINTS = \[(.*?)\];",
                          cls.script, re.S).group(1)
        cls.endpoints = re.findall(r'"(https://simbad\.[^"]+)"', block)
        cls.hosts = [u.replace("https://", "", 1).split("/")[0]
                     for u in cls.endpoints]

    def _settle_driver(self, code):
        """Run an async driver, pump the queue, and check its flags.

        @param {string} code - JS starting an async IIFE that ends by
            setting __smDone and, on failure, __smErr.
        """
        self.interp.evaljs("var __smDone = false, __smErr = null; " + code)
        for _ in range(10):
            self.interp.evaljs("0")
        self.assertTrue(self.interp.evaljs("__smDone === true"),
                        "driver did not finish")
        self.assertIsNone(self.interp.evaljs("__smErr"))

    def _light_classes(self):
        """The className of each rendered Simbad light, in order."""
        out = self.interp.evaljs(
            "JSON.stringify($('simbad-lights').children.map("
            "function (s) { return s.className; }))")
        return json.loads(out)

    def test_default_falls_back_when_no_mirror_answers(self):
        """Before any check, and with none answering, the first mirror is used.

        simbadStatus starts "unknown" for every mirror, so the auto
        default (simbadMirrorIndex) falls back to mirror 0; once a
        check finds every mirror unreachable the default stays 0 and
        all the dots turn red.
        """
        self.interp.evaljs(
            "simbadStatus[0] = 'unknown'; simbadStatus[1] = 'unknown';"
            " simbadStatus[2] = 'unknown';"
            " state.options.simbadMirror = null; 0")
        self.assertEqual(self.interp.evaljs("simbadMirrorIndex()"), 0)
        self._settle_driver(r"""
          __simbadMirrorOk = { 'simbad.cfa.harvard.edu': false,
                               'simbad.idia.ac.za': false,
                               'simbad.u-strasbg.fr': false };
          (async function () {
            try {
              var status = await checkSimbadMirrors();
              for (var q = 0; q < 40; q++) await Promise.resolve();
              if (status.join(",") !== "down,down,down")
                throw new Error("status: " + status.join(","));
            } catch (e) { __smErr = String(e && e.message || e); }
            __smDone = true;
          })();
        """)
        self.assertEqual(self.interp.evaljs("simbadMirrorIndex()"), 0)
        self.assertEqual(self._light_classes(),
                         ["simbad-light down", "simbad-light down",
                          "simbad-light down"])
        self.interp.evaljs("__simbadMirrorOk = null; 0")

    def test_default_follows_best_online_mirror(self):
        """With no choice, the first mirror that answers becomes the default.

        checkSimbadMirrors probes each mirror and stores the outcome
        per mirror (simbadStatus); with the first mirror down the
        auto default moves to the second, the dropdown's selection
        follows it, and the dots show green for the answering
        mirrors and red for the down one.
        """
        self.interp.evaljs("state.options.simbadMirror = null; 0")
        self._settle_driver(r"""
          __simbadMirrorOk = { 'simbad.cfa.harvard.edu': false };
          (async function () {
            try {
              var status = await checkSimbadMirrors();
              for (var q = 0; q < 40; q++) await Promise.resolve();
              if (status.join(",") !== "down,up,up")
                throw new Error("status: " + status.join(","));
            } catch (e) { __smErr = String(e && e.message || e); }
            __smDone = true;
          })();
        """)
        self.assertEqual(self.interp.evaljs("simbadMirrorIndex()"), 1)
        self.assertEqual(self.interp.evaljs("$('simbad-mirror').value"),
                         "1")
        self.assertEqual(self._light_classes(),
                         ["simbad-light down", "simbad-light up",
                          "simbad-light up"])
        self.interp.evaljs("__simbadMirrorOk = null; 0")

    def test_mirror_choice_drives_link_urls(self):
        """An explicit choice, else the best answering mirror, drives the URLs.

        simbadNameUrl and simbadHipUrl build from the mirror in use
        (simbadMirrorIndex): the dropdown's choice when set and its
        mirror answered the last check, else the first mirror that
        answered.
        """
        self.interp.evaljs(
            "simbadStatus[0] = 'up'; simbadStatus[1] = 'up';"
            " simbadStatus[2] = 'down'; state.options.simbadMirror = null; 0")
        base = self.endpoints[0]
        self.assertEqual(self.interp.evaljs("simbadNameUrl('Vega')"),
                         base.replace("/sim-id", "/sim-basic") +
                         "?Ident=Vega")
        self.assertEqual(self.interp.evaljs("simbadHipUrl('91262')"),
                         base + "?Ident=HIP+91262")
        self.interp.evaljs("state.options.simbadMirror = 1; 0")
        base = self.endpoints[1]
        self.assertEqual(self.interp.evaljs("simbadNameUrl('Vega')"),
                         base.replace("/sim-id", "/sim-basic") +
                         "?Ident=Vega")
        self.assertEqual(self.interp.evaljs("simbadHipUrl('91262')"),
                         base + "?Ident=HIP+91262")
        self.interp.evaljs("state.options.simbadMirror = null; 0")

    def test_normalize_state_validates_mirror_choice(self):
        """normalizeState keeps an in-range mirror index, else the auto default.

        state.options.simbadMirror is an integer index into
        SIMBAD_ENDPOINTS (0..2 here); a missing, non-numeric, or
        out-of-range value falls back to null, the auto default that
        follows the best mirror that answers.
        """
        for value, expect in [(None, None), (0, 0), (2, 2),
                              (1.5, 1), (3, None), (-1, None),
                              ("1", None)]:
            got = self.interp.evaljs(
                "JSON.stringify(normalizeState({options:"
                " {simbadMirror: " + json.dumps(value) +
                "}}).options.simbadMirror)")
            self.assertEqual(json.loads(got), expect,
                             "input %r" % (value,))

    def test_render_mirror_dropdown_populated(self):
        """The dropdown lists every mirror by host, with one dot per mirror.

        renderSimbadMirror builds the options once (value is the
        mirror's index, label its host) and rebuilds the lights,
        each span carrying its status class and the host as text.
        """
        options = self.interp.evaljs(
            "JSON.stringify($('simbad-mirror').children.map("
            "function (o) { return { value: o.value,"
            " text: o.textContent }; }))")
        self.assertEqual(json.loads(options),
                         [{"value": str(i), "text": h}
                          for i, h in enumerate(self.hosts)])
        lights = self.interp.evaljs(
            "JSON.stringify($('simbad-lights').children.map("
            "function (s) { return { cls: s.className,"
            " host: s.children[1].textContent }; }))")
        got = json.loads(lights)
        self.assertEqual(len(got), 3)
        for i, g in enumerate(got):
            self.assertEqual(g["host"], self.hosts[i])
            self.assertTrue(g["cls"].startswith("simbad-light "),
                            g["cls"])
            self.assertIn(g["cls"].split(" ")[1],
                          ("unknown", "up", "down"))

    def test_stale_choice_falls_back_to_best_online_mirror(self):
        """A saved choice on a down mirror yields to the best online mirror.

        simbadMirrorIndex honors state.options.simbadMirror only while
        its mirror is not down: with the saved mirror down and a
        different mirror up, the page uses the first up mirror, the
        lookup order (simbadMirrorOrder) starts from it, and the
        dropdown's displayed selection (renderSimbadMirror) follows,
        so a stale saved choice cannot hold the page on a dead
        mirror. A choice on an up mirror is kept, and with no mirror
        up the saved choice is kept.
        """
        self.interp.evaljs(
            "simbadStatus[0] = 'down'; simbadStatus[1] = 'up';"
            " simbadStatus[2] = 'down'; state.options.simbadMirror = 0;"
            " renderSimbadMirror(); 0")
        self.assertEqual(self.interp.evaljs("simbadMirrorIndex()"), 1)
        self.assertEqual(
            self.interp.evaljs("JSON.stringify(simbadMirrorOrder())"),
            "[1,2,0]")
        self.assertEqual(self.interp.evaljs("$('simbad-mirror').value"),
                         "1")
        self.interp.evaljs("state.options.simbadMirror = 1;"
                           " renderSimbadMirror(); 0")
        self.assertEqual(self.interp.evaljs("simbadMirrorIndex()"), 1)
        self.interp.evaljs("simbadStatus[1] = 'down';"
                           " renderSimbadMirror(); 0")
        self.assertEqual(self.interp.evaljs("simbadMirrorIndex()"), 1)
        self.interp.evaljs(
            "state.options.simbadMirror = null; simbadStatus[1] = 'up';"
            " renderSimbadMirror(); 0")

    def test_simbad_coo_lookup_tries_chosen_mirror_first(self):
        """The finding-chart star query tries the chosen mirror first.

        simbadCooLookup walks simbadMirrorOrder like simbadLookup:
        the dropdown's choice (here mirror 1) first, then the rest;
        with every reply empty (no objects in any response) it fails
        after trying all three.
        """
        self.interp.evaljs(
            "simbadStatus[0] = 'down'; simbadStatus[1] = 'up';"
            " simbadStatus[2] = 'down'; state.options.simbadMirror = 1; 0")
        self._settle_driver(r"""
          (async function () {
            try {
              var mk = __fetchLog.length;
              try {
                await simbadCooLookup(279.2347, 38.7837, 5);
                throw new Error("query unexpectedly succeeded");
              } catch (err) {
                __smOrder = __fetchLog.slice(mk).map(function (u) {
                  return String(u).replace(/^https:\/\//, "")
                         .replace(/\/.*$/, "");
                });
              }
              for (var q = 0; q < 40; q++) await Promise.resolve();
            } catch (e) { __smErr = String(e && e.message || e); }
            __smDone = true;
          })();
        """)
        order = self.interp.evaljs("JSON.stringify(__smOrder)")
        self.assertEqual(json.loads(order),
                         [self.hosts[1], self.hosts[2], self.hosts[0]])
        self.interp.evaljs("state.options.simbadMirror = null; 0")

    def test_simbad_lookup_tries_chosen_mirror_first(self):
        """A name lookup tries the chosen mirror first, then the others.

        simbadLookup walks simbadMirrorOrder: the dropdown's choice
        (here mirror 2) first, then the remaining mirrors in order;
        with every reply empty (no record in any response) the
        lookup fails after trying all three.
        """
        self.interp.evaljs(
            "simbadStatus[0] = 'down'; simbadStatus[1] = 'down';"
            " simbadStatus[2] = 'up'; state.options.simbadMirror = 2; 0")
        self._settle_driver(r"""
          (async function () {
            try {
              var mk = __fetchLog.length;
              try {
                await simbadLookup("Vega");
                throw new Error("lookup unexpectedly succeeded");
              } catch (err) {
                __smOrder = __fetchLog.slice(mk).map(function (u) {
                  return String(u).replace(/^https:\/\//, "")
                         .replace(/\/.*$/, "");
                });
              }
              for (var q = 0; q < 40; q++) await Promise.resolve();
            } catch (e) { __smErr = String(e && e.message || e); }
            __smDone = true;
          })();
        """)
        order = self.interp.evaljs("JSON.stringify(__smOrder)")
        self.assertEqual(json.loads(order),
                         [self.hosts[2], self.hosts[0], self.hosts[1]])
        self.interp.evaljs("state.options.simbadMirror = null; 0")

    def test_stored_mirror_choice_survives_reload(self):
        """A saved mirror choice loads without breaking page init.

        The dropdown persists state.options.simbadMirror as a number
        (saveState writes the whole state object); on load,
        normalizeState keeps that number while it validates it, so a
        stored numeric mirror choice must not break init and the
        page must render with the choice in force.
        """
        stored = {
            "observatory": {"name": "Mount Graham (LBT)",
                            "lat": 32.70131, "lon": -109.88906,
                            "elevation_m": 3221.0,
                            "timezone": "America/Phoenix",
                            "preset": "Mount Graham (LBT)"},
            "objects": [{"name": "t", "ra": "18:36:56.3",
                         "dec": "+38:47:01.5"}],
            "time_range": {"start": "2026-11-25 00:00", "days": 1},
            "options": {"simbadMirror": 1},
        }
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";\n0")
        interp.evaljs(
            'localStorage.setItem("airmass-gui-site-state", '
            + json.dumps(json.dumps(stored)) + "); 0")
        interp.evaljs(self.script + ";\n0")
        self.assertEqual(interp.evaljs("state.options.simbadMirror"), 1)
        self.assertGreater(interp.evaljs("$('preset').children.length"), 0)
        self.assertGreater(
            interp.evaljs("$('simbad-mirror').children.length"), 0)


class UsableBandsToggleTests(unittest.TestCase):
    """The per-target usable-window bands have their own toggle.

    The bands shade the view window where each target is at or below
    the airmass threshold. They are on by default and can be turned
    off with the Usable bands checkbox (state.options.bands) without
    touching the Windows option, which keeps the dashed threshold
    line, the transit ticks, and the per-night list.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in json.loads(
                re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                          script, re.S).group(1)):
            tz_table.setdefault(o["timezone"], -7)
        om_body = json.loads(json.dumps({
            "latitude": 32.70131, "longitude": -109.88906,
            "timezone": "America/Phoenix", "timezone_abbreviation": "MST",
            "utc_offset_seconds": -25200, "elevation": 3221.0,
            "generationtime_ms": 0.1, "hourly_units": {},
            "hourly": {"time": [], "cloud_cover": [],
                       "precipitation_probability": []},
        }))
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__",
                          json.dumps(json.dumps(om_body))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";\n0")
        cls.interp.evaljs(script + ";\n0")

    def _set_state(self, objects, options=None):
        """Load a one-target state at the LBT preset."""
        code = (
            "state = normalizeState({ observatory: { name: 'Mount Graham (LBT)',"
            " lat: 32.70131, lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps(objects) + ","
            " options: " + json.dumps(options or {}) + ","
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });"
        )
        self.interp.evaljs(code)

    def test_page_has_bands_checkbox(self):
        """The Display panel has the Usable bands checkbox."""
        self.assertIn('id="bands-chk"', self.page)

    def test_bands_toggle_controls_the_bands(self):
        """options.bands = false stops the target-colored bands.

        The bands are full-plot-height fillRects in each target's
        color; the transit ticks are the same color but only 8 px
        tall, so they keep being drawn with Windows on.
        """
        self._set_state(
            [{"name": "Vega", "ra": "18:36:56.3", "dec": "38:47:01.5"}],
            options={"windows": True, "curve": "airmass"})
        self.interp.evaljs(
            "__ctx.__rects = []; var __origFillRect = __ctx.fillRect;"
            " __ctx.fillRect = function (x, y, w, h) {"
            "   __ctx.__rects.push({ h: h, style: __ctx.fillStyle });"
            "   __origFillRect.apply(__ctx, arguments); }; 0")

        def bands():
            self.interp.evaljs("__ctx.__rects = [];")
            self.interp.evaljs("draw();")
            rects = json.loads(self.interp.evaljs(
                "JSON.stringify(__ctx.__rects)"))
            color = json.loads(self.interp.evaljs(
                "JSON.stringify(state.objects[0].color)"))
            return [r for r in rects if r["style"] == color and r["h"] > 50]

        self.assertTrue(bands(),
                        "bands are drawn with the default options")
        self.interp.evaljs("state.options.bands = false;")
        self.assertEqual(bands(), [],
                         "bands are still drawn with options.bands = false")

    def test_no_extreme_tags_on_chart(self):
        """The chart draws no per-target min-airmass or max-altitude tags."""
        self._set_state(
            [{"name": "Vega", "ra": "18:36:56.3", "dec": "38:47:01.5"}],
            options={"windows": True, "curve": "airmass"})
        self.interp.evaljs(
            "__ctx.__texts = []; var __origFillText = __ctx.fillText;"
            " __ctx.fillText = function (t, x, y) {"
            "   __ctx.__texts.push(String(t));"
            "   __origFillText.apply(__ctx, arguments); }; 0")
        tags = []
        for curve in ("airmass", "altitude"):
            self.interp.evaljs(
                "state.options.curve = %s; __ctx.__texts = []; draw();"
                " 0" % json.dumps(curve))
            texts = json.loads(self.interp.evaljs(
                "JSON.stringify(__ctx.__texts)"))
            tags += [t for t in texts if re.match(r"^(min|max) [0-9]", t)]
        self.assertEqual(tags, [],
                         "extreme tags still drawn: %r" % tags)


class LstAxisTests(unittest.TestCase):
    """The LST axis option relabels the chart's bottom time axis.

    With state.options.lstAxis set, the bottom axis ticks fall on
    round local sidereal time hours instead of local clock times; the
    top axis keeps showing the same ticks in UTC. The default is off,
    so the axis reads local time.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in json.loads(
                re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                          script, re.S).group(1)):
            tz_table.setdefault(o["timezone"], -7)
        om_body = json.loads(json.dumps({
            "latitude": 32.70131, "longitude": -109.88906,
            "timezone": "America/Phoenix", "timezone_abbreviation": "MST",
            "utc_offset_seconds": -25200, "elevation": 3221.0,
            "generationtime_ms": 0.1, "hourly_units": {},
            "hourly": {"time": [], "cloud_cover": [],
                       "precipitation_probability": []},
        }))
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__",
                          json.dumps(json.dumps(om_body))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";\n0")
        cls.interp.evaljs(script + ";\n0")

    def _set_state(self, days=1.0):
        """Load a one-target Vega state at the LBT preset."""
        code = (
            "state = normalizeState({ observatory: { name: 'Mount Graham (LBT)',"
            " lat: 32.70131, lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            ' objects: [{name: "Vega", ra: "18:36:56.3", dec: "38:47:01.5"}],'
            " options: { windows: false, bands: false, dusk: false,"
            " calendar: false },"
            " time_range: { start: '2026-11-25T00:00', days: " + str(days)
            + " } });")
        self.interp.evaljs(code)

    def _lst_at_ms(self, ms, lon_deg):
        """astropy's mean sidereal time in degrees at the given UTC ms."""
        t = Time(ms / 86400000 + 2440587.5, format="jd")
        return t.sidereal_time("mean", longitude=lon_deg * u.deg).deg

    def test_page_has_lst_axis_checkbox(self):
        """The Display panel has the LST axis checkbox and its handler."""
        self.assertIn('id="lst-axis-chk"', self.page)
        self.assertIn(
            '$("lst-axis-chk").addEventListener("change"', self.page)
        self.assertIn("state.options.lstAxis = this.checked", self.page)

    def test_normalize_state_defaults(self):
        """lstAxis defaults to false and a saved true survives."""
        base = ("normalizeState({ observatory: { name: 'X', lat: 1, lon: 2,"
                ' elevation_m: 0, timezone: \'UTC\' },'
                ' objects: [{name: "Vega", ra: "18:36:56.3",'
                ' dec: "38:47:01.5"}],'
                " options: " + "{}" + ", time_range: { start:"
                " '2026-11-25T00:00', days: 1 } }).options.lstAxis")
        self.assertFalse(self.interp.evaljs(base))
        self.assertTrue(self.interp.evaljs(
            base.replace("options: {},", "options: { lstAxis: true },")))

    def test_lst_ticks_match_astropy(self):
        """One-day ticks sit on their LST hour within 0.02 h of astropy."""
        self._set_state()
        ticks = json.loads(self.interp.evaljs(
            "JSON.stringify(lstTimeTicks(startUtcMs(), endUtcMs(),"
            " state.observatory.lon))"))
        self.assertGreaterEqual(len(ticks), 5)
        self.assertLessEqual(len(ticks), 8)
        lon = LBT.lon
        for i, tk in enumerate(ticks):
            if i:
                self.assertGreater(tk["ms"], ticks[i - 1]["ms"])
            expected = tk["h"] * 15
            diff = abs((self._lst_at_ms(tk["ms"], lon) - expected + 180)
                       % 360 - 180)
            self.assertLess(diff, 0.3)

    def test_lst_ticks_long_view_thinned(self):
        """A 365-day view keeps at most 12 ticks, all at 0 h LST."""
        self._set_state(365.0)
        ticks = json.loads(self.interp.evaljs(
            "JSON.stringify(lstTimeTicks(startUtcMs(), endUtcMs(),"
            " state.observatory.lon))"))
        self.assertGreaterEqual(len(ticks), 1)
        self.assertLessEqual(len(ticks), 12)
        lon = LBT.lon
        for i, tk in enumerate(ticks):
            self.assertEqual(tk["h"], 0)
            if i:
                self.assertGreater(tk["ms"], ticks[i - 1]["ms"])
            diff = abs((self._lst_at_ms(tk["ms"], lon) + 180) % 360 - 180)
            self.assertLess(diff, 0.3)

    def test_dusk_ticks_hidden_beyond_two_weeks(self):
        """Dusk ticks draw at two weeks exactly; a range over two weeks hides them."""
        def letters(days):
            self._set_state(days=days)
            self.interp.evaljs(
                " if (!__ctx.__duskOrigFill) __ctx.__duskOrigFill = __ctx.fillText;"
                " __ctx.__duskTexts = [];"
                " __ctx.fillText = function (s, x, y) {"
                "   __ctx.__duskTexts.push([String(s), x, y]);"
                "   __ctx.__duskOrigFill.apply(__ctx, arguments); }; 0")
            self.interp.evaljs("state.options.dusk = true; draw(); 0")
            plot = json.loads(self.interp.evaljs(
                "JSON.stringify(lastPlot)"))
            texts = json.loads(self.interp.evaljs(
                "JSON.stringify(__ctx.__duskTexts)"))
            y = plot["y"] + plot["h"] + 31
            return [t for t in texts
                    if t[0] in ("S", "C", "N", "A") and abs(t[2] - y) < 1]

        self.assertTrue(letters(14.0),
                        "dusk ticks missing at exactly two weeks")
        self.assertEqual(letters(15.0), [],
                         "dusk ticks drawn on a 15-day range")

    def test_dusk_arrows_sit_on_shading_edges(self):
        """Each dawn/dusk arrow is centered on its shading band's edge,
        with the letter 7 px to the arrow's left."""
        self._set_state()
        self.interp.evaljs(
            " if (!__ctx.__duskArrowWrap) {"
            "   __ctx.__duskArrowWrap = true; __ctx.__duskArrows = [];"
            "   var __ob = __ctx.beginPath, __om = __ctx.moveTo,"
            "       __ol = __ctx.lineTo, __os = __ctx.stroke;"
            "   __ctx.beginPath = function () {"
            "     __ctx.__cur = { pts: [] }; __ob.apply(__ctx, arguments); };"
            "   __ctx.moveTo = function (x, y) {"
            "     if (__ctx.__cur) __ctx.__cur.pts.push([x, y]);"
            "     __om.apply(__ctx, arguments); };"
            "   __ctx.lineTo = function (x, y) {"
            "     if (__ctx.__cur) __ctx.__cur.pts.push([x, y]);"
            "     __ol.apply(__ctx, arguments); };"
            "   __ctx.stroke = function () {"
            "     if (__ctx.__cur) __ctx.__duskArrows.push(__ctx.__cur);"
            "     __ctx.__cur = null; __os.apply(__ctx, arguments); }; }"
            " if (!__ctx.__duskLetterWrap) {"
            "   __ctx.__duskLetterWrap = true; __ctx.__duskLetters = [];"
            "   var __of = __ctx.fillText;"
            "   __ctx.fillText = function (s, x, y) {"
            "     __ctx.__duskLetters.push([String(s), x, y]);"
            "     __of.apply(__ctx, arguments); }; }"
            " __ctx.__duskArrows = []; __ctx.__duskLetters = [];"
            " 0")
        self.interp.evaljs("state.options.dusk = true; draw(); 0")
        plot = json.loads(self.interp.evaljs(
            "JSON.stringify({ x: lastPlot.x, y: lastPlot.y,"
            " w: lastPlot.w, h: lastPlot.h })"))
        evs = json.loads(self.interp.evaljs(
            "JSON.stringify(gridSunEventsView(startUtcMs(), endUtcMs()))"))
        v0 = self.interp.evaljs("startUtcMs()")
        v1 = self.interp.evaljs("endUtcMs()")

        def x_of(ms):
            return plot["x"] + (ms - v0) / (v1 - v0) * plot["w"]

        kept = []
        last_lx = float("-inf")
        for ev in evs:
            dx = x_of(ev["ms"])
            if dx - last_lx < 16:
                continue
            last_lx = dx
            kept.append(dx)
        self.assertTrue(kept, "no dusk events expected in view")
        y0 = plot["y"] + plot["h"]
        shafts = []
        for st in json.loads(
                self.interp.evaljs("JSON.stringify(__ctx.__duskArrows)")):
            pts = st["pts"]
            if len(pts) != 2:
                continue
            (x1, y1), (x2, y2) = pts
            if x1 != x2 or abs(abs(y1 - y2) - 12) > 0.01:
                continue
            if min(y1, y2) < y0 + 21 or max(y1, y2) > y0 + 35:
                continue
            shafts.append(x1)
        self.assertEqual(
            len(shafts), len(kept),
            "arrow count %d != kept events %d"
            % (len(shafts), len(kept)))
        for ax, dx in zip(shafts, kept):
            self.assertAlmostEqual(ax, dx, delta=0.01)
        letters = [
            (s, x) for s, x, y in json.loads(self.interp.evaljs(
                "JSON.stringify(__ctx.__duskLetters)"))
            if s in ("S", "C", "N", "A") and abs(y - (y0 + 31)) < 1]
        self.assertEqual(len(letters), len(kept))
        for (s, x), dx in zip(letters, kept):
            self.assertAlmostEqual(x, dx - 7, delta=0.01)

    def test_lst_axis_labels_drawn(self):
        """On, the bottom labels are LST hours; off, local time."""
        self._set_state()
        self.interp.evaljs(
            "__ctx.__texts = []; var __origFillText = __ctx.fillText;"
            " __ctx.fillText = function (s, x, y) {"
            "   __ctx.__texts.push(String(s));"
            "   __origFillText.apply(__ctx, arguments); }; 0")
        self.interp.evaljs("state.options.lstAxis = true; draw(); 0")
        texts = json.loads(self.interp.evaljs("JSON.stringify(__ctx.__texts)"))
        self.assertTrue(any(re.fullmatch(r"\d+h", t) for t in texts))
        self.assertIn("Local sidereal time (LST)", texts)
        self.interp.evaljs(
            "__ctx.__texts = []; state.options.lstAxis = false; draw(); 0")
        texts = json.loads(self.interp.evaljs("JSON.stringify(__ctx.__texts)"))
        self.assertEqual([t for t in texts
                          if re.fullmatch(r"\d+(?:\.\d+)?h", t)], [])
        self.assertIn("Local time (America/Phoenix)", texts)

    def test_hover_text_gates_tooltip_text(self):
        """The Hover text option gates the hover tooltip's text; the crosshair follows the cursor either way."""
        self._set_state()
        self.interp.evaljs("view = null; draw(); 0")
        plot = json.loads(self.interp.evaljs(
            "JSON.stringify({ x: lastPlot.x, y: lastPlot.y,"
            " w: lastPlot.w, h: lastPlot.h })"))

        def hover():
            self.interp.evaljs(
                '(function () {'
                '  var ev = { type: "mousemove", clientX: %f,'
                '    clientY: %f }; ev.preventDefault = function () {}; '
                '  $("chart").dispatchEvent(ev); })(); 0'
                % (plot["x"] + plot["w"] / 2,
                   plot["y"] + plot["h"] / 2))

        hover()
        self.assertEqual(
            self.interp.evaljs('String($("tooltip").style.display)'),
            "block")
        self.assertEqual(
            self.interp.evaljs('String($("xhair").style.display)'),
            "block")
        self.assertNotEqual(
            self.interp.evaljs('String($("tooltip").textContent)'), "")
        # Unchecked: the crosshair still follows, the text is off.
        self.interp.evaljs('$("hover-chk").checked = false; 0')
        self.interp.evaljs(
            '$("hover-chk").dispatchEvent({ type: "change" }); 0')
        hover()
        self.assertEqual(
            self.interp.evaljs('String($("tooltip").style.display)'),
            "none")
        self.assertEqual(
            self.interp.evaljs('String($("xhair").style.display)'),
            "block")
        # Rechecked: the text comes back.
        self.interp.evaljs('$("hover-chk").checked = true; 0')
        self.interp.evaljs(
            '$("hover-chk").dispatchEvent({ type: "change" }); 0')
        hover()
        self.assertEqual(
            self.interp.evaljs('String($("tooltip").style.display)'),
            "block")


class SkySyncLineTests(unittest.TestCase):
    """The sky view's shown time is marked on the airmass chart.

    With the sky view on and its Chart line option set (default on),
    the chart draws a dashed vertical line at the sky view's shown
    time, labeled with the mean local sidereal time at that instant
    (the RA transiting there), and carries a legend entry. The line
    is absent when the sky view or the option is off, and it follows
    the sky time as setSkyTime moves it, at each step with a fast
    redraw while the debounced redraw is pending (the full redraw
    settling 150 ms after the last step). The chart's window is
    2026-11-25, a past date, so the red now marker never falls in
    it.
    """

    COLOR = "#38bdf8"
    LON = -109.88906

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in json.loads(
                re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                          script, re.S).group(1)):
            tz_table.setdefault(o["timezone"], -7)
        om_body = json.loads(json.dumps({
            "latitude": 32.70131, "longitude": -109.88906,
            "timezone": "America/Phoenix", "timezone_abbreviation": "MST",
            "utc_offset_seconds": -25200, "elevation": 3221.0,
            "generationtime_ms": 0.1, "hourly_units": {},
            "hourly": {"time": [], "cloud_cover": [],
                       "precipitation_probability": []},
        }))
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__",
                          constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__",
                          json.dumps(json.dumps(om_body))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";\n0")
        cls.interp.evaljs(script + ";\n0")

    def _set_state(self, days=1.0):
        """Load a one-target Vega state at the LBT preset, 2026-11-25."""
        code = (
            "state = normalizeState({ observatory: { name: 'Mount Graham (LBT)',"
            " lat: 32.70131, lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            ' objects: [{name: "Vega", ra: "18:36:56.3", dec: "38:47:01.5"}],'
            " options: { windows: false, bands: false, dusk: false,"
            " calendar: false },"
            " time_range: { start: '2026-11-25T00:00', days: " + str(days)
            + " } });")
        self.interp.evaljs(code)

    def _prep(self):
        """Enable sky and the option, stub drawSky, wrap the chart ctx.

        drawSky is stubbed so the chart's own canvas traffic (where
        the line is drawn) is recorded alone; the ctx wrappers record
        every stroked path with its stroke style and every fillText.
        """
        self.interp.evaljs(
            "state.options.sky = true; state.options.skySync = true;"
            " if (typeof __noDrawSky === \"undefined\") { __noDrawSky = true;"
            "   __origDrawSky = drawSky; drawSky = function () {}; }"
            " if (!__ctx.__wrapped) {"
            "   __ctx.__wrapped = true; __ctx.__strokes = [];"
            "   __ctx.__texts = [];"
            "   var __ob = __ctx.beginPath, __om = __ctx.moveTo,"
            "       __ol = __ctx.lineTo, __os = __ctx.stroke,"
            "       __of = __ctx.fillText;"
            "   __ctx.beginPath = function () {"
            "     __ctx.__cur = { pts: [] }; __ob.apply(__ctx, arguments); };"
            "   __ctx.moveTo = function (x, y) {"
            "     if (__ctx.__cur) __ctx.__cur.pts.push([x, y]);"
            "     __om.apply(__ctx, arguments); };"
            "   __ctx.lineTo = function (x, y) {"
            "     if (__ctx.__cur) __ctx.__cur.pts.push([x, y]);"
            "     __ol.apply(__ctx, arguments); };"
            "   __ctx.stroke = function () {"
            "     if (__ctx.__cur) {"
            "       __ctx.__cur.style = __ctx.strokeStyle;"
            "       __ctx.__strokes.push(__ctx.__cur); }"
            "     __ctx.__cur = null; __os.apply(__ctx, arguments); };"
            "   __ctx.fillText = function (t, x, y) {"
            "     __ctx.__texts.push([String(t), x, y]);"
            "     __of.apply(__ctx, arguments); }; }"
            " __ctx.__strokes = []; __ctx.__texts = [];"
            " 0")

    def _lines(self):
        """The chart's COLOR strokes: full-height verticals in the plot."""
        strokes = json.loads(self.interp.evaljs(
            "JSON.stringify(__ctx.__strokes)"))
        plot = json.loads(self.interp.evaljs(
            "JSON.stringify({ x: lastPlot.x, y: lastPlot.y,"
            " w: lastPlot.w, h: lastPlot.h })"))
        v0 = self.interp.evaljs("startUtcMs()")
        v1 = self.interp.evaljs("endUtcMs()")
        out = []
        for st in strokes:
            if st["style"] != self.COLOR:
                continue
            pts = st["pts"]
            if len(pts) != 2 or pts[0][0] != pts[1][0]:
                continue
            if pts[0][1] == plot["y"] and pts[1][1] == plot["y"] + plot["h"]:
                out.append({"x": pts[0][0], "plot": plot,
                            "v0": v0, "v1": v1})
        return out

    def _legend_texts(self):
        """The rendered legend's texts."""
        return json.loads(self.interp.evaljs(
            "(function () {"
            " var box = $(\"legend\"); var texts = [];"
            " var walk = function (el) {"
            "   if (el.textContent) texts.push(el.textContent);"
            "   (el.children || []).forEach(walk); };"
            " walk(box); return JSON.stringify(texts); })()"))

    def _lst_minutes(self, ms):
        """astropy's mean sidereal time, in minutes, at UTC ms, at LON."""
        t = Time(ms / 86400000 + 2440587.5, format="jd")
        return t.sidereal_time("mean",
                               longitude=self.LON * u.deg).deg * 4.0

    def test_page_has_sky_sync_checkbox(self):
        """The sky panel carries the Chart line checkbox and its handler."""
        self.assertIn('id="sky-sync-chk"', self.page)
        self.assertIn('$("sky-sync-chk").addEventListener("change"',
                      self.page)
        self.assertIn("state.options.skySync = this.checked", self.page)

    def test_normalize_state_sky_sync(self):
        """skySync defaults to on, a saved off survives, junk becomes on."""
        base = ("normalizeState({ observatory: { name: 'X', lat: 1, lon: 2,"
                " elevation_m: 0, timezone: 'UTC' },"
                ' objects: [{name: "Vega", ra: "18:36:56.3",'
                ' dec: "38:47:01.5"}],'
                " options: " + "{}" + ", time_range: { start:"
                " '2026-11-25T00:00', days: 1 } }).options.skySync")
        self.assertTrue(self.interp.evaljs(base))
        self.assertFalse(self.interp.evaljs(
            base.replace("options: {},", "options: { skySync: false },")))
        self.assertTrue(self.interp.evaljs(
            base.replace("options: {},", "options: { skySync: 'x' },")))

    def test_sync_line_drawn_at_sky_time_labeled_lst(self):
        """On, the chart carries the line at the sky time, LST-labeled."""
        self._set_state()
        self._prep()
        ts = int(datetime(2026, 11, 26, 2, 0,
                          tzinfo=timezone.utc).timestamp() * 1000)
        self.interp.evaljs("state.options.skyTime = %d; draw(); 0" % ts)
        lines = self._lines()
        self.assertEqual(len(lines), 1, "expected one sync line: %r" % lines)
        line = lines[0]
        plot, v0, v1 = line["plot"], line["v0"], line["v1"]
        want_x = plot["x"] + (ts - v0) / (v1 - v0) * plot["w"]
        self.assertAlmostEqual(line["x"], want_x, delta=0.5)
        texts = json.loads(self.interp.evaljs(
            "JSON.stringify(__ctx.__texts)"))
        labels = [t for t in texts if str(t[0]).startswith("LST ")]
        self.assertEqual(len(labels), 1, "no single LST label: %r" % labels)
        m = re.fullmatch(r"LST (\d{2}):(\d{2})", str(labels[0][0]))
        self.assertIsNotNone(m, "bad LST label %r" % labels[0][0])
        got_min = int(m.group(1)) * 60 + int(m.group(2))
        diff = abs((got_min - self._lst_minutes(ts) + 720) % 1440 - 720)
        self.assertLessEqual(diff, 1.0,
                             "label off from astropy's LST by %s min" % diff)
        # The label sits at the top of the line, clamped inside the plot.
        self.assertAlmostEqual(labels[0][1], want_x, delta=32.5)
        self.assertAlmostEqual(labels[0][2], plot["y"] + 13, delta=1)
        self.assertIn("Sky view time", self._legend_texts())

    def test_sync_line_absent_when_option_off(self):
        """With the option off, no line and no legend entry."""
        self._set_state()
        self._prep()
        self.interp.evaljs("state.options.skySync = false; draw(); 0")
        self.assertEqual(self._lines(), [])
        self.assertNotIn("Sky view time", self._legend_texts())

    def test_sync_line_absent_when_panel_off(self):
        """With the sky view off, no line and no legend entry."""
        self._set_state()
        self._prep()
        self.interp.evaljs("state.options.sky = false; draw(); 0")
        self.assertEqual(self._lines(), [])
        self.assertNotIn("Sky view time", self._legend_texts())

    def test_sync_line_follows_continuous_set_sky_time(self):
        """Continuous setSkyTime moves the line at each step, without waiting for the debounce."""
        self._set_state()
        self._prep()
        self.interp.evaljs("clearTimeout(redrawTimer); redrawTimer = null; 0")
        ts1 = int(datetime(2026, 11, 25, 8, 0,
                           tzinfo=timezone.utc).timestamp() * 1000)
        ts2 = int(datetime(2026, 11, 25, 9, 0,
                           tzinfo=timezone.utc).timestamp() * 1000)
        ts3 = int(datetime(2026, 11, 25, 10, 0,
                           tzinfo=timezone.utc).timestamp() * 1000)
        # The first call arms the debounced redraw; no line yet.
        self.interp.evaljs("setSkyTime(%d); 0" % ts1)
        self.assertEqual(self._lines(), [])
        # While the debounce is pending, each further step moves the
        # line at once with a fast redraw that skips the panels.
        self.interp.evaljs("setSkyTime(%d); 0" % ts2)
        lines = self._lines()
        self.assertEqual(len(lines), 1,
                         "the line did not move while the debounce is pending")
        plot, v0, v1 = lines[0]["plot"], lines[0]["v0"], lines[0]["v1"]
        self.assertAlmostEqual(
            lines[0]["x"], plot["x"] + (ts2 - v0) / (v1 - v0) * plot["w"],
            delta=0.5)
        self.interp.evaljs(
            "__ctx.__strokes = [];"
            " setSkyTime(%d); 0" % ts3)
        lines = self._lines()
        self.assertEqual(len(lines), 1)
        self.assertAlmostEqual(
            lines[0]["x"], plot["x"] + (ts3 - v0) / (v1 - v0) * plot["w"],
            delta=0.5)
        # The pending full redraw settles at the last step.
        self.interp.evaljs("__ctx.__strokes = []; flushTimers(); 0")
        lines = self._lines()
        self.assertEqual(len(lines), 1)
        self.assertAlmostEqual(
            lines[0]["x"], plot["x"] + (ts3 - v0) / (v1 - v0) * plot["w"],
            delta=0.5)

    def test_sync_line_follows_set_sky_time(self):
        """setSkyTime moves the line through the debounced redraw."""
        self._set_state()
        self._prep()
        ts1 = int(datetime(2026, 11, 25, 8, 0,
                           tzinfo=timezone.utc).timestamp() * 1000)
        ts2 = int(datetime(2026, 11, 25, 20, 0,
                           tzinfo=timezone.utc).timestamp() * 1000)
        self.interp.evaljs("state.options.skyTime = %d; draw(); 0" % ts1)
        lines = self._lines()
        self.assertEqual(len(lines), 1)
        plot, v0, v1 = lines[0]["plot"], lines[0]["v0"], lines[0]["v1"]
        self.assertAlmostEqual(
            lines[0]["x"], plot["x"] + (ts1 - v0) / (v1 - v0) * plot["w"],
            delta=0.5)
        self.interp.evaljs(
            "__ctx.__strokes = [];"
            " setSkyTime(%d); flushTimers(); 0" % ts2)
        lines = self._lines()
        self.assertEqual(len(lines), 1,
                         "the line did not move with the sky time")
        self.assertAlmostEqual(
            lines[0]["x"], plot["x"] + (ts2 - v0) / (v1 - v0) * plot["w"],
            delta=0.5)


class TargetHiddenChartTests(unittest.TestCase):
    """A row's show/hide checkbox keeps the target off the airmass
    chart.

    A per-object hidden flag (absent or false = shown) drops the
    target's curve, usable-band fill, transit tick, legend entry, and
    hover tooltip line from the chart (the target is out of every
    panel; the sibling TargetHiddenPanelTests covers the other
    panels); normalizeState keeps the flag only when it is exactly
    true.
    The chart's window is 2026-11-25, a past date, so the red now
    marker never falls in it.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in json.loads(
                re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                          script, re.S).group(1)):
            tz_table.setdefault(o["timezone"], -7)
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__",
                          constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__",
                          json.dumps(json.dumps({}))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";\n0")
        cls.interp.evaljs(script + ";\n0")

    def _set_state(self):
        """Load a two-target Vega + Procyon state at the LBT preset, 2026-11-25."""
        code = (
            "state = normalizeState({ observatory: { name: 'Mount Graham (LBT)',"
            " lat: 32.70131, lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            ' objects: [{name: "Vega", ra: "18:36:56.3", dec: "38:47:01.5"},'
            ' {name: "Procyon", ra: "07:39:23.3", dec: "5:18:14.4"}],'
            " options: { windows: false, bands: false, dusk: false,"
            " calendar: false },"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });")
        self.interp.evaljs(code)

    def _prep(self):
        """Wrap the chart ctx so every stroked path is recorded with its style."""
        self.interp.evaljs(
            " if (!__ctx.__wrapped) {"
            "   __ctx.__wrapped = true; __ctx.__strokes = [];"
            "   __ctx.__texts = [];"
            "   var __ob = __ctx.beginPath, __om = __ctx.moveTo,"
            "       __ol = __ctx.lineTo, __os = __ctx.stroke,"
            "       __of = __ctx.fillText;"
            "   __ctx.beginPath = function () {"
            "     __ctx.__cur = { pts: [] }; __ob.apply(__ctx, arguments); };"
            "   __ctx.moveTo = function (x, y) {"
            "     if (__ctx.__cur) __ctx.__cur.pts.push([x, y]);"
            "     __om.apply(__ctx, arguments); };"
            "   __ctx.lineTo = function (x, y) {"
            "     if (__ctx.__cur) __ctx.__cur.pts.push([x, y]);"
            "     __ol.apply(__ctx, arguments); };"
            "   __ctx.stroke = function () {"
            "     if (__ctx.__cur) {"
            "       __ctx.__cur.style = __ctx.strokeStyle;"
            "       __ctx.__strokes.push(__ctx.__cur); }"
            "     __ctx.__cur = null; __os.apply(__ctx, arguments); };"
            "   __ctx.fillText = function (t, x, y) {"
            "     __ctx.__texts.push([String(t), x, y]);"
            "     __of.apply(__ctx, arguments); }; }"
            " __ctx.__strokes = []; __ctx.__texts = [];"
            " 0")

    def _stroke_colors(self):
        """The set of stroke styles used by the last draw()."""
        strokes = json.loads(self.interp.evaljs(
            "JSON.stringify(__ctx.__strokes)"))
        return set(st["style"] for st in strokes)

    def _legend_texts(self):
        """The rendered legend's texts."""
        return json.loads(self.interp.evaljs(
            "(function () {"
            " var box = $(\"legend\"); var texts = [];"
            " var walk = function (el) {"
            "   if (el.textContent) texts.push(el.textContent);"
            "   (el.children || []).forEach(walk); };"
            " walk(box); return JSON.stringify(texts); })()"))

    def _object_color(self, i):
        return json.loads(self.interp.evaljs(
            "JSON.stringify(state.objects[%d].color)" % i))

    def test_hidden_target_drops_curve_legend_and_hover(self):
        """hidden drops the curve, legend entry, and hover line; clearing it restores them."""
        self._set_state()
        self._prep()
        self.interp.evaljs("__ctx.__strokes = []; draw(); 0")
        texts = self._legend_texts()
        self.assertIn("Vega", texts)
        self.assertIn("Procyon", texts)
        colors = self._stroke_colors()
        self.assertIn(self._object_color(0), colors)
        self.assertIn(self._object_color(1), colors)
        # Hide Procyon: its curve and legend entry vanish, Vega's survive.
        self.interp.evaljs("state.objects[1].hidden = true; __ctx.__strokes = []; draw(); 0")
        texts = self._legend_texts()
        self.assertIn("Vega", texts)
        self.assertNotIn("Procyon", texts)
        colors = self._stroke_colors()
        self.assertIn(self._object_color(0), colors)
        self.assertNotIn(self._object_color(1), colors)
        # The hover line follows: Vega stays, Procyon drops out.
        self.interp.evaljs("updateTooltip({clientX: 100, clientY: 100}); 0")
        tip = json.loads(self.interp.evaljs(
            "JSON.stringify($(\"tooltip\").textContent)"))
        self.assertIn("Vega", tip)
        self.assertNotIn("Procyon", tip)
        # Unhiding restores everything.
        self.interp.evaljs("delete state.objects[1].hidden; __ctx.__strokes = []; draw(); 0")
        texts = self._legend_texts()
        self.assertIn("Procyon", texts)
        self.assertIn(self._object_color(1), self._stroke_colors())

    def test_normalize_state_hidden_flag(self):
        """hidden: true survives normalization; any other value is dropped."""
        base = ("JSON.stringify(normalizeState({ observatory: { name: 'X',"
                " lat: 1, lon: 2,"
                " elevation_m: 0, timezone: 'UTC' },"
                ' objects: [{name: "Vega", ra: "18:36:56.3",'
                ' dec: "38:47:01.5"%s }],'
                " options: {}, time_range: { start:"
                " '2026-11-25T00:00', days: 1 } }).objects[0])")
        self.assertTrue(json.loads(
            self.interp.evaljs(base % " , hidden: true"))["hidden"])
        for junk in ("false", "'x'", "1"):
            got = json.loads(self.interp.evaljs(
                base % (" , hidden: " + junk)))
            self.assertNotIn("hidden", got)


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class TargetHiddenPanelTests(unittest.TestCase):
    """A row's show/hide checkbox keeps the target out of every panel.

    While a target is hidden (its Targets row's checkbox off) it
    drops out of the sky view, the observing windows, the annual
    calendar, the SED, the finding chart, and the Target details; the
    panels' target dropdowns list only the visible targets and a
    selection pointing at a hidden target falls back to the first
    visible one; with every target hidden the panels show an
    all-hidden note instead of data. The state is Vega + Procyon at
    the LBT preset, 2026-11-25, with the panels the tests exercise
    switched on; the targets sit about 11 h apart in RA, so the sky
    test uses local noon, when Vega is up and Procyon below the
    horizon.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in json.loads(
                re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                          script, re.S).group(1)):
            tz_table.setdefault(o["timezone"], -7)
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__",
                          constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__",
                          json.dumps(json.dumps({}))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";" + chr(10) + "0")
        cls.interp.evaljs(
            "for (var __k in __els) {"
            " Object.defineProperty(__els[__k], 'options', {"
            "  get: function () { return this.children; } }); }"
            ";" + chr(10) + "0")
        cls.interp.evaljs(script + ";" + chr(10) + "0")

    def _state(self):
        """Load the two-target Vega + Procyon state with the panels on."""
        self.interp.evaljs(
            "state = normalizeState({ observatory: { name:"
            " 'Mount Graham (LBT)', lat: 32.70131, lon: -109.88906,"
            " elevation_m: 3221.0, timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            ' objects: [{name: "Vega", ra: "18:36:56.3",'
            ' dec: "38:47:01.5"},'
            ' {name: "Procyon", ra: "07:39:23.3", dec: "5:18:14.4"}],'
            " options: { windows: true, calendar: true, sky: true,"
            " finding: true, sed: true, extraInfo: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });")

    def _settle(self):
        for _ in range(10):
            self.interp.evaljs("0")

    def _opts(self, sel_id):
        return json.loads(self.interp.evaljs(
            "JSON.stringify(Array.prototype.map.call("
            "$('%s').options, function (o) { return o.value; }))"
            % sel_id))

    def _inner(self, el_id):
        return json.loads(self.interp.evaljs(
            "JSON.stringify($('%s').__innerHTML)" % el_id))

    def _cleartexts(self):
        self.interp.evaljs(
            "if (!__ctx.__wrappedSky) {"
            " __ctx.__wrappedSky = true; __ctx.__texts = [];"
            " var __of = __ctx.fillText;"
            " __ctx.fillText = function (t, x, y) {"
            "   __ctx.__texts.push(String(t));"
            "   __of.apply(__ctx, arguments); }; }"
            " __ctx.__texts = []; 0")

    def _texts(self):
        return json.loads(self.interp.evaljs("JSON.stringify(__ctx.__texts)"))

    def _alt(self, i):
        return self.interp.evaljs(
            "(function (i) { var ms = skyTimeMs();"
            " var c = objCoords(state.objects[i], ms);"
            " var tt = precessIcrsToTete(c.raDeg, c.dec,"
            " jdFromUtcMs(ms)); return altitude(tt.raDeg / 15, tt.dec,"
            " jdFromUtcMs(ms), state.observatory.lat,"
            " state.observatory.lon); })(%d)" % i)

    def test_dropdowns_exclude_hidden_and_fallback(self):
        """A hidden target leaves every panel's target dropdown, and a
        saved selection pointing at it falls back to the first visible
        target while a saved all is kept."""
        self._state()
        self.interp.evaljs("renderTargets(); 0")
        for sel in ("windows-target", "calendar-target",
                    "finding-target", "sed-target"):
            self.assertIn("1", self._opts(sel))
        self.interp.evaljs(
            "state.options.windowsTarget = '1';"
            " state.objects[1].hidden = true;"
            " renderTargets(); 0")
        for sel in ("windows-target", "calendar-target",
                    "finding-target"):
            opts = self._opts(sel)
            self.assertNotIn("1", opts)
            self.assertIn("0", opts)
            self.assertIn("all", opts)
        sed_opts = self._opts("sed-target")
        self.assertNotIn("1", sed_opts)
        self.assertIn("separate", sed_opts)
        self.assertIn("together", sed_opts)
        self.assertEqual(json.loads(self.interp.evaljs(
            "JSON.stringify(state.options.windowsTarget)")), "0")
        self.interp.evaljs(
            "state.options.calendarTarget = 'all'; renderTargets(); 0")
        self.assertEqual(json.loads(self.interp.evaljs(
            "JSON.stringify(state.options.calendarTarget)")), "all")
        # Unhiding puts Procyon back in the dropdowns.
        self.interp.evaljs(
            "delete state.objects[1].hidden; renderTargets(); 0")
        self.assertIn("1", self._opts("windows-target"))

    def test_summary_calendar_skip_hidden(self):
        """The observing-windows and annual-calendar panels list only
        the visible targets, and the any-target union shrinks to them
        (also proving the cache key includes the hidden flag)."""
        self._state()
        self.interp.evaljs(
            "state.options.windowsTarget = 'all';"
            " state.options.calendarTarget = 'all';"
            " state.objects[1].hidden = true;"
            " renderSummary(); renderCalendar(); 0")
        self.assertIn("Vega", self._inner("summary"))
        self.assertNotIn("Procyon", self._inner("summary"))
        self.assertIn("Vega", self._inner("calendar"))
        self.assertNotIn("Procyon", self._inner("calendar"))
        anyH_hidden = self.interp.evaljs("summaryData().anyH")
        self.interp.evaljs("delete state.objects[1].hidden; 0")
        self.assertLess(anyH_hidden, self.interp.evaljs("summaryData().anyH"))

    def test_sky_view_hides_target(self):
        """The sky view draws only the visible targets."""
        self._state()
        # Local noon on the 25th: Vega is up, Procyon below the
        # horizon (while visible, each still draws: Vega as a
        # solid marker, Procyon as a ghost at the next horizon
        # crossing).
        self.interp.evaljs("setSkyTime(startUtcMs() + 12 * 3600000); 0")
        self.assertGreater(self._alt(0), 0)
        self.assertLess(self._alt(1), 0)
        self.interp.evaljs("drawSky(); 0")
        self._settle()
        self.assertTrue(self.interp.evaljs("SKY_CONSTELLATIONS !== null"))
        self._cleartexts()
        self.interp.evaljs("drawSky(); 0")
        self.assertIn("Vega", self._texts())
        self.assertIn("Procyon", self._texts())
        # Hide Vega: its marker and label vanish entirely.
        self.interp.evaljs("state.objects[0].hidden = true; 0")
        self._cleartexts()
        self.interp.evaljs("drawSky(); 0")
        self.assertNotIn("Vega", self._texts())
        # Unhiding puts Vega back.
        self.interp.evaljs("delete state.objects[0].hidden; 0")
        self._cleartexts()
        self.interp.evaljs("drawSky(); 0")
        self.assertIn("Vega", self._texts())

    def test_sed_panel_hides_target(self):
        """The SED panel lists and plots only the visible targets, and
        a stale selection pointing at a hidden target falls back to
        the first visible one."""
        self._state()
        self.interp.evaljs(
            "state.objects[0].fluxes = { J: { value: -0.177 },"
            " W4: { value: 1.0 } };"
            " state.objects[1].fluxes = { J: { value: -0.3 } };"
            " state.objects[1].hidden = true;"
            " state.options.sedUnits = 'flux'; 0")
        self.interp.evaljs(
            "state.options.sedTarget = 'separate'; updateSedPanel(); 0")
        self._settle()
        self.assertEqual(self.interp.evaljs("sedSeparateSections.length"), 1)
        self.assertEqual(self.interp.evaljs("sedSeparateOpts.length"), 1)
        self.assertEqual(json.loads(self.interp.evaljs(
            "JSON.stringify(sedSeparateSections[0].label)")), "Vega")
        self.interp.evaljs(
            "state.options.sedTarget = 'together'; updateSedPanel(); 0")
        self._settle()
        labels = json.loads(self.interp.evaljs(
            "JSON.stringify(($('sed-chart').__sedPts || [])"
            ".map(function (p) { return p.label; }))"))
        self.assertEqual(labels, ["Vega"])
        # A stale single selection pointing at the hidden target
        # falls back to the first visible one.
        self.interp.evaljs(
            "state.options.sedTarget = '1'; updateSedPanel(); 0")
        self._settle()
        note = json.loads(self.interp.evaljs(
            "JSON.stringify($('sed-units-note').textContent)"))
        self.assertIn("W4 (Vega)", note)
        self.assertNotIn("Procyon", note)

    def test_finding_all_hides_target(self):
        """The All targets finding chart builds one row per visible
        target, each pointed at its own object."""
        self._state()
        populate = (
            "var size = findingCanvasSize();"
            "var q = findingQueryRadius(7.5, size);"
            "for (var t = 0; t < state.objects.length; t++) {"
            " var c = objCoords(state.objects[t], Date.now());"
            " findingCache[c.raDeg.toFixed(4) + ',' + c.dec.toFixed(4)"
            "   + ',' + q.toFixed(1)] = {"
            "   rows: [{ name: 'TGS' + t, raDeg: c.raDeg, dec: c.dec,"
            "           v: 0.5 }], count: 1 }; }")
        self.interp.evaljs(
            "$('finding-target').value = 'all';"
            "$('finding-zoom').value = '1000';"
            "var oc = document.createElement;"
            "document.createElement = function (tag) {"
            " var el = oc(tag);"
            " if (String(tag).toLowerCase() === 'canvas')"
            "   el.getContext = function () { return __ctx; };"
            " return el; };"
            + populate +
            "state.objects[1].hidden = true;"
            "updateFindingChart(); 0")
        self.assertEqual(self.interp.evaljs("findingRowSlots.length"), 1)
        self.assertEqual(json.loads(self.interp.evaljs(
            "JSON.stringify(findingRowSlots[0].hover.label)")), "Vega")
        # Unhiding restores the second row, pointed at Procyon.
        self.interp.evaljs(
            "delete state.objects[1].hidden; " + populate +
            "updateFindingChart(); 0")
        self.assertEqual(self.interp.evaljs("findingRowSlots.length"), 2)
        self.assertEqual(json.loads(self.interp.evaljs(
            "JSON.stringify(findingRowSlots[1].hover.label)")), "Procyon")

    def test_target_details_hide(self):
        """The Target details window lists only the visible targets."""
        self._state()
        self.interp.evaljs(
            "state.objects[1].hidden = true; renderTargetDetails(); 0")
        html = self._inner("target-details")
        self.assertIn("Vega", html)
        self.assertNotIn("Procyon", html)

    def test_all_hidden_notes(self):
        """With every target hidden the panels show an all-hidden note
        and the dropdowns keep only the All targets choices."""
        self._state()
        self.interp.evaljs(
            "state.objects[0].hidden = true;"
            " state.objects[1].hidden = true;"
            " renderTargets(); 0")
        for sel in ("windows-target", "calendar-target",
                    "finding-target"):
            self.assertEqual(self._opts(sel), ["all"])
        self.assertEqual(self._opts("sed-target"),
                         ["separate", "together"])
        self.interp.evaljs("renderSummary(); renderCalendar(); 0")
        self.assertIn("All targets are hidden", self._inner("summary"))
        self.assertIn("All targets are hidden", self._inner("calendar"))
        self.interp.evaljs(
            "$('finding-target').value = 'all'; updateFindingChart(); 0")
        self.assertIn("All targets are hidden", json.loads(
            self.interp.evaljs(
                "JSON.stringify($('finding-status').textContent)")))
        self.assertEqual(json.loads(self.interp.evaljs(
            "JSON.stringify($('finding-rows').style.display)")), "none")
        self.assertEqual(json.loads(self.interp.evaljs(
            "JSON.stringify($('finding-panes').style.display)")), "")
        self.interp.evaljs("updateSedPanel(); 0")
        self.assertIn("All targets are hidden", json.loads(
            self.interp.evaljs(
                "JSON.stringify($('sed-status').textContent)")))
        self.interp.evaljs("renderTargetDetails(); 0")
        self.assertIn("No targets to list", self._inner("target-details"))

class NowMarkerLiveTests(unittest.TestCase):
    """The chart's now marker tracks the current time live.

    draw() arms the now tick: while the current time lies in the view
    window, a fast redraw fires once a second, so the red marker moves
    with real time without any interaction; while it lies before the
    window, a wake fires at most once a minute until it enters; the
    tick stops once the current time is past the window's end, and
    every draw re-arms it to match. The stub's timers ignore their
    delays, so flushTimers drives the tick (each round re-fires a
    re-armed one), and the chart's own canvas traffic is recorded
    through the ctx wrappers (the now marker is the only full-height
    #ef4444 stroke the chart draws).
    """

    COLOR = "#ef4444"
    NOW = int(datetime(2026, 11, 25, 19, 0,
                       tzinfo=timezone.utc).timestamp() * 1000)

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in json.loads(
                re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                          script, re.S).group(1)):
            tz_table.setdefault(o["timezone"], -7)
        om_body = json.loads(json.dumps({
            "latitude": 32.70131, "longitude": -109.88906,
            "timezone": "America/Phoenix", "timezone_abbreviation": "MST",
            "utc_offset_seconds": -25200, "elevation": 3221.0,
            "generationtime_ms": 0.1, "hourly_units": {},
            "hourly": {"time": [], "cloud_cover": [],
                       "precipitation_probability": []},
        }))
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__",
                          constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__",
                          json.dumps(json.dumps(om_body))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";\n0")
        cls.interp.evaljs(script + ";\n0")

    def _set_state(self, start="2026-11-25T00:00", days=1.0):
        """Load a one-target Vega state at the LBT preset (MST, UTC-7)."""
        code = (
            "state = normalizeState({ observatory: { name: 'Mount Graham (LBT)',"
            " lat: 32.70131, lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            ' objects: [{name: "Vega", ra: "18:36:56.3", dec: "38:47:01.5"}],'
            " options: { windows: false, bands: false, dusk: false,"
            " calendar: false },"
            " time_range: { start: '%s', days: %s } });"
            % (start, days))
        self.interp.evaljs(code)

    def _pin(self, ms):
        """Pin the clock at the given epoch ms."""
        self.interp.evaljs("Date.now = function () { return %d; }; 0" % ms)

    def _prep(self):
        """Wrap the chart ctx to record every stroked path (fresh list)."""
        self.interp.evaljs(
            " if (!__ctx.__wrapped) {"
            "   __ctx.__wrapped = true; __ctx.__strokes = [];"
            "   var __ob = __ctx.beginPath, __om = __ctx.moveTo,"
            "       __ol = __ctx.lineTo, __os = __ctx.stroke;"
            "   __ctx.beginPath = function () {"
            "     __ctx.__cur = { pts: [] }; __ob.apply(__ctx, arguments); };"
            "   __ctx.moveTo = function (x, y) {"
            "     if (__ctx.__cur) __ctx.__cur.pts.push([x, y]);"
            "     __om.apply(__ctx, arguments); };"
            "   __ctx.lineTo = function (x, y) {"
            "     if (__ctx.__cur) __ctx.__cur.pts.push([x, y]);"
            "     __ol.apply(__ctx, arguments); };"
            "   __ctx.stroke = function () {"
            "     if (__ctx.__cur) {"
            "       __ctx.__cur.style = __ctx.strokeStyle;"
            "       __ctx.__strokes.push(__ctx.__cur); }"
            "     __ctx.__cur = null; __os.apply(__ctx, arguments); }; }"
            " __ctx.__strokes = []; 0")

    def _marker(self):
        """The most recent full-height COLOR vertical, or None."""
        strokes = json.loads(self.interp.evaljs(
            "JSON.stringify(__ctx.__strokes)"))
        plot = json.loads(self.interp.evaljs(
            "JSON.stringify({ x: lastPlot.x, y: lastPlot.y,"
            " w: lastPlot.w, h: lastPlot.h })"))
        v0 = self.interp.evaljs("startUtcMs()")
        v1 = self.interp.evaljs("endUtcMs()")
        for st in reversed(strokes):
            if st["style"] != self.COLOR:
                continue
            pts = st["pts"]
            if len(pts) == 2 and pts[0][0] == pts[1][0] and \
                    pts[0][1] == plot["y"] and pts[1][1] == plot["y"] + plot["h"]:
                return {"x": pts[0][0], "plot": plot, "v0": v0, "v1": v1}
        return None

    def _want_x(self, plot, v0, v1, ms):
        """The marker's x for the given time in the given window."""
        return plot["x"] + (ms - v0) / (v1 - v0) * plot["w"]

    def test_now_marker_moves_with_live_tick(self):
        """One-second ticks move the marker; each firing re-arms it."""
        self._pin(self.NOW)
        self._set_state()
        self._prep()
        self.interp.evaljs("draw(); 0")
        m0 = self._marker()
        self.assertIsNotNone(m0)
        self.assertAlmostEqual(m0["x"], self._want_x(
            m0["plot"], m0["v0"], m0["v1"], self.NOW), delta=0.5)
        later = self.NOW + 2000
        self.interp.evaljs(
            "__ctx.__strokes = [];"
            " Date.now = function () { return %d; }; flushTimers(); 0"
            % later)
        m1 = self._marker()
        self.assertIsNotNone(m1, "the tick never redrew the marker")
        self.assertAlmostEqual(m1["x"], self._want_x(
            m1["plot"], m1["v0"], m1["v1"], later), delta=0.5)
        latest = self.NOW + 4000
        self.interp.evaljs(
            "__ctx.__strokes = [];"
            " Date.now = function () { return %d; }; flushTimers(); 0"
            % latest)
        m2 = self._marker()
        self.assertIsNotNone(m2, "the tick did not re-arm after firing")
        self.assertAlmostEqual(m2["x"], self._want_x(
            m2["plot"], m2["v0"], m2["v1"], latest), delta=0.5)

    def test_wake_before_window(self):
        """Before the window, wakes redraw but never draw the marker."""
        self._pin(self.NOW)
        self._set_state(start="2026-11-25T14:00")
        self._prep()
        self.interp.evaljs("draw(); 0")
        self.assertIsNone(self._marker())
        self.interp.evaljs("flushTimers(); 0")
        self.assertIsNone(self._marker(),
                          "the marker appeared before the window starts")
        later = int(datetime(2026, 11, 25, 21, 30,
                             tzinfo=timezone.utc).timestamp() * 1000)
        self.interp.evaljs(
            "__ctx.__strokes = [];"
            " Date.now = function () { return %d; }; flushTimers(); 0"
            % later)
        m1 = self._marker()
        self.assertIsNotNone(m1, "the marker never appeared after it entered")
        self.assertAlmostEqual(m1["x"], self._want_x(
            m1["plot"], m1["v0"], m1["v1"], later), delta=0.5)

    def test_stops_after_window(self):
        """Past the window's end, the tick stops; no marker on re-entry."""
        self._pin(self.NOW + 2 * 86400 * 1000)
        self._set_state()
        self._prep()
        self.interp.evaljs("draw(); 0")
        self.assertIsNone(self._marker())
        self.interp.evaljs("flushTimers(); 0")
        self.assertIsNone(self._marker())
        self.interp.evaljs(
            "__ctx.__strokes = [];"
            " Date.now = function () { return %d; }; flushTimers(); 0"
            % self.NOW)
        self.assertIsNone(self._marker(),
                          "a stopped tick redrew the marker on re-entry")


class PaCurveTests(unittest.TestCase):
    """The parallactic angle curve mode.

    With state.options.curve set to "pa", the chart draws each
    target's parallactic angle against time on the left axis,
    spanning -180 to +180 degrees, with the right axis and its
    labels omitted; the curve breaks where the angle wraps, and
    the Moon curve reads its angle from the same formula. The
    default stays airmass, so existing states are unaffected.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in json.loads(
                re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                          script, re.S).group(1)):
            tz_table.setdefault(o["timezone"], -7)
        om_body = json.loads(json.dumps({
            "latitude": 32.70131, "longitude": -109.88906,
            "timezone": "America/Phoenix", "timezone_abbreviation": "MST",
            "utc_offset_seconds": -25200, "elevation": 3221.0,
            "generationtime_ms": 0.1, "hourly_units": {},
            "hourly": {"time": [], "cloud_cover": [],
                       "precipitation_probability": []},
        }))
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__",
                          json.dumps(json.dumps(om_body))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";\n0")
        cls.interp.evaljs(script + ";\n0")

    def _set_state(self, days=1.0):
        """Load a one-target Vega state at the LBT preset, curve pa."""
        code = (
            "state = normalizeState({ observatory: { name: 'Mount Graham (LBT)',"
            " lat: 32.70131, lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            ' objects: [{name: "Vega", ra: "18:36:56.3", dec: "38:47:01.5"}],'
            " options: { windows: false, bands: false, dusk: false,"
            ' calendar: false, curve: "pa" },'
            " time_range: { start: '2026-11-25T00:00', days: " + str(days)
            + " } });")
        self.interp.evaljs(code)

    def _ref_pa_deg(self, ms, lon_deg, tet_ra_deg, tet_dec_deg):
        """astropy's parallactic angle in degrees at the given UTC ms.

        The hour angle is the mean sidereal time minus the target's
        right ascension in the TETE frame of date.

        Parameters
        ----------
        ms : float
            Time in epoch ms, UTC.
        lon_deg : float
            Observer longitude in degrees, positive east.
        tet_ra_deg : float
            Target right ascension in degrees, TETE frame.
        tet_dec_deg : float
            Target declination in degrees, TETE frame.
        """
        t = Time(ms / 86400000 + 2440587.5, format="jd")
        ha = (t.sidereal_time("mean", longitude=lon_deg * u.deg)
              - tet_ra_deg * u.deg).to_value(u.deg)
        return _enu_parallactic_deg(math.radians(ha), LBT.lat, tet_dec_deg)

    def test_normalize_state_accepts_pa(self):
        """curve "pa" survives normalizeState; an unknown curve resets."""
        expr = ("normalizeState({ observatory: { name: 'X', lat: 1, lon: 2,"
                ' elevation_m: 0, timezone: \'UTC\' },'
                ' objects: [{name: "Vega", ra: "18:36:56.3",'
                ' dec: "38:47:01.5"}],'
                " options: { curve: '%s' },"
                " time_range: { start: '2026-11-25T00:00', days: 1 } }"
                ").options.curve")
        self.assertEqual(self.interp.evaljs(expr % "pa"), "pa")
        self.assertEqual(self.interp.evaljs(expr % "bogus"), "airmass")

    def test_pa_axis_labels_and_no_right_axis(self):
        """Left axis carries the -180..180 labels and title; no right degree label."""
        self._set_state()
        self.interp.evaljs(
            "__ctx.__texts = []; var __origFillText = __ctx.fillText;"
            " __ctx.fillText = function (s, x, y) {"
            "   __ctx.__texts.push([String(s), x, y]);"
            "   __origFillText.apply(__ctx, arguments); }; 0")
        self.interp.evaljs("draw(); 0")
        texts = json.loads(self.interp.evaljs("JSON.stringify(__ctx.__texts)"))
        plot = json.loads(self.interp.evaljs(
            "JSON.stringify({ x: lastPlot.x, y: lastPlot.y,"
            " w: lastPlot.w, h: lastPlot.h })"))
        left = [t for t, x, y in texts if x < plot["x"] + 10]
        for lab in ("-180\u00b0", "-90\u00b0", "0\u00b0",
                    "90\u00b0", "180\u00b0"):
            self.assertIn(lab, left)
        self.assertIn("Parallactic angle", left)
        right = [t for t, x, y in texts
                 if x >= plot["x"] + plot["w"] - 2 and "\u00b0" in t]
        self.assertEqual(right, [])

    def test_pa_curve_matches_reference(self):
        """Drawn PA values match astropy's PA within 3 deg, both paths."""
        # Runs twice: a one-hour view computes the curve exactly, a
        # one-day view reads it from the shared grid. Each captured
        # lineTo endpoint maps exactly onto its sample time, so the
        # tolerance covers only the core's astrophysics relative to
        # astropy (Meeus GMST, the precession fit).
        for days in (1.0 / 24.0, 1.0):
            self._set_state(days=days)
            self.interp.evaljs(
                "__ctx.__segs = []; __ctx.lineTo = function () {};"
                " var __origLineTo = __ctx.lineTo;"
                " __ctx.lineTo = function (x, y) {"
                "   if (__ctx.strokeStyle === (state.objects[0].color || PALETTE[0]))"
                "     __ctx.__segs.push([x, y]);"
                "   __origLineTo.apply(__ctx, arguments); }; 0")
            self.interp.evaljs("draw(); 0")
            segs = json.loads(self.interp.evaljs("JSON.stringify(__ctx.__segs)"))
            plot = json.loads(self.interp.evaljs(
                "JSON.stringify({ x: lastPlot.x, y: lastPlot.y,"
                " w: lastPlot.w, h: lastPlot.h })"))
            v0 = self.interp.evaljs("startUtcMs()")
            v1 = self.interp.evaljs("endUtcMs()")
            self.assertGreater(len(segs), 100)
            for px, py in segs:
                ms = v0 + (px - plot["x"]) / plot["w"] * (v1 - v0)
                t = Time(ms / 86400000 + 2440587.5, format="jd")
                tet = VEGA.transform_to(TETE(obstime=t))
                ref = self._ref_pa_deg(ms, LBT.lon, tet.ra.deg, tet.dec.deg)
                val = -180 + (1 - (py - plot["y"]) / plot["h"]) * 360
                dq = abs(val - ref) % 360
                self.assertLess(
                    min(dq, 360 - dq), 3.0,
                    msg=(days, round(ms / 3600000, 3), round(val, 3),
                         round(ref, 3)))

    def test_grid_carries_parallactic_angle(self):
        """The grid's pa arrays equal the exact per-sample parallacticAngle."""
        self._set_state(days=3.0)
        self.interp.evaljs("g = ensureAstroGrid(); 0")
        idxs = [0, 137, 274, 2000, 4320]
        rows = json.loads(self.interp.evaljs(
            "JSON.stringify((function () {"
            " var out = []; var obj = state.objects[0];"
            " var obs = state.observatory; var jds = %s;"
            " for (var i = 0; i < jds.length; i++) {"
            "  var ms = g.t[jds[i]]; var jd = jdFromUtcMs(ms);"
            "  var c = objCoords(obj, ms);"
            "  var tt = precessIcrsToTete(c.raDeg, c.dec, jd);"
            "  var m = moonTopocentric(jd, obs.lat, obs.lon,"
            "   obs.elevation_m);"
            "  out.push([g.targets[0].pa[jds[i]],"
            "   parallacticAngle(tt.raDeg / 15, tt.dec, jd,"
            "    obs.lat, obs.lon),"
            "   g.moon.pa[jds[i]],"
            "   parallacticAngle(m.raH, m.dec, jd, obs.lat, obs.lon)]);"
            " }"
            " return out; })())" % json.dumps(idxs)))
        for grid_pa, exact_pa, grid_m, exact_m in rows:
            self.assertAlmostEqual(grid_pa, exact_pa, places=6)
            self.assertAlmostEqual(grid_m, exact_m, places=6)


class AstroGridCacheTests(unittest.TestCase):
    """The chart's astronomy is computed once per state and cached.

    ensureAstroGrid precomputes each target's altitude and azimuth,
    the Moon's altitude and azimuth, and the Sun's 0/-6/-12/-18 deg
    crossings over the full time range; draw() and summaryData() read
    the grid instead of recomputing the astronomy on every redraw, so
    a redraw after a view change costs almost nothing. The grid is
    rebuilt only when its key (range, observatory, targets) changes.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in json.loads(
                re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                          script, re.S).group(1)):
            tz_table.setdefault(o["timezone"], -7)
        om_body = json.loads(json.dumps({
            "latitude": 32.70131, "longitude": -109.88906,
            "timezone": "America/Phoenix", "timezone_abbreviation": "MST",
            "utc_offset_seconds": -25200, "elevation": 3221.0,
            "generationtime_ms": 0.1, "hourly_units": {},
            "hourly": {"time": [], "cloud_cover": [],
                       "precipitation_probability": []},
        }))
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__",
                          json.dumps(json.dumps(om_body))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";" + chr(10) + "0")
        cls.interp.evaljs(script + ";" + chr(10) + "0")

    def _set_state(self, days=3.0, start="2026-11-20T00:00"):
        """Three targets at the LBT preset over the given range."""
        code = (
            "state = normalizeState({ observatory: { name: 'Mount Graham (LBT)',"
            " lat: 32.70131, lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix', preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps([
                {"name": "Vega", "ra": "18:36:56.3", "dec": "38:47:01.5"},
                {"name": "Sirius", "ra": "06:45:08.9",
                 "dec": "-16:42:58.0"},
                {"name": "M31", "ra": "00:42:44.3", "dec": "+41:16:07.5"},
            ]) + ","
            " options: { windows: true, bands: true, moon: true,"
            ' weather: false, curve: "airmass" },'
            " time_range: { start: '" + start + "', days: "
            + repr(days) + " } });"
        )
        self.interp.evaljs(code)

    def _instrument(self):
        """Count objCoords and moonTopocentric calls.

        The dukpy interpreter is shared across this class's tests, so
        the wrap is applied once and then no-ops.
        """
        self.interp.evaljs(
            "if (typeof __calls === 'undefined') {"
            "  var __calls = { objCoords: 0, moonTopocentric: 0 };"
            "  var __oc = objCoords, __mt = moonTopocentric;"
            "  objCoords = function () {"
            "    __calls.objCoords++; return __oc.apply(null, arguments); };"
            "  moonTopocentric = function () {"
            "    __calls.moonTopocentric++; return __mt.apply(null,"
            "    arguments); };"
            " } 0")

    def _calls(self):
        return json.loads(self.interp.evaljs("JSON.stringify(__calls)"))

    def test_redraw_reuses_the_grid(self):
        """A second draw at the same state recomputes almost nothing.

        The first draw is a full draw and builds the grid; the second
        is the fast pan path that drawNow uses, which skips the
        summary and calendar, so the only objCoords calls are the
        per-target transit ticks and there are no moonTopocentric
        calls at all.
        """
        self._instrument()
        self._set_state()
        self.interp.evaljs("draw(); 0")
        base = self._calls()
        self.interp.evaljs("draw(true); 0")
        after = self._calls()
        self.assertLessEqual(after["objCoords"] - base["objCoords"], 3,
                             "second draw should use at most the transit "
                             "tick's per-target objCoords calls")
        self.assertEqual(after["moonTopocentric"] - base["moonTopocentric"],
                         0, "second draw should take the Moon curve from "
                            "the grid")

    def test_state_change_rebuilds_the_grid(self):
        """Changing the time range invalidates the grid."""
        self._instrument()
        self._set_state()
        self.interp.evaljs("draw(); 0")
        base = self._calls()
        self._set_state(days=2.0)
        self.interp.evaljs("draw(); 0")
        after = self._calls()
        self.assertGreater(after["objCoords"] - base["objCoords"], 3,
                           "a new range must rebuild the target grid")
        self.assertGreater(
            after["moonTopocentric"] - base["moonTopocentric"], 0,
            "a new range must rebuild the Moon grid")

    def test_grid_sample_matches_exact_astronomy(self):
        """gridArrSample agrees with the exact altitude at grid times."""
        self._set_state()
        self.interp.evaljs("ensureAstroGrid(); 0")
        pairs = json.loads(self.interp.evaljs(
            "JSON.stringify((function () {"
            "  var grid = astroGrid, obs = state.observatory, out = [];"
            "  for (var i = 0; i < 5; i++) {"
            "    var k = Math.floor(i * grid.n / 5), ms = grid.t[k];"
            "    var jd = jdFromUtcMs(ms);"
            "    var c = objCoords(state.objects[0], ms);"
            "    var tt = precessIcrsToTete(c.raDeg, c.dec, jd);"
            "    out.push([gridArrSample(grid, grid.targets[0].alt, ms),"
            "              horizonCoords(tt.raDeg / 15, tt.dec, jd, obs.lat,"
            "              obs.lon).alt]);"
            "  }"
            "  return out;"
            "})())"))
        for approx, exact in pairs:
            self.assertAlmostEqual(approx, exact, delta=0.01)

    def test_grid_sun_matches_core(self):
        """Grid sun shading and twilight agree with the core within 2 s."""
        self._set_state()
        self.interp.evaljs("draw(); 0")
        res = json.loads(self.interp.evaljs(
            "JSON.stringify((function () {"
            "  var vr = viewRange(), obs = state.observatory;"
            "  return {"
            "    gsh: gridSunShading(vr.t0, vr.t1)"
            "      .map(function (r) { return [r[0], r[2]]; }),"
            "    csh: sunShading(vr.t0, vr.t1, obs.lat, obs.lon)"
            "      .map(function (r) { return [r[0], r[2]]; }),"
            "    gtw: gridTwilightEvents(vr.t0, vr.t1, -6),"
            "    ctw: twilightEvents(vr.t0, vr.t1, obs.lat, obs.lon, -6)"
            "  };"
            "})())"))
        self.assertEqual(len(res["gsh"]), len(res["csh"]))
        for g, c in zip(res["gsh"], res["csh"]):
            self.assertEqual(g[1], c[1])
            self.assertAlmostEqual(g[0], c[0], delta=2000)
        self.assertEqual(len(res["gtw"]), len(res["ctw"]))
        for g, c in zip(res["gtw"], res["ctw"]):
            self.assertAlmostEqual(g, c, delta=2000)

    def test_grid_moon_rise_set_matches_core(self):
        """gridMoonRiseSet agrees with moonRiseSet over three days."""
        self._set_state()
        self.interp.evaljs("ensureAstroGrid(); 0")
        rows = json.loads(self.interp.evaljs(
            "JSON.stringify((function () {"
            "  var obs = state.observatory, out = [];"
            "  var s = startUtcMs(), e = endUtcMs();"
            "  for (var day = 0; day < 3; day++) {"
            "    var d0 = s + day * 86400000, d1 = d0 + 86400000;"
            "    if (d1 > e) d1 = e;"
            "    out.push([gridMoonRiseSet(d0, d1),"
            "              moonRiseSet(d0, d1, obs.lat, obs.lon,"
            "              obs.elevation_m)]);"
            "  }"
            "  return out;"
            "})())"))
        saw_crossing = False
        for g, c in rows:
            for key in ("rise", "set"):
                if c[key] is None:
                    self.assertIsNone(g[key])
                else:
                    saw_crossing = True
                    self.assertIsNotNone(g[key])
                    self.assertAlmostEqual(g[key], c[key], delta=2000)
            self.assertEqual(g["upAll"], c["upAll"])
            self.assertEqual(g["downAll"], c["downAll"])
        self.assertTrue(saw_crossing,
                        "the test days should include a Moon rise or set")

    def test_summary_data_is_memoized(self):
        """summaryData recomputes only when its state changes.

        A second call at the same state returns the stored object and
        recomputes no astronomy; a changed range invalidates the memo
        and the data is recomputed.
        """
        self._instrument()
        self._set_state(days=365.0)
        self.interp.evaljs("var s0 = summaryData(); 0")
        base = self._calls()
        self.interp.evaljs("var s1 = summaryData(); 0")
        after = self._calls()
        self.assertTrue(self.interp.evaljs("s1 === s0"),
                        "the unchanged state must return the stored "
                        "summary data")
        self.assertEqual(after["objCoords"] - base["objCoords"], 0,
                         "the stored summary must not re-sample the sky")
        self._set_state(days=364.0)
        self.interp.evaljs("var s2 = summaryData(); 0")
        final = self._calls()
        self.assertFalse(self.interp.evaljs("s2 === s0"),
                         "a changed range must recompute the summary")
        self.assertGreater(final["objCoords"] - after["objCoords"], 0,
                           "the recomputed summary must sample the sky")


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class PanelTargetSelectTests(unittest.TestCase):
    """The observing-windows, annual-calendar and finding-chart panels
    pick their target with a dropdown: the first target by default,
    any other target, or all of them."""

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__",
                          json.dumps(json.dumps({}))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";" + chr(10) + "0")
        cls.interp.evaljs(
            "for (var __k in __els) {"
            " Object.defineProperty(__els[__k], 'options', {"
            "  get: function () { return this.children; } }); }"
            ";" + chr(10) + "0")
        cls.interp.evaljs(script + ";" + chr(10) + "0")

    def _two_targets(self, options):
        """Load a two-target state at the LBT preset."""
        self.interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps([
                {"name": "TGAlpha", "ra": "279.2347", "dec": "38.7837"},
                {"name": "TGBravo", "ra": "101.2872", "dec": "-16.7161"}]) + ","
            " options: " + json.dumps(options) + ","
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });")

    def _inner(self, sel):
        return json.loads(self.interp.evaljs(
            "JSON.stringify($('%s').__innerHTML)" % sel))

    def test_dropdowns_present(self):
        """The page carries the windows and calendar target selects."""
        self.assertIn('<select id="windows-target">', self.page)
        self.assertIn('<select id="calendar-target">', self.page)
        self.assertIn('<select id="finding-target">', self.page)

    def test_options_default_and_clamp(self):
        """normalizeState defaults the panel target selections to the
        first target, keeps a valid choice, and clamps a stale index.

        The SED panel's All targets choices ("separate" and
        "together") are kept only for sedTarget: the windows and
        calendar selections clamp them to the first target, and the
        SED selection clamps a plain "all".
        """
        self._two_targets({})
        got = json.loads(self.interp.evaljs(
            "JSON.stringify({ w: state.options.windowsTarget,"
            " c: state.options.calendarTarget,"
            " s: state.options.sedTarget })"))
        self.assertEqual(got, {"w": "0", "c": "0", "s": "0"})
        self._two_targets({"windowsTarget": "5", "calendarTarget": "all",
                           "sedTarget": "9"})
        got = json.loads(self.interp.evaljs(
            "JSON.stringify({ w: state.options.windowsTarget,"
            " c: state.options.calendarTarget,"
            " s: state.options.sedTarget })"))
        self.assertEqual(got, {"w": "0", "c": "all", "s": "0"})
        self._two_targets({"windowsTarget": "1"})
        self.assertEqual(self.interp.evaljs("state.options.windowsTarget"),
                         "1")
        self._two_targets({"sedTarget": "separate"})
        self.assertEqual(self.interp.evaljs("state.options.sedTarget"),
                         "separate")
        self._two_targets({"sedTarget": "together"})
        self.assertEqual(self.interp.evaljs("state.options.sedTarget"),
                         "together")
        self._two_targets({"windowsTarget": "separate",
                           "calendarTarget": "together",
                           "sedTarget": "all"})
        got = json.loads(self.interp.evaljs(
            "JSON.stringify({ w: state.options.windowsTarget,"
            " c: state.options.calendarTarget,"
            " s: state.options.sedTarget })"))
        self.assertEqual(got, {"w": "0", "c": "0", "s": "0"})

    def test_windows_panel_filters_targets(self):
        """renderSummary lists only the selected target by default."""
        self._two_targets({"windows": True})
        self.interp.evaljs("renderSummary();")
        html = self._inner("summary")
        self.assertIn("TGAlpha", html)
        self.assertNotIn("TGBravo", html)
        self.interp.evaljs(
            "state.options.windowsTarget = '1'; renderSummary();")
        html = self._inner("summary")
        self.assertIn("TGBravo", html)
        self.assertNotIn("TGAlpha", html)
        self.interp.evaljs(
            "state.options.windowsTarget = 'all'; renderSummary();")
        html = self._inner("summary")
        self.assertIn("TGAlpha", html)
        self.assertIn("TGBravo", html)

    def test_calendar_panel_filters_targets(self):
        """renderCalendar shows only the selected target by default."""
        self._two_targets({"calendar": True})
        self.interp.evaljs("renderCalendar();")
        html = self._inner("calendar")
        self.assertIn("TGAlpha", html)
        self.assertNotIn("TGBravo", html)
        self.interp.evaljs(
            "state.options.calendarTarget = '1'; renderCalendar();")
        html = self._inner("calendar")
        self.assertIn("TGBravo", html)
        self.assertNotIn("TGAlpha", html)
        self.interp.evaljs(
            "state.options.calendarTarget = 'all'; renderCalendar();")
        html = self._inner("calendar")
        self.assertIn("TGAlpha", html)
        self.assertIn("TGBravo", html)

    def test_dropdowns_at_panel_tops(self):
        """The windows and calendar Target dropdowns sit at the top
        of their panels, above the panel content (the windows panel's
        CSV button stays at the bottom)."""
        self.assertLess(self.page.index('<select id="windows-target">'),
                        self.page.index('<div id="summary">'))
        self.assertLess(self.page.index('<select id="calendar-target">'),
                        self.page.index('<div id="calendar">'))
        self.assertGreater(self.page.index('id="csv-btn"'),
                           self.page.index('<div id="summary">'))

    def test_finding_all_option(self):
        """All targets in the finding chart shows one finding chart
        and sky image per target, stacked in rows.

        The Target select carries an All targets option (value all);
        chosen, the fixed single-target row is hidden and one row is
        built per workspace target in #finding-rows, each row
        centered on its own target at the zoom slider's radius, with
        its own status line and Simbad caption link. Choosing a
        single target again drops the rows and restores the fixed
        row, with the global findingHover mirroring it.
        """
        self._two_targets({"finding": True})
        self.interp.evaljs("refreshFindingTargets();")
        opts = json.loads(self.interp.evaljs(
            "JSON.stringify(Array.prototype.map.call("
            "$('finding-target').options,"
            " function (o) { return o.value; }))"))
        self.assertIn("all", opts)
        self.interp.evaljs(
            "$('finding-target').value = 'all';"
            "$('finding-zoom').value = '1000';"
            "var oc = document.createElement;"
            "document.createElement = function (tag) {"
            " var el = oc(tag);"
            " if (String(tag).toLowerCase() === 'canvas')"
            "   el.getContext = function () { return __ctx; };"
            " return el; };"
            "var size = findingCanvasSize();"
            "var q = findingQueryRadius(7.5, size);"
            "__tg_centers = [];"
            "for (var t = 0; t < state.objects.length; t++) {"
            " var c = objCoords(state.objects[t], Date.now());"
            " __tg_centers.push(c);"
            " findingCache[c.raDeg.toFixed(4) + ',' + c.dec.toFixed(4)"
            "   + ',' + q.toFixed(1)] = {"
            "   rows: [{ name: 'TGS' + t, raDeg: c.raDeg, dec: c.dec,"
            "           v: 0.5 }], count: 1 }; }"
            "updateFindingChart();"
        )
        self.assertEqual(self.interp.evaljs("findingRowSlots.length"), 2)
        self.assertEqual(json.loads(self.interp.evaljs(
            "JSON.stringify($('finding-panes').style.display)")), "none")
        self.assertEqual(json.loads(self.interp.evaljs(
            "JSON.stringify($('finding-rows').style.display)")), "")
        size = self.interp.evaljs("findingCanvasSize()")
        for i, name in enumerate(("TGAlpha", "TGBravo")):
            got = json.loads(self.interp.evaljs(
                "JSON.stringify({ ra: findingRowSlots[%d]"
                ".hover.center.raDeg,"
                " dec: findingRowSlots[%d].hover.center.dec,"
                " radius: findingRowSlots[%d].hover.radiusArcmin,"
                " label: findingRowSlots[%d].hover.label })"
                % (i, i, i, i)))
            want = json.loads(self.interp.evaljs(
                "JSON.stringify(__tg_centers[%d])" % i))
            self.assertAlmostEqual(got["ra"], want["raDeg"], places=4)
            self.assertAlmostEqual(got["dec"], want["dec"], places=4)
            self.assertEqual(got["radius"], 7.5)
            self.assertEqual(got["label"], name)
            status = json.loads(self.interp.evaljs(
                "JSON.stringify(findingRowSlots[%d].status.textContent)"
                % i))
            self.assertIn(name, status)
            self.assertNotIn("Querying", status)
            sim = json.loads(self.interp.evaljs(
                "JSON.stringify(findingRowSlots[%d].simlink.textContent)"
                % i))
            self.assertEqual(sim, name)
            self.assertEqual(self.interp.evaljs(
                "findingRowSlots[%d].panes.children.length" % i), 2)
            self.assertEqual(self.interp.evaljs(
                "findingRowSlots[%d].chart.width" % i), 2 * size)
            cls = json.loads(self.interp.evaljs(
                "JSON.stringify({ img: findingRowSlots[%d].img.className,"
                " overlay: findingRowSlots[%d].overlay.className })"
                % (i, i)))
            self.assertIn("finding-img", cls["img"])
            self.assertIn("finding-img-overlay", cls["overlay"])
        # Back to a single target: the rows are dropped and the fixed
        # row is restored, with findingHover mirroring the fixed
        # slot's hover.
        self.interp.evaljs(
            "$('finding-target').value = '0';"
            "updateFindingChart();"
        )
        self.assertEqual(self.interp.evaljs("findingRowSlots.length"), 0)
        self.assertEqual(json.loads(self.interp.evaljs(
            "JSON.stringify($('finding-rows').style.display)")), "none")
        self.assertEqual(json.loads(self.interp.evaljs(
            "JSON.stringify($('finding-panes').style.display)")), "")
        got = json.loads(self.interp.evaljs(
            "JSON.stringify({ ra: findingHover.center.raDeg,"
            " dec: findingHover.center.dec })"))
        want = json.loads(self.interp.evaljs(
            "JSON.stringify(objCoords(state.objects[0], Date.now()))"))
        self.assertAlmostEqual(got["ra"], want["raDeg"], places=4)
        self.assertAlmostEqual(got["dec"], want["dec"], places=4)


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class CdsSkyImageTests(unittest.TestCase):
    """The finding chart's sky image centers on the J2000 position.

    The CDS HiPS2FITS cutout is requested at J2000, so the inline img
    and its new-tab link must carry the J2000 position that objCoords
    returns, not the precessed equinox-of-date position; precessing
    shifts the image center by the precession (10.7 arcmin for Vega
    on 2026-11-25), which puts the target outside the returned field.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__",
                          json.dumps(json.dumps({}))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";" + chr(10) + "0")
        cls.interp.evaljs(script + ";" + chr(10) + "0")

    def _img_position_deg(self, ra, dec):
        """Return the inline image's center parsed back to degrees."""
        self.interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps(
                [{"name": "t", "ra": ra, "dec": dec}]) + ","
            " options: { finding: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });"
            "$('finding-target').value = '0';"
            "$('finding-zoom').value = '640';"
            "updateFindingChart();"
        )
        src = self.interp.evaljs(
            "JSON.stringify($('finding-img').src)")
        ra_raw = urllib.parse.unquote(
            re.search(r"[?&]ra=([^&]+)", src).group(1))
        dec_raw = urllib.parse.unquote(
            re.search(r"[?&]dec=([^&]+)", src).group(1))
        return float(ra_raw), float(dec_raw)

    def test_img_src_is_cds_cutout(self):
        """The inline image centers within 1 arcsec of J2000 for
        Vega, Sirius and M31."""
        for ra, dec, (want_ra, want_dec) in (
                ("279.2347", "38.7837", (279.2347, 38.7837)),
                ("101.2872", "-16.7161", (101.2872, -16.7161)),
                ("00:42:44.33", "+41:16:07.32", (10.6847, 41.2687))):
            got_ra, got_dec = self._img_position_deg(ra, dec)
            self.assertAlmostEqual(got_ra % 360, want_ra, delta=1.0 / 3600)
            self.assertAlmostEqual(got_dec, want_dec, delta=1.0 / 3600)

    def test_hips2fits_url_matches_recorded_fetch(self):
        """The URL builder reproduces the recorded reply's URL.

        tests/fixtures/cds_hips2fits_m31.jpg was requested from the CDS
        HiPS2FITS service with hips=DSS2%2Fcolor, 500 x 500, TAN, fov
        0.25, M31's J2000 center, format jpg.
        """
        url = self.interp.evaljs(
            "hips2fitsImageUrl(10.6847083, 41.26875)")
        self.assertEqual(
            url,
            "https://alasky.cds.unistra.fr/hips-image-services/"
            "hips2fits?hips=DSS2%2Fcolor&width=500&height=500"
            "&projection=TAN&fov=0.25&ra=10.68471&dec=41.26875"
            "&format=jpg")
        url = self.interp.evaljs(
            "hips2fitsImageUrl(101.2872, -16.7161)")
        self.assertEqual(
            url,
            "https://alasky.cds.unistra.fr/hips-image-services/"
            "hips2fits?hips=DSS2%2Fcolor&width=500&height=500"
            "&projection=TAN&fov=0.25&ra=101.28720&dec=-16.71610"
            "&format=jpg")
        url = self.interp.evaljs(
            "hips2fitsImageUrl(10.6847083, 41.26875, 0.125)")
        self.assertIn("&projection=TAN&fov=0.125&", url)

    def test_zoom_ties_image_field_to_chart(self):
        """The cutout's field of view is twice the chart radius.

        The slider runs the radius from 0.5 to 7.5 arcmin, so the
        requested cutout field runs from 1 arcmin to 0.25 deg (the
        recorded DSS2 field): at both ends the img URL carries that
        fov.
        """
        for zoom, fov in (("0", 1.0 / 60.0), ("1000", 0.25)):
            self.interp.evaljs(
                "state = normalizeState({ observatory: {"
                " name: 'Mount Graham (LBT)', lat: 32.70131,"
                " lon: -109.88906, elevation_m: 3221.0,"
                " timezone: 'America/Phoenix',"
                " preset: 'Mount Graham (LBT)' },"
                " objects: " + json.dumps(
                    [{"name": "t", "ra": "279.2347", "dec": "38.7837"}]) + ","
                " options: { finding: true },"
                " time_range: { start: '2026-11-25T00:00', days: 1.0 } });"
                "$('finding-target').value = '0';"
                "$('finding-zoom').value = '" + zoom + "';"
                "updateFindingChart();"
            )
            src = self.interp.evaljs(
                "JSON.stringify($('finding-img').src)")
            got = float(re.search(r"[?&]fov=([^&]+)", src).group(1))
            self.assertAlmostEqual(got, fov, delta=1e-5)

    def test_panes_share_fixed_square(self):
        """Star chart and sky image are the same fixed square.

        The pane widths follow the shared canvas size, not the info
        tables, so a table that grows pushes the window down instead
        of resizing the squares: after updateFindingChart the canvas,
        the image and both panes all carry findingCanvasSize().
        """
        self.interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps(
                [{"name": "t", "ra": "279.2347", "dec": "38.7837"}]) + ","
            " options: { finding: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });"
            "$('finding-target').value = '0';"
            "$('finding-zoom').value = '1000';"
            "var fc = $('finding-chart');"
            "fc.getContext = function () { return __ctx; };"
            "var c = objCoords(state.objects[0], Date.now());"
            "var q = findingQueryRadius(7.5, findingCanvasSize());"
            "findingCache[c.raDeg.toFixed(4) + ',' + c.dec.toFixed(4) + "
            " ',' + q.toFixed(1)] = { rows: [], count: 0 };"
            "updateFindingChart();"
        )
        sizes = json.loads(self.interp.evaljs(
            "JSON.stringify({ canvas: $('finding-chart').style.width,"
            " img: $('finding-img').style.width,"
            " imgH: $('finding-img').style.height,"
            " left: $('finding-chart-pane').style.width,"
            " right: $('finding-img-pane').style.width,"
            " size: findingCanvasSize() + 'px' })"))
        for key in ("canvas", "img", "imgH", "left", "right"):
            self.assertEqual(sizes[key], sizes["size"], key)

    def test_hover_mark_encircled_crosshair(self):
        """Hovering the star chart marks the nearest object with an
        encircled crosshair in the theme's highlight color.

        The mark is drawn on top of the chart at the pixel position of
        the object whose details the hover panel shows, and follows it:
        hovering a different object moves the mark, and its color is
        THEME.highlight (red in the dark theme, white in the red/night
        theme, which the theme-sel change handler re-applies through
        updateFindingChart).
        """
        self.interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps(
                [{"name": "Vega", "ra": "279.2347", "dec": "38.7837"}]) + ","
            " options: { finding: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });"
            "$('finding-target').value = '0';"
            "$('finding-zoom').value = '1000';"
            "var fc = $('finding-chart');"
            "fc.getContext = function () { return __ctx; };"
            "var __noctx = { setTransform: function () {}, clearRect: function"
            " () {}, beginPath: function () {}, arc: function () {},"
            " moveTo: function () {}, lineTo: function () {},"
            " stroke: function () {} };"
            "$('finding-img-overlay').getContext = function () {"
            " return __noctx; };"
            "var fcsize = findingCanvasSize();"
            "var c = objCoords(state.objects[0], Date.now());"
            "var q = findingQueryRadius(7.5, fcsize);"
            "findingCache[c.raDeg.toFixed(4) + ',' + c.dec.toFixed(4) + "
            " ',' + q.toFixed(1)] = { rows: ["
            "  { name: 'Vega', raDeg: c.raDeg, dec: c.dec, v: 0.03 },"
            "  { name: 'faint', raDeg: 279.3, dec: 38.7, v: 9.0 } ],"
            " count: 2 };"
            "__arcCalls = [];"
            "__strokeSet = [];"
            "(function () {"
            "  var orig = __ctx.arc;"
            "  __ctx.arc = function (x, y, r) {"
            "    __arcCalls.push([x, y, r]); return orig(x, y, r); };"
            "  var style = null;"
            "  Object.defineProperty(__ctx, 'strokeStyle', {"
            "    get: function () { return style; },"
            "    set: function (v) { __strokeSet.push(v); style = v; }"
            "  });"
            "})(); "
            "updateFindingChart();"
        )
        center = self.interp.evaljs("fcsize / 2")
        self.interp.evaljs(
            "updateFindingInfo(" + repr(center) + ", " + repr(center)
            + "); 0")
        arcs = json.loads(self.interp.evaljs("JSON.stringify(__arcCalls)"))
        strokes = json.loads(self.interp.evaljs("JSON.stringify(__strokeSet)"))
        # The mark sits at the gnomonic projection of the hovered row,
        # which equals the canvas center up to float noise for a row at
        # the center, so allow a sub-nanopixel tolerance.
        hits = [a for a in arcs
                if abs(a[2] - 9) < 1e-9 and abs(a[0] - center) < 1e-6
                and abs(a[1] - center) < 1e-6]
        self.assertTrue(hits,
                        "no encircled crosshair on the hovered object")
        self.assertEqual(strokes[-1], "#ff5555",
                         "crosshair not stroked in the theme highlight")
        # The mark follows the object: hover the faint row instead.
        self.interp.evaljs(
            "var p2 = gnomonicProject(279.3, 38.7,"
            " findingHover.center.raDeg, findingHover.center.dec);"
            "var scale2 = (fcsize / 2 - 8) / d2r(findingHover.radiusArcmin"
            " / 60);"
            "updateFindingInfo(fcsize / 2 - p2.x * scale2,"
            " fcsize / 2 - p2.y * scale2); 0")
        ok = json.loads(self.interp.evaljs(
            "JSON.stringify((function () {"
            "  var last = __arcCalls[__arcCalls.length - 1];"
            "  return { ok: Math.abs(last[0] - (fcsize / 2 - p2.x * scale2))"
            "           < 1e-9"
            "          && Math.abs(last[1] - (fcsize / 2 - p2.y * scale2))"
            "           < 1e-9"
            "          && Math.abs(last[2] - 9) < 1e-9 };"
            "})())"))
        self.assertTrue(ok["ok"], "crosshair did not follow the hover")
        # Red/night theme: the theme-sel handler re-draws through
        # updateFindingChart; the mark comes back white.
        self.interp.evaljs(
            "applyTheme('red'); updateFindingChart(); 0")
        ok2 = json.loads(self.interp.evaljs(
            "JSON.stringify({ stroke: __strokeSet[__strokeSet.length - 1] })"))
        self.assertEqual(ok2["stroke"], "#ffffff",
                         "red/night theme crosshair is not white")

    def test_hover_mark_encircled_crosshair_on_image(self):
        """The hover crosshair is drawn on the sky image, too.

        The DSS2 cutout covers the same field as the star chart, so
        the object whose details the hover panel shows gets the
        encircled crosshair on the image overlay as well, at the
        linear pixel position the image's own hover mapping uses, in
        the theme's highlight color (white in red/night). Clearing the
        hover and hiding the image clear the overlay.
        """
        self.interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps(
                [{"name": "Vega", "ra": "279.2347", "dec": "38.7837"}]) + ","
            " options: { finding: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });"
            "applyTheme('dark');"
            "$('finding-target').value = '0';"
            "$('finding-zoom').value = '1000';"
            "var fc = $('finding-chart');"
            "fc.getContext = function () { return __ctx; };"
            "__octx = { arcs: [], clears: 0, strokeSet: [] };"
            "__octx.setTransform = function () {};"
            "__octx.clearRect = function () { this.clears++; };"
            "__octx.beginPath = function () {};"
            "__octx.arc = function (x, y, r) { this.arcs.push([x, y, r]); };"
            "__octx.moveTo = function () {};"
            "__octx.lineTo = function () {};"
            "__octx.stroke = function () {"
            " this.strokeSet.push(this.strokeStyle); }; "
            "var ov = $('finding-img-overlay');"
            "ov.getContext = function () { return __octx; };"
            "var c = objCoords(state.objects[0], Date.now());"
            "var q = findingQueryRadius(7.5, findingCanvasSize());"
            "findingCache[c.raDeg.toFixed(4) + ',' + c.dec.toFixed(4) + "
            " ',' + q.toFixed(1)] = { rows: ["
            "  { name: 'Vega', raDeg: c.raDeg, dec: c.dec, v: 0.03 },"
            "  { name: 'faint', raDeg: 279.3, dec: 38.7, v: 9.0 } ],"
            " count: 2 };"
            "updateFindingChart();"
        )
        size = self.interp.evaljs("findingCanvasSize()")
        center = size / 2
        self.interp.evaljs(
            "updateFindingInfo(" + repr(center) + ", " + repr(center)
            + "); 0")
        rec = json.loads(self.interp.evaljs(
            "JSON.stringify({ arcs: __octx.arcs, clears: __octx.clears,"
            " strokeSet: __octx.strokeSet })"))
        self.assertEqual(rec["strokeSet"][-1], "#ff5555",
                         "image crosshair not stroked in the highlight color")
        last = rec["arcs"][-1]
        self.assertAlmostEqual(last[2], 9.0, delta=1e-9)
        self.assertAlmostEqual(last[0], center, delta=1e-6)
        self.assertAlmostEqual(last[1], center, delta=1e-6)
        # The mark follows the hover: the faint row sits at the linear
        # pixel position its angular offset from the center implies
        # (the image maps its square field around the J2000 center).
        self.interp.evaljs(
            "var p2 = gnomonicProject(279.3, 38.7,"
            " findingHover.center.raDeg, findingHover.center.dec);"
            "var scale2 = (findingCanvasSize() / 2 - 8) / d2r("
            " findingHover.radiusArcmin / 60);"
            "updateFindingInfo(findingCanvasSize() / 2 - p2.x * scale2,"
            " findingCanvasSize() / 2 - p2.y * scale2); 0")
        exp = json.loads(self.interp.evaljs(
            "(function () {"
            "  var fovDeg = findingHover.radiusArcmin / 30;"
            "  var dRa = wrap360(279.3 - findingHover.center.raDeg)"
            "           * Math.cos(d2r(findingHover.center.dec));"
            "  var dDec = 38.7 - findingHover.center.dec;"
            "  var s = findingCanvasSize();"
            "  return JSON.stringify({"
            "    x: s / 2 - dRa / fovDeg * s,"
            "    y: s / 2 - dDec / fovDeg * s });"
            "})()"))
        last = json.loads(self.interp.evaljs(
            "JSON.stringify(__octx.arcs[__octx.arcs.length - 1])"))
        self.assertAlmostEqual(last[0], exp["x"], delta=1e-6)
        self.assertAlmostEqual(last[1], exp["y"], delta=1e-6)
        self.assertAlmostEqual(last[2], 9.0, delta=1e-9)
        # Red/night theme: the theme-sel handler re-draws through
        # updateFindingChart; the mark comes back white.
        self.interp.evaljs(
            "applyTheme('red'); updateFindingChart(); 0")
        self.assertEqual(json.loads(self.interp.evaljs(
            "JSON.stringify(__octx.strokeSet[__octx.strokeSet.length - 1])"
        )), "#ffffff", "red/night image crosshair is not white")
        # Clearing the hover clears the overlay.
        before = self.interp.evaljs("__octx.clears")
        self.interp.evaljs("clearFindingInfo(); 0")
        self.assertGreater(self.interp.evaljs("__octx.clears"), before,
                           "clearing the hover does not clear the overlay")
        # Hiding the image clears the overlay, too.
        self.interp.evaljs(
            "updateFindingInfo(" + repr(center) + ", " + repr(center)
            + "); 0")
        before = self.interp.evaljs("__octx.clears")
        self.interp.evaljs(
            "$('finding-img').dispatchEvent({ type: 'error' }); 0")
        self.assertGreater(self.interp.evaljs("__octx.clears"), before,
                           "hiding the image does not clear the overlay")

    def test_image_crosshair_click_opens_simbad(self):
        """A click on the sky image's encircled crosshair opens that
        object's CDS Simbad page; other clicks do not.

        The overlay canvas is transparent to the mouse, so the click
        lands on the image itself, which hit-tests the crosshair's
        position (15 px reach, its outer tick) as the star chart does.
        The shared interpreter keeps stub element state between
        tests, so the image's display is reset to visible: an
        earlier test in this class simulates a failed load, and
        updateFindingChart re-shows the image only when its URL
        changes.
        """
        self.interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps(
                [{"name": "Vega", "ra": "279.2347", "dec": "38.7837"}]) + ","
            " options: { finding: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });"
            "applyTheme('dark');"
            "$('finding-img').style.display = '';"
            "$('finding-target').value = '0';"
            "$('finding-zoom').value = '1000';"
            "var fc = $('finding-chart');"
            "fc.getContext = function () { return __ctx; };"
            "var ov = $('finding-img-overlay');"
            "ov.getContext = function () { return __ctx; };"
            "var c = objCoords(state.objects[0], Date.now());"
            "var q = findingQueryRadius(7.5, findingCanvasSize());"
            "findingCache[c.raDeg.toFixed(4) + ',' + c.dec.toFixed(4) + "
            " ',' + q.toFixed(1)] = { rows: ["
            "  { name: 'Vega', raDeg: c.raDeg, dec: c.dec, v: 0.03 } ],"
            " count: 1 };"
            "updateFindingChart();"
            "updateFindingInfo(findingCanvasSize() / 2,"
            " findingCanvasSize() / 2); 0"
        )
        url = json.loads(self.interp.evaljs(
            "JSON.stringify(simbadNameUrl('Vega'))"))
        self.interp.evaljs(
            "var ev = { type: 'click',"
            " clientX: findingCanvasSize() / 2,"
            " clientY: findingCanvasSize() / 2 };"
            " $('finding-img').dispatchEvent(ev); 0")
        self.assertEqual(
            json.loads(self.interp.evaljs("JSON.stringify(__opened)")),
            [[url, "_blank", "noopener"]],
            "click on the image crosshair did not open the Simbad page")
        self.interp.evaljs(
            "var ev = { type: 'click', clientX: 30, clientY: 30 };"
            " $('finding-img').dispatchEvent(ev); 0")
        self.assertEqual(
            len(json.loads(self.interp.evaljs(
                "JSON.stringify(__opened)"))), 1,
            "a click away from the crosshair opened a page")

    def test_img_error_shows_unavailable(self):
        """A failed image load says the image is unavailable, hides the
        img, and leaves the new-tab link in place."""
        self.interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps(
                [{"name": "t", "ra": "279.2347", "dec": "38.7837"}]) + ","
            " options: { finding: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });"
            "$('finding-target').value = '0';"
            "$('finding-zoom').value = '640';"
            "updateFindingChart();"
            "$('finding-img').dispatchEvent({ type: 'error' });"
        )
        status = json.loads(self.interp.evaljs(
            "JSON.stringify($('finding-img-status').textContent)"))
        self.assertIn("unavailable", status)
        display = json.loads(self.interp.evaljs(
            "JSON.stringify($('finding-img').style.display)"))
        self.assertEqual(display, "none")

    def test_scale_bar_matches_recorded_wcs(self):
        """The scale bar spans one third of the cutout's field.

        At the default maximum zoom-out (7.5 arcmin radius, 0.25 deg
        cutout) findingScaleArcmin picks 5 arcmin, so after
        updateFindingChart the bar is 33.33 percent of the image
        width with a 5' label; the fov the URL builder requests
        reproduces the recorded FITS WCS's center-row field.
        """
        self.assertEqual(self.interp.evaljs("findingScaleArcmin(15)"), 5)
        self.interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps(
                [{"name": "t", "ra": "00:42:44.33", "dec": "+41:16:07.32"}]) + ","
            " options: { finding: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });"
            "$('finding-target').value = '0';"
            "$('finding-zoom').value = '1000';"
            "updateFindingChart();"
        )
        width = float(self.interp.evaljs(
            "parseFloat($('finding-scale-bar').style.width)"))
        self.assertAlmostEqual(width, 100.0 * 5.0 / 15.0, delta=0.01)
        label = json.loads(self.interp.evaljs(
            "JSON.stringify($('finding-scale-label').textContent)"))
        self.assertEqual(label, "5\u2032")
        src = self.interp.evaljs("JSON.stringify($('finding-img').src)")
        fov = float(re.search(r"[?&]fov=([^&]+)", src).group(1))
        header = fits.getheader(CDS_FITS_FIXTURE)
        self.assertAlmostEqual(fov, 500.0 * abs(header["CDELT1"]),
                               delta=1e-5)


CDS_FIXTURE = (Path(__file__).resolve().parent / "fixtures" /
               "cds_hips2fits_m31.jpg")
CDS_FITS_FIXTURE = (Path(__file__).resolve().parent / "fixtures" /
                    "cds_hips2fits_m31_fits.fits")


def _jpeg_sof0(data):
    """Return (width, height, n_components) from a JPEG's first SOF0.

    Walks the marker segments of a JPEG byte stream: each marker is FF
    followed by a type; most carry a big-endian length, SOF0 (FF C0)
    the precision, height, width and the component count.
    """
    i = 2
    while i < len(data) - 1:
        if data[i] != 0xFF:
            raise ValueError("no JPEG marker at byte %d" % i)
        while data[i + 1] == 0xFF:
            i += 1
        marker = data[i + 1]
        if marker == 0xC0:
            # precision byte, then height, width, component count
            height = int.from_bytes(data[i + 5:i + 7], "big")
            width = int.from_bytes(data[i + 7:i + 9], "big")
            return width, height, data[i + 9]
        if marker == 0xD9 or 0xD0 <= marker <= 0xD7 or marker == 0x01:
            i += 2
            continue
        i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    raise ValueError("SOF0 not found")


class TestCdsHiPS2FITSFixture(unittest.TestCase):
    """The archived CDS HiPS2FITS reply is the recorded M31 cutout.

    Recorded 2026-11-28 00:07:56 UTC (HTTP 200, content-type
    image/jpeg, content-disposition cutout-CDS_P_DSS2_color.jpg) from
    https://alasky.cds.unistra.fr/hips-image-services/hips2fits
    ?hips=DSS2%2Fcolor&width=500&height=500&projection=TAN&fov=0.25
    &ra=10.6847083&dec=41.26875&format=jpg, saved unedited.
    """

    def test_reply_is_a_500x500_jpeg(self):
        """The reply is a 3-component 500 x 500 JPEG, as recorded."""
        data = CDS_FIXTURE.read_bytes()
        self.assertEqual(data[:3], b"\xff\xd8\xff")
        self.assertEqual(_jpeg_sof0(data), (500, 500, 3))

    def test_m31_disk_is_in_the_cutout(self):
        """The field is not blank sky: the M31 disk is present.

        The center 60 x 60 median exceeds the mean of the four corner
        40 x 40 box medians by more than 1.3 (measured 1.7 on the
        recorded reply); the same field from SkyView's DSS copy, which
        lacks M31, was flat (center-to-sky ratio 1.25).
        """
        if Image is None:
            self.skipTest("Pillow not installed")
        with Image.open(CDS_FIXTURE) as im:
            gray = np.asarray(im.convert("L")).astype(float)
        cy, cx = gray.shape[0] // 2, gray.shape[1] // 2
        central = np.median(gray[cy - 30:cy + 30, cx - 30:cx + 30])
        h, w = gray.shape
        corners = [
            np.median(gray[10:50, 10:50]),
            np.median(gray[10:50, w - 50:w - 10]),
            np.median(gray[h - 50:h - 10, 10:50]),
            np.median(gray[h - 50:h - 10, w - 50:w - 10]),
        ]
        self.assertGreater(central / float(np.mean(corners)), 1.3)


class TestCdsHiPS2FITSFitsFixture(unittest.TestCase):
    """The archived CDS HiPS2FITS FITS reply fixes the cutout's WCS.

    Recorded 2026-11-28 01:02 UTC (HTTP 200, content-type
    application/fits) from the same service and parameters as
    tests/fixtures/cds_hips2fits_m31.jpg with format=fits:
    https://alasky.cds.unistra.fr/hips-image-services/hips2fits
    ?hips=DSS2%2Fcolor&width=500&height=500&projection=TAN&fov=0.25
    &ra=10.6847083&dec=41.26875&format=fits, saved unedited. The
    JPEG reply carries no WCS, so this reply fixes the cutout's field
    of view and plate scale.
    """

    @classmethod
    def setUpClass(cls):
        cls.header = fits.getheader(CDS_FITS_FIXTURE)

    def test_reply_is_a_500x500_tan_cutout(self):
        """Single HDU, 500 x 500 x 4 uint8, TAN in ICRS centered on
        M31's J2000 position."""
        header = self.header
        self.assertEqual(header["NAXIS"], 3)
        self.assertEqual((header["NAXIS1"], header["NAXIS2"],
                          header["NAXIS3"]), (500, 500, 4))
        self.assertEqual(header["BITPIX"], 8)
        self.assertEqual(header["CTYPE1"], "RA---TAN")
        self.assertEqual(header["CTYPE2"], "DEC--TAN")
        self.assertEqual(header["RADESYS"], "ICRS")
        self.assertAlmostEqual(header["CRVAL1"], 10.6847083, delta=1e-6)
        self.assertAlmostEqual(header["CRVAL2"], 41.26875, delta=1e-6)

    def test_field_and_plate_scale(self):
        """The fov parameter is the center-row width: 0.25 deg,
        about 1.8 arcsec per pixel."""
        header = self.header
        self.assertAlmostEqual(500.0 * abs(header["CDELT1"]), 0.25,
                               delta=0.25 * 0.001)
        self.assertAlmostEqual(abs(header["CDELT1"]) * 3600.0, 1.8,
                               delta=1.8 * 0.001)


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class MoonTopocentricTests(unittest.TestCase):
    """The displayed Moon is topocentric, not geocentric.

    The geocentric Moon and the Moon an observer sees differ by the
    diurnal parallax: at the LBT over 30 days the altitude differs by
    0.74 deg on mean and 1.03 deg at most (against astropy's
    topocentric Moon). moonTopocentric adds the correction of Meeus,
    Astronomical Algorithms (2nd ed.), chapters 11 and 40.
    """

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.page = build_site(new_workspace(),
                              Path(cls.dir.name) / "index.html").read_text(
            encoding="utf-8")
        cls.js = dukpy.JSInterpreter()
        cls.js.evaljs(_extract_core(cls.page))

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def test_moon_altitude_is_topocentric(self):
        """Hourly for 30 days at the LBT, within 0.05 deg of astropy.

        astropy's get_body('moon', t, location) is the topocentric
        apparent position; the AltAz frame's refraction is zeroed,
        as the page applies none.
        """
        loc = EarthLocation.from_geodetic(
            LBT.lon * u.deg, LBT.lat * u.deg, LBT.elevation_m)
        t0 = Time("2026-11-25 00:00:00")
        max_diff = 0.0
        n = 0
        for i in range(720):
            t = t0 + i * 3600 * u.s
            aa = AltAz(obstime=t, location=loc)
            aa.refraction = 0 * u.deg
            alt_astro = float(
                SkyCoord(get_body("moon", t, loc)).transform_to(aa).alt.deg)
            if alt_astro < -2.0:
                continue
            jd = float(t.jd)
            moon = json.loads(self.js.evaljs(
                "JSON.stringify(moonTopocentric(%r, %r, %r, %r))"
                % (jd, LBT.lat, LBT.lon, LBT.elevation_m)))
            alt_js = self.js.evaljs(
                "horizonCoords(%r, %r, %r, %r, %r).alt"
                % (moon["raH"], moon["dec"], jd, LBT.lat, LBT.lon))
            n += 1
            max_diff = max(max_diff, abs(alt_js - alt_astro))
        self.assertGreater(n, 300)
        self.assertLess(max_diff, 0.05)

    def test_page_draw_and_tooltip_use_topocentric_moon(self):
        """draw() and the tooltip call moonTopocentric, not moonRaDec."""
        self.assertGreaterEqual(
            self.page.count("moonTopocentric(jd, obs.lat, obs.lon, obs.elevation_m)"),
            2)


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class TransitTimesRaOfDateTests(unittest.TestCase):
    """Transit times use the RA of date, not J2000.

    The sidereal time is in the equinox of date, so transitTimes
    must be given the RA precessed to TETE. Fed the J2000 RA, the
    first transits of 2026-11-25 at the LBT come out early by
    52 s (Vega), 73 s (Sirius), 89 s (M31) and 186 s (Dec +80).
    """

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.page = build_site(new_workspace(),
                              Path(cls.dir.name) / "index.html").read_text(
            encoding="utf-8")
        cls.js = dukpy.JSInterpreter()
        cls.js.evaljs(_extract_core(cls.page))
        cls.loc = EarthLocation.from_geodetic(
            LBT.lon * u.deg, LBT.lat * u.deg, LBT.elevation_m)

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def _astropy_first_transit(self, ra_deg, dec_deg, start, span_s):
        """First instant after start at which the apparent hour angle
        is zero, from astropy (apparent sidereal time minus the TETE
        RA), by a 60 s scan and bisection.
        """
        coord = SkyCoord(ra_deg * u.deg, dec_deg * u.deg, frame="icrs")
        prev = None
        for i in range(int(span_s / 60.0)):
            t = start + i * 60 * u.s
            st_deg = t.sidereal_time(
                "apparent", self.loc.lon.deg * u.deg).to_value("deg") % 360
            d = (st_deg - coord.transform_to(TETE(obstime=t)).ra.deg) % 360
            if prev is not None and prev > 180.0 and d <= 180.0:
                lo = t - 60 * u.s
                hi = t
                for _ in range(40):
                    mid = lo + 0.5 * (hi - lo)
                    st_m = mid.sidereal_time(
                        "apparent", self.loc.lon.deg * u.deg).to_value(
                        "deg") % 360
                    dm = (st_m - coord.transform_to(TETE(obstime=mid)).ra.deg) % 360
                    if dm > 180.0:
                        lo = mid
                    else:
                        hi = mid
                return lo + 0.5 * (hi - lo)
            prev = d
        self.fail("no apparent transit within the span")

    def test_first_transit_matches_astropy(self):
        """First transit after 2026-11-25 00:00 UTC, within 10 s.

        The RA of date comes from precessIcrsToTete at the start of
        the scan, the way both callers now pass it.
        """
        start = Time("2026-11-25 00:00:00")
        start_ms = int((start - Time("1970-01-01 00:00:00")).sec * 1000)
        end_ms = start_ms + 48 * 3600 * 1000
        for ra, dec in ((279.2347, 38.7837), (101.2872, -16.7161),
                        (10.6847, 41.2687), (150.0, 80.0)):
            got_ms = self.js.evaljs(
                "JSON.stringify(transitTimes(precessIcrsToTete(%r, %r, "
                "jdFromUtcMs(%r)).raDeg / 15, %r, %r, %r))"
                % (ra, dec, start_ms, start_ms, end_ms, LBT.lon))
            got = json.loads(got_ms)[0]
            want = self._astropy_first_transit(ra, dec, start, 48 * 3600)
            diff_s = abs((Time(got / 1000, format="unix") - want).sec)
            self.assertLess(diff_s, 10.0,
                            "transit for (%s, %s) off by %.1f s" % (ra, dec, diff_s))

    def test_callers_precess_before_transit_times(self):
        """Both callers pass the RA of date, precessed at the scan start."""
        self.assertIn(
            "precessIcrsToTete(mid.raDeg, mid.dec, jdFromUtcMs(day[0])).raDeg / 15",
            self.page)
        self.assertIn(
            "precessIcrsToTete(mid.raDeg, mid.dec, jdFromUtcMs(v0)).raDeg / 15",
            self.page)


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class SummaryMoonMidnightTests(unittest.TestCase):
    """The per-night list gives the Moon's phase at local midnight.

    The illumination changes by up to 6 points in 12 hours, so the
    listed phase must be evaluated at a local midnight, not at the
    middle of each day's part of the chart (local noon for a full
    day).
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__",
                          json.dumps(json.dumps({}))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";" + chr(10) + "0")
        cls.interp.evaljs(script + ";" + chr(10) + "0")

    def test_moon_phase_evaluated_at_local_midnight(self):
        """Chart 2026-11-20 12:00 to 2026-11-22 12:00, America/Phoenix.

        The three listed days must use 2026-11-21 00:00,
        2026-11-22 00:00 and 2026-11-22 00:00 local: the first day's
        part runs to a midnight, the full day to its end midnight,
        and the last day starts at a midnight.
        """
        self.interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: [{\"name\": \"t\", \"ra\": \"18:36:56.3\","
            " \"dec\": \"+38:47:01.5\"}],"
            " options: { windows: true, threshold: 2.0 },"
            " time_range: { start: '2026-11-20T12:00', days: 2.0 } });"
            "var __moonJd = [];"
            "var __origMpi = moonPhaseInfo;"
            "moonPhaseInfo = function (jd) {"
            " __moonJd.push(jd); return __origMpi(jd); }; 0")
        self.interp.evaljs("renderSummary();")
        got = json.loads(self.interp.evaljs("JSON.stringify(__moonJd)"))
        want_ms = [int(datetime(y, m, d, 7, 0, 0,
                                tzinfo=timezone.utc).timestamp() * 1000)
                   for (y, m, d) in ((2026, 11, 21), (2026, 11, 22),
                                     (2026, 11, 22))]
        self.assertEqual(len(got), 3)
        for jd, want in zip(got, want_ms):
            self.assertAlmostEqual(jd, want / 86400000 + 2440587.5,
                                   delta=1.0 / 86400)


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class CenterNowTests(unittest.TestCase):
    """The Center button expands the time range so the current time is its middle.

    The clock is pinned. The range is 2026-11-25 00:00 to
    2026-11-27 00:00 America/Phoenix, i.e. 2026-11-25T07:00Z to
    2026-11-27T07:00Z. Clicking the chart's Center button expands
    the range symmetrically about the current time: the longer of
    the before-now and after-now portions is mirrored onto the
    shorter side, so the current time sits at the exact middle of
    the range. When the current time is outside the range the
    range expands until it is contained and mirrored the same way.
    The zoomed view is discarded and the range is saved.
    """

    RANGE_START = int(datetime(2026, 11, 25, 7, 0,
                               tzinfo=timezone.utc).timestamp() * 1000)
    RANGE_END = int(datetime(2026, 11, 27, 7, 0,
                             tzinfo=timezone.utc).timestamp() * 1000)
    HOUR = 3600000

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__", json.dumps(all_ids))
                     .replace("__TZ_TABLE__", json.dumps(tz_table))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self, clock_ms):
        """Page interpreter with the clock pinned at the given epoch ms."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs("Date.now = function () { return %d; }; 0"
                      % clock_ms)
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _after_center(self, interp, now):
        """Click Center on the pinned range and read back the result.

        now is the pinned clock in epoch ms. Returns a dict with the
        range start string, the duration in days, the range's
        middle in epoch ms, and the view window (None when the full
        range is shown).
        """
        interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: [{\"name\": \"t\", \"ra\": \"18:36:56.3\","
            " \"dec\": \"+38:47:01.5\"}],"
            " options: { windows: true, threshold: 2.0 },"
            " time_range: { start: '2026-11-25T00:00', days: 2.0 } });"
            "$('center-now').click(); 0")
        return json.loads(interp.evaljs(
            "JSON.stringify({ start: state.time_range.start,"
            " days: state.time_range.days,"
            " center_ms: startUtcMs() + state.time_range.days * 43200000,"
            " view: view })"))

    def test_center_mirrors_after_side_when_it_is_larger(self):
        """Now inside the range with a longer after side: the range extends before."""
        now = int(datetime(2026, 11, 25, 19, 0,
                           tzinfo=timezone.utc).timestamp() * 1000)
        got = self._after_center(self._interp(now), now)
        self.assertEqual(got["start"], "2026-11-24 00:00")
        self.assertEqual(got["days"], 3.0)
        self.assertIsNone(got["view"])
        self.assertAlmostEqual(got["center_ms"], now, delta=5000)

    def test_center_mirrors_before_side_when_it_is_larger(self):
        """Now inside the range with a longer before side: the range extends after."""
        now = int(datetime(2026, 11, 26, 19, 0,
                           tzinfo=timezone.utc).timestamp() * 1000)
        got = self._after_center(self._interp(now), now)
        self.assertEqual(got["start"], "2026-11-25 00:00")
        self.assertEqual(got["days"], 3.0)
        self.assertIsNone(got["view"])
        self.assertAlmostEqual(got["center_ms"], now, delta=5000)

    def test_center_expands_when_now_is_before_range(self):
        """Now before the range: the range grows back until it is centered."""
        now = int(datetime(2026, 11, 24, 12, 0,
                           tzinfo=timezone.utc).timestamp() * 1000)
        got = self._after_center(self._interp(now), now)
        self.assertEqual(got["start"], "2026-11-21 10:00")
        self.assertAlmostEqual(got["days"], 134 / 24, delta=1e-4)
        self.assertIsNone(got["view"])
        self.assertAlmostEqual(got["center_ms"], now, delta=5000)

    def test_center_expands_when_now_is_after_range(self):
        """Now after the range: the range grows forward until it is centered."""
        now = int(datetime(2026, 11, 27, 18, 0,
                           tzinfo=timezone.utc).timestamp() * 1000)
        got = self._after_center(self._interp(now), now)
        self.assertEqual(got["start"], "2026-11-25 00:00")
        self.assertAlmostEqual(got["days"], 118 / 24, delta=1e-4)
        self.assertIsNone(got["view"])
        self.assertAlmostEqual(got["center_ms"], now, delta=5000)

    def test_center_leaves_range_unchanged_when_now_is_mid_range(self):
        """Now at the range's middle: nothing changes."""
        now = int(datetime(2026, 11, 26, 7, 0,
                           tzinfo=timezone.utc).timestamp() * 1000)
        got = self._after_center(self._interp(now), now)
        self.assertEqual(got["start"], "2026-11-25 00:00")
        self.assertEqual(got["days"], 2.0)
        self.assertIsNone(got["view"])


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class TimeRangeControlsTests(unittest.TestCase):
    """Start and End fields plus the +/- day, week, month shift buttons.

    The Time range panel shows the range's start and end as local
    'YYYY-MM-DD HH:MM' stamps (the end is the start plus the
    duration). Typing an end commits it as a new duration; an end at
    or before the start is ignored. The six shift buttons move the
    whole range, start and end alike, by one day, one week, or one
    calendar month, keeping the duration; the month steps follow the
    local calendar and clamp the day of month to the target month's
    last day.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(STUBS
                          .replace("__ALL_IDS__", json.dumps(all_ids))
                          .replace("__TZ_TABLE__", json.dumps(
                              {"UTC": 0, "America/Phoenix": -7}))
                          .replace("__SIMBAD_BODY__", json.dumps(""))
                          .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                          .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                          .replace("__OPEN_METEO_BODY__",
                                   json.dumps(json.dumps({})))
                          + ";\n0")
        cls.interp.evaljs(script + ";\n0")

    def _set_state(self, start, days):
        """Load a one-target state with the given start stamp and days."""
        self.interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            ' objects: [{"name": "t", "ra": "18:36:56.3",'
            ' "dec": "+38:47:01.5"}],'
            ' time_range: { start: "' + start + '", days: ' + repr(days)
            + ' } }); $("end").value = ""; syncAllControls(); 0')

    def test_shift_controls_present(self):
        """The panel offers an End field and six shift buttons."""
        self.assertIn('<input id="end" type="text"', self.page)
        for bid in ("shift-nmo", "shift-nwk", "shift-nd",
                    "shift-pd", "shift-pwk", "shift-pmo"):
            self.assertIn('id="%s"' % bid, self.page)
        self.assertIn("function shiftRange(", self.page)
        self.assertNotIn('id="days"', self.page)

    def test_end_field_shows_range_end(self):
        """syncAllControls fills the End field with start + duration."""
        self._set_state("2026-11-25 00:00", 2)
        self.interp.evaljs("syncAllControls(); 0")
        self.assertEqual(self.interp.evaljs('$("end").value'),
                         "2026-11-27 00:00")

    def test_end_edit_sets_duration(self):
        """Typing an end two days after the start sets days to 2."""
        self._set_state("2026-11-25 00:00", 1)
        self.interp.evaljs(
            '$("end").value = "2026-11-27 00:00";'
            ' $("end").dispatchEvent(new Event("input")); 0')
        self.assertEqual(self.interp.evaljs("state.time_range.days"), 2.0)
        self.assertEqual(self.interp.evaljs("endUtcMs()"),
                         self.interp.evaljs("startUtcMs() + 172800000"))

    def test_end_before_start_ignored(self):
        """An end at or before the start does not change the duration."""
        self._set_state("2026-11-25 00:00", 2)
        for bad in ("2026-11-24 00:00", "2026-11-25 00:00"):
            self.interp.evaljs(
                '$("end").value = "%s";'
                ' $("end").dispatchEvent(new Event("input")); 0' % bad)
            self.assertEqual(self.interp.evaljs("state.time_range.days"),
                             2.0)

    def test_shift_day_and_week_buttons(self):
        """+/- day and +/- week move start and end, keeping the duration."""
        self._set_state("2026-11-25 00:00", 2)
        self.interp.evaljs('$("shift-pd").click(); 0')
        self.assertEqual(self.interp.evaljs("state.time_range.start"),
                         "2026-11-26 00:00")
        self.assertEqual(self.interp.evaljs("state.time_range.days"), 2.0)
        self.assertEqual(self.interp.evaljs("endUtcMs()"),
                         int(datetime(2026, 11, 28, 7, 0,
                                       tzinfo=timezone.utc)
                             .timestamp() * 1000))
        self.interp.evaljs('$("shift-nwk").click(); 0')
        self.assertEqual(self.interp.evaljs("state.time_range.start"),
                         "2026-11-19 00:00")

    def test_shift_month_clamps_to_month_end(self):
        """The month steps follow the calendar, clamping the day of month."""
        self._set_state("2026-01-31 00:00", 1)
        self.interp.evaljs('$("shift-pmo").click(); 0')
        self.assertEqual(self.interp.evaljs("state.time_range.start"),
                         "2026-02-28 00:00")
        self.assertEqual(self.interp.evaljs("state.time_range.days"), 1.0)
        self._set_state("2026-03-31 00:00", 2)
        self.interp.evaljs('$("shift-nmo").click(); 0')
        self.assertEqual(self.interp.evaljs("state.time_range.start"),
                         "2026-02-28 00:00")
        self.assertEqual(self.interp.evaljs("state.time_range.days"), 2.0)
        self._set_state("2026-01-15 12:00", 0.5)
        self.interp.evaljs('$("shift-nmo").click(); 0')
        self.assertEqual(self.interp.evaljs("state.time_range.start"),
                         "2025-12-15 12:00")


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class TimeRangeHardeningTests(unittest.TestCase):
    """Start and End text is validated, a dead saved range self-heals, and the header badge names the in-flight fetch."""

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.script = script
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        cls.stubs = (
            STUBS
            .replace("__ALL_IDS__", json.dumps(all_ids))
            .replace("__TZ_TABLE__", json.dumps(
                {"UTC": 0, "America/Phoenix": -7}))
            .replace("__SIMBAD_BODY__", json.dumps(""))
            .replace("__SED_GRID_BODY__", sed_grid_stub_body())
            .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
            .replace("__OPEN_METEO_BODY__", json.dumps(json.dumps({})))
        )
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(cls.stubs + ";\n0")
        cls.interp.evaljs(script + ";\n0")

    def _set_state(self, start, days):
        """Load a one-target state with the given start stamp and days."""
        self.interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            ' objects: [{"name": "t", "ra": "18:36:56.3",'
            ' "dec": "+38:47:01.5"}],'
            ' time_range: { start: "' + start + '", days: ' + repr(days)
            + ' } }); $("end").value = ""; syncAllControls(); 0')

    def _fresh_interp(self, stored, pin_ms=None):
        """Run the page script with seeded storage, optionally at a pinned clock."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";\n0")
        if pin_ms is not None:
            interp.evaljs(
                "Date.now = function () { return %d; }; 0" % pin_ms)
        if stored is not None:
            interp.evaljs(
                'localStorage.setItem("airmass-gui-site-state", '
                + json.dumps(json.dumps(stored)) + "); 0")
        interp.evaljs(self.script + ";\n0")
        return interp

    def test_start_accepts_bare_date(self):
        """A bare date in the Start field commits, completed to local midnight."""
        self._set_state("2026-11-25 06:00", 1)
        self.interp.evaljs(
            '$("start").value = "2026-11-25";'
            ' $("start").dispatchEvent(new Event("input")); 0')
        self.assertEqual(self.interp.evaljs("state.time_range.start"),
                         "2026-11-25 00:00")
        self.assertEqual(self.interp.evaljs('$("start").value'),
                         "2026-11-25 00:00")
        self.assertEqual(self.interp.evaljs('$("end").value'),
                         "2026-11-26 00:00")

    def test_invalid_start_text_is_ignored(self):
        """Unusable Start text keeps the last usable range and says what the field wants."""
        self._set_state("2026-11-25 06:00", 1)
        for bad in ("2026-13-99 25:99", "banana", "2026-11-2"):
            self.interp.evaljs(
                '$("start").value = "%s";'
                ' $("start").dispatchEvent(new Event("input")); 0' % bad)
            self.assertEqual(self.interp.evaljs("state.time_range.start"),
                             "2026-11-25 06:00")
            self.assertEqual(self.interp.evaljs('$("end").value'),
                             "2026-11-26 06:00")
        self.assertIn("YYYY-MM-DD",
                      self.interp.evaljs('$("status").textContent'))

    def test_end_bare_date_sets_duration(self):
        """A bare date in the End field sets the duration from the start; an end at the start is ignored."""
        self._set_state("2026-11-25 00:00", 1)
        self.interp.evaljs(
            '$("end").value = "2026-11-27";'
            ' $("end").dispatchEvent(new Event("input")); 0')
        self.assertEqual(self.interp.evaljs("state.time_range.days"), 2.0)
        self.interp.evaljs(
            '$("end").value = "2026-11-25";'
            ' $("end").dispatchEvent(new Event("input")); 0')
        self.assertEqual(self.interp.evaljs("state.time_range.days"), 2.0)
        self.assertIn("at or before",
                      self.interp.evaljs('$("status").textContent'))

    def test_dead_saved_range_self_heals(self):
        """A saved range with an unusable start (or nonpositive days) recenters on tonight at load."""
        pin = int(calendar.timegm((2026, 11, 25, 7, 0, 0)) * 1000)
        stored = {
            "observatory": {"name": "Mount Graham (LBT)",
                            "lat": 32.70131, "lon": -109.88906,
                            "elevation_m": 3221.0,
                            "timezone": "America/Phoenix",
                            "preset": "Mount Graham (LBT)"},
            "objects": [{"name": "t", "ra": "18:36:56.3",
                         "dec": "+38:47:01.5"}],
            "time_range": {"start": "not-a-date", "days": 2},
        }
        interp = self._fresh_interp(stored, pin_ms=pin)
        self.assertEqual(interp.evaljs("state.time_range.start"),
                         "2026-11-25 00:00")
        self.assertEqual(interp.evaljs("state.time_range.days"), 2.0)
        self.assertIsNotNone(interp.evaljs("startUtcMs()"))
        stored["time_range"] = {"start": "2026-11-25 00:00", "days": -1}
        interp = self._fresh_interp(stored, pin_ms=pin)
        self.assertEqual(interp.evaljs("state.time_range.days"), 1.0)
        self.assertEqual(interp.evaljs("state.time_range.start"),
                         "2026-11-25 12:00")

    def test_loading_badge_tracks_loads(self):
        """beginLoad shows the badge naming the fetch; endLoad hides it when none remain."""
        self.assertIn('id="loading"', self.page)
        self.assertIn('class="loading-badge"', self.page)
        self.assertIn(".loading-badge", self.page)
        self.interp.evaljs('beginLoad("weather"); 0')
        self.assertFalse(self.interp.evaljs('$("loading").hidden'))
        text = self.interp.evaljs('$("loading").textContent')
        self.assertIn("Loading weather", text)
        self.assertIn("please wait", text)
        self.interp.evaljs(
            'beginLoad("weather"); beginLoad("Simbad");'
            ' endLoad("weather"); 0')
        self.assertFalse(self.interp.evaljs('$("loading").hidden'))
        self.assertNotIn("Loading weather, Simbad",
                         self.interp.evaljs('$("loading").textContent'))
        self.assertIn("Simbad", self.interp.evaljs('$("loading").textContent'))
        self.interp.evaljs('endLoad("Simbad"); 0')
        self.assertTrue(self.interp.evaljs('$("loading").hidden'))

    def test_badge_follows_simbad_fetch(self):
        """The badge appears while simbadFetchText is in flight and clears once the reply settles."""
        self.interp.evaljs(r"""
          var __bdDone = false;
          var __bdErr = null;
          (async function () {
            try {
              var p = simbadFetchText("http://smoke/simbad");
              if ($("loading").hidden)
                throw new Error("badge not shown in flight");
              var inFlight = String($("loading").textContent);
              if (inFlight.indexOf("Simbad") < 0)
                throw new Error("no name in badge: " + inFlight);
              for (var q = 0; q < 40; q++) await Promise.resolve();
              if (!$("loading").hidden)
                throw new Error("badge still shown after the reply");
            } catch (e) { __bdErr = String(e && e.message || e); }
            __bdDone = true;
          })();
        """)
        for _ in range(10):
            self.interp.evaljs("0")
        self.assertTrue(self.interp.evaljs("__bdDone === true"),
                        "badge driver did not finish")
        self.assertIsNone(self.interp.evaljs("__bdErr"))

    def test_today_button_sets_range_to_today(self):
        """Today sets a one-day range centered on tonight's midpoint.

        The clock is pinned to 2026-11-25 00:00 America/Phoenix, so
        tonight is 2026-11-25 and its closing midnight is 2026-11-26
        00:00: the range becomes 2026-11-25 12:00 to 2026-11-26 12:00
        no matter the previous duration.
        """
        pin = int(calendar.timegm((2026, 11, 25, 7, 0, 0)) * 1000)
        base = {
            "observatory": {"name": "Mount Graham (LBT)",
                            "lat": 32.70131, "lon": -109.88906,
                            "elevation_m": 3221.0,
                            "timezone": "America/Phoenix",
                            "preset": "Mount Graham (LBT)"},
            "objects": [{"name": "t", "ra": "18:36:56.3",
                         "dec": "+38:47:01.5"}],
        }
        for days in (2, 1):
            stored = dict(base)
            stored["time_range"] = {"start": "2026-11-20 00:00",
                                    "days": days}
            interp = self._fresh_interp(stored, pin_ms=pin)
            interp.evaljs('$("today-btn").click(); 0')
            self.assertEqual(interp.evaljs("state.time_range.start"),
                             "2026-11-25 12:00")
            self.assertEqual(interp.evaljs("state.time_range.days"), 1.0)
            self.assertEqual(interp.evaljs('$("start").value'),
                             "2026-11-25 12:00")
            self.assertEqual(interp.evaljs('$("end").value'),
                             "2026-11-26 12:00")


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class LoadHardeningTests(unittest.TestCase):
    """The first draw is not skipped when a data panel update fails.

    The page's init runs buildPresetSelect, refreshWsSelect,
    syncAllControls, addPanelOrderButtons, and draw in that order (then
    the quiet Simbad mirror online check); a throw anywhere before
    draw skips the draw and the saved workspace shows a blank chart.
    syncAllControls ends by rendering the target list, the finding
    chart and SED panels, and the Simbad mirror row, all from the
    stored state, so each of those failures must leave the chart drawn
    and report the failure in the panel's own status line.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        cls.script = re.findall(r"<script>(.*?)</script>",
                                cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        cls.stubs = (
            STUBS
            .replace("__ALL_IDS__", json.dumps(all_ids))
            .replace("__TZ_TABLE__", json.dumps(
                {"UTC": 0, "America/Phoenix": -7}))
            .replace("__SIMBAD_BODY__", json.dumps(""))
            .replace("__SED_GRID_BODY__", sed_grid_stub_body())
            .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
            .replace("__OPEN_METEO_BODY__", json.dumps(json.dumps({}))))

    def _stored(self):
        """LBT workspace with a named target and the data panels on."""
        return {
            "observatory": {"name": "Mount Graham (LBT)",
                            "lat": 32.70131, "lon": -109.88906,
                            "elevation_m": 3221.0,
                            "timezone": "America/Phoenix",
                            "preset": "Mount Graham (LBT)"},
            "objects": [{"name": "t", "ra": "18:36:56.3",
                         "dec": "+38:47:01.5"}],
            "options": {"windows": True, "finding": True, "sed": True},
            "time_range": {"start": "2026-11-25 00:00", "days": 1},
        }

    def _load(self, script):
        """Run the given page script with the stored state at a pinned clock."""
        pin = int(calendar.timegm((2026, 11, 25, 7, 0, 0)) * 1000)
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";\n0")
        interp.evaljs(
            "Date.now = function () { return %d; }; 0" % pin)
        interp.evaljs(
            'localStorage.setItem("airmass-gui-site-state", '
            + json.dumps(json.dumps(self._stored())) + "); 0")
        interp.evaljs(script + ";\n0")
        return interp

    def _throwing_script(self, fn):
        """The page script with fn made to throw at entry."""
        marker = "function %s() {" % fn
        self.assertEqual(self.script.count(marker), 1)
        return self.script.replace(
            marker, marker + " throw new Error('forced %s'); " % fn, 1)

    def test_sed_failure_still_draws_chart(self):
        """A throw in updateSedPanel at load leaves the chart drawn and names the failure in the SED panel."""
        interp = self._load(self._throwing_script("updateSedPanel"))
        self.assertTrue(interp.evaljs("lastPlot !== null"),
                        "chart not drawn after the SED panel failure")
        self.assertIn("SED panel failed",
                      interp.evaljs('$("sed-status").textContent'))

    def test_finding_failure_still_draws_chart(self):
        """A throw in updateFindingChart at load leaves the chart drawn and names the failure in the finding panel."""
        interp = self._load(self._throwing_script("updateFindingChart"))
        self.assertTrue(interp.evaljs("lastPlot !== null"),
                        "chart not drawn after the finding chart failure")
        self.assertIn("Finding chart failed",
                      interp.evaljs('$("finding-status").textContent'))

    def test_targets_failure_still_draws_chart(self):
        """A throw in renderTargets at load leaves the chart drawn and names the failure in the targets box."""
        interp = self._load(self._throwing_script("renderTargets"))
        self.assertTrue(interp.evaljs("lastPlot !== null"),
                        "chart not drawn after the targets list failure")
        self.assertIn("Targets list failed",
                      interp.evaljs('$("targets").textContent'))

    def test_clean_load_draws_chart(self):
        """The unmodified stored state loads and draws the chart."""
        interp = self._load(self.script)
        self.assertTrue(interp.evaljs("lastPlot !== null"))


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class PanelOrderTests(unittest.TestCase):
    """The up/down arrows in a panel header reorder the panel window.

    Each panel window's header carries a small up arrow and a small
    down arrow at its right end; clicking one moves that panel one
    visible slot in that direction within its column, the sidebar
    panels among themselves and the panels of the main column among
    themselves. Hidden panels are skipped, and the non-panel
    siblings (the chart box, the sidebar strip) bound the columns,
    so the arrows are disabled at the column ends. Showing or
    hiding an optional panel refreshes the arrows on the next
    redraw. The panel order is per-page only: it is not part of the
    saved state. The clock is pinned to 2026-11-25T19:00Z.
    """

    NOW = int(datetime(2026, 11, 25, 19, 0,
                       tzinfo=timezone.utc).timestamp() * 1000)

    BUILD_TREE = """
    (function () {
      function prepPanel(id) {
        var p = $(id);
        p.className = "panel";
        var h2 = document.createElement("h2");
        h2.textContent = id;
        p.appendChild(h2);
        return p;
      }
      var sidebar = $("sidebar");
      var ids = ["panel-observatory", "panel-time", "panel-display",
                 "panel-targets", "panel-workspace"], i;
      for (i = 0; i < ids.length; i++) sidebar.appendChild(prepPanel(ids[i]));
      sidebar.appendChild($("sidebar-strip"));
      var main = document.createElement("main");
      main.className = "chart-col";
      var chart = document.createElement("div");
      chart.className = "chart-box";
      main.appendChild(chart);
      main.appendChild(prepPanel("finding-panel"));
      main.appendChild(prepPanel("summary-panel"));
      main.appendChild(prepPanel("wxreport-panel"));
      main.appendChild(prepPanel("calendar-panel"));
      document.body.appendChild(sidebar);
      document.body.appendChild(main);
      __mainCol = main;
    })(); 0"""

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__", json.dumps(all_ids))
                     .replace("__TZ_TABLE__", json.dumps(tz_table))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter with the clock pinned at self.NOW."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs("Date.now = function () { return %d; }; 0"
                      % self.NOW)
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _setup(self, interp):
        """Pinned LBT state, the two column trees, and the arrows.

        The stub body carries the page's two panel columns: the five
        sidebar panels plus the sidebar strip, and the main column's
        chart box plus its four panels, with the finding chart and
        the weather report hidden as by default.
        """
        interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: [{\"name\": \"t\", \"ra\": \"18:36:56.3\","
            " \"dec\": \"+38:47:01.5\"}],"
            " options: { windows: true, calendar: true, threshold: 2.0 },"
            " time_range: { start: '2026-11-25T00:00', days: 1 } });"
            "syncAllControls(); 0")
        interp.evaljs(self.BUILD_TREE)
        interp.evaljs(
            '$("summary-panel").style.display = "";'
            '$("wxreport-panel").style.display = "none";'
            '$("finding-panel").style.display = "none";'
            '$("calendar-panel").style.display = ""; 0')
        interp.evaljs("addPanelOrderButtons(); 0")

    @staticmethod
    def _orders(interp):
        """The id (or class) of every child of both columns, in order."""
        return json.loads(interp.evaljs(
            "(function () {"
            " return JSON.stringify({"
            "  sidebar: $(\"sidebar\").children.map(function (c) {"
            "    return c.id; }),"
            "  main: __mainCol.children.map(function (c) {"
            "    return c.id || c.className; }) }); })()"))

    @staticmethod
    def _arrows(interp, panel_id):
        """The panel's header buttons: class, glyph, disabled flag."""
        return json.loads(interp.evaljs(
            "(function () {"
            " var h2 = $(\"%s\").children[0];"
            " var out = [];"
            " for (var i = 0; i < h2.children.length; i++)"
            "   out.push({ cls: h2.children[i].className || \"\","
            "              glyph: h2.children[i].textContent || \"\","
            "              disabled: !!h2.children[i].disabled });"
            " return JSON.stringify(out); })()" % panel_id))

    @classmethod
    def _click_arrow(cls, interp, panel_id, which):
        """Click the panel's up/down arrow; assert it exists."""
        ok = interp.evaljs(
            "(function () {"
            " var h2 = $(\"%s\").children[0];"
            " for (var i = 0; i < h2.children.length; i++)"
            "   if (h2.children[i].className === \"%s\") {"
            "     h2.children[i].click(); return true; }"
            " return false; })()" % (panel_id, which))
        assert ok is True, "no %s arrow on %s" % (which, panel_id)

    @classmethod
    def _disabled(cls, interp, panel_id, which):
        """Whether the panel's up/down arrow is disabled."""
        for arrow in cls._arrows(interp, panel_id):
            if arrow["cls"] == which:
                return arrow["disabled"]
        raise AssertionError("no %s arrow on %s" % (which, panel_id))

    def test_every_panel_header_gets_arrows(self):
        """All nine panels get up/down arrows, disabled at the ends.

        The sidebar column ends at the sidebar strip, the main
        column starts at the chart box, and the finding chart and
        the weather report are hidden, so the arrows with no
        visible neighbor in that direction are disabled.
        """
        interp = self._interp()
        self._setup(interp)
        panels = ["panel-observatory", "panel-time", "panel-display",
                  "panel-targets", "panel-workspace", "finding-panel",
                  "summary-panel", "wxreport-panel", "calendar-panel"]
        for panel in panels:
            arrows = self._arrows(interp, panel)
            self.assertEqual([a["cls"] for a in arrows], ["pu", "pd"])
            self.assertEqual(arrows[0]["glyph"], "\u25b2")
            self.assertEqual(arrows[1]["glyph"], "\u25bc")
        self.assertTrue(self._disabled(interp, "panel-observatory", "pu"))
        self.assertFalse(self._disabled(interp, "panel-observatory", "pd"))
        self.assertFalse(self._disabled(interp, "panel-workspace", "pu"))
        self.assertTrue(self._disabled(interp, "panel-workspace", "pd"))
        self.assertTrue(self._disabled(interp, "summary-panel", "pu"))
        self.assertTrue(self._disabled(interp, "calendar-panel", "pd"))
        orders = self._orders(interp)
        self.assertEqual(orders["sidebar"][-1], "sidebar-strip")
        self.assertEqual(orders["main"][0], "chart-box")

    def test_down_arrow_swaps_with_next_visible_panel(self):
        """The sidebar's down arrow moves a panel below the next one.

        Moving the observatory panel down swaps it with the time
        panel; the arrows are refreshed at the new ends, and the
        up arrow moves the panel back to its original slot.
        """
        interp = self._interp()
        self._setup(interp)
        self._click_arrow(interp, "panel-observatory", "pd")
        orders = self._orders(interp)
        self.assertEqual(orders["sidebar"][:2],
                         ["panel-time", "panel-observatory"])
        self.assertTrue(self._disabled(interp, "panel-time", "pu"))
        self.assertFalse(self._disabled(interp, "panel-observatory", "pd"))
        self._click_arrow(interp, "panel-observatory", "pu")
        orders = self._orders(interp)
        self.assertEqual(orders["sidebar"][:3],
                         ["panel-observatory", "panel-time",
                          "panel-display"])
        self.assertTrue(self._disabled(interp, "panel-observatory", "pu"))

    def test_up_arrow_skips_hidden_panels(self):
        """The main column's up arrow skips the hidden panels.

        The calendar's up arrow jumps over the hidden weather
        report to swap with the summary; above the calendar there
        is only the hidden finding chart and the chart box, so its
        up arrow is disabled, and so is the summary's down arrow
        over the hidden weather report.
        """
        interp = self._interp()
        self._setup(interp)
        self._click_arrow(interp, "calendar-panel", "pu")
        orders = self._orders(interp)
        self.assertEqual(orders["main"],
                         ["chart-box", "finding-panel", "calendar-panel",
                          "summary-panel", "wxreport-panel"])
        self.assertTrue(self._disabled(interp, "calendar-panel", "pu"))
        self.assertFalse(self._disabled(interp, "summary-panel", "pu"))
        self.assertTrue(self._disabled(interp, "summary-panel", "pd"))

    def test_showing_a_panel_refreshes_the_arrows(self):
        """Turning the weather report on re-enables the arrows above it.

        The checkbox shows the panel on the next redraw, which
        refreshes the arrows; the summary's up arrow then swaps it
        past the calendar back to its original slot.
        """
        interp = self._interp()
        self._setup(interp)
        self._click_arrow(interp, "calendar-panel", "pu")
        interp.evaljs(
            '$("wxreport-chk").checked = true;'
            '$("wxreport-chk").dispatchEvent({ type: "change" }); 0')
        interp.evaljs("flushTimers(); 0")
        self.assertEqual(interp.evaljs(
            '$("wxreport-panel").style.display'), "")
        self.assertFalse(self._disabled(interp, "summary-panel", "pu"))
        self._click_arrow(interp, "summary-panel", "pu")
        orders = self._orders(interp)
        self.assertEqual(orders["main"],
                         ["chart-box", "finding-panel", "summary-panel",
                          "calendar-panel", "wxreport-panel"])


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class DisplayJumpTests(unittest.TestCase):
    """A Display item name scrolls to its panel instead of toggling it.

    The eight Display names (Airmass chart, Windows, Weather
    report, Annual calendar, Finding chart, SED, Sky view,
    Notes) carry a
    panel-jump class and a data-panel attribute naming their panel;
    clicking a name prevents the label's default behavior (which
    would toggle the checkbox) and scrolls the page to the panel,
    smooth, top of view. A name whose panel is hidden turns the
    panel on through its own checkbox and then scrolls; a name
    whose panel is shown leaves the checkbox alone. The Max
    airmass and Curve items have no panel and keep plain names.
    The clock is pinned to 2026-11-25T19:00Z.
    """

    NOW = int(datetime(2026, 11, 25, 19, 0,
                       tzinfo=timezone.utc).timestamp() * 1000)

    NAMES = [("Airmass chart", "chart-box", "chart-chk", True),
             ("Windows", "summary-panel", "windows-chk", True),
             ("Weather report", "wxreport-panel", "wxreport-chk", False),
             ("Annual calendar", "calendar-panel", "calendar-chk", True),
             ("Finding chart", "finding-panel", "finding-chk", False),
             ("SED", "sed-panel", "sed-chk", False),
             ("Sky view", "sky-panel", "sky-chk", False),
             ("Notes", "notes-panel", "notes-chk", True)]

    BUILD_TREE = """
    (function () {
      var disp = $("panel-display");
      var items = [
        ["chart-box", "Airmass chart", "chart-chk"],
        ["summary-panel", "Windows", "windows-chk"],
        ["wxreport-panel", "Weather report", "wxreport-chk"],
        ["calendar-panel", "Annual calendar", "calendar-chk"],
        ["finding-panel", "Finding chart", "finding-chk"],
        ["sed-panel", "SED", "sed-chk"],
        ["sky-panel", "Sky view", "sky-chk"],
        ["notes-panel", "Notes", "notes-chk"]
      ];
      for (var i = 0; i < items.length; i++) {
        var label = document.createElement("label");
        label.className = "field";
        var span = document.createElement("span");
        span.className = "panel-jump";
        span.setAttribute("data-panel", items[i][0]);
        span.textContent = items[i][1];
        label.appendChild(span);
        label.appendChild($(items[i][2]));
        disp.appendChild(label);
      }
      document.body.appendChild(disp);
    })(); 0"""

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__", json.dumps(all_ids))
                     .replace("__TZ_TABLE__", json.dumps(tz_table))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__",
                              constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter with the clock pinned at self.NOW."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs("Date.now = function () { return %d; }; 0"
                      % self.NOW)
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _setup(self, interp):
        """Pinned LBT state with the Display names wired.

        The airmass chart, Windows, and the annual calendar are on, as
        by default; the other five panels are off. The Display labels
        are built
        the way the page's markup lays them out (a panel-jump name
        span next to its checkbox), then wireDisplayJumps attaches
        the click handlers.
        """
        interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: [{\"name\": \"t\", \"ra\": \"18:36:56.3\","
            " \"dec\": \"+38:47:01.5\"}],"
            " options: { windows: true, calendar: true, threshold: 2.0 },"
            " time_range: { start: '2026-11-25T00:00', days: 1 } });"
            "syncAllControls(); 0")
        interp.evaljs(self.BUILD_TREE)
        interp.evaljs("wireDisplayJumps(); 0")

    def _click_name(self, interp, name):
        """Click the Display name; assert it exists."""
        ok = interp.evaljs(
            "(function () {"
            " var s = document.querySelectorAll('.panel-jump');"
            " for (var i = 0; i < s.length; i++)"
            "   if (s[i].textContent === '%s') { s[i].click(); return true; }"
            " return false; })()" % name)
        assert ok is True, "no Display name %r" % name

    def _scrolled(self, interp):
        """The recorded scrollIntoView calls."""
        return json.loads(interp.evaljs("JSON.stringify(__scrolled)"))

    def test_markup_carries_the_jump_targets(self):
        """Each Display name span names its panel; Max airmass and
        Curve do not."""
        pairs = re.findall(
            r'<label class="field"><span class="panel-jump"'
            r' data-panel="([a-z-]+)">([^<]+)</span>'
            r'<input id="([a-z]+)-chk"',
            self.page)
        self.assertEqual(pairs, [
            ("chart-box", "Airmass chart", "chart"),
            ("summary-panel", "Windows", "windows"),
            ("wxreport-panel", "Weather report", "wxreport"),
            ("calendar-panel", "Annual calendar", "calendar"),
            ("finding-panel", "Finding chart", "finding"),
            ("sed-panel", "SED", "sed"),
            ("sky-panel", "Sky view", "sky"),
            ("notes-panel", "Notes", "notes"),
        ])
        for name in ("Max airmass", "Curve"):
            m = re.search(r'<label class="field"><span>%s</span>' % name,
                          self.page)
            self.assertIsNotNone(m, name)
            self.assertNotIn("panel-jump", m.group(0))

    def test_each_name_jumps_to_its_panel(self):
        """Clicking every Display name scrolls to its own panel."""
        interp = self._interp()
        self._setup(interp)
        for name, panel, _chk, _on in self.NAMES:
            before = len(self._scrolled(interp))
            self._click_name(interp, name)
            scrolled = self._scrolled(interp)
            self.assertEqual(len(scrolled), before + 1, name)
            self.assertEqual(scrolled[-1]["id"], panel, name)
            self.assertEqual(scrolled[-1]["behavior"], "smooth", name)
            self.assertEqual(scrolled[-1]["block"], "start", name)

    def test_name_click_prevents_the_label_toggle(self):
        """The name's click handler calls preventDefault, so the
        label never toggles its checkbox."""
        interp = self._interp()
        self._setup(interp)
        self._click_name(interp, "Windows")
        prevented = json.loads(interp.evaljs(
            "JSON.stringify(__prevented.map(function (el) {"
            " return { text: el.textContent, panel: el.getAttribute("
            "'data-panel') }; }))"))
        self.assertEqual(prevented[-1],
                         {"text": "Windows", "panel": "summary-panel"})

    def test_name_click_does_not_uncheck_a_shown_panel(self):
        """Clicking Windows' name leaves its checkbox checked and
        its panel shown."""
        interp = self._interp()
        self._setup(interp)
        self._click_name(interp, "Windows")
        self.assertTrue(interp.evaljs('$("windows-chk").checked'))
        self.assertEqual(interp.evaljs('$("summary-panel").style.display'),
                         "")

    def test_name_click_shows_a_hidden_panel(self):
        """Clicking Weather report's name turns the report on through
        its checkbox, shows the panel, and scrolls to it."""
        interp = self._interp()
        self._setup(interp)
        self.assertFalse(interp.evaljs('$("wxreport-chk").checked'))
        self.assertEqual(interp.evaljs('$("wxreport-panel").style.display'),
                         "none")
        self._click_name(interp, "Weather report")
        self.assertTrue(interp.evaljs('$("wxreport-chk").checked'))
        self.assertEqual(interp.evaljs('$("wxreport-panel").style.display'),
                         "")
        self.assertEqual(self._scrolled(interp)[-1]["id"],
                         "wxreport-panel")


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class FindingHoverLayoutTests(unittest.TestCase):
    """The finding chart's hover info is split across the two panes.

    The left pane below the star chart (#finding-nearest) shows the
    cursor position and, when a row is available, the nearest
    object's name, angular offset from the cursor, and the basic
    field table (findingBasicTable: RA/Dec, Mags, SpT, Type, From
    target, Bib/Notes, a "-" cell where a field is blank); the right
    pane below the sky image (#finding-details) shows only the record
    expansion (findingDetailTable: Parallax, Distance, Proper motion,
    Radial velocity, Identifiers, a "-" cell where the record lacks
    the field, a single "querying" row while the lookup is in
    flight). clearFindingInfo restores the placeholder in the left
    element and empties the right one. The star chart canvas, the
    sky image and the two panes stay the same shared size across
    window resizes, even when the resize colds the star cache. A
    hover selects the nearest Simbad row drawn in the pane the
    cursor is in, so a row queried past a pane's field never
    steals the hover. A row the draw caps left undrawn is excluded from the star chart's hover as well, so an invisible row under the cursor never steals it. The sky image's RA offset is signed (west negative), so a star west of the target still answers to the hover on either pane. Releasing a manual resize of the finding window (mouseup or touchend) re-runs its shared square layout, since the browser reflows the window's content width only then. The clock is pinned to 2026-11-25T19:00Z.
    """

    NOW = int(datetime(2026, 11, 25, 19, 0,
                       tzinfo=timezone.utc).timestamp() * 1000)

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__", json.dumps(all_ids))
                     .replace("__TZ_TABLE__", json.dumps(tz_table))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter with the clock pinned at self.NOW."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs("Date.now = function () { return %d; }; 0"
                      % self.NOW)
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _setup_hover(self, interp):
        """Pinned LBT state with a one-row findingHover for Vega."""
        interp.evaljs(
            "state = normalizeState({"
            " observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: [{\"name\": \"Vega\", \"ra\": \"18:36:56.3\","
            " \"dec\": \"+38:47:01.5\"}],"
            " options: { windows: true, calendar: true, threshold: 2.0,"
            " finding: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1 } });"
            "syncAllControls();"
            "var fc = $('finding-chart');"
            "fc.getContext = function () { return __ctx; }; 0")
        interp.evaljs(
            "findingHover = { center: { raDeg: 279.2347, dec: 38.7837 },"
            " rows: [{ name: 'Vega', raDeg: 279.2347, dec: 38.7837,"
            " v: 0.03, distArcsec: 12.5 }],"
            " radiusArcmin: 7.5, label: 'Vega', centerIdx: 0 }; 0")

    def test_hover_line_under_chart_table_under_image(self):
        """updateFindingInfoAt puts the cursor + nearest line and the
        basic table in #finding-nearest and the expansion table in
        #finding-details.

        The Vega record is the archived sim-id reply
        (fixtures/simbad_vega.txt) parsed by the page's own
        simbadParseRecord.
        """
        interp = self._interp()
        self._setup_hover(interp)
        vega = VEGA_FIXTURE.read_text(encoding="utf-8")
        interp.evaljs(
            "findingDetailsCache['Vega'] = { ok: true, record:"
            " simbadParseRecord(" + json.dumps(vega) + ") }; 0")
        out = interp.evaljs(
            "updateFindingInfoAt({ raDeg: 279.235, dec: 38.784 });"
            ' JSON.stringify({ left: $("finding-nearest").innerHTML,'
            ' right: $("finding-details").innerHTML })')
        info = json.loads(out)
        self.assertIn("Cursor:", info["left"])
        self.assertIn("Nearest: Vega", info["left"])
        self.assertIn("from cursor", info["left"])
        self.assertNotIn("from cursor", info["right"])
        self.assertIn("<table>", info["left"])
        self.assertIn("<table>", info["right"])
        for label in ("RA/Dec", "Mags", "SpT", "Type", "From target",
                      "Bib/Notes"):
            self.assertIn(label, info["left"])
            self.assertNotIn(label, info["right"])
        for label in ("Parallax", "Distance", "Proper motion",
                      "Radial velocity", "Identifiers"):
            self.assertNotIn(label, info["left"])
            self.assertIn(label, info["right"])

    def test_hover_sparse_row_fixed_rows(self):
        """A row with no optional fields still renders every basic
        row in the left pane with a "-" cell, and the right pane shows
        a single "querying" row while the record lookup is in flight,
        then the five expansion rows, all "-", once the record is
        (nonexistent) and cached.
        """
        interp = self._interp()
        self._setup_hover(interp)
        interp.evaljs(
            "findingHover.rows.push({ name: 'faint object',"
            " raDeg: 279.5, dec: 38.7 }); 0")
        out = interp.evaljs(
            "updateFindingInfoAt({ raDeg: 279.5, dec: 38.7 });"
            ' JSON.stringify({ left: $("finding-nearest").innerHTML,'
            ' right: $("finding-details").innerHTML })')
        info = json.loads(out)
        self.assertIn("Nearest: faint object", info["left"])
        for label in ("RA/Dec", "Mags", "SpT", "Type", "From target",
                      "Bib/Notes"):
            self.assertIn(label, info["left"])
        self.assertEqual(info["left"].count("<td>-</td>"), 5,
                         info["left"])
        self.assertNotIn("querying", info["left"])
        self.assertIn("querying Simbad", info["right"])
        self.assertEqual(info["right"].count("<tr>"), 1, info["right"])
        interp.evaljs(
            'findingDetailsCache["faint object"] = { ok: true,'
            " record: null }; 0")
        right2 = interp.evaljs(
            "updateFindingInfoAt({ raDeg: 279.5, dec: 38.7 });"
            ' JSON.stringify($("finding-details").innerHTML)')
        for label in ("Parallax", "Distance", "Proper motion",
                      "Radial velocity", "Identifiers"):
            self.assertIn("<th>%s</th><td>-</td>" % label, right2)
        self.assertNotIn("querying", right2)
        self.assertNotIn("<th>RA/Dec</th>", right2)

    def test_clear_finding_info_split(self):
        """clearFindingInfo restores the placeholder under the chart
        and empties the detail element under the image."""
        interp = self._interp()
        self._setup_hover(interp)
        interp.evaljs(
            "updateFindingInfoAt({ raDeg: 279.235, dec: 38.784 }); 0")
        interp.evaljs("clearFindingInfo(); 0")
        left = interp.evaljs('JSON.stringify($("finding-nearest").innerHTML)')
        right = interp.evaljs('JSON.stringify($("finding-details").innerHTML)')
        self.assertIn(
            "Hover the star chart or the sky image for object info", left)
        self.assertEqual(right, '""')

    def test_panes_stay_linked_on_window_resize(self):
        """A window resize keeps the star chart and sky image the same
        size.

        The star cache key includes the canvas size, so a resize that
        moves the shared square colds the cache; the canvas must then
        be re-sized with the image and the panes right away, not left
        at its old size until the re-query answers (in the stub the
        Simbad reply is empty, so it never does, and the mismatch
        would persist).
        """
        interp = self._interp()
        interp.evaljs(
            "state = normalizeState({"
            " observatory: { name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: [{name: 'Vega', ra: '279.2347', dec: '38.7837'}],"
            " options: { finding: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1 } });"
            "applyTheme('dark');"
            "$('finding-target').value = '0';"
            "$('finding-zoom').value = '1000';"
            "var fc = $('finding-chart');"
            "fc.getContext = function () { return __ctx; };"
            "var c = objCoords(state.objects[0], Date.now());"
            "var q = findingQueryRadius(7.5, findingCanvasSize());"
            "findingCache[c.raDeg.toFixed(4) + ',' + c.dec.toFixed(4) + "
            " ',' + q.toFixed(1)] = {"
            " rows: [{ name: 'Vega', raDeg: c.raDeg, dec: c.dec, v: 0.03 }],"
            " count: 1 };"
            "updateFindingChart(); 0")
        probe = ("JSON.stringify({ canvas: $('finding-chart').style.width,"
                 " canvasH: $('finding-chart').style.height,"
                 " img: $('finding-img').style.width,"
                 " imgH: $('finding-img').style.height,"
                 " paneL: $('finding-chart-pane').style.width,"
                 " paneR: $('finding-img-pane').style.width,"
                 " size: findingCanvasSize() + 'px' })")
        for cw in (300, 1100):
            interp.evaljs(
                "$('finding-panes').clientWidth = %d;"
                "__winHandlers['resize'](); flushTimers(); 0" % cw)
            sizes = json.loads(interp.evaljs(probe))
            for key in ("canvas", "canvasH", "img", "imgH",
                        "paneL", "paneR"):
                self.assertEqual(sizes[key], sizes["size"], key)

    def test_image_hover_nearest_inside_image_field(self):
        """Hovering the sky image selects the nearest star inside the
        image's square field.

        The star query pads the radius out to the canvas
        half-diagonal (findingQueryRadius), so rows exist between
        the image's square field and the canvas; such a row must not
        win even when it is closer to the cursor, or a hover at the
        image edge shows details and a star chart crosshair but no
        crosshair on the image at all. With a 220 px canvas and the
        7.5 arcmin display radius, the image half-field is 0.125 deg
        and the canvas half-side is 110/102 of that.
        """
        interp = self._interp()
        self._setup_hover(interp)
        interp.evaljs(
            "$('finding-panes').clientWidth = 300;"
            "$('finding-img').clientWidth = 220;"
            "$('finding-img').clientHeight = 220;"
            "findingHover.rows = ["
            " { name: 'in-star', raDeg: 279.2347, dec: 38.8837,"
            "   v: 2.0, distArcsec: 12.5 },"
            " { name: 'edge-star', raDeg: 279.2347, dec: 38.9117,"
            "   v: 1.0, distArcsec: 25.5 } ]; 0")
        interp.evaljs(
            "$('finding-img').dispatchEvent("
            "{ type: 'mousemove', clientX: 110, clientY: 0 }); 0")
        out = interp.evaljs(
            "JSON.stringify({ name: findingChartHighlight &&"
            " findingChartHighlight.name,"
            " imgPt: FINDING_SLOT.imgHighlightPt,"
            " chartPt: FINDING_SLOT.chartHighlightPt,"
            " left: $('finding-nearest').innerHTML })")
        info = json.loads(out)
        self.assertEqual(info["name"], "in-star")
        self.assertIn("Nearest: in-star", info["left"])
        self.assertIsNotNone(info["imgPt"])
        self.assertIsNotNone(info["chartPt"])

    def test_chart_hover_nearest_inside_canvas(self):
        """Hovering the star chart selects the nearest star drawn on
        the canvas.

        The queried rows reach the query circle, past the canvas
        square's corners (findingQueryRadius); a row in that ring
        must not win even when it is closer to the cursor, or a
        hover near the canvas edge shows details but no crosshair.
        With a 220 px canvas and the 7.5 arcmin display radius the
        canvas half-side is 110/102 of 0.125 deg in dec and that
        over cos(dec) in ra; the query circle is 7.5 arcmin times
        sqrt(2) times 110/102 (11.4 arcmin).
        """
        interp = self._interp()
        self._setup_hover(interp)
        interp.evaljs(
            "$('finding-panes').clientWidth = 300;"
            "findingHover.rows = ["
            " { name: 'edge-row', raDeg: 279.2347 + 0.160,"
            "   dec: 38.8137, v: 2.0, distArcsec: 20.5 },"
            " { name: 'outer-row', raDeg: 279.2347 + 0.176,"
            "   dec: 38.8137, v: 1.0, distArcsec: 26.5 } ]; 0")
        out = interp.evaljs(
            "var size = findingCanvasSize();"
            "var scale = (size / 2 - 8) / d2r(7.5 / 60);"
            "var p = gnomonicProject(279.2347 + 0.169, 38.8137,"
            " 279.2347, 38.7837);"
            "updateFindingInfo(size / 2 - p.x * scale,"
            " size / 2 - p.y * scale);"
            "JSON.stringify({ name: findingChartHighlight &&"
            " findingChartHighlight.name,"
            " chartPt: FINDING_SLOT.chartHighlightPt,"
            " left: $('finding-nearest').innerHTML })")
        info = json.loads(out)
        self.assertEqual(info["name"], "edge-row")
        self.assertIn("Nearest: edge-row", info["left"])
        self.assertIsNotNone(info["chartPt"])

    def test_image_hover_west_of_center(self):
        """Hovering a star west of the target still selects it.

        The image's linear pixel scale takes the RA offset signed
        (west negative); wrap360 wraps a negative offset to near
        360 degrees, so a west row read as a half-turn away was
        excluded from the image hover and its crosshair clamped off
        the image: only stars east of the target answered. The
        cursor sits on the west row's image pixel.
        """
        interp = self._interp()
        self._setup_hover(interp)
        interp.evaljs(
            "$('finding-panes').clientWidth = 300;"
            "$('finding-img').clientWidth = 220;"
            "$('finding-img').clientHeight = 220;"
            "findingHover.rows = ["
            " { name: 'west-star', raDeg: 279.2347 - 0.0167,"
            "   dec: 38.7837, v: 2.0, distArcsec: 97.0 },"
            " { name: 'center-star', raDeg: 279.2347, dec: 38.7837,"
            "   v: 1.0, distArcsec: 5.0 } ];"
            "var size = findingCanvasSize();"
            "var fov = findingHover.radiusArcmin / 30;"
            "var ix = size / 2 + 0.0167 * Math.cos(d2r(38.7837))"
            " / fov * size;"
            "$('finding-img').dispatchEvent("
            "{ type: 'mousemove', clientX: ix, clientY: size / 2 }); 0")
        out = interp.evaljs(
            "JSON.stringify({ name: findingChartHighlight &&"
            " findingChartHighlight.name,"
            " imgPt: FINDING_SLOT.imgHighlightPt,"
            " chartPt: FINDING_SLOT.chartHighlightPt,"
            " left: $('finding-nearest').innerHTML })")
        info = json.loads(out)
        self.assertEqual(info["name"], "west-star")
        self.assertIn("Nearest: west-star", info["left"])
        self.assertIsNotNone(info["imgPt"])
        self.assertGreater(info["imgPt"]["x"], 110)
        self.assertIsNotNone(info["chartPt"])

    def test_chart_hover_west_of_center_marks_image(self):
        """A chart hover on a star west of the target marks the image.

        The star chart projects gnomonically, so its crosshair was
        always right; the image overlay used wrap360 for the RA
        offset, which clamped the same star off the image, so only
        the chart showed the crosshair for a west star.
        """
        interp = self._interp()
        self._setup_hover(interp)
        interp.evaljs(
            "$('finding-panes').clientWidth = 300;"
            "findingHover.rows = ["
            " { name: 'west-star', raDeg: 279.2347 - 0.0167,"
            "   dec: 38.7837, v: 2.0, distArcsec: 97.0 } ];"
            "var size = findingCanvasSize();"
            "var scale = (size / 2 - 8) / d2r(7.5 / 60);"
            "var p = gnomonicProject(279.2347 - 0.0167, 38.7837,"
            " 279.2347, 38.7837);"
            "updateFindingInfo(size / 2 - p.x * scale,"
            " size / 2 - p.y * scale); 0")
        out = interp.evaljs(
            "JSON.stringify({ name: findingChartHighlight &&"
            " findingChartHighlight.name,"
            " imgPt: FINDING_SLOT.imgHighlightPt,"
            " chartPt: FINDING_SLOT.chartHighlightPt })")
        info = json.loads(out)
        self.assertEqual(info["name"], "west-star")
        self.assertIsNotNone(info["imgPt"])
        self.assertGreater(info["imgPt"]["x"], 110)
        self.assertIsNotNone(info["chartPt"])

    def test_finding_panel_resize_release_refreshes_layout(self):
        """Releasing a manual resize of the finding window re-lays it out.

        The shared square derives from the window's inner width
        (findingCanvasSize), which the browser reflows as the drag
        progresses; nothing re-runs the finding layout on the
        reflow, so the release itself (mouseup and touchend) must
        refresh it, not wait for the next target change. The stub
        elements' clientWidth does not follow style.width, so each
        drag step is followed by an explicit reflow emulation.
        """
        interp = self._interp()
        self._setup_hover(interp)
        interp.evaljs(
            "$('finding-zoom').value = '1000';"
            "var el = $('finding-panel');"
            "el.clientWidth = 700; el.clientHeight = 400;"
            "$('finding-panes').clientWidth = 700;"
            "updateFindingChart(); 0")
        probe = ("JSON.stringify({ canvas: $('finding-chart').style.width,"
                 " canvasH: $('finding-chart').style.height,"
                 " img: $('finding-img').style.width,"
                 " imgH: $('finding-img').style.height,"
                 " paneL: $('finding-chart-pane').style.width,"
                 " paneR: $('finding-img-pane').style.width,"
                 " size: findingCanvasSize() + 'px' })")
        sizes = json.loads(interp.evaljs(probe))
        for key in ("canvas", "canvasH", "img", "imgH",
                    "paneL", "paneR"):
            self.assertEqual(sizes[key], sizes["size"], key)
        self.assertEqual(sizes["size"], "345px")

        # Mouse: grab the corner, drag out, release.
        interp.evaljs(
            "var el = $('finding-panel');"
            "el.dispatchEvent({ type: 'mousedown', button: 0,"
            " clientX: 690, clientY: 390,"
            " preventDefault: function () {} }); 0")
        self.assertEqual(interp.evaljs("dragState && dragState.mode"),
                         "corner")
        interp.evaljs(
            "(__winAll['mousemove'] || []).forEach(function (fn) {"
            " fn({ clientX: 790, clientY: 390 }); }); 0")
        self.assertEqual(
            interp.evaljs("$('finding-panel').style.width"), "800px")
        interp.evaljs(
            "var el = $('finding-panel');"
            "el.clientWidth = 800; $('finding-panes').clientWidth = 790; 0")
        interp.evaljs(
            "(__winAll['mouseup'] || []).forEach(function (fn) { fn(); }); 0")
        sizes = json.loads(interp.evaljs(probe))
        for key in ("canvas", "canvasH", "img", "imgH",
                    "paneL", "paneR"):
            self.assertEqual(sizes[key], "390px", key)

        # Touch: grab the corner, drag out, release.
        interp.evaljs(
            "var el = $('finding-panel');"
            "el.dispatchEvent({ type: 'touchstart',"
            " touches: [{ clientX: 790, clientY: 390 }],"
            " preventDefault: function () {} }); 0")
        self.assertEqual(interp.evaljs("touchState && touchState.mode"),
                         "corner")
        interp.evaljs(
            "var el = $('finding-panel');"
            "el.dispatchEvent({ type: 'touchmove',"
            " touches: [{ clientX: 880, clientY: 390 }],"
            " preventDefault: function () {} }); 0")
        self.assertEqual(
            interp.evaljs("$('finding-panel').style.width"), "890px")
        interp.evaljs(
            "var el = $('finding-panel');"
            "el.clientWidth = 890; $('finding-panes').clientWidth = 880; 0")
        interp.evaljs(
            "var el = $('finding-panel');"
            "el.dispatchEvent({ type: 'touchend', touches: [] }); 0")
        sizes = json.loads(interp.evaljs(probe))
        for key in ("canvas", "canvasH", "img", "imgH",
                    "paneL", "paneR"):
            self.assertEqual(sizes[key], "435px", key)

    def test_undrawn_row_does_not_steal_hover(self):
        """A chart hover cannot select a star the draw caps skipped.

        drawFindingChart draws at most FINDING_DRAW_CAP stars with a
        V magnitude, so in a crowded field a queried row inside the
        canvas is left undrawn; that row must not win the hover even
        with the cursor on it, or a visible star nearby shows
        details but no crosshair. With the 220 px canvas and the 7.5
        arcmin display radius the canvas half-side is 110/102 of
        0.125 deg in dec; the cursor sits on the 402nd with-V row
        (past the cap), 1 arcmin from the nearest drawn row.
        """
        interp = self._interp()
        interp.evaljs(
            "state = normalizeState({"
            " observatory: { name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: [{name: 'Vega', ra: '279.2347', dec: '38.7837'}],"
            " options: { finding: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1 } });"
            "applyTheme('dark');"
            "$('finding-target').value = '0';"
            "$('finding-zoom').value = '1000';"
            "var fc = $('finding-chart');"
            "fc.getContext = function () { return __ctx; };"
            "$('finding-panes').clientWidth = 300;"
            "var c = objCoords(state.objects[0], Date.now());"
            "var q = findingQueryRadius(7.5, findingCanvasSize());"
            "var rows = [{ name: 'visible-star', raDeg: c.raDeg,"
            " dec: c.dec + 2 / 60, v: 5.0 }];"
            "for (var i = 0; i < 400; i++) rows.push("
            " { name: 'filler ' + i, raDeg: c.raDeg + (i % 40) * 2 / 3600,"
            " dec: c.dec + (5 + (i % 12) / 10) / 60, v: 10.0 });"
            "rows.push({ name: 'invisible-star', raDeg: c.raDeg,"
            " dec: c.dec + 3 / 60, v: 5.0 });"
            "findingCache[c.raDeg.toFixed(4) + ',' + c.dec.toFixed(4) + "
            " ',' + q.toFixed(1)] = { rows: rows, count: rows.length };"
            "updateFindingChart(); 0")
        out = interp.evaljs(
            "var size = findingCanvasSize();"
            "var scale = (size / 2 - 8) / d2r(7.5 / 60);"
            "var p = gnomonicProject(findingHover.center.raDeg,"
            " findingHover.center.dec + 3 / 60,"
            " findingHover.center.raDeg, findingHover.center.dec);"
            "updateFindingInfo(size / 2 - p.x * scale,"
            " size / 2 - p.y * scale);"
            "JSON.stringify({ name: findingChartHighlight &&"
            " findingChartHighlight.name,"
            " left: $('finding-nearest').innerHTML })")
        info = json.loads(out)
        self.assertEqual(info["name"], "visible-star")
        self.assertIn("Nearest: visible-star", info["left"])


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class NightOfTests(unittest.TestCase):
    """The Night-of dropdown lists local nights and sets the range to one.

    The clock is pinned to 2026-11-25T19:00Z, local noon of Nov 25 in
    America/Phoenix. The dropdown offers the local day before the
    current local day (tagged "yesterday") through 14 days ahead
    (tagged with the year): 16 nights, each a one-day range starting
    at that local day's midnight. Each label carries the Moon's
    illumination at the night's closing local midnight and the max
    altitude of up to two targets over the night. Choosing a night
    sets the range to that local day; a range whose start is not on
    an offered night leaves "(custom range)" selected, and choosing
    it changes nothing.
    """

    NOW = int(datetime(2026, 11, 25, 19, 0,
                       tzinfo=timezone.utc).timestamp() * 1000)

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__", json.dumps(all_ids))
                     .replace("__TZ_TABLE__", json.dumps(tz_table))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter with the clock pinned at self.NOW."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs("Date.now = function () { return %d; }; 0"
                      % self.NOW)
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _set_state(self, interp, start, days):
        """Normalize an LBT state with one target (Vega) into the page."""
        interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: [{\"name\": \"Vega\", \"ra\": \"18:36:56.3\","
            " \"dec\": \"+38:47:01.5\"}],"
            " options: { windows: true, threshold: 2.0 },"
            " time_range: { start: %r, days: %r } }); 0" % (start, days))

    def _options(self, interp):
        """The [value, label] pairs currently in the #night-of select."""
        return json.loads(interp.evaljs(
            "JSON.stringify($('night-of').children.map("
            "function (o) { return [o.value, o.textContent]; }))"))

    @staticmethod
    def _moon_illum(t):
        """Illuminated fraction of the Moon at t from astropy positions.

        The fraction is (1 + cos phi)/2 where phi is the
        Sun-Moon-Earth phase angle; the Sun and Moon geocentric
        positions come from get_sun and get_body.
        """
        geoc = EarthLocation(0 * u.m, 0 * u.m, 0 * u.m)
        moon = get_body("moon", t, location=geoc).cartesian
        sun = get_sun(t).cartesian
        to_sun = sun - moon
        to_earth = -moon
        cos_phi = float(np.dot(to_sun.xyz.value, to_earth.xyz.value)
                        / (np.linalg.norm(to_sun.xyz.value)
                           * np.linalg.norm(to_earth.xyz.value)))
        return (1.0 + cos_phi) / 2.0

    def test_night_of_lists_yesterday_through_fourteen_ahead(self):
        """Sixteen nights are offered, tagged, with moon percent in each."""
        interp = self._interp()
        self._set_state(interp, "2026-11-25T00:00", 2.0)
        interp.evaljs("refreshNightOf(); 0")
        opts = self._options(interp)
        self.assertEqual(opts[0], ["", "(custom range)"])
        vals = [o[0] for o in opts[1:]]
        self.assertEqual(
            vals, ["2026-11-%02d" % d for d in range(24, 31)]
            + ["2026-12-%02d" % d for d in range(1, 10)])
        labels = [o[1] for o in opts[1:]]
        self.assertIn("yesterday", labels[0])
        self.assertIn("tonight", labels[1])
        self.assertIn("tomorrow", labels[2])
        for lab in labels[3:]:
            self.assertIn("2026", lab)
        for lab in labels:
            self.assertRegex(lab, r" moon \d+%$")
            self.assertRegex(lab, "Vega \\d+°")

    def test_night_of_change_sets_range_to_that_night(self):
        """Choosing a night sets the range to that local day, one day long."""
        interp = self._interp()
        self._set_state(interp, "2026-11-25T00:00", 2.0)
        interp.evaljs("refreshNightOf(); 0")
        interp.evaljs(
            "$('night-of').value = '2026-11-26';"
            "$('night-of').dispatchEvent({ type: 'change' }); 0")
        got = json.loads(interp.evaljs(
            "JSON.stringify({ start: state.time_range.start,"
            " days: state.time_range.days,"
            " ctl: $('start').value })"))
        self.assertEqual(got["start"], "2026-11-26 00:00")
        self.assertEqual(got["days"], 1)
        self.assertEqual(got["ctl"], "2026-11-26 00:00")

    def test_night_of_change_ignores_custom_range(self):
        """Choosing "(custom range)" leaves the range unchanged."""
        interp = self._interp()
        self._set_state(interp, "2026-01-15T00:00", 2.0)
        interp.evaljs("refreshNightOf(); 0")
        interp.evaljs(
            "$('night-of').value = '';"
            "$('night-of').dispatchEvent({ type: 'change' }); 0")
        got = json.loads(interp.evaljs(
            "JSON.stringify({ start: state.time_range.start,"
            " days: state.time_range.days })"))
        self.assertEqual(got["start"], "2026-01-15T00:00")
        self.assertEqual(got["days"], 2.0)

    def test_night_of_selects_the_shown_night(self):
        """The night the range starts on is selected; none for custom."""
        interp = self._interp()
        self._set_state(interp, "2026-11-25T00:00", 1.0)
        interp.evaljs("refreshNightOf(); 0")
        self.assertEqual(
            json.loads(interp.evaljs("JSON.stringify($('night-of').value)")),
            "2026-11-25")
        self._set_state(interp, "2026-01-15T00:00", 2.0)
        interp.evaljs("refreshNightOf(); 0")
        self.assertEqual(
            json.loads(interp.evaljs("JSON.stringify($('night-of').value)")),
            "")

    def test_night_of_labels_match_astropy(self):
        """Tonight's label: moon percent and Vega max alt agree with astropy.

        The moon percent is at the night's closing local midnight
        (2026-11-26 07:00 UTC at America/Phoenix); the Vega altitude is
        the max over the night sampled at the same half-hour grid the
        page uses, against astropy's refraction-free apparent altitude.
        """
        interp = self._interp()
        self._set_state(interp, "2026-11-25T00:00", 2.0)
        interp.evaljs("refreshNightOf(); 0")
        opts = self._options(interp)
        tonight = [o[1] for o in opts if o[0] == "2026-11-25"][0]
        m = re.search(r"moon (\d+)%$", tonight)
        self.assertIsNotNone(m)
        illum = self._moon_illum(Time("2026-11-26 07:00:00"))
        self.assertAlmostEqual(int(m.group(1)), illum * 100, delta=1.0)
        am = re.search(r"Vega (\d+)°", tonight)
        self.assertIsNotNone(am)
        loc = EarthLocation.from_geodetic(
            LBT.lon * u.deg, LBT.lat * u.deg, LBT.elevation_m)
        best = -90.0
        for i in range(49):
            ts = Time("2026-11-25 07:00:00") + i * 1800 * u.s
            aa = AltAz(obstime=ts, location=loc)
            aa.refraction = 0 * u.deg
            alt = float(VEGA.transform_to(aa).alt.deg)
            if alt > best:
                best = alt
        self.assertAlmostEqual(int(am.group(1)), best, delta=0.5)


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class WorkspacePresetTests(unittest.TestCase):
    """Named workspace presets carry a save stamp and rich labels.

    Saved entries are name -> {state, saved}, where saved is the UTC
    wall time the workspace was saved. The dropdown label of such an
    entry is its name, the saved state's observatory, the target
    count, and the save time; an entry saved by an older version as a
    bare state keeps its name only as the label. Load accepts both
    shapes; Delete removes the entry.
    """

    WS = "airmass-gui:workspaces"

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__", json.dumps(all_ids))
                     .replace("__TZ_TABLE__", json.dumps(tz_table))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter with the clock pinned at 2026-11-25T19:00Z."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs(
            "Date.now = function () {"
            " return " + str(int(datetime(2026, 11, 25, 19, 0,
                                          tzinfo=timezone.utc)
                                     .timestamp() * 1000)) + "; }; 0")
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _set_state(self, interp):
        """Normalize an LBT state with one target (Vega) into the page."""
        interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: [{\"name\": \"Vega\", \"ra\": \"18:36:56.3\","
            " \"dec\": \"+38:47:01.5\"}],"
            " options: { windows: true, threshold: 2.0 },"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } }); 0")

    def _ws(self, interp):
        """The parsed name -> entry map currently in browser storage."""
        raw = interp.evaljs("localStorage.getItem('%s')" % self.WS)
        return json.loads(raw) if raw else {}

    def _ws_options(self, interp):
        """The [value, label] pairs currently in the #ws-select select."""
        return json.loads(interp.evaljs(
            "JSON.stringify($('ws-select').children.map("
            "function (o) { return [o.value, o.textContent]; }))"))

    def _seed(self, interp):
        """Seed storage with a v2 entry (Alpha) and a legacy entry (Beta)."""
        interp.evaljs(
            "localStorage.setItem('%s', JSON.stringify({"
            " Alpha: { state: { observatory: {"
            " name: 'Kitt Peak (Mayall 4m)', lat: 31.96333,"
            " lon: -111.6, elevation_m: 2120,"
            " timezone: 'America/Phoenix' },"
            " objects: [{ name: 'a', ra: '5:55:40.8',"
            " dec: '+38:47:01.28' },"
            " { name: 'b', ra: '18:36:56.3', dec: '+38:47:01.5' }],"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } },"
            " saved: '2026-11-01 05:00 UTC' },"
            " Beta: { observatory: { name: 'X', lat: 10.0,"
            " lon: 20.0, elevation_m: 100.0, timezone: 'UTC' },"
            " objects: [], time_range: {"
            " start: '2026-11-25T00:00', days: 1.0 } }"
            "})); 0" % self.WS)

    def test_save_stores_state_with_saved_stamp(self):
        """Saving stores {state, saved} and the label shows the details."""
        interp = self._interp()
        self._set_state(interp)
        interp.evaljs("$('ws-save-btn').click(); 0")
        ws = self._ws(interp)
        self.assertIn("Smoke WS", ws)
        entry = ws["Smoke WS"]
        self.assertIn("state", entry)
        self.assertEqual(entry["state"]["objects"][0]["name"], "Vega")
        self.assertRegex(entry["saved"],
                         r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC$")
        opts = self._ws_options(interp)
        self.assertEqual(opts[0][0], "Smoke WS")
        self.assertRegex(
            opts[0][1],
            r"^Smoke WS · Mount Graham \(LBT\) ·"
            r" 1 target · saved \d{4}-\d{2}-\d{2} \d{2}:\d{2} UTC$")

    def test_labels_describe_v2_and_legacy_entries(self):
        """v2 entries are described; legacy bare-state entries keep the name."""
        interp = self._interp()
        self._seed(interp)
        interp.evaljs("refreshWsSelect(); 0")
        by_val = dict(self._ws_options(interp))
        self.assertEqual(
            by_val["Alpha"],
            "Alpha · Kitt Peak (Mayall 4m) · 2 targets"
            " · saved 2026-11-01 05:00 UTC")
        self.assertEqual(by_val["Beta"], "Beta")

    def test_load_unwraps_v2_entry(self):
        """Loading a v2 entry loads its inner state."""
        interp = self._interp()
        self._seed(interp)
        interp.evaljs(
            "refreshWsSelect();"
            "$('ws-select').value = 'Alpha';"
            "$('ws-load-btn').click(); 0")
        got = json.loads(interp.evaljs(
            "JSON.stringify({ obs: state.observatory.name,"
            " names: state.objects.map(function (o) { return o.name; }),"
            " status: $('status').textContent })"))
        self.assertEqual(got["obs"], "Kitt Peak (Mayall 4m)")
        self.assertEqual(got["names"], ["a", "b"])
        self.assertIn("Alpha", got["status"])

    def test_load_accepts_legacy_bare_state(self):
        """Loading an entry saved as a bare state still works."""
        interp = self._interp()
        interp.evaljs(
            "localStorage.setItem('%s', JSON.stringify({"
            " Beta: { observatory: { name: 'X', lat: 10.0,"
            " lon: 20.0, elevation_m: 100.0, timezone: 'UTC' },"
            " objects: [{ name: 'only', ra: '7.5', dec: '-45' }],"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } }"
            "})); 0" % self.WS)
        interp.evaljs(
            "refreshWsSelect();"
            "$('ws-select').value = 'Beta';"
            "$('ws-load-btn').click(); 0")
        got = json.loads(interp.evaljs(
            "JSON.stringify({ obs: state.observatory.name,"
            " names: state.objects.map(function (o) { return o.name; }) })"))
        self.assertEqual(got["obs"], "X")
        self.assertEqual(got["names"], ["only"])

    def test_delete_removes_the_entry(self):
        """Delete drops the entry and refreshes the dropdown."""
        interp = self._interp()
        self._seed(interp)
        interp.evaljs(
            "refreshWsSelect();"
            "$('ws-select').value = 'Alpha';"
            "$('ws-delete-btn').click(); 0")
        ws = self._ws(interp)
        self.assertNotIn("Alpha", ws)
        self.assertIn("Beta", ws)
        self.assertEqual([o[0] for o in self._ws_options(interp)],
                         ["Beta"])


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class MoonRiseSetTests(unittest.TestCase):
    """The per-night list shows the Moon's rise and set and the day's
    maximum hourly rain chance.

    moonRiseSet scans the topocentric Moon's altitude at five-minute
    steps over a local day's part of the chart and bisects each
    horizon crossing; summaryData adds one entry per day, and
    renderSummary lists the events in local time (or notes that the
    Moon stays up or down for the whole window) and, with weather on,
    appends the day's maximum hourly rain chance and the average
    clear-sky fraction.
    """

    NOW = int(datetime(2026, 11, 25, 19, 0,
                       tzinfo=timezone.utc).timestamp() * 1000)

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__", json.dumps(all_ids))
                     .replace("__TZ_TABLE__", json.dumps(tz_table))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script
        cls.js = dukpy.JSInterpreter()
        cls.js.evaljs(_extract_core(cls.page))

    def _interp(self):
        """Page interpreter with the clock pinned at self.NOW."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs("Date.now = function () { return %d; }; 0"
                      % self.NOW)
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _set_state(self, interp, start, days, weather):
        """Normalize an LBT state with one target (Vega) into the page."""
        interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: [{\"name\": \"Vega\", \"ra\": \"18:36:56.3\","
            " \"dec\": \"+38:47:01.5\"}],"
            " options: { windows: true, threshold: 2.0,"
            " weather: %s },"
            " time_range: { start: %r, days: %r } }); 0"
            % ("true" if weather else "false", start, days))

    @staticmethod
    def _astro_moon_crossings_s(day_start_ms, n_steps=288, step_s=300.0):
        """First Moon horizon crossings within a day, from astropy.

        The topocentric apparent Moon (get_body at the observer's
        location, refraction zeroed because the page applies none)
        is sampled at step_s seconds from the day's start, the
        page's five-minute grid; each horizon sign change is refined
        by linear interpolation between its bracketing samples.

        Parameters
        ----------
        day_start_ms : int
            Day start in UTC epoch ms.
        n_steps : int, default 288
            Number of step_s steps spanning the day.
        step_s : float, default 300
            Grid spacing in seconds.

        Returns
        -------
        (rise_s, set_s, alts) : (float or None, float or None,
        list of float)
            First rise and first set as seconds from the day start
            (None when absent), and the altitude samples in degrees.
        """
        loc = EarthLocation.from_geodetic(
            LBT.lon * u.deg, LBT.lat * u.deg, LBT.elevation_m)
        t0 = Time(day_start_ms / 1000.0, format="unix")
        alts = []
        for i in range(n_steps + 1):
            t = t0 + i * step_s * u.s
            aa = AltAz(obstime=t, location=loc)
            aa.refraction = 0 * u.deg
            alts.append(float(
                SkyCoord(get_body("moon", t, loc)).transform_to(aa).alt.deg))
        rise_s = None
        set_s = None
        for i in range(1, n_steps + 1):
            a = alts[i - 1]
            b = alts[i]
            if a < 0.0 and b >= 0.0 and rise_s is None:
                rise_s = (i - 1 + a / (a - b)) * step_s
            elif a > 0.0 and b <= 0.0 and set_s is None:
                set_s = (i - 1 + a / (a - b)) * step_s
        return rise_s, set_s, alts

    def test_moon_rise_set_matches_astropy(self):
        """LBT local days 2026-11-25 through 28: page crossings agree
        with astropy within five minutes.

        Days are the local (America/Phoenix) days at 07:00 UTC
        boundaries. Interior crossings (more than five minutes from
        the day boundaries) are compared directly; with no interior
        crossing and both endpoint altitudes more than 0.5 deg from
        the horizon, the page's events and upAll/downAll flags must
        match astropy's.
        """
        for day in range(25, 29):
            day_start_ms = int(
                datetime(2026, 11, day, 7, 0, tzinfo=timezone.utc)
                .timestamp() * 1000)
            rise_s, set_s, alts = self._astro_moon_crossings_s(day_start_ms)
            n = len(alts) - 1
            page = json.loads(self.js.evaljs(
                "JSON.stringify(moonRiseSet(%r, %r, %r, %r, %r))"
                % (day_start_ms, day_start_ms + n * 300 * 1000,
                   LBT.lat, LBT.lon, LBT.elevation_m)))
            edge_margin = min(abs(alts[0]), abs(alts[-1])) > 0.5
            for kind, astro in (("rise", rise_s), ("set", set_s)):
                if astro is not None and 300 < astro < n * 300 - 300:
                    self.assertIsNotNone(
                        page[kind], "day %d: page missed %s" % (day, kind))
                    self.assertLessEqual(
                        abs(page[kind] - (day_start_ms + astro * 1000)),
                        5 * 60 * 1000, "day %d %s" % (day, kind))
                elif astro is None and edge_margin:
                    self.assertIsNone(
                        page[kind], "day %d: phantom %s" % (day, kind))
            if rise_s is None and set_s is None and edge_margin:
                self.assertEqual(page["upAll"], alts[0] > 0.0)
                self.assertEqual(page["downAll"], alts[0] < 0.0)

    def test_summary_lists_moon_events_and_rain(self):
        """The per-night list carries moonset/moonrise in local time
        and the day's maximum hourly rain chance.

        Local day 2026-11-26 at the LBT: near the 2026-11-24/25 full
        Moon, the Moon's only crossing that day is a set in the
        early morning (astropy cross-check). The weather cache is
        seeded with a 30-minute grid at 50% cloud cover and
        pp = (7 i) % 101, so the day's maximum rain chance is 99%.
        """
        interp = self._interp()
        self._set_state(interp, "2026-11-26T00:00", 1, True)
        day_start_ms = int(
            datetime(2026, 11, 26, 7, 0, tzinfo=timezone.utc)
            .timestamp() * 1000)
        hours = [{"ms": day_start_ms + i * 1800000, "cc": 50.0,
                  "pp": float((i * 7) % 101), "prec": None, "wc": None}
                 for i in range(48)]
        interp.evaljs("__wxCache = { key: 'seed', fetchedMs: 0,"
                      " hours: %s }; 0" % json.dumps(hours))
        data = json.loads(interp.evaljs("JSON.stringify(summaryData())"))
        self.assertEqual(len(data["days"]), 1)
        self.assertEqual(data["weather"][0]["clear"], 50.0)
        self.assertEqual(data["weather"][0]["rain"], 99.0)
        mo = data["moon"][0]
        rise_s, set_s, alts = self._astro_moon_crossings_s(day_start_ms)
        n = len(alts) - 1
        edge_margin = min(abs(alts[0]), abs(alts[-1])) > 0.5
        for kind, astro in (("rise", rise_s), ("set", set_s)):
            if astro is not None and 300 < astro < n * 300 - 300:
                self.assertIsNotNone(mo[kind])
                self.assertLessEqual(
                    abs(mo[kind] - (day_start_ms + astro * 1000)),
                    5 * 60 * 1000)
            elif astro is None and edge_margin:
                self.assertIsNone(mo[kind])
        interp.evaljs("renderSummary(); 0")
        html = json.loads(interp.evaljs(
            'JSON.stringify($("summary").innerHTML)'))
        self.assertIn("rain 99%", html)
        self.assertIn("50% clear", html)
        if mo["set"] is not None:
            dt = datetime.fromtimestamp(
                mo["set"] / 1000.0, tz=timezone(timedelta(hours=-7)))
            self.assertIn("moonset %02d:%02d" % (dt.hour, dt.minute), html)
        if mo["rise"] is None:
            self.assertNotIn("moonrise", html)

    def test_summary_moon_without_weather(self):
        """The per-night Moon events show with the Weather off too."""
        interp = self._interp()
        self._set_state(interp, "2026-11-26T00:00", 1, False)
        data = json.loads(interp.evaljs("JSON.stringify(summaryData())"))
        self.assertIsNone(data["weather"])
        self.assertEqual(len(data["moon"]), 1)
        self.assertIn("rise", data["moon"][0])
        self.assertIn("set", data["moon"][0])
        self.assertIn("upAll", data["moon"][0])
        self.assertIn("downAll", data["moon"][0])


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class WxReportTests(unittest.TestCase):
    """The Weather report panel shows the current conditions and
    the daily or hourly outlook for the observatory.

    The checkbox in the Display panel is off by default. When on,
    the page asks open-meteo's forecast API for the current
    conditions, a daily forecast, and hourly values covering the
    observatory's local today through seven days out, and renders
    a current-conditions line, a caption naming the source
    (Open-Meteo, open-meteo.com), and, for the panel's Timeframe
    choice, one row per day for eight days (condition, min and
    max temperature, maximum rain chance, mean cloud cover, maximum
    wind, and the Moon's illumination at the day's closing local
    midnight) or, for the hourly timeframe, one row per hour for
    the next 48 hours (the first row the next local hour, the time
    labeled with its day except on today's rows; condition,
    temperature, rain chance, cloud cover, wind), and links to the
    underlying weather services, including the
Meteoblue meteogram for the site's coordinates. The
    reply is cached per observatory and reused for one hour.

    The render test uses the reply recorded 2026-11-25 from
    https://api.open-meteo.com/v1/forecast?latitude=32.70131
    &longitude=-109.88906&current=temperature_2m,wind_speed_10m,
    cloud_cover,precipitation_probability,weather_code&daily=
    temperature_2m_max,temperature_2m_min,precipitation_
    probability_max,cloudcover_mean,wind_speed_10m_max,weather_code
    &timezone=America/Phoenix&start_date=2026-11-25&end_date=
    2026-12-02, saved unedited in
    tests/fixtures/open_meteo_daily_20261125.json and seeded
    directly into the report cache, so no network is needed.

    For United States sites the panel also shows the official
    NWS point forecast from api.weather.gov: a caption and a
    second table with one row per day (the eighth day is
    skipped, as NWS covers seven). The NWS tests use a
    hand-built forecast body in this environment's live
    api.weather.gov shape (flat integer Celsius temperatures,
    "N km/h" wind strings, per-period precipitation-probability
    objects, and local start times) seeded directly into the
    NWS cache, and the refresh test routes a stub fetch through
    the real two-step points-then-forecast sequence.

    The hourly render tests seed a copy of the recorded reply
    with a hand-built hourly block in the live shape (the
    recorded request carried no hourly variables, so the
    fixture itself is unedited).
    """

    NOW = int(datetime(2026, 11, 25, 19, 0,
                       tzinfo=timezone.utc).timestamp() * 1000)
    FIXTURE = ROOT / "tests" / "fixtures" / "open_meteo_daily_20261125.json"
    EXPECTED_URL = (
        "https://api.open-meteo.com/v1/forecast"
        "?latitude=32.70131&longitude=-109.88906"
        "&current=temperature_2m,wind_speed_10m,cloud_cover,"
        "precipitation_probability,weather_code"
        "&daily=temperature_2m_max,temperature_2m_min,"
        "precipitation_probability_max,cloudcover_mean,"
        "wind_speed_10m_max,weather_code"
        "&hourly=temperature_2m,weather_code,precipitation_"
        "probability,cloud_cover,wind_speed_10m"
        "&timezone=America%2FPhoenix"
        "&start_date=2026-11-25&end_date=2026-12-02")
    WMO_ICON = {0: "\u2600", 1: "\U0001F324", 2: "\u26c5",
               3: "\u2601", 45: "\U0001F32b", 48: "\U0001F32b",
               51: "\U0001F326", 53: "\U0001F326", 55: "\U0001F326",
               56: "\U0001F327", 57: "\U0001F327", 61: "\U0001F327",
               63: "\U0001F327", 65: "\U0001F327", 66: "\U0001F327",
               67: "\U0001F327", 71: "\U0001F328", 73: "\U0001F328",
               75: "\U0001F328", 77: "\U0001F328", 80: "\U0001F327",
               81: "\U0001F327", 82: "\U0001F327", 85: "\U0001F328",
               86: "\U0001F328", 95: "\u26c8", 96: "\u26c8",
               99: "\u26c8"}
    WMO = {0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy",
           3: "Overcast", 45: "Fog", 48: "Fog", 51: "Drizzle",
           53: "Drizzle", 55: "Drizzle", 56: "Freezing drizzle",
           57: "Freezing drizzle", 61: "Rain", 63: "Rain", 65: "Rain",
           66: "Freezing rain", 67: "Freezing rain", 71: "Snow",
           73: "Snow", 75: "Snow", 77: "Snow", 80: "Rain showers",
           81: "Rain showers", 82: "Rain showers", 85: "Snow showers",
           86: "Snow showers", 95: "Thunderstorm",
           96: "Thunderstorm with hail", 99: "Thunderstorm with hail"}
    MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun",
              "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

    NWS_DAYS = {
        "2026-11-25": {"tmin": -8.0, "tmax": -2.0, "pop": 5,
                       "wind": 12.0,
                       "texts": ["Mostly clear", "Clear"]},
        "2026-11-26": {"tmin": -1.0, "tmax": 4.0, "pop": 12,
                       "wind": 15.0, "texts": ["Partly cloudy"]},
        "2026-11-27": {"tmin": -3.0, "tmax": 1.0, "pop": 0,
                       "wind": 0.0, "texts": ["Windy"]},
        "2026-11-28": {"tmin": -5.0, "tmax": 2.0, "pop": 8,
                       "wind": 20.0, "texts": ["Snow showers"]},
        "2026-11-29": {"tmin": -4.0, "tmax": 0.0, "pop": 3,
                       "wind": 10.0, "texts": ["Mostly cloudy"]},
        "2026-11-30": {"tmin": -6.0, "tmax": -1.0, "pop": 1,
                       "wind": 18.0, "texts": ["Overcast"]},
        "2026-12-01": {"tmin": -7.0, "tmax": -3.0, "pop": 2,
                       "wind": 14.0, "texts": ["Clear"]},
    }

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__", json.dumps(all_ids))
                     .replace("__TZ_TABLE__", json.dumps(tz_table))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script
        cls.body = json.loads(cls.FIXTURE.read_text(encoding="utf-8"))

    def _interp(self):
        """Page interpreter with the clock pinned at self.NOW."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs("Date.now = function () { return %d; }; 0"
                      % self.NOW)
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _set_state(self, interp, wx_report):
        """Normalize an LBT state with the report option set."""
        interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: [],"
            " options: { wxReport: %s },"
            " time_range: { start: '2026-11-25T00:00', days: 1 } }); 0"
            % ("true" if wx_report else "false"))

    @staticmethod
    def _moon_illum(t):
        """Illuminated fraction of the Moon at t from astropy.

        The fraction is (1 + cos phi)/2 where phi is the
        Sun-Moon-Earth phase angle; the Sun and Moon geocentric
        positions come from get_sun and get_body.
        """
        t = Time(t)
        geoc = EarthLocation(0 * u.m, 0 * u.m, 0 * u.m)
        moon = get_body("moon", t, location=geoc).cartesian
        sun = get_sun(t).cartesian
        to_sun = sun - moon
        to_earth = -moon
        cos_phi = float(np.dot(to_sun.xyz.value, to_earth.xyz.value)
                        / (np.linalg.norm(to_sun.xyz.value)
                           * np.linalg.norm(to_earth.xyz.value)))
        return (1.0 + cos_phi) / 2.0

    def _report_dump(self, interp):
        """The wxreport box's text and table rows, by a walk."""
        return json.loads(interp.evaljs("""(function () {
          var out = { rows: [], text: "" };
          var walk = function (el) {
            if (el.textContent) out.text += el.textContent + " ";
            if (el.tagName === "TR")
              out.rows.push((el.children || []).map(function (c) {
                return c.textContent; }));
            (el.children || []).forEach(walk);
          };
          walk($("wxreport"));
          return JSON.stringify(out);
        })()"""))

    def test_daily_request_url(self):
        """The request names the current, daily, and hourly variables.

        With the clock pinned at 2026-11-25T19:00Z (local noon of
        Nov 25 at the LBT), the range is 2026-11-25 through
        2026-12-02 for the daily and hourly blocks (the hourly
        window the report renders, the next 48 hours, lies inside
        it) and the time zone is percent-encoded, as in
        weatherRequest.
        """
        interp = self._interp()
        self._set_state(interp, True)
        url = interp.evaljs("wxDailyRequest(state.observatory).url")
        self.assertEqual(url, self.EXPECTED_URL)

    def test_wmo_icon(self):
        """wmoIcon maps WMO codes to their display glyphs.

        Codes without a glyph, and null, give an empty string so the
        condition cell degrades to text only.
        """
        interp = self._interp()
        checks = {0: "\u2600", 1: "\U0001F324", 2: "\u26c5",
                  3: "\u2601", 45: "\U0001F32b", 51: "\U0001F326",
                  61: "\U0001F327", 71: "\U0001F328", 95: "\u26c8",
                  99: "\u26c8"}
        for code, icon in checks.items():
            self.assertEqual(interp.evaljs("wmoIcon(%d)" % code), icon)
        self.assertEqual(interp.evaljs("wmoIcon(null)"), "")
        self.assertEqual(interp.evaljs("wmoIcon(123)"), "")

    def test_report_hidden_by_default(self):
        """The panel is off by default and hidden after a sync."""
        interp = self._interp()
        self._set_state(interp, False)
        self.assertEqual(interp.evaljs("state.options.wxReport"), False)
        interp.evaljs("syncAllControls(); 0")
        self.assertEqual(interp.evaljs(
            '$("wxreport-panel").style.display'), "none")
        self.assertFalse(interp.evaljs('$("wxreport-chk").checked'))

    def test_report_renders_recorded_reply(self):
        """The panel shows the recorded reply's values, DOM-built.

        The report cache is seeded with the unedited 2026-11-25
        reply; the current line and every day's row are checked
        against the fixture, the Moon column against astropy's
        phase, and the footer links are checked one by one.
        """
        interp = self._interp()
        self._set_state(interp, True)
        interp.evaljs("__wxReportCache = { key: 'seed', fetchedMs: %d,"
                      " body: %s }; 0" % (self.NOW, json.dumps(self.body)))
        interp.evaljs("renderWxReport(); 0")
        self.assertEqual(interp.evaljs(
            '$("wxreport-panel").style.display'), "")
        report = json.loads(interp.evaljs("""(function () {
          var out = { rows: [], links: [], text: "" };
          var walk = function (el) {
            if (el.textContent) out.text += el.textContent + " ";
            if (el.tagName === "TR")
              out.rows.push((el.children || []).map(function (c) {
                return c.textContent; }));
            if (el.tagName === "A")
              out.links.push(String(el.href || ""));
            (el.children || []).forEach(walk);
          };
          walk($("wxreport"));
          return JSON.stringify(out);
        })()"""))
        rows = report["rows"]
        self.assertEqual(rows[0], ["Date", "Condition", "Tmin (\u00b0C)",
                                   "Tmax (\u00b0C)", "Rain %", "Cloud %",
                                   "Wind max (km/h)", "Moon %"])
        self.assertEqual(len(rows), 9)
        cur = self.body["current"]
        self.assertIn("Now:", report["text"])
        c = cur["temperature_2m"]
        self.assertIn("%s \u00b0C" % ("%.1f" % c), report["text"])
        self.assertNotIn("\u00b0F", report["text"])
        self.assertIn("wind %s km/h" % ("%.1f" % cur["wind_speed_10m"]),
                      report["text"])
        self.assertIn("cloud %d%%" % cur["cloud_cover"], report["text"])
        self.assertIn("rain %d%%" % cur["precipitation_probability"],
                      report["text"])
        self.assertIn(self.WMO[cur["weather_code"]], report["text"])
        self.assertIn("Open-Meteo (open-meteo.com)", report["text"])
        self.assertIn("the next eight local days.", report["text"])
        d = self.body["daily"]
        for i, day in enumerate(d["time"]):
            y, mo, dd = day.split("-")
            row = rows[1 + i]
            self.assertEqual(row[0], self.MONTHS[int(mo) - 1] + " " + dd)
            self.assertEqual(row[1],
                             self.WMO_ICON[d["weather_code"][i]] + " " +
                             self.WMO[d["weather_code"][i]])
            self.assertEqual(row[2],
                             "%.1f \u00b0C" % d["temperature_2m_min"][i])
            self.assertEqual(row[3],
                             "%.1f \u00b0C" % d["temperature_2m_max"][i])
            self.assertEqual(row[4],
                             "%d%%" % d["precipitation_probability_max"][i])
            self.assertEqual(row[5], "%d%%" % d["cloudcover_mean"][i])
            self.assertEqual(row[6],
                             "%.1f km/h" % d["wind_speed_10m_max"][i])
            closing = datetime(int(y), int(mo), int(dd), 7, 0,
                               tzinfo=timezone.utc) + timedelta(days=1)
            self.assertEqual(int(row[7].rstrip("%")),
                             int(round(self._moon_illum(closing) * 100)))
        self.assertEqual(report["links"], [
            "https://open-meteo.com/", "https://www.windy.com/",
            "https://www.weather.gov/", "https://www.wunderground.com/",
            "https://www.meteoblue.com/en/weather/forecast"
            "?latitude=32.70131&longitude=-109.88906"])

    def test_report_imperial_units(self):
        """The panel's Units dropdown switches to Fahrenheit and mph.

        The same recorded reply, with the option set to imperial,
        shows every temperature in degrees Fahrenheit and every
        wind speed in mph, in the current line, the table
        headers, and the day rows.
        """
        interp = self._interp()
        self._set_state(interp, True)
        interp.evaljs(
            "state.options.wxUnits = 'imperial';"
            "syncAllControls(); 0")
        self.assertEqual(interp.evaljs('$("wx-units").value'),
                         "imperial")
        interp.evaljs("__wxReportCache = { key: 'seed', fetchedMs: %d,"
                      " body: %s }; 0" % (self.NOW, json.dumps(self.body)))
        interp.evaljs("renderWxReport(); 0")
        report = json.loads(interp.evaljs("""(function () {
          var out = { rows: [], text: "" };
          var walk = function (el) {
            if (el.textContent) out.text += el.textContent + " ";
            if (el.tagName === "TR")
              out.rows.push((el.children || []).map(function (c) {
                return c.textContent; }));
            (el.children || []).forEach(walk);
          };
          walk($("wxreport"));
          return JSON.stringify(out);
        })()"""))
        rows = report["rows"]
        self.assertEqual(rows[0], ["Date", "Condition", "Tmin (\u00b0F)",
                                   "Tmax (\u00b0F)", "Rain %", "Cloud %",
                                   "Wind max (mph)", "Moon %"])
        cur = self.body["current"]
        c = cur["temperature_2m"]
        self.assertIn("%s \u00b0F" % ("%.1f" % (c * 9 / 5 + 32)),
                      report["text"])
        self.assertNotIn("\u00b0C", report["text"])
        self.assertIn("wind %s mph" % ("%.1f" % (cur["wind_speed_10m"]
                                                * 0.621371)),
                      report["text"])
        d = self.body["daily"]
        for i, day in enumerate(d["time"]):
            row = rows[1 + i]
            self.assertEqual(row[2],
                             "%.1f \u00b0F"
                             % (d["temperature_2m_min"][i] * 9 / 5 + 32))
            self.assertEqual(row[3],
                             "%.1f \u00b0F"
                             % (d["temperature_2m_max"][i] * 9 / 5 + 32))
            self.assertEqual(row[6], "%.1f mph"
                             % (d["wind_speed_10m_max"][i] * 0.621371))

    def test_units_choice_renders_and_saves(self):
        """Choosing units in the panel re-renders in those units and
        saves the choice.

        The default is metric (normalizeState seeds the option);
        moving the panel's dropdown to imperial re-renders the
        report in Fahrenheit and mph and stores the choice with
        the state, so it survives a reload.
        """
        interp = self._interp()
        self._set_state(interp, True)
        self.assertEqual(interp.evaljs('$("wx-units").value'), "metric")
        interp.evaljs("__wxReportCache = { key: 'seed', fetchedMs: %d,"
                      " body: %s }; 0" % (self.NOW, json.dumps(self.body)))
        interp.evaljs("renderWxReport(); 0")
        interp.evaljs('$("wx-units").value = "imperial";'
                      '$("wx-units").dispatchEvent({ type: "change" }); 0')
        self.assertEqual(interp.evaljs("state.options.wxUnits"),
                         "imperial")
        report = interp.evaljs(
            '(function () { var out = "";'
            ' (function walk(el) {'
            '   if (el.textContent) out += el.textContent + " ";'
            '   (el.children || []).forEach(walk); })($("wxreport"));'
            ' return out; })()')
        self.assertIn("\u00b0F", report)
        self.assertIn("mph", report)
        self.assertNotIn("\u00b0C", report)

    def _hourly_body(self):
        """A copy of the recorded reply with a synthetic hourly block.

        The recorded reply carries no hourly block (it was saved
        from a current-and-daily-only request), so the hourly tests
        use a copy with a hand-built hourly block in the live
        shape: local ISO times over the same eight-day span the
        request asks for (2026-11-25T00:00 through
        2026-12-02T23:00), with per-hour temperature, WMO code,
        rain chance (null on the hours 5 mod 7), cloud cover, and
        wind.
        """
        body = json.loads(json.dumps(self.body))
        times, temps, codes, pops, clouds, winds = [], [], [], [], [], []
        for i in range(192):
            t = datetime(2026, 11, 25, tzinfo=timezone.utc) + timedelta(hours=i)
            times.append(t.strftime("%Y-%m-%dT%H:00"))
            temps.append(round(-5.0 + 0.1 * i, 1))
            codes.append(i % 4)
            pops.append(None if i % 7 == 5 else (2 * i) % 101)
            clouds.append((3 * i) % 101)
            winds.append(round(5.0 + 1.5 * (i % 10), 1))
        body["hourly"] = {
            "time": times,
            "temperature_2m": temps,
            "weather_code": codes,
            "precipitation_probability": pops,
            "cloud_cover": clouds,
            "wind_speed_10m": winds,
        }
        return body

    def test_report_renders_hourly(self):
        """The hourly timeframe renders the next 48 hours, DOM-built.

        The reply cache is seeded with the recorded reply plus a
        synthetic hourly block; with the Timeframe choice on
        hourly the panel shows the source caption with its
        48-hour tail and one row per hour from the next local hour
        (13:00 on Nov 25, the clock being local noon) through
        13:00 on Nov 27: the time labeled with its day off today,
        a null rain chance leaving its cell empty, and every value
        checked against the synthetic block.
        """
        interp = self._interp()
        self._set_state(interp, True)
        interp.evaljs("state.options.wxTimeframe = 'hourly';"
                      "syncAllControls(); 0")
        interp.evaljs("__wxReportCache = { key: 'seed', fetchedMs: %d,"
                      " body: %s }; 0" % (self.NOW,
                                          json.dumps(self._hourly_body())))
        interp.evaljs("renderWxReport(); 0")
        report = self._report_dump(interp)
        rows = report["rows"]
        self.assertEqual(len(rows), 50)
        self.assertEqual(rows[0], ["Time", "Condition", "Temp (\u00b0C)",
                                   "Rain %", "Cloud %", "Wind (km/h)"])
        self.assertIn("Open-Meteo (open-meteo.com)", report["text"])
        self.assertIn("the next 48 hours.", report["text"])
        self.assertIn("Now:", report["text"])
        self.assertNotIn("Moon %", report["text"])
        self.assertEqual(rows[1], ["13:00",
                                   self.WMO_ICON[1] + " Mainly clear",
                                   "-3.7 \u00b0C", "26%", "39%",
                                   "9.5 km/h"])
        self.assertEqual(rows[7], ["19:00",
                                   "\u2601 Overcast", "-3.1 \u00b0C",
                                   "", "57%", "18.5 km/h"])
        self.assertEqual(rows[12], ["Nov 26 00:00",
                                    "\u2600 Clear sky", "-2.6 \u00b0C",
                                    "48%", "72%", "11.0 km/h"])
        self.assertEqual(rows[49], ["Nov 27 13:00",
                                    self.WMO_ICON[1] + " Mainly clear",
                                    "1.1 \u00b0C", "", "82%",
                                    "6.5 km/h"])

    def test_report_hourly_imperial_units(self):
        """The hourly table follows the panel's Units choice.

        The same seeded reply with the units set to imperial shows
        every temperature in degrees Fahrenheit and every wind
        speed in mph, in the table headers and the hour rows.
        """
        interp = self._interp()
        self._set_state(interp, True)
        interp.evaljs(
            "state.options.wxUnits = 'imperial';"
            "state.options.wxTimeframe = 'hourly';"
            "syncAllControls(); 0")
        interp.evaljs("__wxReportCache = { key: 'seed', fetchedMs: %d,"
                      " body: %s }; 0" % (self.NOW,
                                          json.dumps(self._hourly_body())))
        interp.evaljs("renderWxReport(); 0")
        report = self._report_dump(interp)
        rows = report["rows"]
        self.assertEqual(rows[0], ["Time", "Condition", "Temp (\u00b0F)",
                                   "Rain %", "Cloud %", "Wind (mph)"])
        self.assertEqual(rows[1][2], "25.3 \u00b0F")
        self.assertEqual(rows[1][5], "5.9 mph")
        self.assertNotIn("\u00b0C", report["text"])

    def test_timeframe_choice_renders_and_saves(self):
        """Choosing the timeframe re-renders the matching table and
        saves the choice.

        The default is daily (normalizeState seeds the option); the
        daily table shows until the panel's dropdown is moved to
        hourly, which re-renders the 48-hour table and stores the
        choice with the state, so it survives a reload.
        """
        interp = self._interp()
        self._set_state(interp, True)
        self.assertEqual(interp.evaljs("state.options.wxTimeframe"),
                         "daily")
        interp.evaljs("syncAllControls(); 0")
        self.assertEqual(interp.evaljs('$("wx-timeframe").value'), "daily")
        interp.evaljs("__wxReportCache = { key: 'seed', fetchedMs: %d,"
                      " body: %s }; 0" % (self.NOW,
                                          json.dumps(self._hourly_body())))
        interp.evaljs("renderWxReport(); 0")
        report = self._report_dump(interp)
        self.assertEqual(report["rows"][0], ["Date", "Condition",
                                             "Tmin (\u00b0C)",
                                             "Tmax (\u00b0C)", "Rain %",
                                             "Cloud %", "Wind max (km/h)",
                                             "Moon %"])
        self.assertIn("the next eight local days.", report["text"])
        interp.evaljs('$("wx-timeframe").value = "hourly";'
                      '$("wx-timeframe").dispatchEvent({ type: "change" }); 0')
        self.assertEqual(interp.evaljs("state.options.wxTimeframe"),
                         "hourly")
        report = self._report_dump(interp)
        self.assertEqual(report["rows"][0], ["Time", "Condition",
                                             "Temp (\u00b0C)", "Rain %",
                                             "Cloud %", "Wind (km/h)"])
        self.assertEqual(len(report["rows"]), 50)
        self.assertIn("the next 48 hours.", report["text"])
        self.assertNotIn("Moon %", report["text"])

    def test_report_nws_absent_in_hourly(self):
        """The NWS section, a per-day product, is daily-only.

        With the Timeframe choice on hourly the cached NWS days are
        ignored entirely: no caption, table, or loading note, and
        the day-of rows (with their Moon column) stay out of the
        panel too.
        """
        interp = self._interp()
        self._set_state(interp, True)
        interp.evaljs("state.options.wxTimeframe = 'hourly'; 0")
        interp.evaljs(
            "__wxReportCache = { key: 'seed', fetchedMs: %d, body: %s };"
            " __nwsReportCache = { key: 'seed', fetchedMs: %d,"
            " days: %s }; 0"
            % (self.NOW, json.dumps(self._hourly_body()), self.NOW,
               json.dumps(self.NWS_DAYS)))
        interp.evaljs("renderWxReport(); 0")
        report = self._report_dump(interp)
        self.assertEqual(len(report["rows"]), 50)
        self.assertNotIn("NWS point forecast (weather.gov)", report["text"])
        self.assertNotIn("NWS forecast: loading", report["text"])
        self.assertNotIn("Moon %", report["text"])

    def test_refresh_fetches_once_then_reuses(self):
        """wxReportRefresh fetches once and serves later calls from cache.

        The stub fetch is replaced with a counter that returns the
        recorded reply in the live shape; two refreshes in a row
        issue one request for the exact daily URL, and the panel is
        rendered from the cache.
        """
        interp = self._interp()
        self._set_state(interp, True)
        interp.evaljs("var __wxrepBody = " + json.dumps(self.body) + "; 0")
        interp.evaljs("""
          var __wxrepFetches = [];
          fetch = function (url, opts) {
            __wxrepFetches.push(String(url));
            return Promise.resolve({
              ok: true, status: 200,
              text: function () {
                return Promise.resolve(JSON.stringify(__wxrepBody)); }
            });
          };
          0""")
        interp.evaljs("wxReportRefresh(); 0")
        interp.evaljs("Promise.resolve(); 0")
        self.assertEqual(json.loads(
            interp.evaljs("JSON.stringify(__wxrepFetches)")),
            [self.EXPECTED_URL])
        interp.evaljs("wxReportRefresh(); 0")
        interp.evaljs("Promise.resolve(); 0")
        self.assertEqual(json.loads(
            interp.evaljs("JSON.stringify(__wxrepFetches)")),
            [self.EXPECTED_URL])
        text = json.loads(interp.evaljs("""(function () {
          var out = "";
          var walk = function (el) {
            out += el.textContent || "";
            (el.children || []).forEach(walk);
          };
          walk($("wxreport"));
          return JSON.stringify(out);
        })()"""))
        self.assertIn("Now:", text)



    def test_nws_us_site(self):
        """nwsUsSite accepts US sites and rejects the rest.

        The boxes cover the contiguous United States, Alaska,
        Hawaii, and Puerto Rico / the USVI with inclusive
        edges; everything outside is rejected.
        """
        interp = self._interp()
        for lat, lon, expected in [
            (32.70131, -109.88906, True),    # Mount Graham, contiguous US
            (24.4, -125.0, True),            # contiguous US box corner
            (49.4, -66.9, True),             # contiguous US box corner
            (51.0, -145.0, True),            # Alaska
            (21.0, -157.86, True),           # Hawaii
            (18.46, -66.11, True),           # Puerto Rico
            (51.5, -0.12, False),            # Greenwich, UK
            (37.57, 126.98, False),          # Seoul
            (24.3, -100.0, False),           # just south of the US box
            (50.0, -126.0, False),           # just west of the US box
            (51.0, -128.9, False),           # just east of the Alaska box
        ]:
            with self.subTest(lat=lat, lon=lon):
                self.assertEqual(
                    interp.evaljs("nwsUsSite(%r, %r)" % (lat, lon)),
                    expected)

    def test_nws_points_url(self):
        """The points query names the site's coordinates."""
        interp = self._interp()
        self._set_state(interp, True)
        self.assertEqual(interp.evaljs("nwsPointsUrl(state.observatory)"),
                         "https://api.weather.gov/points/32.70131,"
                         "-109.88906")

    def test_nws_parse_days(self):
        """nwsParseDays reduces a live-shape reply to per-day values.

        The body is hand-built in this environment's
        api.weather.gov shape: flat integer Celsius temperatures,
        "N km/h" wind strings, per-period
        precipitation-probability objects, and local start times;
        per day the parser keeps the min and max temperature, the
        maximum rain chance and wind, and the deduplicated
        forecast texts, and a period without a temperature leaves
        that day's extremes null.
        """
        interp = self._interp()
        interp.evaljs("var __nwsFc = " + json.dumps({
            "properties": {
                "units": "celsius",
                "periods": [
                    {"startTime": "2026-11-25T06:00:00-07:00",
                     "temperature": -8, "temperatureUnit": "C",
                     "windSpeed": "12 km/h",
                     "probabilityOfPrecipitation":
                         {"unitCode": "WMO51", "value": 5},
                     "shortForecast": "Mostly clear"},
                    {"startTime": "2026-11-25T18:00:00-07:00",
                     "temperature": -2, "temperatureUnit": "C",
                     "windSpeed": "6 km/h",
                     "probabilityOfPrecipitation":
                         {"unitCode": "WMO51", "value": 0},
                     "shortForecast": "Clear"},
                    {"startTime": "2026-11-25T21:00:00-07:00",
                     "temperature": -3, "temperatureUnit": "C",
                     "windSpeed": "4 km/h",
                     "probabilityOfPrecipitation":
                         {"unitCode": "WMO51", "value": 0},
                     "shortForecast": "Clear"},
                    {"startTime": "2026-11-26T06:00:00-07:00",
                     "temperature": {"value": -1},
                     "temperatureUnit": {"units": "C"},
                     "windSpeed": {"value": 15, "units": "km/h"},
                     "probabilityOfPrecipitation": 10,
                     "shortForecast": "Partly cloudy"},
                    {"startTime": "2026-11-26T18:00:00-07:00",
                     "temperature": 4, "temperatureUnit": "C",
                     "windSpeed": "8 km/h",
                     "probabilityOfPrecipitation":
                         {"unitCode": "WMO51", "value": 12},
                     "shortForecast": "Partly cloudy"},
                    {"startTime": "2026-11-27T06:00:00-07:00",
                     "windSpeed": "3 km/h",
                     "probabilityOfPrecipitation":
                         {"unitCode": "WMO51", "value": 0},
                     "shortForecast": "Windy"}
                ]
            }
        }) + "; 0")
        days = json.loads(interp.evaljs(
            "JSON.stringify(nwsParseDays(__nwsFc))"))
        self.assertEqual(sorted(days),
                         ["2026-11-25", "2026-11-26", "2026-11-27"])
        self.assertEqual(days["2026-11-25"],
                         {"tmin": -8, "tmax": -2, "pop": 5, "wind": 12,
                          "texts": ["Mostly clear", "Clear"]})
        self.assertEqual(days["2026-11-26"],
                         {"tmin": -1, "tmax": 4, "pop": 12, "wind": 15,
                          "texts": ["Partly cloudy"]})
        self.assertEqual(days["2026-11-27"],
                         {"tmin": None, "tmax": None, "pop": 0,
                          "wind": 3, "texts": ["Windy"]})

    def test_nws_parse_days_fahrenheit(self):
        """Fahrenheit temperatures and mi/h winds are normalized to SI.

        The same parser given a US-units shape (Fahrenheit
        temperatures and "N mi/h" wind strings) returns Celsius
        and km/h.
        """
        interp = self._interp()
        interp.evaljs("var __nwsFc = " + json.dumps({
            "properties": {
                "units": "us",
                "periods": [
                    {"startTime": "2026-11-25T06:00:00-07:00",
                     "temperature": 20, "temperatureUnit": "F",
                     "windSpeed": "5 mi/h",
                     "probabilityOfPrecipitation":
                         {"unitCode": "WMO51", "value": 0},
                     "shortForecast": "Clear"},
                    {"startTime": "2026-11-25T18:00:00-07:00",
                     "temperature": 41, "temperatureUnit": "F",
                     "windSpeed": "9 mi/h",
                     "probabilityOfPrecipitation":
                         {"unitCode": "WMO51", "value": 20},
                     "shortForecast": "Partly cloudy"}
                ]
            }
        }) + "; 0")
        days = json.loads(interp.evaljs(
            "JSON.stringify(nwsParseDays(__nwsFc))"))
        day = days["2026-11-25"]
        self.assertAlmostEqual(day["tmin"], (20 - 32) * 5 / 9, delta=1e-9)
        self.assertAlmostEqual(day["tmax"], 5.0, delta=1e-9)
        self.assertEqual(day["pop"], 20)
        self.assertAlmostEqual(day["wind"], 9 * 1.60934, delta=1e-9)
        self.assertEqual(day["texts"], ["Clear", "Partly cloudy"])

    def test_report_renders_nws_days(self):
        """The NWS section renders the cached days below the table.

        The report cache is seeded with the recorded open-meteo
        reply and the NWS cache with seven days; the caption and
        one row per day are checked cell by cell, the eighth day
        (absent from the NWS cache) is skipped, and the
        open-meteo rows are unchanged.
        """
        interp = self._interp()
        self._set_state(interp, True)
        interp.evaljs(
            "__wxReportCache = { key: 'seed', fetchedMs: %d, body: %s };"
            " __nwsReportCache = { key: 'seed', fetchedMs: %d,"
            " days: %s }; 0"
            % (self.NOW, json.dumps(self.body), self.NOW,
               json.dumps(self.NWS_DAYS)))
        interp.evaljs("renderWxReport(); 0")
        report = self._report_dump(interp)
        rows = report["rows"]
        self.assertEqual(len(rows), 17)
        self.assertIn("NWS point forecast (weather.gov)", report["text"])
        self.assertEqual(rows[0], ["Date", "Condition", "Tmin (\u00b0C)",
                                   "Tmax (\u00b0C)", "Rain %", "Cloud %",
                                   "Wind max (km/h)", "Moon %"])
        self.assertEqual(rows[9], ["Date", "Forecast", "Tmin (\u00b0C)",
                                   "Tmax (\u00b0C)", "Rain %",
                                   "Wind max (km/h)"])
        self.assertEqual(rows[10:17], [
            ["Nov 25", "Mostly clear; Clear", "-8.0 \u00b0C",
             "-2.0 \u00b0C", "5%", "12.0 km/h"],
            ["Nov 26", "Partly cloudy", "-1.0 \u00b0C", "4.0 \u00b0C",
             "12%", "15.0 km/h"],
            ["Nov 27", "Windy", "-3.0 \u00b0C", "1.0 \u00b0C",
             "0%", ""],
            ["Nov 28", "Snow showers", "-5.0 \u00b0C", "2.0 \u00b0C",
             "8%", "20.0 km/h"],
            ["Nov 29", "Mostly cloudy", "-4.0 \u00b0C", "0.0 \u00b0C",
             "3%", "10.0 km/h"],
            ["Nov 30", "Overcast", "-6.0 \u00b0C", "-1.0 \u00b0C",
             "1%", "18.0 km/h"],
            ["Dec 01", "Clear", "-7.0 \u00b0C", "-3.0 \u00b0C",
             "2%", "14.0 km/h"]])

    def test_report_nws_imperial_units(self):
        """The NWS table follows the panel's Units choice.

        With the units set to imperial the NWS rows show degrees
        Fahrenheit and mph, like the open-meteo rows.
        """
        interp = self._interp()
        self._set_state(interp, True)
        interp.evaljs(
            "state.options.wxUnits = 'imperial';"
            " syncAllControls(); 0")
        interp.evaljs(
            "__wxReportCache = { key: 'seed', fetchedMs: %d, body: %s };"
            " __nwsReportCache = { key: 'seed', fetchedMs: %d,"
            " days: %s }; 0"
            % (self.NOW, json.dumps(self.body), self.NOW,
               json.dumps(self.NWS_DAYS)))
        interp.evaljs("renderWxReport(); 0")
        report = self._report_dump(interp)
        self.assertEqual(report["rows"][9],
                         ["Date", "Forecast", "Tmin (\u00b0F)",
                          "Tmax (\u00b0F)", "Rain %", "Wind max (mph)"])
        self.assertEqual(report["rows"][10],
                         ["Nov 25", "Mostly clear; Clear", "17.6 \u00b0F",
                          "28.4 \u00b0F", "5%", "7.5 mph"])
        self.assertNotIn("\u00b0C", report["text"])
        self.assertNotIn("km/h", report["text"])

    def test_report_nws_error_note(self):
        """A failed NWS fetch shows the error note instead of the table.

        The error note takes precedence over stale cached days, so
        a failed refresh hides the old table until the next
        success.
        """
        interp = self._interp()
        self._set_state(interp, True)
        interp.evaljs(
            "__wxReportCache = { key: 'seed', fetchedMs: %d, body: %s };"
            " __nwsReportCache = { key: 'seed', fetchedMs: %d,"
            " days: %s };"
            " __nwsReportError = 'NWS forecast unavailable: timed out'; 0"
            % (self.NOW, json.dumps(self.body), self.NOW,
               json.dumps(self.NWS_DAYS)))
        interp.evaljs("renderWxReport(); 0")
        report = self._report_dump(interp)
        self.assertEqual(len(report["rows"]), 9)
        self.assertIn("NWS forecast unavailable: timed out",
                      report["text"])
        self.assertNotIn("NWS point forecast (weather.gov)",
                         report["text"])

    def test_report_nws_loading_note(self):
        """A request in flight with no days yet shows the loading note."""
        interp = self._interp()
        self._set_state(interp, True)
        interp.evaljs(
            "__wxReportCache = { key: 'seed', fetchedMs: %d, body: %s };"
            " __nwsReportFlight = {}; 0"
            % (self.NOW, json.dumps(self.body)))
        interp.evaljs("renderWxReport(); 0")
        report = self._report_dump(interp)
        self.assertEqual(len(report["rows"]), 9)
        self.assertIn("NWS forecast: loading", report["text"])
        self.assertNotIn("NWS point forecast (weather.gov)",
                         report["text"])

    def test_nws_refresh_fetches_points_then_forecast(self):
        """nwsReportRefresh runs the two-step points-then-forecast fetch.

        A routing stub fetch answers the points query with a
        forecast grid URL and the forecast query with a
        hand-built body in the live api.weather.gov shape; two
        refreshes in a row issue exactly one points request and
        one forecast request (with the SI units), and the panel
        renders the NWS table from the cache.
        """
        interp = self._interp()
        self._set_state(interp, True)
        points_url = "https://api.weather.gov/points/32.70131,-109.88906"
        grid_url = "https://api.weather.gov/gridpoints/TWC/133,65/forecast"
        interp.evaljs("var __nwsFc = " + json.dumps({
            "properties": {
                "units": "celsius",
                "periods": [
                    {"startTime": "2026-11-25T06:00:00-07:00",
                     "temperature": -8, "temperatureUnit": "C",
                     "windSpeed": "12 km/h",
                     "probabilityOfPrecipitation":
                         {"unitCode": "WMO51", "value": 5},
                     "shortForecast": "Mostly clear"},
                    {"startTime": "2026-11-25T18:00:00-07:00",
                     "temperature": -2, "temperatureUnit": "C",
                     "windSpeed": "6 km/h",
                     "probabilityOfPrecipitation":
                         {"unitCode": "WMO51", "value": 0},
                     "shortForecast": "Clear"}
                ]
            }
        }) + "; 0")
        interp.evaljs(
            "var __nwsFetches = [];"
            " fetch = function (url, opts) {"
            "   var u = String(url); __nwsFetches.push(u);"
            "   var text = u.indexOf('https://api.weather.gov/points/') === 0"
            "       ? JSON.stringify({ properties:"
            "           { forecast: '%s' } })"
            "       : JSON.stringify(__nwsFc);"
            "   return Promise.resolve({"
            "     ok: true, status: 200,"
            "     text: function () { return Promise.resolve(text); }"
            "   }); };"
            " 0" % grid_url)
        interp.evaljs(
            "__wxReportCache = { key: 'seed', fetchedMs: %d, body: %s }; 0"
            % (self.NOW, json.dumps(self.body)))
        interp.evaljs("nwsReportRefresh(); 0")
        interp.evaljs("Promise.resolve(); 0")
        fetches = json.loads(interp.evaljs("JSON.stringify(__nwsFetches)"))
        self.assertEqual(fetches, [points_url, grid_url + "?units=si"])
        self.assertEqual(interp.evaljs("__nwsReportCache.key"),
                         "nws|32.70131|-109.88906")
        self.assertIsNone(interp.evaljs("nwsReportRefresh()"))
        self.assertEqual(json.loads(
            interp.evaljs("JSON.stringify(__nwsFetches)")),
            [points_url, grid_url + "?units=si"])
        report = self._report_dump(interp)
        self.assertIn("NWS point forecast (weather.gov)", report["text"])
        self.assertEqual(len(report["rows"]), 11)
        self.assertEqual(report["rows"][9],
                         ["Date", "Forecast", "Tmin (\u00b0C)",
                          "Tmax (\u00b0C)", "Rain %", "Wind max (km/h)"])
        self.assertEqual(report["rows"][10],
                         ["Nov 25", "Mostly clear; Clear", "-8.0 \u00b0C",
                          "-2.0 \u00b0C", "5%", "12.0 km/h"])

    def test_nws_refresh_non_us_site_no_fetch(self):
        """Sites outside NWS coverage request nothing and show no section.

        A custom observatory at Greenwich (outside every NWS box,
        UTC so the stub time-zone table resolves it) gets a null
        from nwsReportRefresh with zero fetches, and the rendered
        report keeps only the open-meteo table.
        """
        interp = self._interp()
        interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Test Hill', lat: 51.5, lon: -0.12,"
            " elevation_m: 47.0, timezone: 'UTC',"
            " preset: 'Test Hill' },"
            " objects: [], options: { wxReport: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1 } }); 0")
        interp.evaljs(
            "var __nwsFetches = [];"
            " fetch = function (url, opts) {"
            "   __nwsFetches.push(String(url));"
            "   return Promise.reject(new Error('unexpected fetch')); };"
            " 0")
        self.assertIsNone(interp.evaljs("nwsReportRefresh()"))
        self.assertEqual(json.loads(
            interp.evaljs("JSON.stringify(__nwsFetches)")), [])
        interp.evaljs(
            "__wxReportCache = { key: 'seed', fetchedMs: %d, body: %s }; 0"
            % (self.NOW, json.dumps(self.body)))
        interp.evaljs("renderWxReport(); 0")
        report = self._report_dump(interp)
        self.assertEqual(len(report["rows"]), 9)
        self.assertNotIn("NWS point forecast", report["text"])

@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class JsCoreNumericTests(unittest.TestCase):
    """Evaluate the page's JS core in Duktape and compare against astropy."""

    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.TemporaryDirectory()
        cls.page = build_site(new_workspace(), Path(cls.dir.name) / "index.html").read_text(encoding="utf-8")
        cls.js = dukpy.JSInterpreter()
        cls.js.evaljs(_extract_core(cls.page))
        cls.js.evaljs(_extract_fn(cls.page, "sexagesimalString"))

    @classmethod
    def tearDownClass(cls):
        cls.dir.cleanup()

    def _js(self, expr: str):
        return self.js.evaljs(expr)

    def test_gmst(self):
        """gmstMeeus agrees with astropy mean GMST to 0.01 deg."""
        for jd in (2440587.5, 2451545.0, 2460234.5, 2488575.0):
            expected = (
                Time(jd, format="jd")
                .sidereal_time("mean", longitude=0 * u.deg)
                .to_value(u.hourangle)
                * 15.0
                % 360.0
            )
            got = self._js(f"gmstMeeus({jd})")
            diff = abs(got - expected) % 360.0
            self.assertLessEqual(min(diff, 360.0 - diff), 0.01)

    def test_altitude(self):
        """altitude matches astropy AltAz: pure geometry to 0.01 deg, end-to-end to 0.05 deg."""
        # (a) Pure geometry: feeding altitude() true-equator-of-date
        # coordinates must match astropy's refraction-free AltAz to ~0.01 deg.
        t = Time("2026-11-20 22:00:00")
        frame = AltAz(obstime=t, location=astro.location(LBT))
        expected = VEGA.transform_to(frame).alt.deg
        tete = VEGA.transform_to(TETE(obstime=t))
        got = self._js(
            f"altitude({tete.ra.to_value(u.hourangle)}, {tete.dec.deg}, {t.jd}, {LBT.lat}, {LBT.lon})"
        )
        self.assertAlmostEqual(got, expected, delta=0.01)

        # (b) End to end, as the page draws curves: ICRS input ->
        # precessIcrsToTete -> altitude. Nutation is omitted, so allow 0.05 deg.
        for iso in (
            "2000-01-01 00:00:00",
            "2026-11-20 22:00:00",
            "2050-06-01 00:00:00",
            "2090-01-01 00:00:00",
        ):
            t = Time(iso)
            expected = VEGA.transform_to(
                AltAz(obstime=t, location=astro.location(LBT))
            ).alt.deg
            tt = json.loads(
                self._js(
                    f"JSON.stringify(precessIcrsToTete({VEGA.ra.deg}, {VEGA.dec.deg}, {t.jd}))"
                )
            )
            got = self._js(
                f"altitude({tt['raDeg'] / 15}, {tt['dec']}, {t.jd}, {LBT.lat}, {LBT.lon})"
            )
            self.assertAlmostEqual(got, expected, delta=0.05, msg=iso)

    def test_horizon_coords(self):
        """horizonCoords matches astropy AltAz: alt to 0.01 deg, az to 0.02 deg."""
        # Same pattern as test_altitude: feed true equator-of-date
        # coordinates and compare against astropy's refraction-free
        # AltAz to ~0.01 deg (azimuth to ~0.02 deg: the TETE-vs-mean
        # equinox nutation offset is amplified by 1/sin(alt) in azimuth).
        # Azimuth is clockwise from north.
        for iso in ("2026-11-20 22:00:00", "2026-11-20 08:30:00"):
            t = Time(iso)
            frame = AltAz(obstime=t, location=astro.location(LBT))
            ref = VEGA.transform_to(frame)
            tete = VEGA.transform_to(TETE(obstime=t))
            got = json.loads(
                self._js(
                    f"JSON.stringify(horizonCoords({tete.ra.to_value(u.hourangle)}, {tete.dec.deg}, {t.jd}, {LBT.lat}, {LBT.lon}))"
                )
            )
            self.assertAlmostEqual(got["alt"], ref.alt.deg, delta=0.01, msg=iso)
            daz = abs(got["az"] - ref.az.deg) % 360.0
            self.assertLessEqual(min(daz, 360.0 - daz), 0.02, msg=iso)

    def test_parallactic_angle(self):
        """parallacticAngle matches the ENU vector definition to 1e-5 deg."""
        # Reference: angle at the object between the vertical circle and
        # the hour circle, from ENU unit vectors. The hour angle is taken
        # from the core's own lstDeg so LST precision cannot pollute the
        # comparison (LST accuracy is covered by test_gmst).
        rng = random.Random(42)
        checked = 0
        for _ in range(40):
            jd = rng.uniform(2451545.0, 2490000.0)
            lat = rng.uniform(-60.0, 60.0)
            lon = rng.uniform(-180.0, 180.0)
            dec = rng.uniform(-85.0, 85.0)
            if abs(dec - lat) < 3.0:
                continue  # near zenith: the angle is ill-conditioned
            ra_h = rng.uniform(0.0, 24.0)
            H = math.radians((self._js(f"lstDeg({jd}, {lon})") - ra_h * 15.0) % 360.0)
            q_ref = _enu_parallactic_deg(H, lat, dec)
            got = self._js(f"parallacticAngle({ra_h}, {dec}, {jd}, {lat}, {lon})")
            dq = abs(got - q_ref) % 360.0
            self.assertLessEqual(
                min(dq, 360.0 - dq), 1e-5, msg=(round(jd, 4), round(lat, 2), round(dec, 2))
            )
            checked += 1
        self.assertGreaterEqual(checked, 30)

    def test_parallactic_angle_rate(self):
        """parallacticAngleRate matches the analytic dec = 0 derivative."""
        # For a declination-0 target the parallactic angle reduces to
        # q = atan2(cos(lat) sin H, sin(lat)); the 30-s central
        # difference should recover dq/dH times the hour-angle advance
        # per minute, where H is the hour angle in radians. The
        # advance is taken from the core's own lstDeg (sidereal rate)
        # so LST precision cannot pollute the comparison.
        rng = random.Random(7)
        checked = 0
        for _ in range(40):
            jd = rng.uniform(2451545.0, 2490000.0)
            lat = rng.uniform(-55.0, 55.0)
            lon = rng.uniform(-180.0, 180.0)
            H_deg = rng.uniform(-80.0, 80.0)
            lst = self._js(f"lstDeg({jd}, {lon})")
            ra_h = (lst - H_deg) / 15.0
            dH_min = (self._js(f"lstDeg({jd + 1 / 1440.0}, {lon})") - lst) % 360.0
            H = math.radians(H_deg)
            A = math.cos(math.radians(lat))
            B = math.sin(math.radians(lat))
            ref = dH_min * A * B * math.cos(H) / (
                (A * math.sin(H)) ** 2 + B * B
            )
            got = self._js(f"parallacticAngleRate({ra_h}, 0.0, {jd}, {lat}, {lon})")
            self.assertAlmostEqual(got, ref, delta=1e-4,
                                   msg=(round(jd, 4), round(lat, 2)))
            checked += 1
        self.assertGreaterEqual(checked, 30)

    def test_field_rotation(self):
        """fieldRotationDeg matches the unwrapped ENU parallactic angle to 0.05 deg."""
        # Reference: sum the unwrapped (+/-180 deg) increments of the
        # parallactic angle sampled on the same 15-minute grid (both
        # endpoints included) that the core uses, and take the absolute
        # value of the total. The hour angle is LST - RA, both from
        # astropy's apparent sidereal time and true equator of date, so
        # the reference is independent of the core's GMST and precession.
        # The core omits nutation, so 0.05 deg is allowed.
        ms0 = int(round((Time("2026-11-21 22:00:00").jd - 2440587.5) * 86400000))
        ms1 = int(round((Time("2026-11-22 08:00:00").jd - 2440587.5) * 86400000))
        loc = astro.location(LBT)
        prev = None
        expected = 0.0
        for ms in range(ms0, ms1 + 1, 900000):
            t = Time(ms / 1000.0, format="unix")
            lst = (
                t.sidereal_time("apparent", longitude=LBT.lon * u.deg)
                .to_value(u.hourangle)
                * 15.0
            )
            tete = VEGA.transform_to(TETE(obstime=t))
            H = math.radians(
                (lst - tete.ra.to_value(u.hourangle) * 15.0) % 360.0
            )
            q = _enu_parallactic_deg(H, LBT.lat, tete.dec.deg)
            if prev is not None:
                expected += (q - prev + 180.0) % 360.0 - 180.0
            prev = q
        expected = abs(expected)
        got = self._js(
            f"fieldRotationDeg({{ra: '18:36:56.30142', dec: '+38:47:01.4506'}}, "
            f"{ms0}, {ms1}, {LBT.lat}, {LBT.lon})"
        )
        self.assertAlmostEqual(got, expected, delta=0.05)

    def test_annual_calendar(self):
        """annualCalendarMonths matches astropy: max alt to 0.1 deg,
        usable hours to 2 h, best airmass to 0.01 and its time to 3 h,
        and usable nights to 1 day (usable = X <= 1.7 while the sun is
        at or below -12 deg)."""
        # Reference: sample the refraction-free astropy altitude on the
        # same UTC hour grid the core uses (tz 'UTC'), taking the
        # per-month max altitude and counting the hours with X <=
        # threshold during astronomical night (get_sun altitude <=
        # -12 deg), where X is the core's own kastyAir so only the
        # geometry is cross-checked. The one-hour sampling of the
        # transit phase sets the 0.1 deg max-altitude tolerance.
        # annualCalendarMonths calls tzParts, an Intl-based helper from
        # the UI layer (outside the JS core), so define a UTC-only
        # stand-in in the interpreter: the grid's tz is UTC, and the
        # Date UTC parts agree with Intl's UTC parts.
        self._js(
            "function tzParts(tz, ms) {\n"
            '  if (tz !== "UTC") throw new Error("test tzParts is UTC only");\n'
            "  var d = new Date(ms);\n"
            "  return { year: d.getUTCFullYear(), month: d.getUTCMonth() + 1,\n"
            "           day: d.getUTCDate(), hour: d.getUTCHours(),\n"
            "           minute: d.getUTCMinutes(), second: d.getUTCSeconds() };\n"
            "}"
        )
        ms0 = int(round((Time("2026-03-01 00:00:00").jd - 2440587.5) * 86400000))
        got = json.loads(
            self._js(
                f"JSON.stringify(annualCalendarMonths(function (ms) {{ return "
                f"{{raDeg: {VEGA.ra.deg}, dec: {VEGA.dec.deg}}}; }}, "
                f"'UTC', {LBT.lat}, {LBT.lon}, {ms0}, 1.7))"
            )
        )
        self.assertEqual(len(got), 12)
        self.assertEqual(got[0]["label"], "Mar 2026")
        self.assertEqual(got[11]["label"], "Feb 2027")
        loc = astro.location(LBT)
        for b in range(12):
            m = got[b]
            if m["hours"] == 0:
                self.assertIsNone(m["firstDay"])
                self.assertIsNone(m["lastDay"])
                self.assertEqual(m["nights"], 0)
            else:
                self.assertGreaterEqual(m["firstDay"], 1)
                self.assertLessEqual(m["firstDay"], m["lastDay"])
                self.assertGreaterEqual(m["lastDay"] - m["firstDay"] + 1,
                                        math.ceil(m["hours"] / 24.0))
                self.assertGreaterEqual(m["nights"], 1)
                self.assertLessEqual(m["nights"], m["lastDay"] - m["firstDay"] + 1)
                self.assertLessEqual(m["nights"], m["hours"])
            if m["maxAlt"] is None:
                self.assertIsNone(m["bestMs"])
            else:
                self.assertIsNotNone(m["bestMs"])
                self.assertGreaterEqual(m["bestMs"], ms0)
                self.assertLess(m["bestMs"], ms0 + 8784 * 3600000)
        # Month 0 in full: max altitude, usable-hour count, the
        # first/last usable day (UTC days, since the grid's tz is
        # UTC), the lowest-airmass sample and its time, and the count
        # of distinct usable days.
        ref_alt = -math.inf
        ref_hours = 0
        ref_first = ref_last = None
        ref_best_x = math.inf
        ref_best_ms = None
        ref_nights = set()
        for k in range(744):
            ms = ms0 + k * 3600000
            t = Time(ms / 1000.0, format="unix")
            alt = VEGA.transform_to(AltAz(obstime=t, location=loc)).alt.deg
            if alt > ref_alt:
                ref_alt = alt
            x = self._js(f"kastyAir({alt})")
            if alt > 0:
                if x < ref_best_x:
                    ref_best_x = x
                    ref_best_ms = ms
                dark = get_sun(t).transform_to(
                    AltAz(obstime=t, location=loc)).alt.deg <= -12
                if x <= 1.7 and dark:
                    ref_hours += 1
                    day = int(t.isot[8:10])
                    ref_nights.add(day)
                    if ref_first is None:
                        ref_first = day
                    ref_last = day
        m0 = got[0]
        self.assertAlmostEqual(m0["maxAlt"], ref_alt, delta=0.1)
        self.assertAlmostEqual(m0["hours"], ref_hours, delta=2.0)
        self.assertAlmostEqual(m0["firstDay"], ref_first, delta=1.0)
        self.assertAlmostEqual(m0["lastDay"], ref_last, delta=1.0)
        self.assertAlmostEqual(m0["minAir"], ref_best_x, delta=0.01)
        self.assertLessEqual(abs(m0["bestMs"] - ref_best_ms), 3 * 3600000)
        self.assertAlmostEqual(m0["nights"], len(ref_nights), delta=1.0)

    def test_precess(self):
        """precessIcrsToTete matches astropy TETE at nutation level (~0.02 deg)."""
        # Nutation is omitted, so the residuals are nutation-level. RA is
        # ill-conditioned near the pole (1/cos dec amplification), so compare
        # great-circle distance and dec, and RA only away from the pole.
        rng = random.Random(2026)

        def sep_deg(ra1, dec1, ra2, dec2):
            d1, d2 = math.radians(dec1), math.radians(dec2)
            c = (
                math.sin(d1) * math.sin(d2)
                + math.cos(d1) * math.cos(d2) * math.cos(math.radians(ra1 - ra2))
            )
            return math.degrees(math.acos(max(-1.0, min(1.0, c))))

        for iso in (
            "2000-01-01 00:00:00",
            "2026-11-20 22:00:00",
            "2050-06-01 00:00:00",
            "2090-01-01 00:00:00",
        ):
            t = Time(iso)
            for _ in range(10):
                ra = rng.uniform(0.0, 360.0)
                dec = rng.uniform(-85.0, 85.0)
                ref = SkyCoord(ra, dec, unit=("deg", "deg"), frame="icrs").transform_to(
                    TETE(obstime=t)
                )
                got = json.loads(
                    self._js(f"JSON.stringify(precessIcrsToTete({ra}, {dec}, {t.jd}))")
                )
                ctx = (iso, ra, dec)
                self.assertLessEqual(sep_deg(ref.ra.deg, ref.dec.deg, got["raDeg"], got["dec"]), 0.02, ctx)
                self.assertLessEqual(abs(got["dec"] - ref.dec.deg), 0.01, ctx)
                if abs(dec) < 60.0:
                    dra = abs(got["raDeg"] - ref.ra.deg) % 360.0
                    self.assertLessEqual(min(dra, 360.0 - dra), 0.02, ctx)

    def test_airmass(self):
        """airmass agrees with astro.airmass_from_altitude to 1e-12."""
        for alt in (0.5, 10.0, 30.0, 45.0, 60.0, 89.9, 90.0):
            got = self._js(f"airmass({alt})")
            expected = float(astro.airmass_from_altitude(alt)[0])
            self.assertTrue(math.isclose(got, expected, rel_tol=1e-12), (alt, got, expected))

    def test_horizon_and_inverse(self):
        """horizonX and altFromAirmass agree with the Python functions to 1e-6."""
        self.assertAlmostEqual(self._js("horizonX()"), astro.horizon_airmass(), delta=1e-9)

    def test_blend_hex(self):
        """blendHex agrees with the Python _blend_hex for random colors."""
        self.assertEqual(self._js("blendHex('#123456', 0, '#fedcba')"),
                         "#fedcba")
        self.assertEqual(self._js("blendHex('#123456', 1, '#fedcba')"),
                         "#123456")
        rng = random.Random(42)
        digits = "0123456789abcdef"
        for _ in range(25):
            fg = "#" + "".join(rng.choice(digits) for _ in range(6))
            bg = "#" + "".join(rng.choice(digits) for _ in range(6))
            alpha = round(rng.random(), 2)
            expected = _blend_hex(fg, alpha, bg)
            got = self._js("blendHex('%s', %r, '%s')" % (fg, alpha, bg))
            for i in (1, 3, 5):
                self.assertAlmostEqual(
                    int(got[i : i + 2], 16), int(expected[i : i + 2], 16),
                    delta=1.0)
        for x in (1.0, 1.2, 2.0, 5.0, 10.0, 30.0, 37.9):
            got = self._js(f"altFromAirmass({x})")
            expected = float(astro.altitude_from_airmass(x)[0])
            self.assertAlmostEqual(got, expected, delta=1e-6)

    def test_sun_ra_dec(self):
        """sunRaDec matches astropy get_sun to 0.5 deg RA, 0.15 deg dec."""
        for iso in ("2026-11-20 21:00:00", "2027-06-21 03:00:00"):
            t = Time(iso)
            sun = get_sun(t)
            got = json.loads(self._js(f"JSON.stringify(sunRaDec({float(t.jd)}))"))
            dra = abs(got["raH"] * 15.0 - sun.ra.deg) % 360.0
            self.assertLessEqual(min(dra, 360.0 - dra), 0.5)
            self.assertLessEqual(abs(got["dec"] - sun.dec.deg), 0.15)

    def test_sun_shading(self):
        """sunShading boundaries match astro.sun_shading_intervals to 120 s."""
        start = Time("2026-11-20 00:00:00")
        end = Time("2026-11-21 00:00:00")
        expected = astro.sun_shading_intervals(LBT, start, end)
        start_ms = float(start.to_value("unix")) * 1000.0
        end_ms = float(end.to_value("unix")) * 1000.0
        got = json.loads(
            self._js(f"JSON.stringify(sunShading({start_ms}, {end_ms}, {LBT.lat}, {LBT.lon}))")
        )
        self.assertEqual(len(got), len(expected))
        for (g_a, g_b, g_kind), (p_a, p_b, p_kind) in zip(got, expected):
            self.assertEqual(g_kind, p_kind)
            self.assertAlmostEqual(g_a, (p_a - 40587.0) * 86400000.0, delta=120000.0)
            self.assertAlmostEqual(g_b, (p_b - 40587.0) * 86400000.0, delta=120000.0)

    def test_parse_ra(self):
        """parseRa agrees with astro.parse_ra on good and bad strings."""
        for text in RA_OK:
            got = self._js(f"parseRa({json.dumps(text)})")
            self.assertAlmostEqual(got, astro.parse_ra(text), delta=1e-9)
        for text in RA_BAD:
            with self.assertRaises(ValueError):
                astro.parse_ra(text)
            with self.assertRaises(Exception):
                self._js(f"parseRa({json.dumps(text)})")

    def test_parse_dec(self):
        """parseDec agrees with astro.parse_dec on good and bad strings."""
        for text in DEC_OK:
            got = self._js(f"parseDec({json.dumps(text)})")
            self.assertAlmostEqual(got, astro.parse_dec(text), delta=1e-9)
        for text in DEC_BAD:
            with self.assertRaises(ValueError):
                astro.parse_dec(text)
            with self.assertRaises(Exception):
                self._js(f"parseDec({json.dumps(text)})")

    def test_parse_dec_negative_zero(self):
        """parseDec takes the sign from the leading '-', not from -0.

        Sexagesimal decs between 0 and -1 deg carry a degree part of
        -0; a "deg < 0" sign check reads that as positive. Simbad
        prints delta Ori as -00 17 56.74.
        """
        cases = [
            ("-00:17:57", -(17 / 60 + 57 / 3600)),
            ("-00:30:00", -0.5),
            ("-0:00:48", -48 / 3600),
            ("-00d30m00s", -0.5),
            ("+00:30:00", 0.5),
            ("-01:00:00", -1.0),
            ("-0.5", -0.5),
        ]
        for entry, expected in cases:
            self.assertAlmostEqual(
                self._js("parseDec(%s)" % json.dumps(entry)), expected, delta=1e-9)

    def test_parse_dec_simbad_round_trip(self):
        """Simbad-formatted decs (sign + sexagesimalString) parse back.

        A lookup fills the dec field as sign plus sexagesimalString of
        the record's dec; parseDec must return the same value to 1e-5
        deg, including decs between 0 and -1 deg.
        """
        for dec in (-0.2990944, -0.5, -0.0125, -1.0):
            formatted = self._js(
                "(function (d) { return (d < 0 ? '-' : '+') + "
                "sexagesimalString(Math.abs(d), 2); })("
                + repr(dec) + ")")
            got = self._js("parseDec(%s)" % json.dumps(formatted))
            self.assertAlmostEqual(got, dec, delta=1e-5)

    def test_simbad_parse(self):
        """simbadParseRecord agrees with lookup._parse_ascii_record on a real record."""
        # The page's parser must agree with the desktop app's on a real record.
        fixture = (Path(__file__).parent / "fixtures" / "simbad_vega.txt").read_text(encoding="utf-8")
        expected = lookup._parse_ascii_record(fixture)
        got = self._js(f"simbadParseRecord({json.dumps(fixture)})")
        self.assertIsNotNone(got, "JS parser found no coordinates")
        self.assertEqual(got["name"], expected["name"])
        self.assertAlmostEqual(got["raDeg"], expected["ra"], delta=1e-9)
        self.assertAlmostEqual(got["dec"], expected["dec"], delta=1e-9)
        self.assertAlmostEqual(got["mag"], float(expected["mag"]))
        self.assertEqual(got["spec"], expected["spec"])
        self.assertAlmostEqual(got["plx"], float(expected["plx"]))
        self.assertAlmostEqual(got["plxErr"], float(expected["plxErr"]))
        self.assertAlmostEqual(got["pmRa"], float(expected["pmRa"]))
        self.assertAlmostEqual(got["pmDec"], float(expected["pmDec"]))
        self.assertAlmostEqual(got["pmRaErr"], float(expected["pmRaErr"]))
        self.assertAlmostEqual(got["pmDecErr"], float(expected["pmDecErr"]))
        self.assertAlmostEqual(got["rv"], float(expected["rv"]))
        self.assertEqual(got["idents"], expected["idents"])
        self.assertEqual(got["idTotal"], expected["idTotal"])
        self.assertEqual(set(got["fluxes"]), set(expected["fluxes"]))
        for band, ref in expected["fluxes"].items():
            self.assertAlmostEqual(got["fluxes"][band]["value"], ref["value"])
            if ref["err"] is None:
                self.assertIsNone(got["fluxes"][band]["err"])
            else:
                self.assertAlmostEqual(got["fluxes"][band]["err"], ref["err"])
        no_coords = "C.D.S.  -  SIMBAD4\n\nSome object\n----\nno coordinates here"
        self.assertIsNone(self._js(f"simbadParseRecord({json.dumps(no_coords)})"))
        minimal = ("C.D.S.  -  SIMBAD4\n\nFaint star\n--------\n"
                   "Coordinates(ICRS,ep=J2000,eq=2000): 01 02 03.00000  +10 11 12.0000\n")
        got2 = self._js(f"simbadParseRecord({json.dumps(minimal)})")
        self.assertIsNone(got2["mag"])
        self.assertIsNone(got2["spec"])
        self.assertIsNone(got2["plx"])
        self.assertIsNone(got2["plxErr"])
        self.assertIsNone(got2["pmRa"])
        self.assertIsNone(got2["pmDec"])
        self.assertIsNone(got2["rv"])
        self.assertEqual(got2["fluxes"], {})
        self.assertEqual(got2["idents"], [])
        self.assertIsNone(got2["idTotal"])

    def test_parallax_distance(self):
        """parallaxDistance inverts mas to pc with error propagation; formatDistance picks units."""
        d = self._js("parallaxDistance(130.23, 0.36)")
        self.assertAlmostEqual(d["pc"], 1000.0 / 130.23, places=9)
        self.assertAlmostEqual(d["errPc"], (1000.0 / 130.23) * 0.36 / 130.23,
                               places=9)
        self.assertEqual(self._js("formatDistance(7.678654, 0.021175)"),
                         "7.68 pc \u00b1 0.02 pc")
        self.assertEqual(self._js("formatDistance(1500, 30)"),
                         "1.500 kpc \u00b1 0.030 kpc")
        self.assertEqual(self._js("formatDistance(1234.5, 1.5)"),
                         "1.234 kpc \u00b1 0.002 kpc")
        self.assertEqual(self._js("formatDistance(3296700, 45123)"),
                         "3296.7 kpc \u00b1 45.1 kpc")
        self.assertEqual(self._js("formatDistance(12.5)"), "12.5 pc")
        self.assertIsNone(self._js("formatDistance(null, 0.02)"))
        self.assertIsNone(self._js("parallaxDistance(null, 0.36)")["pc"])
        self.assertIsNone(self._js("parallaxDistance(-1, 0.3)")["pc"])
        self.assertIsNone(self._js("parallaxDistance(10, null)")["errPc"])

    def test_target_info_text(self):
        """targetInfoText shows only the ephemeris point count and the clear cross."""
        self.assertEqual(self._js("targetInfoText({})"), "")
        self.assertEqual(
            self._js("targetInfoText({ephemeris: [[1], [2]]})"),
            "eph 2 pts \u00d7")
        self.assertEqual(self._js("targetInfoText({mag: 0.03})"),
                         "\u00d7")
        self.assertEqual(
            self._js('targetInfoText({ephemeris: [[1]], idents: ["a"]})'),
            "eph 1 pts \u00d7")

    def test_target_detail_table(self):
        """targetDetailTable renders every stored Simbad field, counting identifiers from idTotal."""
        obj = {"name": "Vega", "mag": 0.03, "spec": "A0V",
               "plx": 130.23, "plxErr": 0.36,
               "pmRa": 200.94, "pmDec": 286.23, "pmRaErr": 0.32,
               "pmDecErr": 0.4, "rv": -13.5,
               "fluxes": {"U": {"value": 0.03, "err": None},
                          "J": {"value": -0.177, "err": 0.206}},
               "idents": ["TIC 157587146", "GJ 721"], "idTotal": 65}
        html = self._js(f"targetDetailTable({json.dumps(obj)})")
        self.assertIn("<th>Name</th><td>Vega</td>", html)
        self.assertIn("<th>Mags</th><td>U 0.03  J -0.18 \u00b10.21</td>",
                      html)
        self.assertIn("<th>SpT</th><td>A0V</td>", html)
        self.assertIn("<th>Parallax</th><td>130.23 \u00b1 0.36 mas</td>",
                      html)
        self.assertIn("<th>Distance</th><td>7.68 pc \u00b1 0.02 pc</td>",
                      html)
        self.assertIn("<th>Proper motion</th><td>RA +200.94\u00b10.32 / "
                      "Dec +286.23\u00b10.40 mas/yr</td>", html)
        self.assertIn("<th>Radial velocity</th><td>-13.5 km/s</td>", html)
        self.assertIn("<th>Identifiers</th><td>TIC 157587146, GJ 721 "
                      "(+ 63 more)</td>", html)
        self.assertEqual(self._js("targetDetailTable({})"), "")

    def test_simbad_coo_parse(self):
        """simbadCooParse extracts the full default table column set."""
        table = (
            "C.D.S.  -  SIMBAD4 rel 1.8  -  2026.11.24CET17:45:23\n\n"
            + "coord 18 36 56.30 38 47 01.45 (ICRS, J2000, 2000.0), "
              "radius: 10 arcmin\n"
            + "----------------------------------------------------------------------\n\n"
            + "Number of objects : 2\n\n"
            + " # |dist(asec)|            identifier             |typ|"
              "       coord1 (ICRS,J2000/2000)        | Mag U  |  Mag B"
              "  |  Mag V  |  Mag R  | Mag I  |  spec. type   |#bib"
              "|#not\n"
            + "--|----------|-----------------------------------|---|"
              "---------------------------------------|--------|------"
              "---|---------|---------|--------|---------------|----"
              "|----\n"
            + "1 |      0.46|* alf Lyr                          |dS*|"
              "18 36 56.33635 +38 47 01.2802          |0.03    |0.03"
              "     |0.03     |0.07     |0.10    |A0V            |2817"
              "|   1\n"
            + "2 |     91.90|2MASS J18370125+3848126            |*  "
              "|18 37 01.2678131808 +38 48 12.673392336|     ~  |    "
              "   ~  |9.5      |     ~  |     ~  |~              |   0"
              "|   0\n"
        )
        got = self._js(f"simbadCooParse({json.dumps(table)})")
        self.assertEqual(got["count"], 2)
        self.assertEqual(len(got["rows"]), 2)
        first = got["rows"][0]
        self.assertEqual(first["name"], "* alf Lyr")
        self.assertAlmostEqual(
            first["raDeg"], 18 * 15 + 36 / 4 + 56.33635 / 240,
            delta=1e-9)
        self.assertAlmostEqual(
            first["dec"], 38 + 47 / 60 + 1.2802 / 3600, delta=1e-9)
        self.assertAlmostEqual(first["u"], 0.03)
        self.assertAlmostEqual(first["b"], 0.03)
        self.assertAlmostEqual(first["v"], 0.03)
        self.assertAlmostEqual(first["r"], 0.07)
        self.assertAlmostEqual(first["i"], 0.10)
        self.assertEqual(first["spt"], "A0V")
        self.assertEqual(first["typ"], "dS*")
        self.assertAlmostEqual(first["distArcsec"], 0.46)
        self.assertEqual(first["bib"], 2817)
        self.assertEqual(first["notn"], 1)
        second = got["rows"][1]
        self.assertIsNone(second["u"])
        self.assertAlmostEqual(second["v"], 9.5)
        self.assertIsNone(second["spt"])
        self.assertEqual(second["bib"], 0)
        self.assertEqual(
            self._js("simbadCooParse('no table here')")["rows"], [])
        self.assertIsNone(
            self._js("simbadCooParse('no table here')")["count"])

    def test_finding_zoom_radius(self):
        """findingRadiusFromZoom log mapping: endpoints, default, monotonic.

        The range is 0.5 to 7.5 arcmin, the DSS2 cutout's half field
        (0.25 deg / 2), so the maximum zoom-out matches the sky image.
        """
        self.assertEqual(self._js("findingRadiusFromZoom(0)"), 0.5)
        self.assertEqual(self._js("findingRadiusFromZoom(1000)"), 7.5)
        self.assertEqual(self._js("findingRadiusFromZoom(250)"), 1.0)
        self.assertEqual(self._js("findingRadiusFromZoom(500)"), 1.9)
        self.assertEqual(self._js("findingRadiusFromZoom(750)"), 3.8)
        vals = [self._js(f"findingRadiusFromZoom({t})")
                for t in (0, 250, 500, 750, 1000)]
        self.assertEqual(vals, sorted(vals),
                         f"zoom mapping not monotonic: {vals}")
        self.assertTrue(all(v > 0 for v in vals))

    def test_finding_query_radius(self):
        """findingQueryRadius pads out to the square canvas's half-diagonal.

        The star chart canvas is a square with the drawing circle
        inscribed in it (8 px margin), so the Simbad query radius is
        the display radius times sqrt(2) times the half-side over the
        circle's radius.
        """
        for size in (220, 320, 400, 480):
            for radius in (0.5, 7.5):
                want = radius * math.sqrt(2) * size / 2 / (size / 2 - 8)
                got = self._js(f"findingQueryRadius({radius}, {size})")
                self.assertAlmostEqual(got, want, delta=1e-9)
        # Bigger canvas, smaller relative margin: the padding factor
        # s / (s - 8) decreases toward 1, so the query radius
        # decreases toward radius * sqrt(2) as the size grows.
        vals = [self._js(f"findingQueryRadius(7.5, {s})")
                for s in (220, 320, 400, 480)]
        self.assertEqual(vals, sorted(vals, reverse=True),
                         f"query radius not monotonic in size: {vals}")
        self.assertTrue(all(v > 7.5 * math.sqrt(2) for v in vals))

    def test_finding_offset_and_basic_table(self):
        """findingOffsetText units and findingBasicTable's fixed rows.

        The basic table always renders every row - RA/Dec, Mags, SpT,
        Type, From target, Bib/Notes - with a "-" cell where the field
        is blank for this object, and carries no record expansion.
        """
        self.assertEqual(self._js("findingOffsetText(0.75)"), "0.8\u2033")
        self.assertEqual(self._js("findingOffsetText(59.94)"),
                         "59.9\u2033")
        self.assertEqual(self._js("findingOffsetText(91.9)"), "1.53\u2032")
        self.assertIsNone(self._js("findingOffsetText(null)"))
        row = {"raDeg": 279.186354, "dec": 38.783639,
               "u": 0.03, "b": 0.03, "v": 0.03, "r": 0.07, "i": 0.10,
               "spt": "A0V", "typ": "dS*", "distArcsec": 0.46,
               "bib": 2817, "notn": 1}
        html = self._js(f"findingBasicTable({json.dumps(row)})")
        self.assertIn("<th>RA/Dec</th>", html)
        self.assertIn("<th>Mags</th><td>U 0.03  B 0.03  V 0.03  "
                      "R 0.07  I 0.10</td>", html)
        self.assertIn("<th>SpT</th><td>A0V</td>", html)
        self.assertIn("<th>Type</th><td>dS*</td>", html)
        self.assertIn("<th>From target</th><td>0.5\u2033</td>", html)
        self.assertIn("<th>Bib/Notes</th><td>2817 / 1</td>", html)
        for label in ("Parallax", "Distance", "Proper motion",
                      "Radial velocity", "Identifiers"):
            self.assertNotIn("<th>%s</th>" % label, html)
        sparse = {"raDeg": 10.0, "dec": -20.0}
        html2 = self._js(f"findingBasicTable({json.dumps(sparse)})")
        self.assertIn("<th>RA/Dec</th>", html2)
        self.assertEqual(html2.count("<td>-</td>"), 5, html2)
        # The sim-id record's fluxes fill the Mags row.
        extra = {"fluxes": {"J": {"value": -0.177, "err": 0.206}}}
        html3 = self._js("findingBasicTable(" + json.dumps(sparse) +
                         ", " + json.dumps(extra) + ")")
        self.assertIn("<th>Mags</th><td>J -0.18 \u00b10.21</td>", html3)


    def test_finding_detail_table_extra(self):
        """findingDetailTable's fixed expansion rows and the pending row.

        The record's fields - Parallax, Distance, Proper motion,
        Radial velocity, Identifiers - always render, with a "-" cell
        where the record lacks the field; while the lookup is in
        flight the table is a single "querying" row.
        """
        idents = ["ID %d" % k for k in range(13)]
        extra = {"spec": "A0V", "plx": 130.23, "plxErr": 0.36,
                 "pmRa": 200.94, "pmDec": 286.23, "pmRaErr": 0.32,
                 "pmDecErr": 0.4, "rv": -13.5,
                 "fluxes": {"J": {"value": -0.177, "err": 0.206},
                            "H": {"value": -0.029, "err": 0.146},
                            "K": {"value": 0.129, "err": 0.186}},
                 "idents": idents}
        html = self._js("findingDetailTable(" + json.dumps(extra) +
                        ", true)")
        self.assertEqual(html.count("<tr>"), 1, html)
        self.assertIn("<th>Details</th><td>querying Simbad\u2026</td>",
                      html)
        html2 = self._js("findingDetailTable(" + json.dumps(extra) + ")")
        self.assertIn("<th>Parallax</th><td>130.23 \u00b1 0.36 mas</td>",
                      html2)
        self.assertIn("<th>Distance</th><td>7.68 pc \u00b1 0.02 pc</td>",
                      html2)
        self.assertIn("<th>Proper motion</th><td>RA +200.94\u00b10.32 / "
                      "Dec +286.23\u00b10.40 mas/yr</td>", html2)
        self.assertIn("<th>Radial velocity</th><td>-13.5 km/s</td>", html2)
        self.assertIn("<th>Identifiers</th>", html2)
        self.assertIn("(+ 1 more)", html2)
        for label in ("RA/Dec", "Mags", "SpT", "Type", "From target",
                      "Bib/Notes"):
            self.assertNotIn("<th>%s</th>" % label, html2)
        # Without a record, the five expansion rows still render, all
        # "-".
        html3 = self._js("findingDetailTable(null)")
        for label in ("Parallax", "Distance", "Proper motion",
                      "Radial velocity", "Identifiers"):
            self.assertIn("<th>%s</th><td>-</td>" % label, html3)
        # A partial record leaves the missing fields as "-".
        html4 = self._js("findingDetailTable(" + json.dumps({"plx": 23.45})
                         + ")")
        self.assertIn("<th>Parallax</th><td>23.45 mas</td>", html4)
        self.assertIn("<th>Distance</th><td>42.6 pc</td>", html4)
        for label in ("Proper motion", "Radial velocity", "Identifiers"):
            self.assertIn("<th>%s</th><td>-</td>" % label, html4)

    def test_share_fragment_round_trip(self):
        """encode/decodeShareFragment round-trip both ways; malformed fragments give null."""
        doc = {
            "observatory": {"name": "Mount Graham (LBT)", "lat": 31.76,
                            "lon": -111.37, "elevation_m": 2283.0,
                            "timezone": "America/Phoenix",
                            "preset": "Mount Graham (LBT)"},
            "objects": [{"name": "Vega & <friends>", "ra": "18:36:56.3", "dec": "+38:47:01",
                         "color": "#89b4fa"}],
            "time_range": {"start": "2026-11-20 00:00", "days": 2.5},
            "options": {"threshold": 1.5, "windows": True, "moon": False,
                        "civil": False, "nautical": False},
        }
        # JS-encode -> Python-decode
        frag = self._js("encodeShareFragment(" + json.dumps(json.dumps(doc)) + ")")
        self.assertTrue(frag.startswith("#w="))
        self.assertEqual(json.loads(unquote(frag[3:])), doc)
        # Python-encode -> JS-decode (round trip only: the alphabets of
        # encodeURIComponent and quote(safe="") differ on !'()* )
        got = json.loads(self._js(
            "JSON.stringify(decodeShareFragment('#w=' + " + json.dumps(quote(json.dumps(doc), safe="")) + "))"
        ))
        self.assertEqual(got, doc)
        # malformed fragments
        self.assertIsNone(self._js("decodeShareFragment('')"))
        self.assertIsNone(self._js("decodeShareFragment('#w=not json')"))
        self.assertIsNone(self._js("decodeShareFragment('#x=1')"))
        self.assertIsNone(self._js("decodeShareFragment('#w=' + " + json.dumps(quote("[1,2]")) + ")"))


    def test_preset_select_grouping(self):
        """buildPresetSelect groups shared sites into optgroups with facility labels."""
        fn = _extract_fn(self.page, "buildPresetSelect")
        stub = (
            "function __mk(tag) {"
            " var e = {tag: tag, children: [], value: '', textContent: '', label: '',"
            " innerHTML: '', appendChild: function (c) { this.children.push(c); }};"
            " return e; }"
            "var __root = __mk('select');"
            "var document = {createElement: __mk};"
            "function $(id) { return __root; }"
            "var OBSERVATORIES = " + json.dumps([to_dict(p) for p in PRESETS.values()]) + ";"
            + fn + ";"
            "buildPresetSelect();"
            "JSON.stringify(__root.children)"
        )
        got = json.loads(self.js.evaljs(stub))
        groups = [c for c in got if c["tag"] == "optgroup"]
        flat = [c for c in got if c["tag"] == "option"]
        mauna = [g for g in groups if g["label"] == "Mauna Kea"]
        self.assertEqual(len(mauna), 1)
        self.assertEqual(
            [(o["value"], o["textContent"]) for o in mauna[0]["children"]],
            [("Mauna Kea (Gemini North)", "Gemini North"),
             ("Mauna Kea (Keck I/II)", "Keck I/II"),
             ("Mauna Kea (Subaru)", "Subaru")])
        flat_pairs = {(o["value"], o["textContent"]) for o in flat}
        self.assertIn(("Calar Alto", "Calar Alto"), flat_pairs)
        self.assertEqual(got[-1]["value"], "Custom")
        values = [o["value"] for c in got
                  for o in ([c] if c["tag"] == "option" else c["children"])]
        self.assertEqual(sorted(values),
                         sorted([p.name for p in PRESETS.values()] + ["Custom"]))

    def test_preset_rename_migration(self):
        """migratePresetRename rewrites pre-rename preset names to the current names."""
        start = self.page.index("function migratePresetRename")
        end = self.page.index("\n}", start) + 2
        self.js.evaljs("var PRESET_RENAMES = " + json.dumps(RENAME_MAP) + ";")
        self.js.evaljs(self.page[start:end])
        doc = {
            "observatory": {"name": "LBT (Large Binocular Telescope)",
                            "preset": "LBT (Large Binocular Telescope)",
                            "lat": 32.44278, "lon": -111.155,
                            "elevation_m": 2400.0,
                            "timezone": "America/Phoenix"},
            "objects": [],
            "time_range": {"start": "2026-11-20 00:00", "days": 1.0},
        }
        got = json.loads(self.js.evaljs(
            "JSON.stringify(migratePresetRename(JSON.parse(" + json.dumps(json.dumps(doc)) + ")))"))
        self.assertEqual(got["observatory"]["preset"], "Mount Graham (LBT)")
        self.assertEqual(got["observatory"]["name"], "Mount Graham (LBT)")
        doc2 = {"observatory": {"name": "My custom site", "preset": "VLT (Paranal)"}}
        got2 = json.loads(self.js.evaljs(
            "JSON.stringify(migratePresetRename(JSON.parse(" + json.dumps(json.dumps(doc2)) + ")))"))
        self.assertEqual(got2["observatory"]["preset"], "Cerro Paranal (VLT)")
        self.assertEqual(got2["observatory"]["name"], "My custom site")
        self.assertIsNone(self.js.evaljs("migratePresetRename(null)"))
        self.assertEqual(json.loads(self.js.evaljs("JSON.stringify(migratePresetRename({}))")), {})

    def test_html_escape(self):
        """htmlEscape escapes &, <, >, double and single quotes."""
        cases = [
            ("plain", "plain"),
            ("<b>", "&lt;b&gt;"),
            ('"q"', "&quot;q&quot;"),
            ("o'clock", "o&#39;clock"),
            ("a&b", "a&amp;b"),
            ("</script><img src=x>", "&lt;/script&gt;&lt;img src=x&gt;"),
        ]
        for text, want in cases:
            self.assertEqual(self._js("htmlEscape(" + json.dumps(text) + ")"), want)

    def test_true_runs(self):
        """trueRuns recovers run boundaries from a boolean sample."""
        rng = random.Random(7)
        for trial in range(25):
            n = rng.randint(0, 200)
            ok = [rng.random() < 0.5 for _ in range(n)]
            start = 1.7e12
            step = 60000.0
            got = json.loads(
                self._js(f"JSON.stringify(trueRuns({json.dumps(ok)}, {start}, {step}))")
            )
            arr = np.array(ok, dtype=bool)
            padded = np.concatenate(([False], arr, [False]))
            idx = np.where(padded[:-1] != padded[1:])[0]
            runs = []
            for i in range(0, len(idx), 2):
                a = start + idx[i] * step - step / 2
                b = start + (idx[i + 1] - 1) * step + step / 2
                runs.append((a, b))
            self.assertEqual(len(got), len(runs), (trial, ok))
            for (g, r) in zip(got, runs):
                self.assertAlmostEqual(g[0], r[0], delta=1e-6)
                self.assertAlmostEqual(g[1], r[1], delta=1e-6)

    def test_transit_times(self):
        """transitTimes matches a 60 s LST scan to 1 s."""
        start = Time("2026-11-20 00:00:00")
        end = Time("2026-11-21 06:00:00")
        start_ms = float(start.to_value("unix")) * 1000.0
        end_ms = float(end.to_value("unix")) * 1000.0
        # Reference: 60-s scan of the mean sidereal time, linear
        # interpolation on the wrap.
        grid = np.arange(start.mjd, end.mjd + 1e-9, 60.0 / 86400.0)
        lst_deg = (
            Time(grid, format="mjd")
            .sidereal_time("mean", longitude=LBT.lon * u.deg)
            .to_value(u.deg)
        )
        for ra_h in (0.1, 6.5, 12.3, 18.6, 23.9):
            d = (lst_deg - ra_h * 15.0) % 360.0
            idx = np.where((d[:-1] > 180.0) & (d[1:] <= 180.0))[0]
            ref = []
            for i in idx:
                a0, a1 = float(d[i]), float(d[i + 1])
                frac = (360.0 - a0) / ((360.0 - a0) + a1)
                ref.append((float(grid[i]) + frac * (60.0 / 86400.0) - 40587.0) * 86400000.0)
            got = json.loads(
                self._js(f"JSON.stringify(transitTimes({ra_h}, {start_ms}, {end_ms}, {LBT.lon}))")
            )
            self.assertEqual(len(got), len(ref), ra_h)
            for g, r in zip(got, ref):
                self.assertAlmostEqual(g, r, delta=1000.0)  # 1 s

    def test_twilight_events(self):
        """twilightEvents matches threshold crossings to 30 s."""
        start = Time("2026-11-20 00:00:00")
        end = Time("2026-11-21 00:00:00")
        intervals = astro.sun_shading_intervals(LBT, start, end)
        kinds = [k for (_a, _b, k) in intervals]
        bounds = [float(start.to_value("mjd"))] + [float(b) for (_a, b, _k) in intervals]
        start_ms = float(start.to_value("unix")) * 1000.0
        end_ms = float(end.to_value("unix")) * 1000.0
        for thr, above in (
            (-6.0, {"day", "civil"}),
            (-12.0, {"day", "civil", "nautical"}),
        ):
            ref = []
            for i in range(len(kinds) - 1):
                if (kinds[i] in above) != (kinds[i + 1] in above):
                    ref.append((bounds[i + 1] - 40587.0) * 86400000.0)
            got = json.loads(
                self._js(f"JSON.stringify(twilightEvents({start_ms}, {end_ms}, {LBT.lat}, {LBT.lon}, {thr}))")
            )
            self.assertEqual(len(got), len(ref), thr)
            for g, r in zip(got, ref):
                self.assertAlmostEqual(g, r, delta=30000.0)  # 30 s

    def test_sun_events(self):
        """sunEvents boundaries match astro.sun_shading_intervals at all four thresholds, with the right direction."""
        start = Time("2026-11-20 00:00:00")
        end = Time("2026-11-21 00:00:00")
        intervals = astro.sun_shading_intervals(LBT, start, end)
        kinds = [k for (_a, _b, k) in intervals]
        bounds = [float(start.to_value("mjd"))] + [float(b) for (_a, b, _k) in intervals]
        start_ms = float(start.to_value("unix")) * 1000.0
        end_ms = float(end.to_value("unix")) * 1000.0
        got = json.loads(
            self._js(f"JSON.stringify(sunEvents({start_ms}, {end_ms}, {LBT.lat}, {LBT.lon}))")
        )
        side = {0: {"day"}, -6: {"day", "civil"}, -12: {"day", "civil", "nautical"},
                -18: {"day", "civil", "nautical", "astro"}}
        for thr in (0, -6, -12, -18):
            ref = []
            for i in range(len(kinds) - 1):
                if (kinds[i] in side[thr]) != (kinds[i + 1] in side[thr]):
                    ref.append((bounds[i + 1] - 40587.0) * 86400000.0)
            evs = [e for e in got if e["alt"] == thr]
            self.assertEqual(len(evs), len(ref), thr)
            for g, r in zip(evs, ref):
                self.assertAlmostEqual(g["ms"], r, delta=120000.0)  # 120 s
        zeros = [e for e in got if e["alt"] == 0]
        # span starts 17:00 local: first crossing is sunset, then sunrise
        self.assertEqual([e["dir"] for e in zeros], [-1, 1])

    def test_moon_position(self):
        """moonRaDec is within 0.03 deg of astropy's full-ELP Moon."""
        # Truncated NAO 1954/ELP theory: ~0.015 deg from astropy's full ELP.
        for iso in ("2000-01-01 00:00:00", "2026-11-20 22:00:00",
                    "2027-06-21 03:00:00", "2050-06-01 00:00:00",
                    "2090-01-01 00:00:00"):
            t = Time(iso)
            moon = get_body("moon", t, location=EarthLocation(x=0, y=0, z=0, unit="m")).transform_to(TETE(obstime=t))
            got = json.loads(self._js(f"JSON.stringify(moonRaDec({float(t.jd)}))"))
            got_coord = SkyCoord(ra=got["raH"] * 15.0 * u.deg, dec=got["dec"] * u.deg,
                                 frame="tete", obstime=t)
            self.assertLessEqual(got_coord.separation(moon).deg, 0.03, iso)
            self.assertLessEqual(abs(got["dec"] - moon.dec.deg), 0.02, iso)
            self.assertLessEqual(abs(got["dec"]), 28.6, iso)

    def test_moon_phase(self):
        """moonPhase separation and illumination match astropy (0.05 deg, 0.005)."""
        # Reference in TET (equator of date), the frame the JS core works in.
        t = Time("2026-11-20 22:00:00")
        moon = get_body("moon", t, location=EarthLocation(x=0, y=0, z=0, unit="m")).transform_to(TETE(obstime=t))
        sun = get_sun(t).transform_to(TETE(obstime=t))
        sep_ref = moon.separation(sun).deg
        got = json.loads(self._js(f"JSON.stringify(moonPhase({float(t.jd)}))"))
        self.assertLessEqual(abs(got["sepDeg"] - sep_ref), 0.05)
        self.assertLessEqual(abs(got["illum"] - (1 - math.cos(math.radians(sep_ref))) / 2), 0.005)

    def test_angular_sep(self):
        """angularSep: quadrants, identity, antipodes, and the pole."""
        self.assertAlmostEqual(self._js("angularSep(0, 0, 6, 0)"), 90.0, delta=1e-9)
        self.assertAlmostEqual(self._js("angularSep(12, 45, 12, 45)"), 0.0, delta=1e-9)
        self.assertAlmostEqual(self._js("angularSep(0, 0, 12, 0)"), 180.0, delta=1e-9)
        # Both targets at the north celestial pole: RA is undefined there, sep 0.
        self.assertAlmostEqual(self._js("angularSep(0, 90, 12, 90)"), 0.0, delta=1e-9)

    def test_obj_coords_static(self):
        """objCoords returns the catalog coordinates for a static target."""
        got = self._js("objCoords({ra: '18:36:56.30142', dec: '+38:47:01.4506'}, 1000000)")
        self.assertAlmostEqual(got["raDeg"], 279.2345917, delta=0.001)
        self.assertAlmostEqual(got["dec"], 38.7837361, delta=0.001)

    def test_obj_coords_interpolates_with_wrap(self):
        """objCoords interpolates a moving table and wraps RA across 0/360."""
        ep = [[0, 359.0, 47.0], [3600000, 359.5, 47.01], [7200000, 0.0, 47.02], [10800000, 1.0, 47.03]]
        mid = self._js("objCoords({ephemeris: %s}, 5400000)" % ep)
        self.assertAlmostEqual(mid["raDeg"], 359.75, delta=0.001)
        self.assertAlmostEqual(mid["dec"], 47.015, delta=0.001)
        after = self._js("objCoords({ephemeris: %s}, 8100000)" % ep)
        self.assertAlmostEqual(after["raDeg"], 0.25, delta=0.001)
        before = self._js("objCoords({ephemeris: %s}, -1000)" % ep)
        self.assertAlmostEqual(before["raDeg"], 359.0, delta=1e-9)



    def test_instructions_dropdown(self):
        """The footer carries an Instructions dropdown; the header keeps only the title."""
        self.assertIn('<details id="instructions">', self.page)
        self.assertIn('<summary>Instructions</summary>', self.page)
        for lead in ("<b>Observatory</b>", "<b>Time range</b>", "<b>Display</b>",
                     "<b>Targets</b>", "<b>Main chart</b>", "<b>Observing windows</b>",
                     "<b>Annual calendar</b>", "<b>Workspace</b>", "<b>Theme</b>"):
            self.assertIn(lead, self.page)
        self.assertNotIn("<p>Airmass (X) for the targets below", self.page)

    def test_no_snr_leftovers(self):
        """The S/N estimate component is gone from the page."""
        self.assertNotIn("S/N", self.page)
        self.assertNotIn("snr-", self.page)
        self.assertNotIn("snrOn", self.page)
        self.assertNotIn("normalizeSnr", self.page)

    def test_duration_preset_buttons(self):
        """The 1/2/3 day presets set the duration, which moves the End field."""
        for n in (1, 2, 3):
            self.assertIn('<button id="days-%d" title=' % n, self.page)
        self.assertIn("function setDurationDays", self.page)
        self.assertIn("state.time_range.days = n;", self.page)

    def test_moon_glyph_illum_label(self):
        """The midnight moon glyph is radius 8 and carries its % illumination."""
        self.assertIn(
            "drawMoonGlyph(ctx, mnx, plot.y + 26, 8, mni.elongDeg)",
            self.page)
        self.assertIn('Math.round(mni.illum * 100) + "%"', self.page)
        self.assertIn("mnSpPx > 46", self.page)

    def test_moon_phase_info(self):
        """moonPhaseInfo agrees with astropy: elongation, illumination, name, age."""
        from astropy.coordinates.builtin_frames.ecliptic import GeocentricMeanEcliptic
        for jd in (2458000.5, 2460000.5, 2461130.5, 2463000.5):
            t = Time(jd, format="jd")
            moon = get_body("moon", t, location=EarthLocation(x=0, y=0, z=0, unit="m"))
            sun = get_sun(t)
            want_e = (moon.transform_to(GeocentricMeanEcliptic(equinox=t)).lon.deg -
                      sun.transform_to(GeocentricMeanEcliptic(equinox=t)).lon.deg) % 360
            sep = moon.separation(sun)
            want_illum = (1 - math.cos(math.radians(sep.deg))) / 2
            got = json.loads(self._js("JSON.stringify(moonPhaseInfo(%f))" % jd))
            self.assertAlmostEqual(got["elongDeg"], want_e, delta=0.7, msg=jd)
            self.assertAlmostEqual(got["illum"], want_illum, delta=0.005, msg=jd)
            names = ["new moon", "waxing crescent", "first quarter",
                     "waxing gibbous", "full moon", "waning gibbous",
                     "last quarter", "waning crescent"]
            self.assertEqual(got["name"],
                             names[int((got["elongDeg"] + 22.5) % 360 // 45) % 8],
                             msg=jd)
            self.assertAlmostEqual(got["ageDays"],
                                   got["elongDeg"] / 360 * 29.530589, places=12)
            mp = json.loads(self._js("JSON.stringify(moonPhase(%f))" % jd))
            self.assertEqual(got["illum"], mp["illum"])

    def test_weather_symbols(self):
        """weatherSymbolKind classifies storm, rain, or nothing."""
        self.assertEqual(
            self._js("weatherSymbolKind({prec: 0.5, wc: 2, pp: 10})"), "rain")
        self.assertEqual(
            self._js("weatherSymbolKind({wc: 95, prec: 0, pp: 0})"), "storm")
        self.assertTrue(
            self._js("weatherSymbolKind({prec: 0, wc: 2, pp: 30}) === null"))
        self.assertEqual(
            self._js("weatherSymbolKind({prec: 0, wc: null, pp: 40})"), "rain")

    def test_finding_star_size(self):
        """findingStarSize scales the marker radius with V magnitude.

        The radius grows as the star gets brighter, capped at 7 px
        for a V = 0 star and floored at 1.8 px so the faintest
        markers stay visible; an unknown magnitude gets the 1.8 px
        floor.
        """
        self.assertAlmostEqual(self._js("findingStarSize(0)"), 5.8, places=6)
        self.assertAlmostEqual(self._js("findingStarSize(5)"), 4.0, places=6)
        self.assertAlmostEqual(self._js("findingStarSize(10)"), 2.2, places=6)
        self.assertAlmostEqual(self._js("findingStarSize(15)"), 1.8, places=6)
        self.assertAlmostEqual(self._js("findingStarSize(null)"), 1.8, places=6)


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class SimbadLinkTests(unittest.TestCase):
    """Target names and the finding chart link out to CDS Simbad.

    The Targets panel's name cell is an anchor to the sim-basic
    name-search page on the primary Simbad mirror (new tab;
    double-click renames in place, Enter or blur commits, Esc
    cancels). The same link appears on the chart legend's target
    entries, the Target details window's heading (and its no-record
    line), and each All targets SED section's heading. The star chart's caption carries the same link for
    the selected target, and a click on the hovered object's
    encircled crosshair opens that object's page. The DSS2 pane no
    longer offers an open-image-in-a-new-tab link. The URL shape
    (simbad.cfa.harvard.edu/simbad/sim-basic?Ident=...) was checked
    against the live service on 2026-11-27: HTTP 200 results pages
    for Ident=VEGA and Ident=M%2031.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__",
                              json.dumps(sorted(set(
                                  re.findall(r'id="([^"]+)"', cls.page)))))
                     .replace("__TZ_TABLE__",
                              json.dumps({"UTC": 0, "America/Phoenix": -7}))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter (real clock; no service replies needed)."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _state(self, interp, objects):
        interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps(objects) + ","
            " options: { finding: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } }); 0")

    @staticmethod
    def _url(name):
        return ("https://simbad.cfa.harvard.edu/simbad/sim-basic"
                "?Ident=" + quote(name, safe=""))

    def _rows(self, interp):
        """The target rows as plain data (stub elements are not
        JSON-serializable: they carry parentElement cycles)."""
        return json.loads(interp.evaljs(
            "JSON.stringify($('targets').children.filter(function (c) { return c.className === 'target-row'; }).map(function (row) {"
            " return row.children.map(function (c) {"
            "  return { tag: c.tagName, text: c.textContent,"
            "           value: c.value, href: c.href != null"
            "             ? c.href : null, target: c.target || '',"
            "           rel: c.rel || '' };"
            " }); }))"))

    def _simlink(self, interp):
        """The star chart caption's Simbad link as plain data."""
        return json.loads(interp.evaljs(
            "JSON.stringify((function (l) {"
            " return { text: l.textContent,"
            "          href: l.href != null ? l.href : null,"
            "          target: l.target || '' };"
            "})($('finding-simlink')))"))

    def test_target_name_is_simbad_link(self):
        """A named row's name cell is a sim-basic link; an unnamed
        row shows a dim 'Target', carries no href, and reports on
        click, on the Targets panel's status line."""
        interp = self._interp()
        self._state(interp, [
            {"name": "Vega", "ra": "18:36:56.3", "dec": "+38:47:01.5"},
            {"ra": "17:56:00", "dec": "+38:47:00"}])
        interp.evaljs("renderTargets(); 0")
        rows = self._rows(interp)
        name0 = rows[0][2]
        self.assertEqual(name0["tag"], "A")
        self.assertEqual(name0["text"], "Vega")
        self.assertEqual(name0["href"], self._url("Vega"))
        self.assertEqual(name0["target"], "_blank")
        self.assertEqual(name0["rel"], "noopener")
        name1 = rows[1][2]
        self.assertEqual(name1["text"], "Target")
        self.assertIsNone(name1["href"])
        interp.evaljs(
            "var __row = $('targets').children.filter(function (c) {"
            " return c.className === 'target-row'; })[1];"
            " __row.children[2].dispatchEvent({type: 'click'}); 0")
        status = json.loads(
            interp.evaljs("JSON.stringify($('targets-status').textContent)"))
        self.assertIn("name", status)
        self.assertEqual(json.loads(
            interp.evaljs("JSON.stringify($('status').textContent)")),
                         "")

    def test_target_name_doubleclick_renames(self):
        """Double-click swaps the name link for an input; Enter
        commits and Esc cancels, and the row re-renders the link."""
        interp = self._interp()
        self._state(interp, [{"name": "Vega", "ra": "18:36:56.3",
                              "dec": "+38:47:01.5"}])
        interp.evaljs("renderTargets(); 0")
        interp.evaljs(
            "var __row = function (i) { return $('targets').children"
            ".filter(function (c) { return c.className === 'target-row'; })"
            "[i]; }; 0")
        interp.evaljs(
            "__row(0).children[2]"
            ".dispatchEvent({type: 'dblclick'}); 0")
        cell = self._rows(interp)[0][2]
        self.assertEqual(cell["tag"], "INPUT")
        self.assertEqual(cell["value"], "Vega")
        interp.evaljs(
            "var inp = __row(0).children[2];"
            " inp.value = 'Altair';"
            " inp.dispatchEvent({type: 'keydown', key: 'Enter'}); 0")
        self.assertEqual(
            json.loads(interp.evaljs(
                "JSON.stringify(state.objects[0].name)")), "Altair")
        cell = self._rows(interp)[0][2]
        self.assertEqual(cell["tag"], "A")
        self.assertEqual(cell["href"], self._url("Altair"))
        interp.evaljs(
            "__row(0).children[2]"
            ".dispatchEvent({type: 'dblclick'}); 0")
        interp.evaljs(
            "var inp = __row(0).children[2];"
            " inp.value = 'Nope';"
            " inp.dispatchEvent({type: 'keydown', key: 'Escape'}); 0")
        self.assertEqual(
            json.loads(interp.evaljs(
                "JSON.stringify(state.objects[0].name)")), "Altair")

    def test_target_row_show_hide_checkbox(self):
        """Cell 0 is the row's show/hide checkbox: unchecking sets
        hidden, re-checking clears it, and a saved hidden renders
        unchecked."""
        interp = self._interp()
        self._state(interp, [{"name": "Vega", "ra": "18:36:56.3",
                              "dec": "+38:47:01.5"}])
        interp.evaljs("renderTargets(); 0")
        row0 = ("$('targets').children.filter(function (c) {"
                " return c.className === 'target-row'; })[0]")
        # Stub quirk: innerHTML-parsed attributes land as properties.
        self.assertEqual(
            interp.evaljs(
                "(function (r) { return r.children[0]['type']"
                " + '|' + (r.children[0].className || r.children[0]['class']); })"
                "(" + row0 + ")"),
            "checkbox|showchk")
        self.assertTrue(interp.evaljs(row0 + ".children[0].checked"))
        interp.evaljs(
            "var row = " + row0 + ";"
            " row.children[0].checked = false;"
            " row.children[0].dispatchEvent({type: 'change'}); 0")
        self.assertTrue(interp.evaljs("state.objects[0].hidden === true"))
        interp.evaljs(
            "var row = " + row0 + ";"
            " row.children[0].checked = true;"
            " row.children[0].dispatchEvent({type: 'change'}); 0")
        self.assertIsNone(interp.evaljs(
            "'hidden' in state.objects[0] ? 'set' : null"))
        self._state(interp, [{"name": "Vega", "ra": "18:36:56.3",
                              "dec": "+38:47:01.5", "hidden": True}])
        interp.evaljs("renderTargets(); 0")
        self.assertFalse(interp.evaljs(row0 + ".children[0].checked"))
        self.assertTrue(interp.evaljs("state.objects[0].hidden === true"))

    def test_star_chart_caption_simbad_link(self):
        """The star chart caption links the selected target to CDS
        Simbad and clears when the target is unnamed or absent."""
        interp = self._interp()
        self._state(interp, [{"name": "Vega", "ra": "18:36:56.3",
                              "dec": "+38:47:01.5"}])
        interp.evaljs(
            "$('finding-target').value = '0';"
            "$('finding-zoom').value = '1000';"
            "var fc = $('finding-chart');"
            "fc.getContext = function () { return __ctx; };"
            "updateFindingChart(); 0")
        link = self._simlink(interp)
        self.assertEqual(link["text"], "Vega")
        self.assertEqual(link["href"], self._url("Vega"))
        self.assertEqual(link["target"], "_blank")
        interp.evaljs(
            "state.objects.push({ra: '17:56:00', dec: '+38:47:00'});"
            "$('finding-target').value = '1';"
            "updateFindingChart(); 0")
        link = self._simlink(interp)
        self.assertEqual(link["text"], "")
        self.assertIsNone(link["href"])
        self._state(interp, [])
        interp.evaljs("updateFindingChart(); 0")
        link = self._simlink(interp)
        self.assertEqual(link["text"], "")
        self.assertIsNone(link["href"])

    def test_crosshair_click_opens_simbad(self):
        """A click on the hovered object's encircled crosshair opens
        that object's CDS Simbad page; other clicks do not."""
        interp = self._interp()
        self._state(interp, [{"name": "Vega", "ra": "18:36:56.3",
                              "dec": "+38:47:01.5"}])
        interp.evaljs(
            "$('finding-target').value = '0';"
            "$('finding-zoom').value = '1000';"
            "var fc = $('finding-chart');"
            "fc.getContext = function () { return __ctx; };"
            "var fcsize = findingCanvasSize();"
            "var c = objCoords(state.objects[0], Date.now());"
            "var q = findingQueryRadius(7.5, fcsize);"
            "findingCache[c.raDeg.toFixed(4) + ',' + c.dec.toFixed(4) + "
            " ',' + q.toFixed(1)] = { rows: ["
            "  { name: 'Vega', raDeg: c.raDeg, dec: c.dec, v: 0.03 } ],"
            " count: 1 };"
            "updateFindingChart();"
            "updateFindingInfo(fcsize / 2, fcsize / 2); 0")
        interp.evaljs(
            "var ev = { type: 'click', clientX: fcsize / 2,"
            " clientY: fcsize / 2 };"
            " $('finding-chart').dispatchEvent(ev); 0")
        self.assertEqual(
            json.loads(interp.evaljs("JSON.stringify(__opened)")),
            [[self._url("Vega"), "_blank", "noopener"]])
        interp.evaljs(
            "var ev = { type: 'click', clientX: 30, clientY: 30 };"
            " $('finding-chart').dispatchEvent(ev); 0")
        self.assertEqual(
            len(json.loads(interp.evaljs("JSON.stringify(__opened)"))), 1)

    def test_chart_legend_links_target_names(self):
        """The chart legend links each named target's name to Simbad; the others stay plain text."""
        interp = self._interp()
        self._state(interp, [{"name": "Vega", "ra": "18:36:56.3",
                              "dec": "+38:47:01.5"}])
        interp.evaljs(
            "renderLegend([{ name: 'Vega', color: '#ff0000',"
            " objName: 'Vega' }, { name: 'Target 2',"
            " color: '#00ff00' }, { name: 'Moon', color: '#9aa5c4' }]); 0")
        rows = json.loads(interp.evaljs(
            "JSON.stringify($('legend').children.map(function (e) {"
            " var l = e.children[e.children.length - 1];"
            " return { tag: l.tagName, text: l.textContent,"
            "          href: l.href != null ? l.href : null };"
            " }))"))
        self.assertEqual(rows[0]["tag"], "A")
        self.assertEqual(rows[0]["text"], "Vega")
        self.assertEqual(rows[0]["href"], self._url("Vega"))
        self.assertEqual(rows[1]["tag"], "SPAN")
        self.assertEqual(rows[2]["tag"], "SPAN")

    def test_target_details_heading_links(self):
        """The Target details window's heading links the target's name to Simbad."""
        interp = self._interp()
        self._state(interp, [{"name": "Vega", "ra": "18:36:56.3",
                              "dec": "+38:47:01.5", "spec": "A0V",
                              "plx": 12.94, "plxErr": 0.03}])
        interp.evaljs(
            "state.options.extraInfo = true; renderTargetDetails(); 0")
        kids = json.loads(interp.evaljs(
            "JSON.stringify($('target-details').children.map("
            " function (c) {"
            "  return { tag: c.tagName, href: c.href != null"
            "    ? c.href : null };"
            " }))"))
        self.assertEqual(kids[0]["tag"], "H3")
        self.assertEqual(kids[1]["tag"], "A")
        self.assertEqual(kids[1]["href"], self._url("Vega"))
        # The no-record line links a named target too.
        interp.evaljs(
            "delete state.objects[0].spec; delete state.objects[0].plx;"
            " delete state.objects[0].plxErr; renderTargetDetails(); 0")
        kids = json.loads(interp.evaljs(
            "JSON.stringify($('target-details').children.map("
            " function (c) {"
            "  return { tag: c.tagName, href: c.href != null"
            "    ? c.href : null };"
            " }))"))
        anchors = [k for k in kids if k["tag"] == "A"]
        self.assertEqual(len(anchors), 1)
        self.assertEqual(anchors[0]["href"], self._url("Vega"))

    def test_sed_section_heading_links(self):
        """An All targets SED section's heading links the target's name to Simbad; a nameless one stays plain."""
        interp = self._interp()
        sec = json.loads(interp.evaljs(
            "JSON.stringify((function (s) {"
            " var h3 = s.el.children[0]; var a = h3.children[0];"
            " return { tag: h3.tagName, aTag: a ? a.tagName : null,"
            "          aHref: a && a.href != null ? a.href : null,"
            "          aText: a ? a.textContent : null };"
            "})(sedTargetSection('Vega', 'Vega', true)))"))
        self.assertEqual(sec["tag"], "H3")
        self.assertEqual(sec["aTag"], "A")
        self.assertEqual(sec["aHref"], self._url("Vega"))
        self.assertEqual(sec["aText"], "Vega")
        plain = json.loads(interp.evaljs(
            "JSON.stringify((function (s) {"
            " var h3 = s.el.children[0]; var a = h3.children[0];"
            " return { aTag: a ? a.tagName : null,"
            "          text: h3.textContent };"
            "})(sedTargetSection('Target 2', '', false)))"))
        self.assertIsNone(plain["aTag"])
        self.assertEqual(plain["text"], "Target 2")

    def test_image_new_tab_link_removed(self):
        """The DSS2 pane no longer offers an open-in-new-tab link."""
        self.assertNotIn("finding-cdslink", self.page)
        self.assertNotIn("open the image in a new tab", self.page)
        self.assertNotIn(".finding-link", self.page)

    def test_simbad_fetch_abandons_slow_mirror_quickly(self):
        """simbadFetchText aborts a hanging mirror after 10 s, not 30.

        The fallback list (SIMBAD_ENDPOINTS) only helps when a dead
        mirror is abandoned quickly: on 2026-11-29 the primary mirror
        answered a name query with a 504 after about 50 s and then
        hung with no reply, so at the old 30 s per-mirror wait every
        lookup cost a full 30 s before the healthy mirror, which
        answers in about 1 s, was reached. The abort timer's delay
        (the one the stub's setTimeout records) must therefore be
        10000 ms.
        """
        interp = self._interp()
        interp.evaljs(r"""
          var __toMs = [];
          var __realSt = setTimeout;
          setTimeout = function (fn, ms) { __toMs.push(ms);
                                           return __realSt(fn, ms); };
          var __ftDone = false, __ftErr = null;
          (async function () {
            try {
              await simbadFetchText(
                "https://simbad.cfa.harvard.edu/simbad/sim-id?Ident=smoke");
              __ftDone = true;
            } catch (e) { __ftErr = String(e && e.message || e); }
          })();
        """)
        for _ in range(10):
            interp.evaljs("0")
        self.assertTrue(interp.evaljs("__ftDone === true"),
                        "fetch did not settle")
        self.assertIsNone(interp.evaljs("__ftErr"))
        self.assertEqual(json.loads(interp.evaljs("JSON.stringify(__toMs)")),
                         [10000])


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class NotesPanelTests(unittest.TestCase):
    """The Notes panel: free text saved with the workspace, printed, and downloaded.

    The field starts blank for a fresh workspace. Typing stores the text
    in the state (the browser's storage and the shared link), a hidden
    copy in a <pre> takes the textarea's place in print (browsers clip
    textarea content to the visible box), and the Text button downloads
    the notes as notes.txt. The exported JSON workspace carries the
    notes too.
    """

    OBS = (" observatory: { name: 'Mount Graham (LBT)', lat: 32.70131,"
           " lon: -109.88906, elevation_m: 3221.0,"
           " timezone: 'America/Phoenix',"
           " preset: 'Mount Graham (LBT)' },"
           " objects: [], options: {}, time_range: { start: "
           "'2026-11-20T12:00', days: 1.0 },")

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        stubs = (STUBS
                 .replace("__ALL_IDS__", json.dumps(all_ids))
                 .replace("__TZ_TABLE__", json.dumps(tz_table))
                 .replace("__SIMBAD_BODY__", json.dumps(""))
                 .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                 .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                 .replace("__OPEN_METEO_BODY__",
                          json.dumps(json.dumps({}))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(stubs + ";" + chr(10) + "0")
        cls.interp.evaljs(script + ";" + chr(10) + "0")

    def test_page_has_notes_controls_and_print_rules(self):
        """The built page carries the panel, field, print copy, and print CSS."""
        for marker in ('id="notes-panel"', 'id="notes"',
                       'id="notes-txt-btn"', 'id="notes-print"',
                       'id="notes-chk"'):
            self.assertIn(marker, self.page)
        self.assertIn("#notes-print { display: none;", self.page)
        m = re.search(r"@media print \{(.*?)\n}", self.page, re.S)
        self.assertIsNotNone(m, "no @media print block")
        block = m.group(1)
        self.assertIn("#notes { display: none", block)
        self.assertIn("#notes-print { display: block", block)

    def test_normalize_state_defaults_notes(self):
        """Absent notes become the blank string; strings keep; non-strings reset."""
        self.interp.evaljs("state = normalizeState({ %s }); 0" % self.OBS)
        self.assertEqual(self.interp.evaljs("state.notes"), "")
        self.interp.evaljs(
            "state = normalizeState({ %s notes: 'line one\\nline two' }); 0"
            % self.OBS)
        self.assertEqual(self.interp.evaljs("state.notes"),
                         "line one\nline two")
        self.interp.evaljs("state.notes = 42; normalizeState(state); 0")
        self.assertEqual(self.interp.evaljs("state.notes"), "")

    def test_load_state_shows_notes_in_field(self):
        """A loaded state with notes fills the field and the print copy."""
        self.interp.evaljs(
            "state = normalizeState({ %s notes: 'stored notes' });"
            " syncAllControls(); 0" % self.OBS)
        self.assertEqual(self.interp.evaljs("$('notes').value"),
                         "stored notes")
        self.assertEqual(self.interp.evaljs("$('notes-print').textContent"),
                         "stored notes")

    def test_typing_updates_state_and_storage(self):
        """Typing the field stores the text in the state, the print copy, and storage."""
        self.interp.evaljs(
            "$('notes').value = 'M31 best after 21:00 local.';"
            " $('notes').dispatchEvent({ type: 'input' }); 0")
        self.assertEqual(self.interp.evaljs("state.notes"),
                         "M31 best after 21:00 local.")
        self.assertEqual(self.interp.evaljs("$('notes-print').textContent"),
                         "M31 best after 21:00 local.")
        stored = json.loads(self.interp.evaljs(
            'localStorage.getItem("airmass-gui-site-state")'))
        self.assertEqual(stored["notes"], "M31 best after 21:00 local.")

    def test_text_button_downloads_notes(self):
        """The Text button downloads the notes as notes.txt; empty notes report it."""
        self.interp.evaljs(
            "$('notes').value = 'M31 best after 21:00 local.';"
            " $('notes').dispatchEvent({ type: 'input' }); 0")
        self.interp.evaljs(r"""
          __blobs.length = 0;
          var __lastAnchor = null;
          var __bAppend = document.body.appendChild.bind(document.body);
          document.body.appendChild = function (el) {
            if (el.tagName === "A") __lastAnchor = el;
            return __bAppend(el);
          };
          $("notes-txt-btn").click();
          window.__notesText = __blobs.length ? __blobs[0].text : null;
          window.__notesBlobType = __blobs.length ? __blobs[0].type : null;
          window.__notesName =
              __lastAnchor ? String(__lastAnchor.download) : null;
          document.body.appendChild = __bAppend; 0""")
        self.assertEqual(self.interp.evaljs("window.__notesText"),
                         "M31 best after 21:00 local.")
        self.assertEqual(self.interp.evaljs("window.__notesBlobType"),
                         "text/plain")
        self.assertEqual(self.interp.evaljs("window.__notesName"),
                         "notes.txt")
        self.interp.evaljs(
            "$('notes').value = '';"
            " $('notes').dispatchEvent({ type: 'input' });"
            " __blobs.length = 0;"
            " window.__emptyAnchor = null;"
            " var __bAppend2 = document.body.appendChild.bind(document.body);"
            " document.body.appendChild = function (el) {"
            '   if (el.tagName === "A") __emptyAnchor = el;'
            "   return __bAppend2(el);"
            " };"
            " $('notes-txt-btn').click();"
            " window.__emptyStatus = String($('status').textContent);"
            " window.__emptyBlobs = __blobs.length;"
            " document.body.appendChild = __bAppend2; 0")
        self.assertIsNone(self.interp.evaljs("window.__emptyAnchor"))
        self.assertEqual(self.interp.evaljs("window.__emptyBlobs"), 0)
        self.assertEqual(self.interp.evaljs("window.__emptyStatus"),
                         "No notes to export.")

    def test_normalize_state_notes_option(self):
        """The Notes display option defaults on; false keeps; non-booleans reset."""
        self.interp.evaljs("state = normalizeState({ %s }); 0" % self.OBS)
        self.assertEqual(self.interp.evaljs("state.options.notes"), True)
        self.interp.evaljs(
            "state = normalizeState({ %s options: { notes: false } }); 0"
            % self.OBS)
        self.assertEqual(self.interp.evaljs("state.options.notes"), False)
        self.interp.evaljs(
            "state = normalizeState({ %s options: { notes: 1 } }); 0"
            % self.OBS)
        self.assertEqual(self.interp.evaljs("state.options.notes"), False)

    def test_notes_checkbox_toggles_panel_and_retains_text(self):
        """Toggling the checkbox hides the panel; the text survives the round trip."""
        self.interp.evaljs(
            "$('notes').value = 'M31 best after 21:00 local.';"
            " $('notes').dispatchEvent({ type: 'input' }); 0")
        self.interp.evaljs(
            "$('notes-chk').checked = false;"
            " $('notes-chk').dispatchEvent({ type: 'change' }); 0")
        self.assertEqual(
            self.interp.evaljs("$('notes-panel').style.display"), "none")
        self.assertEqual(self.interp.evaljs("state.options.notes"), False)
        self.assertEqual(self.interp.evaljs("state.notes"),
                         "M31 best after 21:00 local.")
        self.assertEqual(self.interp.evaljs("$('notes').value"),
                         "M31 best after 21:00 local.")
        self.interp.evaljs(
            "$('notes-chk').checked = true;"
            " $('notes-chk').dispatchEvent({ type: 'change' }); 0")
        self.assertEqual(
            self.interp.evaljs("String($('notes-panel').style.display)"),
            "")
        self.assertEqual(self.interp.evaljs("state.options.notes"), True)
        self.assertEqual(self.interp.evaljs("$('notes').value"),
                         "M31 best after 21:00 local.")
        self.assertEqual(self.interp.evaljs("$('notes-print').textContent"),
                         "M31 best after 21:00 local.")
        stored = json.loads(self.interp.evaljs(
            'localStorage.getItem("airmass-gui-site-state")'))
        self.assertEqual(stored["options"]["notes"], True)
        self.assertEqual(stored["notes"], "M31 best after 21:00 local.")

    def test_export_workspace_carries_notes(self):
        """The exported JSON workspace file carries the notes."""
        self.interp.evaljs(
            "$('notes').value = 'M31 best after 21:00 local.';"
            " $('notes').dispatchEvent({ type: 'input' }); 0")
        self.interp.evaljs(r"""
          __blobs.length = 0;
          var __lastAnchor = null;
          var __bAppend = document.body.appendChild.bind(document.body);
          document.body.appendChild = function (el) {
            if (el.tagName === "A") __lastAnchor = el;
            return __bAppend(el);
          };
          exportWorkspace();
          window.__wsJson = __blobs.length
              ? JSON.parse(__blobs[0].text) : null;
          window.__wsName =
              __lastAnchor ? String(__lastAnchor.download) : null;
          document.body.appendChild = __bAppend; 0""")
        ws = json.loads(self.interp.evaljs(
            "JSON.stringify(window.__wsJson)"))
        self.assertEqual(ws["notes"], "M31 best after 21:00 local.")
        self.assertEqual(self.interp.evaljs("window.__wsName"),
                         "airmass-workspace.json")



@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class ChartPanelTests(unittest.TestCase):
    """The Display panel's Airmass chart checkbox shows or hides the main chart.

    The chart is shown by default (it is the page's main view). Hiding
    it takes the chart box with its overlay row, legend, and zoom
    controls off the page and leaves the live now-tick off, while the
    chart's range, zoom, and overlay choices stay in the workspace
    state and reappear unchanged when the chart is re-enabled. A
    workspace saved with the chart hidden loads hidden. The clock is
    pinned to 2026-11-20T20:00Z, inside the default test range.
    """

    NOW = int(datetime(2026, 11, 20, 20, 0,
                       tzinfo=timezone.utc).timestamp() * 1000)

    OBS = (" observatory: { name: 'Mount Graham (LBT)', lat: 32.70131,"
           " lon: -109.88906, elevation_m: 3221.0,"
           " timezone: 'America/Phoenix',"
           " preset: 'Mount Graham (LBT)' },"
           " objects: [], options: {}, time_range: { start: "
           "'2026-11-20T12:00', days: 1.0 },")

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        obs = json.loads(
            re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                      script, re.S).group(1))
        tz_table = {"UTC": 0, "America/Phoenix": -7}
        for o in obs:
            tz_table.setdefault(o["timezone"], -7)
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__", json.dumps(all_ids))
                     .replace("__TZ_TABLE__", json.dumps(tz_table))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__",
                              constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(cls.stubs + ";" + chr(10) + "0")
        cls.interp.evaljs("Date.now = function () { return %d; }; 0"
                          % cls.NOW)
        cls.interp.evaljs(script + ";" + chr(10) + "0")

    def test_chart_is_shown_by_default(self):
        """The option defaults on, the checkbox is checked, and the
        chart box is visible."""
        self.interp.evaljs("state = normalizeState({ %s });"
                           " syncAllControls(); 0" % self.OBS)
        self.assertEqual(self.interp.evaljs("state.options.chart"), True)
        self.assertTrue(self.interp.evaljs("$('chart-chk').checked"))
        self.assertEqual(self.interp.evaljs("String(chartBox.style.display)"),
                         "")

    def test_normalize_state_chart_option(self):
        """The chart option defaults on; false keeps; non-booleans reset."""
        self.interp.evaljs("state = normalizeState({ %s }); 0" % self.OBS)
        self.assertEqual(self.interp.evaljs("state.options.chart"), True)
        self.interp.evaljs(
            "state = normalizeState({ %s options: { chart: false } }); 0"
            % self.OBS)
        self.assertEqual(self.interp.evaljs("state.options.chart"), False)
        self.interp.evaljs(
            "state = normalizeState({ %s options: { chart: 1 } }); 0"
            % self.OBS)
        self.assertEqual(self.interp.evaljs("state.options.chart"), False)

    def test_chart_checkbox_toggles_the_chart_box(self):
        """Hiding the chart takes the chart box off and stores the
        choice; re-enabling restores the box; the view window and the
        overlay choices are kept either way."""
        self.interp.evaljs(
            "state = normalizeState({ %s }); syncAllControls();"
            " view = { t0: startUtcMs() + 1800000,"
            "          t1: startUtcMs() + 3600000 };"
            " state.options.moon = true; 0" % self.OBS)
        before = self.interp.evaljs("JSON.stringify(view)")
        self.interp.evaljs(
            "$('chart-chk').checked = false;"
            " $('chart-chk').dispatchEvent({ type: 'change' }); 0")
        self.assertEqual(self.interp.evaljs("state.options.chart"), False)
        self.assertEqual(self.interp.evaljs("chartBox.style.display"),
                         "none")
        self.assertFalse(self.interp.evaljs("$('chart-chk').checked"))
        stored = json.loads(self.interp.evaljs(
            'localStorage.getItem("airmass-gui-site-state")'))
        self.assertEqual(stored["options"]["chart"], False)
        self.interp.evaljs(
            "$('chart-chk').checked = true;"
            " $('chart-chk').dispatchEvent({ type: 'change' }); 0")
        self.assertEqual(self.interp.evaljs("state.options.chart"), True)
        self.assertEqual(self.interp.evaljs("String(chartBox.style.display)"),
                         "")
        self.assertEqual(self.interp.evaljs("JSON.stringify(view)"), before)
        self.assertEqual(self.interp.evaljs("state.options.moon"), True)

    def test_saved_state_with_chart_off_loads_hidden(self):
        """A workspace saved with the chart hidden loads hidden."""
        self.interp.evaljs(
            "state = normalizeState({ %s options: { chart: false } });"
            " syncAllControls(); 0" % self.OBS)
        self.assertEqual(self.interp.evaljs("state.options.chart"), False)
        self.assertFalse(self.interp.evaljs("$('chart-chk').checked"))
        self.assertEqual(self.interp.evaljs("chartBox.style.display"),
                         "none")

    def test_now_tick_is_off_while_the_chart_is_hidden(self):
        """A draw with the chart hidden leaves the now-tick unarmed;
        re-enabling the chart arms it again."""
        self.interp.evaljs(
            "state = normalizeState({ %s }); syncAllControls();"
            " draw(); 0" % self.OBS)
        self.assertIsNotNone(self.interp.evaljs("nowTickTimer"))
        self.interp.evaljs(
            "$('chart-chk').checked = false;"
            " $('chart-chk').dispatchEvent({ type: 'change' }); 0")
        self.interp.evaljs("draw(); 0")
        self.assertIsNone(self.interp.evaljs("nowTickTimer"))
        self.interp.evaljs(
            "$('chart-chk').checked = true;"
            " $('chart-chk').dispatchEvent({ type: 'change' }); 0")
        self.interp.evaljs("draw(); 0")
        self.assertIsNotNone(self.interp.evaljs("nowTickTimer"))


class SedUnitsNoteTests(unittest.TestCase):
    """The SED panel's units note: the flux-unit bands that do not
    plot, named at the panel's bottom, each with its target.

    In the flux units, the bands with no sourced Vega zero point
    (the page plots U, B, V, R, I, J, H, K) do not plot; the line
    below the panel's table area (id sed-units-note) names them, and
    in the All targets (together) and (separate) choices the
    target's name follows each band in parentheses. The top status
    line (id sed-status) keeps the lookup messages and the
    model-spectrum fit status only.
    """

    OBS = (" observatory: { name: 'Mount Graham (LBT)', lat: 32.70131,"
           " lon: -109.88906, elevation_m: 3221.0,"
           " timezone: 'America/Phoenix',"
           " preset: 'Mount Graham (LBT)' },"
           " time_range: { start: '2026-11-20T12:00', days: 1.0 },")

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
            script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
            all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
            obs = json.loads(
                re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                          script, re.S).group(1))
            tz_table = {"UTC": 0, "America/Phoenix": -7}
            for o in obs:
                tz_table.setdefault(o["timezone"], -7)
            stubs = (STUBS
                     .replace("__ALL_IDS__", json.dumps(all_ids))
                     .replace("__TZ_TABLE__", json.dumps(tz_table))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
            cls.interp = dukpy.JSInterpreter()
            cls.interp.evaljs(stubs + ";" + chr(10) + "0")
            cls.interp.evaljs(script + ";" + chr(10) + "0")

    def setUp(self):
        # The page's static sed-chart canvas comes out of the id
        # list as a stubbed div, which lacks getContext; the live
        # draw path (updateSedPanel to drawSedCanvas) needs the
        # shared mock context it uses for every canvas.
        self.interp.evaljs(
            "$('sed-chart').getContext = function () "
            "{ return __ctx; }; 0")

    def _state(self, objects, options):
        """Load a normalized state with the given targets and options."""
        self.interp.evaljs(
            "state = normalizeState({ %s objects: %s, options: %s }); 0"
            % (self.OBS, json.dumps(objects), json.dumps(options)))

    def test_units_note_line_sits_below_table(self):
        """The built page carries the units-note line below the table
        area, at the SED panel's bottom."""
        self.assertIn('id="sed-units-note"', self.page)
        self.assertGreater(
            self.page.index('id="sed-units-note"'),
            self.page.index('id="sed-table-wrap"'))

    def test_units_note_labels_omitted_bands_with_targets(self):
        """sedUnitsNote appends each omitted band's target label from
        the parallel labels array; without labels the bands are bare."""
        self._state([], {"sedUnits": "flux"})
        note = self.interp.evaljs(
            "JSON.stringify(sedUnitsNote([{band:'G'},{band:'V'},"
            " {band:'BP'}], ['Vega','Vega','Sirius']))")
        self.assertEqual(json.loads(note),
                         "No Vega zero point for G (Vega), BP (Sirius).")
        note = self.interp.evaljs(
            "JSON.stringify(sedUnitsNote([{band:'G'},{band:'V'}]))")
        self.assertEqual(json.loads(note), "No Vega zero point for G.")

    def test_single_target_note_goes_to_bottom_line(self):
        """A single target's omitted bands land in the bottom line,
        labeled with the target; the status line carries no note."""
        self._state(
            [{"name": "Vega", "ra": "279.2347", "dec": "38.7837",
              "fluxes": {"G": {"value": 1.9, "err": None},
                         "V": {"value": 0.03, "err": None}}}],
            {"sed": True, "sedUnits": "flux"})
        self.interp.evaljs("updateSedPanel(); 0")
        self.assertEqual(
            self.interp.evaljs("$('sed-units-note').textContent"),
            "No Vega zero point for G (Vega).")
        self.assertNotIn("No Vega zero point",
                         self.interp.evaljs("$('sed-status').textContent"))

    def _two_targets(self, options):
        """Load a two-target state with stored G and V photometry."""
        self._state(
            [{"name": "Vega", "ra": "279.2347", "dec": "38.7837",
              "fluxes": {"G": {"value": 1.9, "err": None},
                         "V": {"value": 0.03, "err": None}}},
             {"name": "Sirius", "ra": "101.2872", "dec": "-16.7161",
              "fluxes": {"G": {"value": 9.83, "err": None},
                         "V": {"value": -1.46, "err": None}}}],
            options)

    def test_together_note_labels_each_target(self):
        """All targets (together): the bottom note lists every
        target's omitted bands, each labeled with its target; the
        status line carries no note."""
        self._two_targets({"sed": True, "sedUnits": "flux",
                           "sedTarget": "together"})
        self.interp.evaljs("updateSedPanel(); 0")
        self.interp.evaljs("Promise.resolve(); 0")
        self.assertEqual(
            self.interp.evaljs("$('sed-units-note').textContent"),
            "No Vega zero point for G (Vega), G (Sirius).")
        self.assertNotIn("No Vega zero point",
                         self.interp.evaljs("$('sed-status').textContent"))

    def test_separate_note_labels_each_target(self):
        """All targets (separate): the bottom note lists every
        target's omitted bands, each labeled with its target."""
        self._two_targets({"sed": True, "sedUnits": "flux",
                           "sedTarget": "separate"})
        self.interp.evaljs("updateSedPanel(); 0")
        self.interp.evaljs("Promise.resolve(); 0")
        self.assertEqual(
            self.interp.evaljs("$('sed-units-note').textContent"),
            "No Vega zero point for G (Vega), G (Sirius).")
        self.assertNotIn("No Vega zero point",
                         self.interp.evaljs("$('sed-status').textContent"))


class SedInfoTableTests(unittest.TestCase):
    """The SED panel's Info checkbox shows or hides its tables.

    The Info checkbox in the panel's controls row (id
    sed-info-chk, on by default) turns the band tables beneath
    the plot on and off in every target selection: a toggle
    updates the tables already rendered, and a panel rebuild
    renders them hidden while the option is off. A stored
    state keeps its choice through normalizeState, and a
    missing sedInfo means on. The tables alone change; the
    plots and the panel's layout do not.
    """

    OBS = (" observatory: { name: 'Mount Graham (LBT)', lat: 32.70131,"
           " lon: -109.88906, elevation_m: 3221.0,"
           " timezone: 'America/Phoenix',"
           " preset: 'Mount Graham (LBT)' },"
           " time_range: { start: '2026-11-20T12:00', days: 1.0 },")

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
            script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
            all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
            obs = json.loads(
                re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                          script, re.S).group(1))
            tz_table = {"UTC": 0, "America/Phoenix": -7}
            for o in obs:
                tz_table.setdefault(o["timezone"], -7)
            stubs = (STUBS
                     .replace("__ALL_IDS__", json.dumps(all_ids))
                     .replace("__TZ_TABLE__", json.dumps(tz_table))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
            cls.interp = dukpy.JSInterpreter()
            cls.interp.evaljs(stubs + ";" + chr(10) + "0")
            cls.interp.evaljs(script + ";" + chr(10) + "0")

    def setUp(self):
        self.interp.evaljs(
            "$('sed-chart').getContext = function () "
            "{ return __ctx; }; 0")

    def _settle(self):
        self.interp.evaljs(
            "(async function () {"
            "  for (var q = 0; q < 40; q++) await Promise.resolve();"
            "})(); 0")

    def _state(self, options):
        """One target with a stored V magnitude and the given options."""
        self.interp.evaljs(
            "state = normalizeState({ %s objects: [{ name: 'Vega',"
            " ra: '279.2347', dec: '38.7837',"
            " fluxes: { V: { value: 0.03, err: null } } }],"
            " options: %s }); 0" % (self.OBS, json.dumps(options)))

    def test_info_checkbox_present_default_on(self):
        """The controls row carries the Info checkbox, on by default."""
        self.assertIn('id="sed-info-chk"', self.page)
        self.assertTrue(self.interp.evaljs("$('sed-info-chk').checked"))
        self.assertTrue(self.interp.evaljs("state.options.sedInfo"))

    def test_toggle_hides_and_restores_rendered_tables(self):
        """Off hides the rendered tables; on shows them again."""
        self._state({"sed": True})
        self.interp.evaljs("updateSedPanel(); 0")
        self._settle()
        self.assertEqual(self.interp.evaljs("sedTables.length"), 1)
        self.assertEqual(self.interp.evaljs(
            "sedTables[0].style.display"), "")
        self.interp.evaljs(
            "$('sed-info-chk').checked = false;"
            " $('sed-info-chk').dispatchEvent({ type: 'change' }); 0")
        self.assertFalse(self.interp.evaljs("state.options.sedInfo"))
        self.assertEqual(self.interp.evaljs(
            "sedTables[0].style.display"), "none")
        self.interp.evaljs(
            "$('sed-info-chk').checked = true;"
            " $('sed-info-chk').dispatchEvent({ type: 'change' }); 0")
        self.assertEqual(self.interp.evaljs(
            "sedTables[0].style.display"), "")

    def test_rebuild_with_info_off_renders_hidden(self):
        """With the option off, a rebuild renders the tables hidden."""
        self._state({"sed": True, "sedInfo": False})
        self.interp.evaljs("updateSedPanel(); 0")
        self._settle()
        self.assertEqual(self.interp.evaljs("sedTables.length"), 1)
        self.assertEqual(self.interp.evaljs(
            "sedTables[0].style.display"), "none")

    def test_normalize_state_keeps_sedinfo(self):
        """normalizeState defaults sedInfo to true and keeps a false."""
        self.assertTrue(self.interp.evaljs(
            "normalizeState({ %s objects: [], options: {} })"
            ".options.sedInfo" % self.OBS))
        self.assertFalse(self.interp.evaljs(
            "normalizeState({ %s objects: [], options: { sedInfo: false"
            " } }).options.sedInfo" % self.OBS))


class StickyHeaderTests(unittest.TestCase):
    """The header bar stays pinned at the top of the page while it
    scrolls, with a Top button that smooth-scrolls back to the
    very top.

    The header carries the title and the theme switch; with
    position: sticky it stays put while the panels scroll past it,
    so the controls are reachable from anywhere on the page. Its
    Top button scrolls the page back to the very top, smoothly.
    In the PDF export the header prints in place instead.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
            script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
            all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
            obs = json.loads(
                re.search(r"var OBSERVATORIES =\s*(\[.*?\]);",
                          script, re.S).group(1))
            tz_table = {"UTC": 0, "America/Phoenix": -7}
            for o in obs:
                tz_table.setdefault(o["timezone"], -7)
            stubs = (STUBS
                     .replace("__ALL_IDS__", json.dumps(all_ids))
                     .replace("__TZ_TABLE__", json.dumps(tz_table))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
            cls.interp = dukpy.JSInterpreter()
            cls.interp.evaljs(stubs + ";" + chr(10) + "0")
            cls.interp.evaljs(script + ";" + chr(10) + "0")

    def test_header_is_sticky(self):
        """The header CSS pins the bar to the top of the viewport,
        and the print rules release it so it prints in place."""
        self.assertIn(
            "header { position: sticky; top: 0; z-index: 20;"
            " background: var(--bg);", self.page)
        self.assertIn("header { position: static; }", self.page)

    def test_top_button_sits_in_the_header(self):
        """The header row carries the Top button, after the theme
        switch."""
        btn = '<button id="top-btn" type="button">Top</button>'
        self.assertIn(btn, self.page)
        self.assertLess(self.page.index("<header>"), self.page.index(btn))
        self.assertLess(self.page.index(btn), self.page.index("</header>"))

    def test_top_button_smooths_back_to_the_top(self):
        """Clicking the Top button calls window.scrollTo with the
        top and the smooth behavior."""
        self.interp.evaljs(
            "var __scrolls = [];"
            " window.scrollTo = function (o) { __scrolls.push(o); }; 0")
        self.interp.evaljs("$('top-btn').click(); 0")
        got = json.loads(self.interp.evaljs("JSON.stringify(__scrolls)"))
        self.assertEqual(got, [{"top": 0, "behavior": "smooth"}])


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class TargetsStatusTests(unittest.TestCase):
    """Target-form feedback shows in the Targets panel's own status line.

    Messages issued by the Targets panel's controls (the Simbad name
    lookup, the Add button's parse error and success clear, and each
    row's name link and Simbad refresh) appear in the panel's own
    status line, not the Workspace panel's #status line, so a panel's
    feedback stays in the panel that owns the control.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.script = script
        vega_body = VEGA_FIXTURE.read_text(encoding="utf-8")
        all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        cls.stubs = (
            STUBS
            .replace("__ALL_IDS__", json.dumps(all_ids))
            .replace("__TZ_TABLE__", json.dumps(
                {"UTC": 0, "America/Phoenix": -7}))
            .replace("__SIMBAD_BODY__", json.dumps(vega_body))
            .replace("__SED_GRID_BODY__", sed_grid_stub_body())
            .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
            .replace("__OPEN_METEO_BODY__", json.dumps(json.dumps({})))
        )
        cls.interp = dukpy.JSInterpreter()
        cls.interp.evaljs(cls.stubs + ";\n0")
        cls.interp.evaljs(cls.script + ";\n0")

    def _set_state(self, objects):
        """Load the given targets into the shared interpreter."""
        self.interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps(objects) + ","
            " time_range: { start: '2026-11-25T00:00', days: 1.0 } });"
            " renderTargets(); syncAllControls(); 0")

    def _clear_status(self):
        self.interp.evaljs('$("status").textContent = ""; 0')

    def test_status_line_lives_in_targets_panel(self):
        """The targets-status element sits in the Targets panel's
        markup, before target-details, and the Workspace panel keeps
        its own status line."""
        self.assertIn('<div class="status" id="targets-status"></div>',
                      self.page)
        self.assertIn('<div class="status" id="status"></div>', self.page)
        p = self.page.index('id="panel-targets"')
        s = self.page.index('id="targets-status"')
        d = self.page.index('id="target-details"')
        self.assertLess(p, s)
        self.assertLess(s, d)

    def test_simbad_lookup_without_name_reports_in_targets_panel(self):
        """An empty-name Simbad click reports in the Targets panel's
        line, leaving the Workspace line untouched."""
        self._set_state([{"name": "t", "ra": "18:36:56.3",
                          "dec": "+38:47:01.5"}])
        self._clear_status()
        self.interp.evaljs(
            '$("new-name").value = ""; $("simbad-btn").click(); 0')
        self.assertEqual(
            self.interp.evaljs('$("targets-status").textContent'),
            "Enter a name to look up in Simbad")
        self.assertEqual(
            self.interp.evaljs('$("status").textContent'), "")

    def test_add_rejects_bad_ra_in_targets_panel(self):
        """A parse error from the Add button lands in the Targets
        panel's line, not the Workspace line, and no row is added."""
        self._set_state([{"name": "t", "ra": "18:36:56.3",
                          "dec": "+38:47:01.5"}])
        self._clear_status()
        self.interp.evaljs(
            '$("new-name").value = "";'
            ' $("new-ra").value = "not a ra";'
            ' $("new-dec").value = "+38:47:01.5";'
            ' $("add-btn").click(); 0')
        self.assertIn(
            "unparseable RA",
            self.interp.evaljs('$("targets-status").textContent'))
        self.assertEqual(
            self.interp.evaljs('$("status").textContent'), "")
        self.assertEqual(self.interp.evaljs("state.objects.length"), 1)

    def test_add_success_clears_targets_panel_status(self):
        """A successful Add clears the Targets panel's line after an
        earlier parse error reported there."""
        self._set_state([{"name": "t", "ra": "18:36:56.3",
                          "dec": "+38:47:01.5"}])
        self._clear_status()
        self.interp.evaljs(
            '$("new-name").value = ""; $("new-ra").value = "bad ra";'
            ' $("new-dec").value = "+00:00:00"; $("add-btn").click(); 0')
        self.assertNotEqual(
            self.interp.evaljs('$("targets-status").textContent'), "")
        self.interp.evaljs(
            '$("new-name").value = "New Target";'
            ' $("new-ra").value = "05:47:00";'
            ' $("new-dec").value = "+00:00:00";'
            ' $("add-btn").click(); 0')
        self.assertEqual(
            self.interp.evaljs('$("targets-status").textContent'), "")
        self.assertEqual(self.interp.evaljs("state.objects.length"), 2)

    def test_row_refresh_reports_in_targets_panel(self):
        """A row's Simbad refresh reports 'Refreshing ...' then
        'Updated ...' in the Targets panel's line, not the Workspace
        line (the reply is the archived Vega sim-id record)."""
        self._set_state([{"name": "Vega", "ra": "18:36:56.3",
                          "dec": "+38:47:01.5"}])
        self._clear_status()
        self.interp.evaljs(r"""
          var __mid = null, __done = false, __err = null;
          (async function () {
            try {
              var row = $('targets').children.filter(function (c) {
                return c.className === 'target-row'; })[0];
              row.children[10].click();
              __mid = $('targets-status').textContent;
              for (var q = 0; q < 60; q++) await Promise.resolve();
              __done = true;
            } catch (e) { __err = String(e && e.message || e); }
          })();
        """)
        for _ in range(10):
            self.interp.evaljs("0")
        self.assertTrue(self.interp.evaljs("__done === true"),
                        "refresh driver did not finish")
        self.assertIsNone(self.interp.evaljs("__err"))
        self.assertEqual(
            self.interp.evaljs("__mid"),
            "Refreshing \u201cVega\u201d from Simbad\u2026")
        self.assertEqual(
            self.interp.evaljs('$("targets-status").textContent'),
            "Updated \u201cVega\u201d from Simbad")
        self.assertEqual(
            self.interp.evaljs('$("status").textContent'), "")

    def test_nameless_row_name_reports_in_targets_panel(self):
        """Clicking an unnamed row's name cell reports in the Targets
        panel's line, not the Workspace line."""
        self._set_state([{"ra": "05:47:00", "dec": "+00:00:00"}])
        self._clear_status()
        self.interp.evaljs(
            "var row = $('targets').children.filter(function (c) {"
            " return c.className === 'target-row'; })[0];"
            " row.children[2].click(); 0")
        self.assertEqual(
            self.interp.evaljs('$("targets-status").textContent'),
            "Give this target a name to link it to CDS Simbad")
        self.assertEqual(
            self.interp.evaljs('$("status").textContent'), "")


class SkyViewConstellationsFileTests(unittest.TestCase):
    """The constellation data file is well formed and self-consistent.

    constellations.json beside the page's package data is the IAU
    sky-culture data the sky view panel draws: 88 modern
    constellations, each with its stick-figure line segments, figure
    stars, and label position, plus a names block with each figure
    star's Bayer or Flamsteed designation (or the catalogue name
    "HIP n" when the star has none) the star tooltip shows. The
    source block names the three sources: Stellarium's modern sky
    culture (skycultures/modern/index.json), the Hipparcos main
    catalogue rows (hip_main.dat), and Stellarium's designation file
    (name.fab), all read 2026-11-30.
    """

    @classmethod
    def setUpClass(cls):
        path = (Path(__file__).resolve().parent.parent
                / "src" / "airmass_gui" / "constellations.json")
        cls.data = json.loads(path.read_text(encoding="utf-8"))

    def test_shape(self):
        """88 constellations with unique names, 710 stars, a source block."""
        self.assertEqual(len(self.data["constellations"]), 88)
        names = [c["name"] for c in self.data["constellations"]]
        self.assertEqual(len(set(names)), len(names))
        self.assertEqual(len(self.data["stars"]), 710)
        self.assertTrue(self.data["source"])

    def test_segments_connect_stars(self):
        """Every figure line joins two catalogue stars.

        Each segment is [ra1, dec1, ra2, dec2] in degrees, and
        rounding each endpoint to 6 decimals must hit the rounded
        coordinates of a star in the file (the stars are keyed by
        Hipparcos id, so the check goes through a coordinate map).
        """
        coord_map = {}
        for hip, (ra, dec, vmag) in self.data["stars"].items():
            coord_map[(round(ra % 360, 6), round(dec, 6))] = hip
        for const in self.data["constellations"]:
            for seg in const["lines"]:
                self.assertEqual(len(seg), 4, const["name"])
                for i in (0, 2):
                    key = (round(seg[i] % 360, 6), round(seg[i + 1], 6))
                    self.assertIn(key, coord_map,
                                  const["name"] + " segment " + repr(seg))

    def test_coordinates_in_range(self):
        """Declinations of the lines, labels, and stars are in [-90, 90]."""
        for const in self.data["constellations"]:
            for seg in const["lines"]:
                self.assertGreaterEqual(seg[1], -90)
                self.assertLessEqual(seg[1], 90)
                self.assertGreaterEqual(seg[3], -90)
                self.assertLessEqual(seg[3], 90)
            self.assertGreaterEqual(const["label"][1], -90)
            self.assertLessEqual(const["label"][1], 90)
        for key, (ra, dec, vmag) in self.data["stars"].items():
            self.assertGreaterEqual(dec, -90, key)
            self.assertLessEqual(dec, 90, key)

    def test_names_cover_every_star(self):
        """The names block names every figure star with a non-empty string.

        names is keyed by Hipparcos id exactly like stars and holds
        each star's proper name where the common-name file has one,
        otherwise its Bayer or Flamsteed designation, and the
        catalogue name "HIP n" for a star with neither; the source
        block cites both files and the date they were read.
        """
        names = self.data.get("names")
        self.assertIsInstance(names, dict)
        self.assertEqual(set(names), set(self.data["stars"]))
        self.assertEqual(len(names), 710)
        for hip, name in names.items():
            self.assertIsInstance(name, str, hip)
            self.assertTrue(name, hip)
        self.assertIn("names", self.data["source"])

    def test_names_spot_checks(self):
        """Spot checks pin the name priority and the fallbacks.

        Proper names win where the common-name file has one (Vega,
        Sirius, Alpheratz, Elnath); a star with no proper name keeps
        its Bayer designation (gamma Cassiopeiae); a star with
        neither falls back to its Hipparcos id.
        """
        names = self.data["names"]
        self.assertEqual(names["91262"], "Vega")
        self.assertEqual(names["32349"], "Sirius")
        self.assertEqual(names["677"], "Alpheratz")
        self.assertEqual(names["25428"], "Elnath")
        self.assertEqual(names["4427"], "\u03b3 Cas")
        self.assertEqual(names["16228"], "HIP 16228")


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class SkyViewMarkupTests(unittest.TestCase):
    """The sky view panel is off by default and its checkbox toggles it.

    The Display panel's Sky view checkbox writes state.options.sky
    (persisted in the browser's storage under the state key) and
    shows or hides the panel. normalizeState keeps sky only as a
    boolean and skyTime only as a finite number (an absent or
    non-numeric skyTime becomes null), so a corrupted stored state
    or an imported file comes back to the default.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__",
                              json.dumps(sorted(set(
                                  re.findall(r'id="([^"]+)"', cls.page)))))
                     .replace("__TZ_TABLE__",
                              json.dumps({"UTC": 0, "America/Phoenix": -7}))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter (real clock; no service replies needed)."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def test_defaults_off(self):
        """A fresh page: sky off, skyTime null, panel hidden."""
        interp = self._interp()
        self.assertFalse(interp.evaljs("state.options.sky === true"))
        self.assertIsNone(interp.evaljs("state.options.skyTime"))
        self.assertEqual(
            interp.evaljs('String($("sky-panel").style.display)'), "none")

    def test_checkbox_toggles_panel_and_state(self):
        """Checking the box shows the panel and persists sky; unchecking reverts."""
        interp = self._interp()
        interp.evaljs('$("sky-chk").checked = true; 0')
        interp.evaljs('$("sky-chk").dispatchEvent({ type: "change" }); 0')
        self.assertTrue(interp.evaljs("state.options.sky === true"))
        self.assertEqual(
            interp.evaljs('String($("sky-panel").style.display)'), "")
        stored = json.loads(
            interp.evaljs('localStorage.getItem("airmass-gui-site-state")'))
        self.assertTrue(stored["options"]["sky"])
        interp.evaljs('$("sky-chk").checked = false; 0')
        interp.evaljs('$("sky-chk").dispatchEvent({ type: "change" }); 0')
        self.assertFalse(interp.evaljs("state.options.sky === true"))
        self.assertEqual(
            interp.evaljs('String($("sky-panel").style.display)'), "none")

    def test_normalize_state_sky(self):
        """normalizeState keeps sky a boolean and skyTime a finite number."""
        interp = self._interp()
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState({ options: {} }).options)"))
        self.assertFalse(opts["sky"])
        self.assertIsNone(opts["skyTime"])
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState("
            "{ options: { skyTime: 'x' } }).options)"))
        self.assertIsNone(opts["skyTime"])
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState("
            "{ options: { sky: true, skyTime: 123 } }).options)"))
        self.assertTrue(opts["sky"])
        self.assertEqual(opts["skyTime"], 123)

    def _slice(self, begin, end):
        """The page between two markers: first begin to the first end after it."""
        a = self.page.index(begin)
        return self.page[a:self.page.index(end, a)]

    def test_display_checks_moved_to_chart_box(self):
        """The chart overlays' checkboxes sit above the chart, not in Display."""
        disp = self._slice('id="panel-display"', 'id="panel-targets"')
        for cid in ("lst-axis-chk", "moon-chk", "civil-chk",
                    "nautical-chk", "dusk-chk", "weather-chk", "bands-chk"):
            self.assertNotIn('id="%s"' % cid, disp)
        box = self._slice('class="chart-box"', '<canvas id="chart">')
        for cid in ("lst-axis-chk", "moon-chk", "civil-chk",
                    "nautical-chk", "dusk-chk", "weather-chk"):
            self.assertIn('id="%s"' % cid, box)

    def test_display_panel_keeps_its_controls(self):
        """Display keeps the Windows, threshold, curve, and panel toggles."""
        disp = self._slice('id="panel-display"', 'id="panel-targets"')
        for cid in ("windows-chk", "threshold", "curve-sel", "wxreport-chk",
                    "calendar-chk", "finding-chk", "sed-chk", "sky-chk",
                    "notes-chk", "chart-chk"):
            self.assertIn('id="%s"' % cid, disp)

    def test_usable_bands_in_observing_windows(self):
        """Usable bands sits in the Observing windows panel's action row."""
        summ = self._slice('id="summary-panel"', 'id="wxreport-panel"')
        self.assertIn('id="bands-chk"', summ)

    def test_sky_panel_markup_order(self):
        """Sky panel: date row, slider row (the scale bar in the slider's cell), the checkboxes on one line when space allows, status, canvas."""
        sky = self._slice('id="sky-panel"', 'id="summary-panel"')
        self.assertIn('<div class="finding-row sky-checks">', sky)
        self.assertEqual(sky.count('<div class="finding-row'), 3)
        pos = [sky.index('id="%s"' % c) for c in
               ("sky-start", "sky-end", "sky-slider", "sky-scale",
                "sky-play-btn", "sky-speed", "sky-live-btn",
                "sky-now-btn", "sky-today-btn",
                "sky-shade-chk",
                "sky-cons-chk", "sky-status", "sky-canvas")]
        pos2 = [sky.index('id="%s"' % c) for c in
               ("sky-shade-chk", "sky-cons-chk", "sky-sync-chk",
                "sky-meridian-chk", "sky-zenith-chk",
                "sky-sun-chk", "sky-moon-chk",
                "sky-day-chk", "sky-status", "sky-canvas")]
        self.assertEqual(pos2, sorted(pos2))
        self.assertEqual(pos, sorted(pos))
        self.assertIn('<input id="sky-shade-chk" type="checkbox" checked',
                      sky)
        self.assertIn('<input id="sky-cons-chk" type="checkbox" checked',
                      sky)

    def test_sky_checkboxes_share_one_row(self):
        """The sky checkboxes are content-sized, so the row fits on one line when there is room (wrapping otherwise)."""
        i = self.page.index(".sky-checks label.field {")
        block = self.page[i:self.page.index("}", i)]
        self.assertIn("flex: 0 0 auto", block)

    def test_sky_speed_dropdown_markup(self):
        """The Speed dropdown offers the speed multiples in order, 1x first (the default)."""
        sky = self._slice('id="sky-panel"', 'id="summary-panel"')
        self.assertIn('<select id="sky-speed"', sky)
        sel = sky[sky.index('<select id="sky-speed"'):]
        sel = sel[:sel.index('</select>')]
        for value, label in (("1", "1x"), ("2", "2x"), ("5", "5x"),
                             ("10", "10x"), ("100", "100x"),
                             ("200", "200x"), ("500", "500x"),
                             ("1000", "1000x"), ("2000", "2000x"),
                             ("5000", "5000x"), ("10000", "10000x"),
                             ("20000", "20000x"), ("50000", "50000x"), ("100000", "100000x")):
            self.assertIn('<option value="%s">%s</option>' % (value, label),
                          sel)
        pos = [sel.index('value="%s"' % v) for v in
               ("1", "2", "5", "10", "100", "200", "500", "1000",
                "2000", "5000", "10000", "20000", "50000",
                "100000")]
        self.assertEqual(pos, sorted(pos))

    def test_normalize_state_sky_shade_and_cons(self):
        """normalizeState defaults skyShade and skyCons to on; false stays."""
        interp = self._interp()
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState({ options: {} }).options)"))
        self.assertTrue(opts["skyShade"])
        self.assertTrue(opts["skyCons"])
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState("
            "{ options: { skyShade: false, skyCons: false } }).options)"))
        self.assertFalse(opts["skyShade"])
        self.assertFalse(opts["skyCons"])
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState("
            "{ options: { skyShade: 'x', skyCons: 0 } }).options)"))
        self.assertTrue(opts["skyShade"])
        self.assertTrue(opts["skyCons"])

    def test_sky_shade_checkbox_toggles_state(self):
        """Toggling the shading box writes skyShade and re-syncs the control."""
        interp = self._interp()
        interp.evaljs('$("sky-shade-chk").checked = false; 0')
        interp.evaljs('$("sky-shade-chk").dispatchEvent({ type: "change" }); 0')
        self.assertFalse(interp.evaljs("state.options.skyShade === true"))
        stored = json.loads(interp.evaljs(
            'localStorage.getItem("airmass-gui-site-state")'))
        self.assertFalse(stored["options"]["skyShade"])
        interp.evaljs('$("sky-shade-chk").checked = true; 0')
        interp.evaljs('$("sky-shade-chk").dispatchEvent({ type: "change" }); 0')
        self.assertTrue(interp.evaljs("state.options.skyShade === true"))
        interp.evaljs('state.options.skyShade = false; syncAllControls(); 0')
        self.assertFalse(interp.evaljs(
            '$("sky-shade-chk").checked === true'))

    def test_sky_meridian_and_zenith_checkboxes(self):
        """The Meridian and Zenith boxes are on by default, in order after the Chart line box."""
        sky = self._slice('id="sky-panel"', 'id="summary-panel"')
        pos = [sky.index('id="%s"' % c) for c in
               ("sky-sync-chk", "sky-meridian-chk", "sky-zenith-chk",
                "sky-status", "sky-canvas")]
        self.assertEqual(pos, sorted(pos))
        self.assertIn(
            '<input id="sky-meridian-chk" type="checkbox" checked', sky)
        self.assertIn(
            '<input id="sky-zenith-chk" type="checkbox" checked', sky)

    def test_scale_bar_title_sun_only(self):
        """The scale bar's tooltip speaks of the sun's rise and set, with no twilight thresholds."""
        sky = self._slice('id="sky-panel"', 'id="summary-panel"')
        i = sky.index('id="sky-scale"')
        j = sky.index('title="', i)
        k = sky.index('"', j + 7)
        title = sky[j:k]
        self.assertIn("rise and set", title)
        self.assertNotIn("twilight", title)
        self.assertNotIn("civil", title)

    def test_normalize_state_sky_meridian_and_zenith(self):
        """normalizeState defaults skyMeridian and skyZenith to on; false stays."""
        interp = self._interp()
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState({ options: {} }).options)"))
        self.assertTrue(opts["skyMeridian"])
        self.assertTrue(opts["skyZenith"])
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState("
            "{ options: { skyMeridian: false, skyZenith: false } }).options)"))
        self.assertFalse(opts["skyMeridian"])
        self.assertFalse(opts["skyZenith"])
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState("
            "{ options: { skyMeridian: 'x', skyZenith: 0 } }).options)"))
        self.assertTrue(opts["skyMeridian"])
        self.assertTrue(opts["skyZenith"])

    def test_sky_meridian_checkbox_toggles_state(self):
        """Toggling the Meridian box writes skyMeridian and re-syncs the control."""
        interp = self._interp()
        interp.evaljs('$("sky-meridian-chk").checked = false; 0')
        interp.evaljs(
            '$("sky-meridian-chk").dispatchEvent({ type: "change" }); 0')
        self.assertFalse(interp.evaljs("state.options.skyMeridian === true"))
        stored = json.loads(interp.evaljs(
            'localStorage.getItem("airmass-gui-site-state")'))
        self.assertFalse(stored["options"]["skyMeridian"])
        interp.evaljs('$("sky-meridian-chk").checked = true; 0')
        interp.evaljs(
            '$("sky-meridian-chk").dispatchEvent({ type: "change" }); 0')
        self.assertTrue(interp.evaljs("state.options.skyMeridian === true"))
        interp.evaljs(
            'state.options.skyMeridian = false; syncAllControls(); 0')
        self.assertFalse(interp.evaljs(
            '$("sky-meridian-chk").checked === true'))

    def test_sky_zenith_checkbox_toggles_state(self):
        """Toggling the Zenith box writes skyZenith and re-syncs the control."""
        interp = self._interp()
        interp.evaljs('$("sky-zenith-chk").checked = false; 0')
        interp.evaljs(
            '$("sky-zenith-chk").dispatchEvent({ type: "change" }); 0')
        self.assertFalse(interp.evaljs("state.options.skyZenith === true"))
        stored = json.loads(interp.evaljs(
            'localStorage.getItem("airmass-gui-site-state")'))
        self.assertFalse(stored["options"]["skyZenith"])
        interp.evaljs('$("sky-zenith-chk").checked = true; 0')
        interp.evaljs(
            '$("sky-zenith-chk").dispatchEvent({ type: "change" }); 0')
        self.assertTrue(interp.evaljs("state.options.skyZenith === true"))
        interp.evaljs('state.options.skyZenith = false; syncAllControls(); 0')
        self.assertFalse(interp.evaljs(
            '$("sky-zenith-chk").checked === true'))

    def test_sky_time_label_constant_width(self):
        """The time readout is monospace and unbroken, so its width never changes with its text."""
        i = self.page.index("#sky-time-label {")
        block = self.page[i:self.page.index("}", i)]
        self.assertIn("white-space: nowrap", block)
        self.assertIn("monospace", block)


    def test_sky_sun_moon_and_day_checkboxes(self):
        """The Sun, Moon, and Day background boxes are on by default, in order after the Zenith box."""
        sky = self._slice('id="sky-panel"', 'id="summary-panel"')
        pos = [sky.index('id="%s"' % c) for c in
               ("sky-zenith-chk", "sky-sun-chk", "sky-moon-chk",
                "sky-day-chk", "sky-status")]
        self.assertEqual(pos, sorted(pos))
        for cid in ("sky-sun-chk", "sky-moon-chk", "sky-day-chk"):
            self.assertIn('<input id="%s" type="checkbox" checked' % cid,
                          sky)

    def test_normalize_state_sky_sun_moon_and_day(self):
        """normalizeState defaults skySun, skyMoon, and skyDay to on; false stays."""
        interp = self._interp()
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState({ options: {} }).options)"))
        self.assertTrue(opts["skySun"])
        self.assertTrue(opts["skyMoon"])
        self.assertTrue(opts["skyDay"])
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState("
            "{ options: { skySun: false, skyMoon: false,"
            " skyDay: false } }).options)"))
        self.assertFalse(opts["skySun"])
        self.assertFalse(opts["skyMoon"])
        self.assertFalse(opts["skyDay"])
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState("
            "{ options: { skySun: 'x', skyMoon: 0, skyDay: 1 } })"
            ".options)"))
        self.assertTrue(opts["skySun"])
        self.assertTrue(opts["skyMoon"])
        self.assertTrue(opts["skyDay"])

    def test_sky_sun_checkbox_toggles_state(self):
        """Toggling the Sun box writes skySun and re-syncs the control."""
        interp = self._interp()
        interp.evaljs('$("sky-sun-chk").checked = false; 0')
        interp.evaljs(
            '$("sky-sun-chk").dispatchEvent({ type: "change" }); 0')
        self.assertFalse(interp.evaljs("state.options.skySun === true"))
        stored = json.loads(interp.evaljs(
            'localStorage.getItem("airmass-gui-site-state")'))
        self.assertFalse(stored["options"]["skySun"])
        interp.evaljs('$("sky-sun-chk").checked = true; 0')
        interp.evaljs(
            '$("sky-sun-chk").dispatchEvent({ type: "change" }); 0')
        self.assertTrue(interp.evaljs("state.options.skySun === true"))
        interp.evaljs('state.options.skySun = false; syncAllControls(); 0')
        self.assertFalse(interp.evaljs(
            '$("sky-sun-chk").checked === true'))

    def test_sky_moon_checkbox_toggles_state(self):
        """Toggling the Moon box writes skyMoon and re-syncs the control."""
        interp = self._interp()
        interp.evaljs('$("sky-moon-chk").checked = false; 0')
        interp.evaljs(
            '$("sky-moon-chk").dispatchEvent({ type: "change" }); 0')
        self.assertFalse(interp.evaljs("state.options.skyMoon === true"))
        stored = json.loads(interp.evaljs(
            'localStorage.getItem("airmass-gui-site-state")'))
        self.assertFalse(stored["options"]["skyMoon"])
        interp.evaljs('$("sky-moon-chk").checked = true; 0')
        interp.evaljs(
            '$("sky-moon-chk").dispatchEvent({ type: "change" }); 0')
        self.assertTrue(interp.evaljs("state.options.skyMoon === true"))
        interp.evaljs('state.options.skyMoon = false; syncAllControls(); 0')
        self.assertFalse(interp.evaljs(
            '$("sky-moon-chk").checked === true'))

    def test_sky_day_checkbox_toggles_state(self):
        """Toggling the Day background box writes skyDay and re-syncs the control."""
        interp = self._interp()
        interp.evaljs('$("sky-day-chk").checked = false; 0')
        interp.evaljs(
            '$("sky-day-chk").dispatchEvent({ type: "change" }); 0')
        self.assertFalse(interp.evaljs("state.options.skyDay === true"))
        stored = json.loads(interp.evaljs(
            'localStorage.getItem("airmass-gui-site-state")'))
        self.assertFalse(stored["options"]["skyDay"])
        interp.evaljs('$("sky-day-chk").checked = true; 0')
        interp.evaljs(
            '$("sky-day-chk").dispatchEvent({ type: "change" }); 0')
        self.assertTrue(interp.evaljs("state.options.skyDay === true"))
        interp.evaljs('state.options.skyDay = false; syncAllControls(); 0')
        self.assertFalse(interp.evaljs(
            '$("sky-day-chk").checked === true'))

    def test_sky_point_ra_hours(self):
        """skyPointRaHours agrees with horizonCoords, and with skyPoint minus its precession."""
        interp = self._interp()
        out = json.loads(interp.evaljs(
            "(function () {"
            "  var jd = 2460000.5, lat = 39.2, lon = -111.5;"
            "  var c = { x: 400, y: 250 }, r = 226;"
            "  var hz = horizonCoords(5.5, 20, jd, lat, lon);"
            "  var p = skyPointRaHours(5.5, 20, jd, lat, lon, c, r);"
            "  var co = precessIcrsToTete(100.5, 42.25, jd);"
            "  var a = skyPoint(100.5, 42.25, jd, lat, lon, c, r);"
            "  var b = skyPointRaHours(co.raDeg / 15, co.dec, jd, lat, lon,"
            "                          c, r);"
            "  var z = skyPointRaHours(lstDeg(jd, lon) / 15, lat, jd,"
            "                          lat, lon, c, r);"
            "  return JSON.stringify({ hz: hz, p: p, a: a, b: b, z: z });"
            "})()"))
        self.assertEqual(out["p"]["alt"], out["hz"]["alt"])
        self.assertEqual(out["p"]["az"], out["hz"]["az"])
        self.assertEqual(out["a"], out["b"])
        self.assertAlmostEqual(out["z"]["alt"], 90.0, places=5)
        self.assertAlmostEqual(out["z"]["x"], 400.0, places=6)
        self.assertAlmostEqual(out["z"]["y"], 250.0, places=6)

    def test_day_sky_alpha(self):
        """daySkyAlpha: 1 at and above the horizon, 0 at -6 deg or below, linear in between."""
        interp = self._interp()
        self.assertEqual(interp.evaljs("daySkyAlpha(5)"), 1)
        self.assertEqual(interp.evaljs("daySkyAlpha(0)"), 1)
        self.assertEqual(interp.evaljs("daySkyAlpha(-6)"), 0)
        self.assertEqual(interp.evaljs("daySkyAlpha(-9)"), 0)
        self.assertAlmostEqual(interp.evaljs("daySkyAlpha(-3)"), 0.5)
        self.assertAlmostEqual(interp.evaljs("daySkyAlpha(-1.5)"), 0.75)
        self.assertAlmostEqual(interp.evaljs("daySkyAlpha(-4.5)"), 0.25)

    def test_sky_day_tint_is_semitransparent(self):
        """The day tint stays semi-transparent; the red theme runs it two steps darker."""
        interp = self._interp()
        base = interp.evaljs("daySkyOpacity('dark')")
        red = interp.evaljs("daySkyOpacity('red')")
        self.assertGreater(base, 0)
        self.assertLess(red, 1)
        self.assertAlmostEqual(
            red - base, 2 * interp.evaljs("SKY_DAY_OPACITY_STEP"))
        self.assertIn(
            "daySkyOpacity(savedTheme)",
            interp.evaljs("drawSky.toString()"))

    def test_sun_symbol_and_moon_glyph_take_a_context(self):
        """drawSunSymbol and drawMoonGlyph draw on the context passed in, in the theme colors."""
        interp = self._interp()
        out = json.loads(interp.evaljs(
            "(function () {"
            "  var rec = [];"
            "  var fake = {"
            "    fillStyle: '', lineWidth: 0, strokeStyle: '',"
            "    beginPath: function () {}, arc: function () {},"
            "    moveTo: function () {}, lineTo: function () {},"
            "    ellipse: function () {}, closePath: function () {},"
            "    fill: function () { rec.push(this.fillStyle); },"
            "    stroke: function () {}"
            "  };"
            "  drawSunSymbol(fake, 100, 80);"
            "  drawMoonGlyph(fake, 100, 80, 6, 90);"
            "  return JSON.stringify({ fills: rec,"
            "    theme: { storm: THEME.storm, dim: THEME.fg_dim } });"
            "})()"))
        self.assertEqual(out["fills"][0], out["theme"]["storm"])
        self.assertEqual(out["fills"][1], out["theme"]["dim"])

    def test_red_theme_day_shade_differs_from_sky_blue(self):
        """The red theme's day-shade color (the day background's red-mode tint) is not the light blue."""
        interp = self._interp()
        interp.evaljs('applyTheme("red"); 0')
        self.assertTrue(interp.evaljs(
            'THEME.shade.day !== SKY_DAY_BLUE'))

    def test_light_theme_day_tint_is_yellow(self):
        """The light theme's day tint (SKY_DAY_LIGHT) is a pale yellow, not the light blue, and drawSky uses it there."""
        interp = self._interp()
        rgb = json.loads(interp.evaljs(
            "JSON.stringify((function (hex) {"
            "  var n = parseInt(hex.slice(1), 16);"
            "  return [n >> 16 & 255, n >> 8 & 255, n & 255];"
            "})(SKY_DAY_LIGHT))"))
        self.assertNotEqual(
            interp.evaljs("SKY_DAY_LIGHT"), interp.evaljs("SKY_DAY_BLUE"))
        self.assertGreater(rgb[0], rgb[2])
        self.assertGreater(rgb[1], rgb[2])
        self.assertIn(
            "SKY_DAY_LIGHT", interp.evaljs("drawSky.toString()"))

    def test_day_tint_opacity_by_theme(self):
        """The single-color night themes run the day tint two steps darker than the rest."""
        interp = self._interp()
        base = interp.evaljs("SKY_DAY_OPACITY")
        step = interp.evaljs("SKY_DAY_OPACITY_STEP")
        for theme in ("dark", "light", "viridis", "viridis_2",
                      "inferno", "inferno_2", "grayscale", "sepia",
                      "solarized", "nord", "contrast", "plasma",
                      "cotton_candy", "cotton_candy_dark", "rbg",
                      "red_white_blue"):
            self.assertAlmostEqual(
                interp.evaljs("daySkyOpacity(\"%s\")" % theme), base)
        for theme in ("red", "green", "blue", "purple", "pink",
                      "yellow", "orange", "grayscale_full"):
            self.assertAlmostEqual(
                interp.evaljs("daySkyOpacity(\"%s\")" % theme),
                base + 2 * step)

    def test_day_tint_color_by_theme(self):
        """Every theme but dark and light tints the day sky with its day-shade color."""
        interp = self._interp()
        src = interp.evaljs("drawSky.toString()")
        self.assertIn("THEME.shade.day", src)
        self.assertNotIn('savedTheme === "red"', src)
        for theme in ("viridis", "viridis_2", "inferno", "inferno_2",
                      "grayscale", "grayscale_full", "sepia", "solarized",
                      "nord", "contrast", "plasma", "cotton_candy",
                      "cotton_candy_dark", "rbg", "red_white_blue"):
            interp.evaljs('applyTheme("%s"); 0' % theme)
            self.assertRegex(interp.evaljs("THEME.shade.day"),
                             r"^#[0-9a-f]{6}$")
            self.assertNotEqual(interp.evaljs("THEME.shade.day"),
                                interp.evaljs("SKY_DAY_BLUE"))
            self.assertNotEqual(interp.evaljs("THEME.shade.day"),
                                interp.evaljs("SKY_DAY_LIGHT"))

    def test_sky_draws_with_sun_up(self):
        """drawSky with the new options on at local noon: the sun is up and the draw settles clean."""
        interp = self._interp()
        interp.evaljs("state.time_range.start = '2026-11-25T00:00';"
                      " state.time_range.days = 1.0;"
                      " state.options.sky = true; 0")
        interp.evaljs(
            "setSkyTime(startUtcMs() + 12 * 3600000); 0")
        interp.evaljs("drawSky(); 0")
        interp.evaljs(
            "(async function () {"
            "  for (var q = 0; q < 40; q++) await Promise.resolve();"
            "  try {"
            "    if (!SKY_CONSTELLATIONS)"
            "      throw new Error('SKY_CONSTELLATIONS not set');"
            "    __svDone = true;"
            "  } catch (err) {"
            "    __svErr = String((err && err.message) || err);"
            "    __svDone = true;"
            "  }"
            "})(); 0")
        for _ in range(10):
            interp.evaljs("0")
        self.assertTrue(interp.evaljs("__svDone === true"),
                        "the async settle did not finish")
        self.assertIsNone(interp.evaljs(
            "(typeof __svErr === 'undefined') ? null : __svErr"))
        interp.evaljs("drawSky(); 0")
        self.assertIsNotNone(interp.evaljs("SKY_VIEW"))
        self.assertGreaterEqual(interp.evaljs(
            "skyPointRaHours(sunRaDec(jdFromUtcMs("
            "state.options.skyTime)).raH, sunRaDec(jdFromUtcMs("
            "state.options.skyTime)).dec, jdFromUtcMs("
            "state.options.skyTime), state.observatory.lat,"
            " state.observatory.lon, SKY_VIEW.c, SKY_VIEW.r).alt"), 0)


class SkyScaleSliderAlignmentTests(unittest.TestCase):
    """The sky view's scale bar sits on the slider's own track.

    The scale bar under the sky view's slider must correspond to
    the slider: a tick at a sun crossing sits exactly
    where the slider's thumb is when the slider shows that time.
    The bar therefore lives in the slider's own flex cell, directly
    under the slider (not in its own full-width row, which is
    wider than the slider because the Play and Now buttons and the
    time readout share the row), and the slider's track is pinned
    to known geometry (appearance none, a 14 px thumb whose center
    runs from 7 px in to 7 px short of the other end) with the bar
    inset by the same 7 px at each side, so the bar's width is the
    track's width and a tick at the crossing's fraction of the bar
    is at the thumb's center for that value.
    """

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")

    def _wrap_span(self):
        """The page span of the slider's flex cell, open to close."""
        start = self.page.index('<div class="sky-slider-wrap">')
        i, depth = start, 0
        while True:
            open_at = self.page.find("<div", i)
            close_at = self.page.find("</div>", i)
            self.assertNotEqual(close_at, -1, "unbalanced divs")
            if open_at != -1 and open_at < close_at:
                depth += 1
                i = open_at + 4
            else:
                depth -= 1
                i = close_at + 6
                if depth == 0:
                    return start, i

    def test_scale_bar_lives_in_the_slider_cell(self):
        """The scale bar is inside the slider's own flex cell, under the slider; no second full-width bar."""
        start, end = self._wrap_span()
        span = self.page[start:end]
        self.assertIn('id="sky-slider"', span)
        self.assertIn('id="sky-scale"', span)
        self.assertLess(span.index('id="sky-slider"'),
                        span.index('id="sky-scale"'))
        self.assertEqual(self.page.count('id="sky-scale"'), 1)

    def test_track_and_bar_geometry(self):
        """The thumb geometry is pinned, and the bar is inset by half of it.

        With appearance none and a 14 px thumb, the thumb's center
        runs from 7 px to width - 7 px; the bar's 7 px margins at
        each side make its width the track's width, so a tick at
        the crossing's fraction of the bar is at the thumb's
        center for that value.
        """
        css = self.page
        i = css.index("#sky-slider {")
        block = css[i:css.index("}", i)]
        self.assertIn("appearance: none", block)
        self.assertIn("width: 100%", block)
        for pseudo in ("::-webkit-slider-thumb", "::-moz-range-thumb"):
            i = css.index("#sky-slider" + pseudo + " {")
            block = css[i:css.index("}", i)]
            m = re.search(r"width:\s*(\d+)px", block)
            self.assertIsNotNone(m, "no thumb width for " + pseudo)
            self.assertEqual(int(m.group(1)), 14)
        i = css.index(".sky-scale {")
        block = css[i:css.index("}", i)]
        for side in ("left", "right"):
            m = re.search(r"margin-" + side + r":\s*(\d+)px", block)
            self.assertIsNotNone(m, "no margin-" + side + " on the bar")
            self.assertEqual(int(m.group(1)), 14 // 2)
        self.assertNotIn("border", block)


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class SkyViewScaleTests(unittest.TestCase):
    """The sky view's time scale bar, airmass shading, and panel height.

    renderSkyScale tiers the bar under the slider by the range's
    length in days: within a day, one tick per 0 degree crossing
    (gridSunEventsFull filtered to the 0 degree threshold) with its
    label, the local time plus an up- or down-arrow for rising or
    setting, a label within 52 px of the previous kept one dropped,
    its tick kept; under two weeks, the arrows alone, one per
    crossing, no ticks; beyond two weeks, non-overlapping dates at
    the local day boundaries, a boundary within 1.5 % of either end
    skipped and a date within 52 px of the previous kept one
    dropped. With skyShade,
    drawSky fills the annulus between the horizon circle and the
    max-airmass circle (radius r*cos(altFromAirmass(threshold)))
    light gray; with skyCons off, no constellation stick-figure lines
    are drawn. The canvas height is the panel's height minus its header
    (the canvas's offsetTop plus the panel's bottom padding, both read
    from the layout); with no manual panel height it defaults to
    788 px (1.75x the original 450 px) and a manual height is clamped
    at the 200 px floor. The top-left corner of the canvas
    carries a small inset of Earth's orbit around the Sun
    (drawEarthOrbitInset): a backing disc, the orbit circle,
    the Sun at the center, and the Earth a dot at its
    heliocentric ecliptic longitude (earthLon, the Sun's true
    ecliptic longitude plus 180 deg) for the view time, the
    four solstices and equinoxes ticked on the orbit and
    labeled with the month.
    """
    NOW = int(datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
             .timestamp() * 1000)

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__",
                              json.dumps(sorted(set(
                                  re.findall(r'id="([^"]+)"', cls.page)))))
                     .replace("__TZ_TABLE__",
                              json.dumps({"UTC": 0, "America/Phoenix": -7}))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter with the clock pinned to 2026-12-15 12:00 UTC."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs("Date.now = function () { return %d; }; 0" % self.NOW)
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _sky_drawn(self, interp, days=1.0):
        """Turn the sky view on for days days from 2026-11-25 local.

        Sets the range (2026-11-25 00:00 local, running days days),
        turns the option on, draws once (which triggers the
        constellation fetch), waits for the async settle, and draws
        again so the canvas and the scale bar reflect the loaded
        state.

        @param {dukpy.JSInterpreter} interp - The page interpreter.
        @param {float} days - The range's length in days.
        @returns {(number, number)} The range (start, end) in UTC ms.
        """
        interp.evaljs(("state.time_range.start = '2026-11-25T00:00';"
                       " state.time_range.days = %s;"
                       " state.options.sky = true; 0") % days)
        s = interp.evaljs("startUtcMs()")
        e = interp.evaljs("endUtcMs()")
        interp.evaljs("drawSky(); 0")
        interp.evaljs(
            "(async function () {"
            "  for (var q = 0; q < 40; q++) await Promise.resolve();"
            "  try {"
            "    if (!SKY_CONSTELLATIONS)"
            "      throw new Error('SKY_CONSTELLATIONS not set');"
            "    __svDone = true;"
            "  } catch (err) {"
            "    __svErr = String((err && err.message) || err);"
            "    __svDone = true;"
            "  }"
            "})(); 0")
        for _ in range(10):
            interp.evaljs("0")
        self.assertTrue(interp.evaljs("__svDone === true"),
                        "the async settle did not finish")
        self.assertIsNone(interp.evaljs(
            "(typeof __svErr === 'undefined') ? null : __svErr"))
        interp.evaljs("drawSky(); 0")
        return s, e

    def _scale_kids(self, interp):
        """The scale bar's children as (className, left, text) tuples."""
        return json.loads(interp.evaljs(
            "JSON.stringify($('sky-scale').children.map(function (c) {"
            "  return [c.className, c.style.left, c.textContent]; }))"))

    def test_scale_ticks_match_grid_sun_events(self):
        """One tick per sun (0 degree) crossing, placed at its fraction of the range."""
        interp = self._interp()
        s, e = self._sky_drawn(interp)
        evs = json.loads(interp.evaljs(
            "JSON.stringify(gridSunEventsFull(startUtcMs(), endUtcMs(),"
            " state.observatory.lat, state.observatory.lon))"))
        suns = [ev for ev in evs if ev["alt"] == 0]
        self.assertGreater(len(evs), len(suns))
        self.assertEqual(len(suns), 2)
        kids = self._scale_kids(interp)
        lefts = [k[1] for k in kids if k[0] == "ss-tick"]
        self.assertEqual(len(lefts), len(suns))
        for left, ev in zip(lefts, suns):
            self.assertAlmostEqual(float(left.rstrip("%")),
                                   (ev["ms"] - s) / (e - s) * 100,
                                   delta=1e-4)

    def test_sun_crossing_ticks_and_labels(self):
        """Sun ticks land where astropy puts the horizon crossings (30 s); kept labels carry the right arrow at their tick's left."""
        interp = self._interp()
        s, e = self._sky_drawn(interp)
        start = Time(s / 1000.0, format="unix")
        end = Time(e / 1000.0, format="unix")
        intervals = astro.sun_shading_intervals(LBT, start, end)
        kinds = [k for (_a, _b, k) in intervals]
        bounds = [float(start.to_value("mjd"))] + [
            float(b) for (_a, b, _k) in intervals]
        ref = []
        for i in range(len(kinds) - 1):
            if (kinds[i] == "day") != (kinds[i + 1] == "day"):
                ref.append((bounds[i + 1] - 40587.0) * 86400000.0)
        evs = json.loads(interp.evaljs(
            "JSON.stringify(gridSunEventsFull(startUtcMs(), endUtcMs(),"
            " state.observatory.lat, state.observatory.lon))"))
        suns = [ev for ev in evs if ev["alt"] == 0]
        self.assertEqual(len(suns), len(ref))
        for g, r in zip(suns, ref):
            self.assertAlmostEqual(g["ms"], r, delta=30000.0)  # 30 s
        kids = self._scale_kids(interp)
        ticks = [k for k in kids if k[0] == "ss-tick"]
        labs = [k for k in kids if k[0] == "ss-lab"]
        self.assertGreaterEqual(len(labs), 1)
        for (_cls, left, text) in labs:
            m = re.match(r"^(\d{2}:\d{2})(\u2191|\u2193)$", text)
            self.assertIsNotNone(m,
                                 "label not HH:MM with an arrow: " + text)
            same = [t for t in ticks if t[1] == left]
            self.assertEqual(len(same), 1, text)
            dirn = 1 if m.group(2) == "\u2191" else -1
            ms = s + float(left.rstrip("%")) / 100.0 * (e - s)
            self.assertTrue(any(ev["dir"] == dirn and
                                abs(ev["ms"] - ms) <= 30000
                                for ev in suns), text)

    def test_close_labels_drop_but_ticks_keep(self):
        """Two crossings 1 s apart: two ticks, one label (the 52 px rule)."""
        interp = self._interp()
        s, e = self._sky_drawn(interp)
        interp.evaljs(
            "__origGSEF = gridSunEventsFull;"
            " gridSunEventsFull = function (a, b, c, d) {"
            "   return [{ ms: %d + 1000000, alt: 0, dir: -1 },"
            "           { ms: %d + 1001000, alt: 0, dir: -1 }];"
            " }; 0" % (s, s))
        try:
            interp.evaljs("drawSky(); 0")
            kids = self._scale_kids(interp)
            self.assertEqual(len([k for k in kids if k[0] == "ss-tick"]),
                             2)
            self.assertEqual(len([k for k in kids if k[0] == "ss-lab"]),
                             1)
        finally:
            interp.evaljs("gridSunEventsFull = __origGSEF; 0")

    def test_arrows_alone_between_one_and_two_weeks(self):
        """A five-day range marks the crossings with arrows alone: no ticks, no times."""
        interp = self._interp()
        s, e = self._sky_drawn(interp, days=5.0)
        evs = json.loads(interp.evaljs(
            "JSON.stringify(gridSunEventsFull(startUtcMs(), endUtcMs(),"
            " state.observatory.lat, state.observatory.lon))"))
        suns = [ev for ev in evs if ev["alt"] == 0]
        self.assertGreaterEqual(len(suns), 9)
        kids = self._scale_kids(interp)
        self.assertEqual(len(kids), len(suns))
        for cls, _left, text in kids:
            self.assertEqual(cls, "ss-lab")
            self.assertIn(text, ("\u2191", "\u2193"))

    def test_dates_beyond_two_weeks(self):
        """A 30-day range: non-overlapping date labels at the day boundaries, no sun marks."""
        interp = self._interp()
        self._sky_drawn(interp, days=30.0)
        w = interp.evaljs("($('sky-scale').offsetWidth || 600)")
        kids = self._scale_kids(interp)
        self.assertGreaterEqual(len(kids), 4)
        self.assertEqual(kids[0][2], "Nov 26")
        lefts = []
        for cls, left, text in kids:
            self.assertEqual(cls, "ss-lab")
            self.assertRegex(text, r"^[A-Z][a-z]{2} \d{2}$")
            lefts.append(float(left.rstrip("%")))
        lefts.sort()
        for a, b in zip(lefts, lefts[1:]):
            self.assertGreaterEqual(b - a, 52.0 / w * 100.0 - 1e-9)

    def test_earth_lon_solstices(self):
        """earthLon is the Sun's ecliptic longitude plus 180 deg (about 270 deg at the June solstice, about 90 deg at the December one)."""
        interp = self._interp()
        june = interp.evaljs("jdFromUtcMs(Date.UTC(2026, 5, 21, 12))")
        dec = interp.evaljs("jdFromUtcMs(Date.UTC(2026, 11, 21, 12))")
        self.assertAlmostEqual(interp.evaljs("earthLon(%s)" % june),
                               270.0, delta=1.5)
        self.assertAlmostEqual(interp.evaljs("earthLon(%s)" % dec),
                               90.0, delta=1.5)

    def test_earth_orbit_inset_at_earth_position(self):
        """The top-left inset: a backing disc, an orbit circle, and the Earth dot at earthLon's ecliptic longitude."""
        interp = self._interp()
        self._sky_drawn(interp)
        interp.evaljs(
            "__arcs = [];"
            " var __origArc = __ctx.arc;"
            " __ctx.arc = function (x, y, r, a0, a1, ccw) {"
            "   __arcs.push({ x: x, y: y, r: r });"
            " }; 0")
        try:
            interp.evaljs("drawSky(); 0")
            arcs = json.loads(interp.evaljs("JSON.stringify(__arcs)"))
            r = float(interp.evaljs("SKY_VIEW.r"))
            rin = max(34.0, min(0.2 * r, 120.0))
            cx = cy = rin + 12.0
            ro = 0.72 * rin
            radii = {}
            for a in arcs:
                radii.setdefault((round(a["x"], 6), round(a["y"], 6)),
                                 []).append(a["r"])
            top = sorted(radii.get((cx, cy), []), reverse=True)
            self.assertEqual(top[:2], [rin, ro])
            jd = float(interp.evaljs("SKY_VIEW.jd"))
            lon = math.radians(
                float(interp.evaljs("earthLon(%s)" % jd)))
            ex = cx + ro * math.cos(lon)
            ey = cy - ro * math.sin(lon)
            self.assertIn(5.0, radii.get((round(ex, 6),
                                          round(ey, 6)), []))
        finally:
            interp.evaljs("__ctx.arc = __origArc; 0")

    def test_earth_orbit_inset_season_marks(self):
        """The inset ticks the four seasons on the orbit, each labeled with its month just inside."""
        interp = self._interp()
        self._sky_drawn(interp)
        interp.evaljs(
            "__texts = [];"
            " var __origFT = __ctx.fillText;"
            " __ctx.fillText = function (t, x, y) {"
            "   __texts.push([t, x, y]);"
            " }; 0")
        try:
            interp.evaljs("drawSky(); 0")
            texts = json.loads(interp.evaljs("JSON.stringify(__texts)"))
        finally:
            interp.evaljs("__ctx.fillText = __origFT; 0")
        r = float(interp.evaljs("SKY_VIEW.r"))
        rin = max(34.0, min(0.2 * r, 120.0))
        c = rin + 12.0
        ro = 0.72 * rin
        lrv = ro - 10.0
        lrh = ro - 13.0
        expected = {"Sep": (c + lrh, c), "Dec": (c, c - lrv),
                    "Mar": (c - lrh, c), "Jun": (c, c + lrv)}
        for label, (ex, ey) in expected.items():
            hits = [t for t in texts if t[0] == label]
            self.assertEqual(len(hits), 1,
                             "season label %r drawn %d times"
                             % (label, len(hits)))
            self.assertAlmostEqual(hits[0][1], ex, delta=1e-6)
            self.assertAlmostEqual(hits[0][2], ey, delta=1e-6)

    def test_airmass_shade_annulus(self):
        """skyShade fills the annulus to the threshold-altitude circle."""
        interp = self._interp()
        self._sky_drawn(interp)
        interp.evaljs(
            "__arcs = [];"
            " var __origArc = __ctx.arc;"
            " __ctx.arc = function (x, y, r, a0, a1, ccw) {"
            "   __arcs.push({ r: r, ccw: !!ccw });"
            " }; 0")
        try:
            interp.evaljs("drawSky(); 0")
            arcs = json.loads(interp.evaljs("JSON.stringify(__arcs)"))
            r_in = float(interp.evaljs(
                "SKY_VIEW.r * Math.cos(d2r(altFromAirmass("
                "state.options.threshold)))"))
            ccw = [a for a in arcs if a["ccw"]]
            self.assertEqual(len(ccw), 1)
            self.assertAlmostEqual(ccw[0]["r"], r_in, delta=1e-6)
        finally:
            interp.evaljs("__ctx.arc = __origArc; 0")

    def test_shade_toggle(self):
        """skyShade off: no counterclockwise arc is drawn."""
        interp = self._interp()
        self._sky_drawn(interp)
        interp.evaljs(
            "__arcs = [];"
            " var __origArc = __ctx.arc;"
            " __ctx.arc = function (x, y, r, a0, a1, ccw) {"
            "   __arcs.push({ r: r, ccw: !!ccw });"
            " }; 0")
        try:
            interp.evaljs("state.options.skyShade = false; drawSky(); 0")
            arcs = json.loads(interp.evaljs("JSON.stringify(__arcs)"))
            self.assertFalse(any(a["ccw"] for a in arcs))
        finally:
            interp.evaljs("__ctx.arc = __origArc; 0")

    def test_constellation_toggle(self):
        """skyCons on draws the stick figures; off draws none."""
        interp = self._interp()
        self._sky_drawn(interp)
        interp.evaljs(
            "__lt = 0;"
            " var __origLT = __ctx.lineTo;"
            " __ctx.lineTo = function () { __lt++; }; 0")
        try:
            interp.evaljs("state.options.skyMeridian = false;"
                          " state.options.skyZenith = false;"
                          " state.options.skySun = false;"
                          " state.options.skyMoon = false;"
                          " state.options.skyDay = false;"
                          " state.options.skyCons = true; drawSky(); 0")
            on = interp.evaljs("__lt")
            interp.evaljs("__lt = 0;"
                          " state.options.skyCons = false; drawSky(); 0")
            off = interp.evaljs("__lt")
        finally:
            interp.evaljs("__ctx.lineTo = __origLT; 0")
        self.assertGreater(on, 0)
        # off draws none of the stick figures; the 12 lineTo
        # calls left are the Earth-orbit inset's sun-symbol rays
        # (8) and its four season ticks.
        self.assertEqual(off, 12)

    def _segments(self, interp):
        """One drawSky's line segments, each with the dash set at its lineTo."""
        interp.evaljs(
            "__segs = [];"
            " var __dash = [], __start = null;"
            " var __origMD = __ctx.moveTo, __origLT = __ctx.lineTo,"
            "     __origDash = __ctx.setLineDash;"
            " __ctx.moveTo = function (x, y) { __start = [x, y]; };"
            " __ctx.lineTo = function (x, y) {"
            "   if (__start) {"
            "     __segs.push({ x1: __start[0], y1: __start[1], x2: x,"
            "                   y2: y, dash: __dash.slice() });"
            "   }"
            "   __start = [x, y]; };"
            " __ctx.setLineDash = function (a) { __dash = a.slice(); }; 0")
        try:
            interp.evaljs("drawSky(); 0")
            return json.loads(interp.evaljs("JSON.stringify(__segs)"))
        finally:
            interp.evaljs("__ctx.moveTo = __origMD; __ctx.lineTo = __origLT;"
                          " __ctx.setLineDash = __origDash; 0")

    def test_meridian_dashed_line(self):
        """skyMeridian draws a dashed north-south line through the zenith; off draws none."""
        interp = self._interp()
        self._sky_drawn(interp)
        cv = json.loads(interp.evaljs("JSON.stringify(SKY_VIEW)"))
        cx, cy, r = cv["c"]["x"], cv["c"]["y"], cv["r"]

        def meridian(g):
            return (abs(g["x1"] - cx) < 1e-6
                    and abs(g["x2"] - cx) < 1e-6
                    and abs(min(g["y1"], g["y2"]) - (cy - r)) < 1e-6
                    and abs(max(g["y1"], g["y2"]) - (cy + r)) < 1e-6)
        self.assertTrue(any(meridian(g) and len(g["dash"]) >= 2
                            for g in self._segments(interp)),
                        "no dashed meridian line")
        interp.evaljs("state.options.skyMeridian = false; 0")
        self.assertFalse(any(meridian(g) for g in self._segments(interp)),
                         "meridian drawn while the option is off")

    def test_zenith_cross(self):
        """skyZenith draws an X at the zenith, both diagonals; off draws none."""
        interp = self._interp()
        self._sky_drawn(interp)
        cv = json.loads(interp.evaljs("JSON.stringify(SKY_VIEW)"))
        cx, cy = cv["c"]["x"], cv["c"]["y"]

        def diagonal(g):
            if (abs(g["x1"] - cx) > 10 or abs(g["y1"] - cy) > 10
                    or abs(g["x2"] - cx) > 10 or abs(g["y2"] - cy) > 10):
                return False
            dx, dy = g["x2"] - g["x1"], g["y2"] - g["y1"]
            return abs(abs(dx) - abs(dy)) < 1e-6 and abs(dx) > 0
        segs = self._segments(interp)
        self.assertTrue(any(diagonal(g) and g["x2"] > g["x1"]
                            for g in segs),
                        "no rising diagonal of the X")
        self.assertTrue(any(diagonal(g) and g["x2"] < g["x1"]
                            for g in segs),
                        "no falling diagonal of the X")
        interp.evaljs("state.options.skyZenith = false; 0")
        self.assertFalse(any(diagonal(g) for g in self._segments(interp)),
                         "zenith X drawn while the option is off")

    def test_canvas_height_defaults_to_670(self):
        """No manual panel height: the canvas takes 670 px (0.85 x 788)."""
        interp = self._interp()
        self._sky_drawn(interp)
        self.assertEqual(
            interp.evaljs('String($("sky-canvas").style.height)'),
            "670px")

    def test_manual_panel_height_sets_canvas(self):
        """A manual panel height drives the canvas, clamped at 200 px."""
        interp = self._interp()
        self._sky_drawn(interp)
        interp.evaljs('$("sky-panel").style.height = "600px"; drawSky(); 0')
        self.assertEqual(
            interp.evaljs('String($("sky-canvas").style.height)'),
            "600px")
        interp.evaljs('$("sky-panel").style.height = "150px"; drawSky(); 0')
        self.assertEqual(
            interp.evaljs('String($("sky-canvas").style.height)'),
            "200px")

    def test_scale_bar_css_labels_above_ticks(self):
        """Labels sit above the ticks: bar 26 px, ticks 11 px down, labels at the top."""
        css = self.page
        i = css.index(".sky-scale {")
        block = css[i:css.index("}", i)]
        self.assertIn("height: 26px", block)
        i = css.index(".ss-tick {")
        block = css[i:css.index("}", i)]
        self.assertIn("top: 11px", block)
        self.assertIn("bottom: 1px", block)
        i = css.index(".ss-lab {")
        block = css[i:css.index("}", i)]
        self.assertIn("top: 1px", block)

    def test_shade_alpha(self):
        """skyShade fills the annulus with the light gray at alpha 0.18."""
        interp = self._interp()
        self._sky_drawn(interp)
        interp.evaljs(
            "__fills = [];"
            " var __fs = null;"
            " Object.defineProperty(__ctx, 'fillStyle', {"
            "   configurable: true,"
            "   get: function () { return __fs; },"
            "   set: function (v) { __fs = v; }"
            " });"
            " var __origFill = __ctx.fill;"
            " __ctx.fill = function (rule) {"
            "   __fills.push([__fs, rule == null ? '' : String(rule)]);"
            " }; 0")
        try:
            interp.evaljs("state.options.skyShade = true; drawSky(); 0")
            fills = json.loads(interp.evaljs("JSON.stringify(__fills)"))
            evenodd = [f for f in fills if f[1] == "evenodd"]
            self.assertEqual(len(evenodd), 1)
            self.assertEqual(evenodd[0][0], "rgba(140,140,140,0.18)")
        finally:
            interp.evaljs("__ctx.fill = __origFill; 0")


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class SkyViewTimeTests(unittest.TestCase):
    """The sky view's time: clamped, wheel-stepped, slider-synced.

    skyTimeMs is the view instant: state.options.skyTime when set,
    else now when now falls in the range, else the range's midpoint,
    all clamped to the range (skyRange: the sky view's own Start/End
    when set, else the chart's range). setSkyTime clamps and stores.
    The ctrl/⌘ wheel on the canvas steps 15 minutes (up forward, down
    back); a plain wheel leaves the time alone so the page scrolls
    normally. The Now button sets now clamped to the range, and the
    slider and its readout stay in sync with the state.
    """
    NOW = int(datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
             .timestamp() * 1000)

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__",
                              json.dumps(sorted(set(
                                  re.findall(r'id="([^"]+)"', cls.page)))))
                     .replace("__TZ_TABLE__",
                              json.dumps({"UTC": 0, "America/Phoenix": -7}))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter with the clock pinned to 2026-12-15 12:00 UTC.

        The assignment expression ends in 0 so the eval returns a
        number, not the function it assigns (dukpy cannot convert a
        function result).
        """
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs("Date.now = function () { return %d; }; 0" % self.NOW)
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _pin_range(self, interp):
        """Pin the range to 2026-11-25..26 local; return (start, end) in UTC ms."""
        interp.evaljs("state.time_range.start = '2026-11-25T00:00';"
                      " state.time_range.days = 1.0;"
                      " state.options.sky = true; 0")
        return (interp.evaljs("startUtcMs()"), interp.evaljs("endUtcMs()"))

    def test_default_time_is_range_midpoint(self):
        """skyTime null and now outside the range: skyTimeMs is the midpoint."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        self.assertEqual(s, interp.evaljs("Date.UTC(2026, 10, 25, 7)"))
        self.assertEqual(e, s + 86400000)
        self.assertIsNone(interp.evaljs("state.options.skyTime"))
        self.assertEqual(interp.evaljs("skyTimeMs()"), (s + e) // 2)

    def test_set_sky_time_clamps_to_range(self):
        """setSkyTime clamps both ends of the range."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        interp.evaljs("setSkyTime(%d - 300000);" % s)
        self.assertEqual(interp.evaljs("state.options.skyTime"), s)
        interp.evaljs("setSkyTime(%d + 300000);" % e)
        self.assertEqual(interp.evaljs("state.options.skyTime"), e)

    def test_wheel_steps_fifteen_minutes(self):
        """A ctrl/⌘ wheel steps 15 minutes, clamped at the range ends."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        wheel = ('$("sky-canvas").dispatchEvent({ type: "wheel", deltaY: '
                 "%d, ctrlKey: true, preventDefault: function () {} }); 0")
        interp.evaljs("setSkyTime(%d + 3600000);" % s)
        interp.evaljs(wheel % -120)
        self.assertEqual(interp.evaljs("state.options.skyTime"),
                         s + 3600000 + 15 * 60000)
        interp.evaljs(wheel % 120)
        self.assertEqual(interp.evaljs("state.options.skyTime"), s + 3600000)
        interp.evaljs("setSkyTime(%d);" % e)
        interp.evaljs(wheel % -120)
        self.assertEqual(interp.evaljs("state.options.skyTime"), e)

    def test_plain_wheel_leaves_time_alone(self):
        """A plain wheel over the view does not step the time (page scrolls)."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        interp.evaljs("setSkyTime(%d + 3600000);" % s)
        interp.evaljs(
            '$("sky-canvas").dispatchEvent({ type: "wheel", deltaY: -120, '
            'preventDefault: function () {} }); 0')
        self.assertEqual(interp.evaljs("state.options.skyTime"),
                         s + 3600000)

    def test_slider_and_label_sync(self):
        """The slider's range, step, and value track the state; its input sets it."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        interp.evaljs("setSkyTime(%d + 3600000);" % s)
        self.assertEqual(interp.evaljs('String($("sky-slider").min)'), str(s))
        self.assertEqual(interp.evaljs('String($("sky-slider").max)'), str(e))
        self.assertEqual(interp.evaljs('String($("sky-slider").step)'), "60000")
        self.assertEqual(interp.evaljs('String($("sky-slider").value)'),
                         str(s + 3600000))
        self.assertIn("UT",
                      interp.evaljs('String($("sky-time-label").textContent)'))
        interp.evaljs('$("sky-slider").value = "%d";' % (s + 2 * 3600000))
        interp.evaljs('$("sky-slider").dispatchEvent({ type: "input" }); 0')
        self.assertEqual(interp.evaljs("state.options.skyTime"),
                         s + 2 * 3600000)


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class SkyViewRangeTests(unittest.TestCase):
    """The sky view's own date range, its readout, and the play button.

    The sky view has Start and End fields of its own. While
    skyStart/skyDays are unset, skyRange is the chart's range
    (startUtcMs/endUtcMs); the first edit to either field
    materializes an own range from the displayed (start, duration),
    after which the sky range is independent of the chart's. An
    end at or before the start, and unusable stamp text, are not
    committed (the status line says what the field wants).
    normalizeState keeps skyStart only as a parseStamp-valid stamp
    and skyDays only as a finite number above zero, and the pair
    falls back to null (the chart's range) when either is unusable.
    The time readout gives the view instant in the observatory's
    local time, the mean local sidereal time (Meeus GMST plus the
    geodetic longitude), and UT. The Now button sets the range to the day/night
    containing now (local noon to local noon; before local noon the
    window starts at the previous noon, so now is always inside it)
    and the view time to now. The Play button sweeps the range at
    the Speed dropdown's multiple of real time (33 ms ticks, each
    advancing 33 ms times the speed; 1x the default, up to 100000x,
    a day in about 1 s; a speed change takes effect from the next
    tick), wrapping at the range end back to the range start
    (keeping the overshoot) and keeping looping until stopped;
    unchecking the panel or Reset stops it, and the Live button
    resets the Speed to 1x when it starts. The Today button
    restores the range to the
    chart's (the sky's default, clearing the own Start and
    End), keeping the view time clamped to the new range,
    and stops the live follow. The readout shows the view
    time with seconds
    (local, LST, and UT). The Live button keeps the range at
    the current day/night and the view time at now, one tick
    per second, until clicked again (or the panel is unchecked,
    or Reset clicked, or the range is manually edited); the
    live follow and the play sweep stop each other when the
    other starts, and a committed Start or End edit stops the
    live follow.
    """
    NOW = int(datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
             .timestamp() * 1000)

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__",
                              json.dumps(sorted(set(
                                  re.findall(r'id="([^"]+)"', cls.page)))))
                     .replace("__TZ_TABLE__",
                              json.dumps({"UTC": 0, "America/Phoenix": -7}))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter with the clock pinned to 2026-12-15 12:00 UTC."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs("Date.now = function () { return %d; }; 0" % self.NOW)
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _pin_range(self, interp):
        """Pin the chart range to 2026-11-25..26 local; return (start, end) in UTC ms."""
        interp.evaljs("state.time_range.start = '2026-11-25T00:00';"
                      " state.time_range.days = 1.0;"
                      " state.options.sky = true; 0")
        return (interp.evaljs("startUtcMs()"), interp.evaljs("endUtcMs()"))

    def _sky_drawn(self, interp):
        """Turn the sky view on for 2026-11-25..26 local and settle loading."""
        interp.evaljs("state.time_range.start = '2026-11-25T00:00';"
                      " state.time_range.days = 1.0;"
                      " state.options.sky = true; 0")
        s = interp.evaljs("startUtcMs()")
        e = interp.evaljs("endUtcMs()")
        interp.evaljs("drawSky(); 0")
        interp.evaljs(
            "(async function () {"
            "  for (var q = 0; q < 40; q++) await Promise.resolve();"
            "  try {"
            "    if (!SKY_CONSTELLATIONS)"
            "      throw new Error('SKY_CONSTELLATIONS not set');"
            "    __svDone = true;"
            "  } catch (err) {"
            "    __svErr = String((err && err.message) || err);"
            "    __svDone = true;"
            "  }"
            "})(); 0")
        for _ in range(10):
            interp.evaljs("0")
        self.assertTrue(interp.evaljs("__svDone === true"),
                        "the async settle did not finish")
        self.assertIsNone(interp.evaljs(
            "(typeof __svErr === 'undefined') ? null : __svErr"))
        interp.evaljs("drawSky(); 0")
        return s, e

    def test_sky_range_defaults_to_chart_range(self):
        """Without skyStart/skyDays, skyRange is the chart's range."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        r = json.loads(interp.evaljs("JSON.stringify(skyRange())"))
        self.assertEqual(r, [s, e])

    def test_normalize_state_sky_range(self):
        """normalizeState keeps skyStart/skyDays only as a valid pair."""
        interp = self._interp()
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState({ options: {} }).options)"))
        self.assertIsNone(opts["skyStart"])
        self.assertIsNone(opts["skyDays"])
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState("
            "{ options: { skyStart: '2026-11-25 03:00', skyDays: 1.5 } }"
            ").options)"))
        self.assertEqual(opts["skyStart"], "2026-11-25 03:00")
        self.assertEqual(opts["skyDays"], 1.5)
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState("
            "{ options: { skyStart: '2026-11-25 03:00' } }).options)"))
        self.assertIsNone(opts["skyStart"])
        self.assertIsNone(opts["skyDays"])
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState("
            "{ options: { skyStart: '2026-11-25 03:00', skyDays: -1 } }"
            ").options)"))
        self.assertIsNone(opts["skyStart"])
        self.assertIsNone(opts["skyDays"])
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState("
            "{ options: { skyStart: 'junk', skyDays: 2 } }).options)"))
        self.assertIsNone(opts["skyStart"])
        self.assertIsNone(opts["skyDays"])

    def test_sky_start_materializes_own_range(self):
        """First Start edit materializes the own range, keeping the displayed end."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        interp.evaljs('$("sky-start").value = "2026-11-25 06:00"; 0')
        interp.evaljs('$("sky-start").dispatchEvent({ type: "input" }); 0')
        self.assertEqual(interp.evaljs("state.options.skyStart"),
                         "2026-11-25 06:00")
        s2 = s + 6 * 3600000
        r = json.loads(interp.evaljs("JSON.stringify(skyRange())"))
        self.assertEqual(r, [s2, e])
        self.assertEqual(interp.evaljs("state.options.skyDays"), 0.75)
        self.assertEqual(interp.evaljs('String($("sky-end").value)'),
                         "2026-11-26 00:00")
        self.assertEqual(
            interp.evaljs('String($("sky-status").textContent)'), "")

    def test_sky_end_materializes_own_range(self):
        """First End edit materializes the own range, keeping the displayed start."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        half = s + 12 * 3600000
        interp.evaljs('$("sky-end").value = localStamp(%d); 0' % half)
        interp.evaljs('$("sky-end").dispatchEvent({ type: "input" }); 0')
        r = json.loads(interp.evaljs("JSON.stringify(skyRange())"))
        self.assertEqual(r, [s, half])
        self.assertEqual(interp.evaljs("state.options.skyDays"), 0.5)
        self.assertEqual(interp.evaljs('String($("sky-start").value)'),
                         "2026-11-25 00:00")

    def test_sky_end_at_or_before_start_rejected(self):
        """An end at or before the start is not committed; the status says so."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        interp.evaljs('$("sky-end").value = localStamp(%d); 0' % s)
        interp.evaljs('$("sky-end").dispatchEvent({ type: "input" }); 0')
        self.assertIsNone(interp.evaljs("state.options.skyStart"))
        self.assertIn("ignored",
                      interp.evaljs('String($("sky-status").textContent)'))
        r = json.loads(interp.evaljs("JSON.stringify(skyRange())"))
        self.assertEqual(r, [s, e])

    def test_sky_start_bad_text_keeps_range(self):
        """Unusable Start text is not committed; the range is unchanged."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        interp.evaljs('$("sky-start").value = "junk"; 0')
        interp.evaljs('$("sky-start").dispatchEvent({ type: "input" }); 0')
        self.assertIsNone(interp.evaljs("state.options.skyStart"))
        self.assertNotEqual(
            interp.evaljs('String($("sky-status").textContent)'), "")
        r = json.loads(interp.evaljs("JSON.stringify(skyRange())"))
        self.assertEqual(r, [s, e])

    def test_sky_time_uses_own_range(self):
        """With an own range, setSkyTime clamps and the default is its midpoint."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        interp.evaljs('$("sky-start").value = "2026-11-25 06:00"; 0')
        interp.evaljs('$("sky-start").dispatchEvent({ type: "input" }); 0')
        s2 = s + 6 * 3600000
        interp.evaljs("setSkyTime(%d);" % s)
        self.assertEqual(interp.evaljs("state.options.skyTime"), s2)
        interp.evaljs("state.options.skyTime = null; 0")
        r = json.loads(interp.evaljs("JSON.stringify(skyRange())"))
        self.assertEqual(interp.evaljs("skyTimeMs()"), (r[0] + r[1]) // 2)

    def test_sky_now_sets_current_day_night_range(self):
        """Now sets the range to the day/night containing now (local noon to noon)."""
        interp = self._interp()
        self._pin_range(interp)
        # NOW is 2026-12-15 12:00 UTC = 05:00 local, before local
        # noon, so the window is 2026-12-14 12:00 local through
        # 2026-12-15 12:00 local.
        interp.evaljs('$("sky-now-btn").click(); 0')
        self.assertEqual(interp.evaljs("state.options.skyStart"),
                         "2026-12-14 12:00")
        self.assertEqual(interp.evaljs("state.options.skyDays"), 1)
        s = int(datetime(2026, 12, 14, 19, 0, tzinfo=timezone.utc)
                .timestamp() * 1000)
        r = json.loads(interp.evaljs("JSON.stringify(skyRange())"))
        self.assertEqual(r, [s, s + 86400000])
        self.assertEqual(interp.evaljs("state.options.skyTime"), self.NOW)
        self.assertEqual(interp.evaljs('String($("sky-start").value)'),
                         "2026-12-14 12:00")
        self.assertEqual(interp.evaljs('String($("sky-end").value)'),
                         "2026-12-15 12:00")

    def test_sky_now_after_local_noon_uses_later_window(self):
        """After local noon, Now uses the noon-to-noon window starting then."""
        interp = self._interp()
        self._pin_range(interp)
        after = int(datetime(2026, 12, 15, 20, 0, tzinfo=timezone.utc)
                    .timestamp() * 1000)  # 13:00 local
        interp.evaljs("Date.now = function () { return %d; }; 0" % after)
        interp.evaljs('$("sky-now-btn").click(); 0')
        self.assertEqual(interp.evaljs("state.options.skyStart"),
                         "2026-12-15 12:00")
        self.assertEqual(interp.evaljs("state.options.skyDays"), 1)
        s = int(datetime(2026, 12, 15, 19, 0, tzinfo=timezone.utc)
                .timestamp() * 1000)
        r = json.loads(interp.evaljs("JSON.stringify(skyRange())"))
        self.assertEqual(r, [s, s + 86400000])
        self.assertEqual(interp.evaljs("state.options.skyTime"), after)

    def test_readout_includes_local_lst_and_ut(self):
        """The readout gives the local date and time, LST (against astropy, to seconds), and the UT date and time, with seconds."""
        interp = self._interp()
        self._sky_drawn(interp)
        label = interp.evaljs('String($("sky-time-label").textContent)')
        m = re.match(
            r"^Sky time (\d{4})-(\d{2})-(\d{2}) "
            r"(\d{2}):(\d{2}):(\d{2}) local, LST "
            r"(\d{2}):(\d{2}):(\d{2}), "
            r"(\d{4})-(\d{2})-(\d{2}) "
            r"(\d{2}):(\d{2}):(\d{2}) UT$",
            label)
        self.assertIsNotNone(m, label)
        self.assertEqual(
            m.group(1) + "-" + m.group(2) + "-" + m.group(3),
            "2026-11-25")
        self.assertEqual(m.group(4) + ":" + m.group(5) + ":" + m.group(6),
                         "12:00:00")
        self.assertEqual(
            m.group(10) + "-" + m.group(11) + "-" + m.group(12),
            "2026-11-25")
        self.assertEqual(m.group(13) + ":" + m.group(14) + ":" + m.group(15),
                         "19:00:00")
        t = Time("2026-11-25T19:00:00", scale="utc")
        lst_sec = (t.sidereal_time("mean", longitude=-109.88906).hour
                   * 3600.0) % 86400
        got_sec = int(m.group(7)) * 3600 + int(m.group(8)) * 60 + \
            int(m.group(9))
        self.assertTrue(abs(got_sec - lst_sec) <= 3.0,
                        "LST %s:%s:%s vs %.2f s"
                        % (m.group(7), m.group(8), m.group(9), lst_sec))

    def test_play_button_loops_at_range_end(self):
        """Play sweeps the range at the Speed (33 ms per tick at 1x, the default) and loops at the range end."""
        interp = self._interp()
        s, e = self._sky_drawn(interp)
        interp.evaljs("setSkyTime(%d);" % s)
        interp.evaljs('$("sky-play-btn").click(); 0')
        self.assertEqual(
            interp.evaljs('String($("sky-play-btn").textContent)'), "Stop")
        # 1x is 33 ms of the range per 33 ms tick; one flushTimers
        # is 20 ticks.
        interp.evaljs("flushTimers(); 0")
        self.assertEqual(interp.evaljs("state.options.skyTime"),
                         s + 20 * 33)
        # A tick that lands past the range end wraps back to the
        # range start, keeping the overshoot.
        interp.evaljs("state.options.skyTime = %d; 0" % (e - 10))
        interp.evaljs(
            "(function () { var fn = __timers[__skyPlayTimer];"
            " delete __timers[__skyPlayTimer]; fn(); })(); 0")
        self.assertEqual(interp.evaljs("state.options.skyTime"),
                         s + 23)
        # Stopping leaves one debounced chart redraw pending.
        interp.evaljs('$("sky-play-btn").click(); 0')
        self.assertEqual(
            interp.evaljs('String($("sky-play-btn").textContent)'), "Play")
        self.assertEqual(interp.evaljs("Object.keys(__timers).length"), 1)
        interp.evaljs("flushTimers(); 0")
        self.assertEqual(interp.evaljs("Object.keys(__timers).length"), 0)

    def test_live_button_follows_now_and_stops(self):
        """Live keeps the range at the current day/night and the view time at now, one tick per second."""
        interp = self._interp()
        self._sky_drawn(interp)
        interp.evaljs('$("sky-live-btn").click(); 0')
        self.assertEqual(
            interp.evaljs('String($("sky-live-btn").textContent)'),
            "Stop live")
        # NOW is 2026-12-15 12:00 UTC = 05:00 local, before local
        # noon, so the window is 2026-12-14 12:00 local through
        # 2026-12-15 12:00 local.
        self.assertEqual(interp.evaljs("state.options.skyStart"),
                         "2026-12-14 12:00")
        self.assertEqual(interp.evaljs("state.options.skyDays"), 1)
        self.assertEqual(interp.evaljs("state.options.skyTime"), self.NOW)
        self.assertEqual(interp.evaljs('String($("sky-start").value)'),
                         "2026-12-14 12:00")
        self.assertEqual(interp.evaljs('String($("sky-end").value)'),
                         "2026-12-15 12:00")
        # Advance the clock; the follow keeps the view time at now.
        later = self.NOW + 3600000
        interp.evaljs("Date.now = function () { return %d; }; 0" % later)
        interp.evaljs("flushTimers(); 0")
        self.assertEqual(interp.evaljs("state.options.skyTime"), later)
        self.assertEqual(
            interp.evaljs('String($("sky-live-btn").textContent)'),
            "Stop live")
        # Clicking again stops the follow; the last setSkyTime leaves
        # one debounced chart redraw pending.
        interp.evaljs('$("sky-live-btn").click(); 0')
        self.assertEqual(
            interp.evaljs('String($("sky-live-btn").textContent)'), "Live")
        self.assertEqual(interp.evaljs("Object.keys(__timers).length"), 1)
        interp.evaljs("flushTimers(); 0")
        self.assertEqual(interp.evaljs("Object.keys(__timers).length"), 0)

    def test_live_and_play_stop_each_other(self):
        """The live follow and the play sweep stop each other when the other starts."""
        interp = self._interp()
        self._sky_drawn(interp)
        interp.evaljs('$("sky-live-btn").click(); 0')
        self.assertEqual(interp.evaljs("state.options.skyTime"), self.NOW)
        # The sweep starts on the live day/night range and stops the
        # follow.
        interp.evaljs('$("sky-play-btn").click(); 0')
        self.assertEqual(
            interp.evaljs('String($("sky-live-btn").textContent)'), "Live")
        self.assertEqual(
            interp.evaljs('String($("sky-play-btn").textContent)'), "Stop")
        # At 1x (the default Speed) each sweep tick advances 33 ms;
        # one flushTimers (20 ticks) advances 660 ms from now.
        interp.evaljs("flushTimers(); 0")
        self.assertEqual(interp.evaljs("state.options.skyTime"),
                         self.NOW + 20 * 33)
        # The follow stays stopped while the sweep runs; stopping the
        # sweep and going live again snaps the view time back to now.
        interp.evaljs('$("sky-play-btn").click(); 0')
        interp.evaljs('$("sky-live-btn").click(); 0')
        self.assertEqual(
            interp.evaljs('String($("sky-play-btn").textContent)'), "Play")
        self.assertEqual(
            interp.evaljs('String($("sky-live-btn").textContent)'),
            "Stop live")
        self.assertEqual(interp.evaljs("state.options.skyTime"), self.NOW)
        interp.evaljs('$("sky-live-btn").click(); 0')
        # One debounced chart redraw pending from the last setSkyTime.
        self.assertEqual(interp.evaljs("Object.keys(__timers).length"), 1)
        interp.evaljs("flushTimers(); 0")
        self.assertEqual(interp.evaljs("Object.keys(__timers).length"), 0)

    def test_sky_end_edit_stops_live(self):
        """A committed Start or End edit stops the live follow, keeping the new range."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        interp.evaljs('$("sky-live-btn").click(); 0')
        self.assertIsNotNone(interp.evaljs("__skyLiveTimer"))
        live_s = interp.evaljs("stampToUtc(state.options.skyStart)")
        far = live_s + 3 * 86400000
        interp.evaljs('$("sky-end").value = localStamp(%d); 0' % far)
        interp.evaljs('$("sky-end").dispatchEvent({ type: "input" }); 0')
        self.assertIsNone(interp.evaljs("__skyLiveTimer"))
        self.assertEqual(
            interp.evaljs('String($("sky-live-btn").textContent)'), "Live")
        self.assertEqual(json.loads(interp.evaljs("JSON.stringify(skyRange())")),
                         [live_s, far])
        interp.evaljs("flushTimers(); 0")
        self.assertEqual(json.loads(interp.evaljs("JSON.stringify(skyRange())")),
                         [live_s, far])
        # A committed Start edit stops it too.
        interp.evaljs('$("sky-live-btn").click(); 0')
        self.assertIsNotNone(interp.evaljs("__skyLiveTimer"))
        interp.evaljs('$("sky-start").value = "2026-12-13 06:00"; 0')
        interp.evaljs('$("sky-start").dispatchEvent({ type: "input" }); 0')
        self.assertIsNone(interp.evaljs("__skyLiveTimer"))
        self.assertEqual(interp.evaljs("state.options.skyStart"),
                         "2026-12-13 06:00")

    def test_unchecking_sky_stops_live(self):
        """Unchecking the panel stops the live follow and leaves one pending debounced chart redraw."""
        interp = self._interp()
        self._sky_drawn(interp)
        interp.evaljs('$("sky-live-btn").click(); 0')
        interp.evaljs("flushTimers(); 0")
        interp.evaljs('$("sky-chk").checked = false; 0')
        interp.evaljs('$("sky-chk").dispatchEvent({ type: "change" }); 0')
        self.assertEqual(
            interp.evaljs('String($("sky-live-btn").textContent)'), "Live")
        self.assertEqual(interp.evaljs("Object.keys(__timers).length"), 1)
        interp.evaljs("flushTimers(); 0")
        self.assertEqual(interp.evaljs("Object.keys(__timers).length"), 0)

    def test_play_starts_from_range_start_when_at_end(self):
        """With the view time at the range end, Play starts the sweep from the range start."""
        interp = self._interp()
        s, e = self._sky_drawn(interp)
        interp.evaljs("setSkyTime(%d);" % e)
        interp.evaljs('$("sky-play-btn").click(); 0')
        self.assertEqual(interp.evaljs("state.options.skyTime"), s)
        self.assertEqual(
            interp.evaljs('String($("sky-play-btn").textContent)'), "Stop")
        interp.evaljs("flushTimers(); 0")
        self.assertEqual(interp.evaljs("state.options.skyTime"),
                         s + 20 * 33)

    def test_sky_play_sweeps_far_own_range_to_its_end(self):
        """Play sweeps an own range set far ahead in full, wrapping at its end, not a day end."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        day = 86400000
        far = s + 3 * day
        interp.evaljs('$("sky-end").value = localStamp(%d); 0' % far)
        interp.evaljs('$("sky-end").dispatchEvent({ type: "input" }); 0')
        self.assertEqual(json.loads(interp.evaljs("JSON.stringify(skyRange())")),
                         [s, far])
        interp.evaljs("state.options.skySpeed = 1000; 0")
        interp.evaljs("skyPlayToggle(); 0")
        # At 1000x each tick advances 33000 ms: the tick landing
        # exactly on the day boundary after the start crosses it
        # without wrapping (the far range end, not the day end, is
        # where the sweep wraps).
        interp.evaljs("state.options.skyTime = %d; 0" % (s + day - 33000))
        interp.evaljs(
            "(function () { var fn = __timers[__skyPlayTimer];"
            " delete __timers[__skyPlayTimer]; fn(); })(); 0")
        self.assertEqual(interp.evaljs("state.options.skyTime"), s + day)
        # A tick past the far end wraps back to the range start,
        # keeping the overshoot.
        interp.evaljs("state.options.skyTime = %d; 0" % (far - 23000))
        interp.evaljs(
            "(function () { var fn = __timers[__skyPlayTimer];"
            " delete __timers[__skyPlayTimer]; fn(); })(); 0")
        self.assertEqual(interp.evaljs("state.options.skyTime"), s + 10000)
        interp.evaljs("skyStopPlay(); 0")

    def test_sky_play_speed_change_takes_effect_next_tick(self):
        """A speed change mid-sweep takes effect from the next tick."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        interp.evaljs("skyPlayToggle(); 0")
        interp.evaljs(
            "(function () { var fn = __timers[__skyPlayTimer];"
            " delete __timers[__skyPlayTimer]; fn(); })(); 0")
        self.assertEqual(interp.evaljs("state.options.skyTime"),
                         s + 33)
        interp.evaljs('$("sky-speed").value = "1000"; 0')
        interp.evaljs('$("sky-speed").dispatchEvent({ type: "change" }); 0')
        interp.evaljs(
            "(function () { var fn = __timers[__skyPlayTimer];"
            " delete __timers[__skyPlayTimer]; fn(); })(); 0")
        self.assertEqual(interp.evaljs("state.options.skyTime"),
                         s + 33 + 33000)
        interp.evaljs("skyStopPlay(); 0")

    def test_sky_speed_accepts_100000x(self):
        """The dropdown's 100000x is honored: skySpeed keeps it, and a tick advances 33 ms times it."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        interp.evaljs('$("sky-speed").value = "100000"; 0')
        interp.evaljs('$("sky-speed").dispatchEvent({ type: "change" }); 0')
        self.assertEqual(interp.evaljs("skySpeed()"), 100000)
        interp.evaljs("skyPlayToggle(); 0")
        interp.evaljs(
            "(function () { var fn = __timers[__skyPlayTimer];"
            " delete __timers[__skyPlayTimer]; fn(); })(); 0")
        self.assertEqual(interp.evaljs("state.options.skyTime"),
                         s + 33 * 100000)
        interp.evaljs("skyStopPlay(); 0")

    def test_normalize_state_sky_speed(self):
        """normalizeState keeps skySpeed only as a dropdown value, defaulting to 1."""
        interp = self._interp()
        opts = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState({ options: {} }).options)"))
        self.assertEqual(opts["skySpeed"], 1)
        for junk in (7, -1, 0, 1.5):
            opts = json.loads(interp.evaljs(
                "JSON.stringify(normalizeState("
                "{ options: { skySpeed: %s } }).options)" % junk))
            self.assertEqual(opts["skySpeed"], 1)
        opts = json.loads(interp.evaljs(
            'JSON.stringify(normalizeState('
            '{ options: { skySpeed: "junk" } }).options)'))
        self.assertEqual(opts["skySpeed"], 1)
        for ok in (1, 2, 5, 10, 100, 200, 500, 1000,
                   2000, 5000, 10000, 20000, 50000, 100000):
            opts = json.loads(interp.evaljs(
                "JSON.stringify(normalizeState("
                "{ options: { skySpeed: %s } }).options)" % ok))
            self.assertEqual(opts["skySpeed"], ok)

    def test_sky_speed_change_updates_state(self):
        """Changing the Speed dropdown writes skySpeed to the state and storage, and syncs back."""
        interp = self._interp()
        interp.evaljs('$("sky-speed").value = "200"; 0')
        interp.evaljs('$("sky-speed").dispatchEvent({ type: "change" }); 0')
        self.assertEqual(interp.evaljs("state.options.skySpeed"), 200)
        stored = json.loads(interp.evaljs(
            'localStorage.getItem("airmass-gui-site-state")'))
        self.assertEqual(stored["options"]["skySpeed"], 200)
        interp.evaljs('state.options.skySpeed = 500; syncAllControls(); 0')
        self.assertEqual(interp.evaljs('$("sky-speed").value'), "500")

    def test_sky_live_resets_speed_to_one(self):
        """Starting the live follow resets the Speed to 1x."""
        interp = self._interp()
        self._sky_drawn(interp)
        interp.evaljs("state.options.skySpeed = 1000; 0")
        interp.evaljs('$("sky-speed").value = "1000"; 0')
        interp.evaljs('$("sky-live-btn").click(); 0')
        self.assertEqual(interp.evaljs("state.options.skySpeed"), 1)
        self.assertEqual(interp.evaljs('$("sky-speed").value'), "1")
        interp.evaljs('$("sky-live-btn").click(); 0')

    def test_unchecking_sky_stops_play(self):
        """Unchecking the panel stops the sweep, hides the panel, and
        leaves one pending debounced chart redraw (the sky-time line
        must come off the airmass chart)."""
        interp = self._interp()
        s, e = self._sky_drawn(interp)
        interp.evaljs("setSkyTime(%d);" % s)
        interp.evaljs('$("sky-play-btn").click(); 0')
        interp.evaljs("flushTimers(); 0")
        interp.evaljs('$("sky-chk").checked = false; 0')
        interp.evaljs('$("sky-chk").dispatchEvent({ type: "change" }); 0')
        self.assertEqual(
            interp.evaljs('String($("sky-play-btn").textContent)'), "Play")
        self.assertEqual(interp.evaljs("Object.keys(__timers).length"), 1)
        interp.evaljs("flushTimers(); 0")
        self.assertEqual(interp.evaljs("Object.keys(__timers).length"), 0)
        self.assertEqual(
            interp.evaljs('String($("sky-panel").style.display)'), "none")

    def test_sky_today_button_restores_chart_range(self):
        """Today restores the sky range to the chart's; the view time is kept, clamped to it."""
        interp = self._interp()
        s, e = self._pin_range(interp)
        day = 86400000
        interp.evaljs('$("sky-end").value = localStamp(%d); 0' % (s + 3 * day))
        interp.evaljs('$("sky-end").dispatchEvent({ type: "input" }); 0')
        interp.evaljs('$("sky-start").value = localStamp(%d); 0' % (s + 2 * day))
        interp.evaljs('$("sky-start").dispatchEvent({ type: "input" }); 0')
        # Moving the start keeps the duration, so the range is
        # [s + 2 days, s + 5 days].
        self.assertEqual(json.loads(interp.evaljs("JSON.stringify(skyRange())")),
                         [s + 2 * day, s + 5 * day])
        interp.evaljs("setSkyTime(%d); 0" % (s + 2 * day + 12 * 3600000))
        interp.evaljs('$("sky-today-btn").click(); 0')
        self.assertIsNone(interp.evaljs("state.options.skyStart"))
        self.assertIsNone(interp.evaljs("state.options.skyDays"))
        self.assertEqual(json.loads(interp.evaljs("JSON.stringify(skyRange())")),
                         [s, e])
        self.assertEqual(interp.evaljs("state.options.skyTime"), e)
        self.assertEqual(interp.evaljs('String($("sky-start").value)'),
                         "2026-11-25 00:00")
        self.assertEqual(interp.evaljs('String($("sky-end").value)'),
                         "2026-11-26 00:00")
        # A view time inside the chart's range is kept without clamping.
        interp.evaljs('$("sky-end").value = localStamp(%d); 0' % (s + 3 * day))
        interp.evaljs('$("sky-end").dispatchEvent({ type: "input" }); 0')
        interp.evaljs("setSkyTime(%d); 0" % (s + 3 * 3600000))
        interp.evaljs('$("sky-today-btn").click(); 0')
        self.assertEqual(json.loads(interp.evaljs("JSON.stringify(skyRange())")),
                         [s, e])
        self.assertEqual(interp.evaljs("state.options.skyTime"),
                         s + 3 * 3600000)
        # It stops the live follow.
        interp.evaljs('$("sky-live-btn").click(); 0')
        self.assertIsNotNone(interp.evaljs("__skyLiveTimer"))
        interp.evaljs('$("sky-today-btn").click(); 0')
        self.assertIsNone(interp.evaljs("__skyLiveTimer"))
        self.assertEqual(json.loads(interp.evaljs("JSON.stringify(skyRange())")),
                         [s, e])


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class SkyViewGeometryTests(unittest.TestCase):
    """The sky view's projection and its precess/horizon pipeline.

    skyProject maps the observer's horizon to a circle: the zenith
    to the center, an altitude to radius r * cos(alt) (the horizon
    to the rim), north up, east to the left; below the horizon it
    is null. The full pipeline (JD from UTC ms, ICRS precessed to
    the mean equinox of date, then the horizon transform) is the
    same code the airmass chart uses, so it agrees with astropy's
    pressure-free AltAz transform to well under a tenth of a
    degree.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__",
                              json.dumps(sorted(set(
                                  re.findall(r'id="([^"]+)"', cls.page)))))
                     .replace("__TZ_TABLE__",
                              json.dumps({"UTC": 0, "America/Phoenix": -7}))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter (real clock; no service replies needed)."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def test_sky_project(self):
        """Zenith to the center, horizon to the rim, north up, east left."""
        interp = self._interp()
        js = (
            "(function () {"
            "  var c = { x: 400, y: 300 }, r = 200;"
            "  function check(label, got, x, y) {"
            "    if (got === null || Math.abs(got.x - x) > 1e-9 ||"
            "        Math.abs(got.y - y) > 1e-9)"
            "      throw new Error(label + ': got ' + JSON.stringify(got)"
            " + ' want (' + x + ', ' + y + ')');"
            "  }"
            "  check('zenith', skyProject(90, 0, c, r), 400, 300);"
            "  check('north horizon', skyProject(0, 0, c, r), 400, 100);"
            "  check('east horizon', skyProject(0, 90, c, r), 200, 300);"
            "  check('south horizon', skyProject(0, 180, c, r), 400, 500);"
            "  check('west horizon', skyProject(0, 270, c, r), 600, 300);"
            "  if (skyProject(-1, 0, c, r) !== null)"
            "    throw new Error('below horizon must project null');"
            "  var d = 200 * Math.cos(Math.PI / 4);"
            "  check('45 deg altitude at east', skyProject(45, 90, c, r),"
            "        400 - d, 300);"
            "  check('45 deg altitude at north', skyProject(45, 0, c, r),"
            "        400, 300 - d);"
            "  return true;"
            "})()")
        self.assertTrue(interp.evaljs(js))

    def test_pipeline_agrees_with_astropy(self):
        """The page's pipeline agrees with astropy's pressure-free AltAz.

        astropy's pressure=0 disables its refraction model, matching
        the page, which applies none; the comparison is Vega's
        J2000 position at 2026-11-25 12:00 UTC at the LBT preset.
        """
        interp = self._interp()
        t = Time("2026-11-25T12:00:00", scale="utc")
        loc = EarthLocation.from_geodetic(lat=32.70131, lon=-109.88906,
                                          height=3221.0)
        frame = SkyCoord(ra=279.2347, dec=38.7837, unit="deg", frame="icrs")
        want = frame.transform_to(AltAz(obstime=t, location=loc, pressure=0))
        got = json.loads(interp.evaljs(
            "(function () {"
            "  var jd = jdFromUtcMs(Date.UTC(2026, 10, 25, 12, 0, 0));"
            "  var co = precessIcrsToTete(279.2347, 38.7837, jd);"
            "  return JSON.stringify(horizonCoords(co.raDeg / 15, co.dec,"
            " jd, 32.70131, -109.88906));"
            "})()"))
        self.assertAlmostEqual(got["alt"], float(want.alt.deg), delta=0.05)
        daz = (got["az"] - float(want.az.deg) + 180) % 360 - 180
        self.assertAlmostEqual(daz, 0.0, delta=0.05)

    def test_sky_segment_horizon_clips(self):
        """Constellation segments clip at the horizon, not the rim.

        A segment crossing the horizon must end where it actually
        crosses (the great circle's horizon point), not at the
        hidden star's azimuth on the rim; a segment fully below the
        horizon is not drawn at all. The two segments are rows of
        constellations.json (an Andromeda line and an Aquila line)
        at 2026-11-25 12:00 UTC at the LBT preset; the expected
        crossing is computed from astropy's pressure-free AltAz
        altitudes and azimuths.
        """
        interp = self._interp()
        t = Time("2026-11-25T12:00:00", scale="utc")
        loc = EarthLocation.from_geodetic(lat=32.70131, lon=-109.88906,
                                          height=3221.0)
        frame = AltAz(obstime=t, location=loc, pressure=0)

        def altaz(ra, dec):
            c = SkyCoord(ra=ra, dec=dec, unit="deg", frame="icrs")
            tr = c.transform_to(frame)
            return float(tr.alt.deg), float(tr.az.deg)

        (alt1, az1), (alt2, az2) = altaz(9.831667, 30.861222), \
            altaz(17.4325, 35.620833)
        self.assertLess(alt1, 0.0)
        self.assertGreater(alt2, 0.0)

        def unit(alt, az):
            a, z = np.radians(alt), np.radians(az)
            return np.array([np.cos(a) * np.sin(z),
                             np.cos(a) * np.cos(z), np.sin(a)])

        vis, hid = unit(alt2, az2), unit(alt1, az1)
        cross = vis + vis[2] / (vis[2] - hid[2]) * (hid - vis)
        ex = cross[0] / np.hypot(cross[0], cross[1])
        ey = cross[1] / np.hypot(cross[0], cross[1])
        got = json.loads(interp.evaljs(
            "(function () {"
            "  var jd = jdFromUtcMs(Date.UTC(2026, 10, 25, 12, 0, 0));"
            "  var c = { x: 400, y: 300 };"
            "  return JSON.stringify(skySegment(9.831667, 30.861222,"
            " 17.4325, 35.620833, jd, 32.70131, -109.88906, c, 200));"
            "})()"))
        self.assertAlmostEqual(got["a"]["x"], 400.0 - 200.0 * ex, delta=1.0)
        self.assertAlmostEqual(got["a"]["y"], 300.0 - 200.0 * ey, delta=1.0)
        self.assertGreater(got["b"]["alt"], 0.0)
        self.assertIsNone(interp.evaljs(
            "(function () {"
            "  var jd = jdFromUtcMs(Date.UTC(2026, 10, 25, 12, 0, 0));"
            "  var c = { x: 400, y: 300 };"
            "  return skySegment(298.828208, 6.407944, 297.6945, 8.867389,"
            " jd, 32.70131, -109.88906, c, 200);"
            "})()"))

    def test_sky_next_crossing(self):
        """The below-horizon marker pins to the next horizon crossing.

        skyNextCrossing gives the azimuth and kind of the target's
        next crossing of the horizon (a rise for a below target, a
        set for an above one); targets that never rise and
        circumpolar targets give null. The reference time is
        2026-11-25 12:00 UTC at the LBT preset; the expected
        crossings are found by scanning astropy's pressure-free
        AltAz for the altitude sign change and bisecting to the
        second.
        """
        interp = self._interp()
        t0 = Time("2026-11-25T12:00:00", scale="utc")
        loc = EarthLocation.from_geodetic(lat=32.70131, lon=-109.88906,
                                          height=3221.0)

        def altaz_at(ra, dec, t):
            c = SkyCoord(ra=ra, dec=dec, unit="deg", frame="icrs")
            tr = c.transform_to(AltAz(obstime=t, location=loc, pressure=0))
            return float(tr.alt.deg), float(tr.az.deg)

        def next_crossing(ra, dec):
            prev = altaz_at(ra, dec, t0)[0]
            for i in range(1, 2880):
                alt, _ = altaz_at(ra, dec, t0 + i * 60 * u.s)
                if (alt > 0) != (prev > 0):
                    lo, hi = i - 1, i
                    for _ in range(40):
                        mid = (lo + hi) / 2
                        if (altaz_at(ra, dec, t0 + mid * 60 * u.s)[0] > 0) \
                                == (prev > 0):
                            lo = mid
                        else:
                            hi = mid
                    tc = t0 + (lo + hi) / 2 * 60 * u.s
                    _, az = altaz_at(ra, dec, tc)
                    return alt > 0, az
            raise AssertionError("no horizon crossing found")

        def js_cross(ra, dec):
            return json.loads(interp.evaljs(
                "(function () {"
                "  var jd = jdFromUtcMs(Date.UTC(2026, 10, 25, 12, 0, 0));"
                "  return JSON.stringify(skyNextCrossing("
                + repr(ra) + ", " + repr(dec)
                + ", jd, 32.70131, -109.88906));"
                "})()"))

        rising, az = next_crossing(279.2347, 38.7837)  # Vega, below
        got = js_cross(279.2347, 38.7837)
        self.assertTrue(got["rising"])
        self.assertAlmostEqual(got["azDeg"], az, delta=0.1)
        rising, az = next_crossing(101.2872, -16.7161)  # Sirius, above
        got = js_cross(101.2872, -16.7161)
        self.assertFalse(got["rising"])
        self.assertAlmostEqual(got["azDeg"], az, delta=0.1)
        self.assertIsNone(js_cross(101.2872, -60.0))  # never rises
        self.assertIsNone(js_cross(190.0, 80.0))  # circumpolar

    def test_sky_star_at_finds_the_hovered_star(self):
        """skyStarAt returns the nearest visible figure star, or null.

        At the first time in 2026-11-25 (UTC) when Vega is above 35
        deg of altitude at the LBT preset, a hit at Vega's projected
        point returns its catalogue id, designation, and magnitude
        with the projected position; a point at least 8 px from
        every visible star (found by a 20 px grid scan of the 800
        by 500 canvas) returns null.
        """
        interp = self._interp()
        interp.evaljs(
            "(function () {"
            "  fetch('constellations.json')"
            "    .then(function (r) { return r.text(); })"
            "    .then(function (t) {"
            "      SKY_CONSTELLATIONS = JSON.parse(t);"
            "      __svDone = true;"
            "    })"
            "    .catch(function (err) {"
            "      __svErr = String((err && err.message) || err);"
            "      __svDone = true;"
            "    });"
            "})(); 0")
        for _ in range(10):
            interp.evaljs("0")
        self.assertTrue(interp.evaljs("__svDone === true"),
                        "the async settle did not finish")
        self.assertIsNone(interp.evaljs(
            "(typeof __svErr === 'undefined') ? null : __svErr"))
        js = (
            "(function () {"
            "  var c = { x: 400, y: 300 }, r = 200;"
            "  var jd0 = jdFromUtcMs(Date.UTC(2026, 10, 25, 0, 0, 0));"
            "  var jd = null;"
            "  for (var i = 0; i < 288; i++) {"
            "    var j = jd0 + i / 24;"
            "    if (skyPoint(279.2347, 38.7837, j, 32.70131,"
            " -109.88906, c, r).alt > 35) { jd = j; break; }"
            "  }"
            "  if (jd === null)"
            "    throw new Error('Vega never above 35 deg in the scan');"
            "  var v = skyPoint(279.2347, 38.7837, jd, 32.70131,"
            " -109.88906, c, r);"
            "  var hit = skyStarAt(v.x, v.y, c, r, jd, 32.70131, -109.88906);"
            "  if (!hit || hit.hip !== '91262')"
            "    throw new Error('hit at Vega: ' + JSON.stringify(hit));"
            "  if (hit.name !== 'Vega')"
            "    throw new Error('name: ' + hit.name);"
            "  if (Math.abs(hit.vmag - 0.03) > 1e-9)"
            "    throw new Error('vmag: ' + hit.vmag);"
            "  var st = SKY_CONSTELLATIONS.stars[hit.hip];"
            "  var ep = skyPoint(st[0], st[1], jd, 32.70131, -109.88906,"
            " c, r);"
            "  if (Math.abs(hit.x - ep.x) > 1e-9 || Math.abs(hit.y - ep.y) > 1e-9)"
            "    throw new Error('position: ' + JSON.stringify(hit));"
            "  if (Math.abs(hit.x - v.x) > 8 || Math.abs(hit.y - v.y) > 8)"
            "    throw new Error('hit not near the mouse point');"
            "  var stars = SKY_CONSTELLATIONS.stars;"
            "  var vis = [];"
            "  for (var hip in stars) {"
            "    var sp = skyPoint(stars[hip][0], stars[hip][1], jd,"
            " 32.70131, -109.88906, c, r);"
            "    if (sp.alt >= 0) vis.push([sp.x, sp.y]);"
            "  }"
            "  var free = null;"
            "  scan:"
            "  for (var y = 10; y < 490; y += 20) {"
            "    for (var x = 10; x < 790; x += 20) {"
            "      var ok = true;"
            "      for (var k = 0; k < vis.length; k++) {"
            "        var dx = x - vis[k][0], dy = y - vis[k][1];"
            "        if (dx * dx + dy * dy < 64) { ok = false; break; }"
            "      }"
            "      if (ok) { free = [x, y]; break scan; }"
            "    }"
            "  }"
            "  if (!free) throw new Error('no free point found');"
            "  var miss = skyStarAt(free[0], free[1], c, r, jd,"
            " 32.70131, -109.88906);"
            "  if (miss !== null)"
            "    throw new Error('hit at free point: ' + JSON.stringify(miss));"
            "  return true;"
            "})()")
        self.assertTrue(interp.evaljs(js))


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class SkyViewFetchTests(unittest.TestCase):
    """The constellation file fetches once, no-store, and caches.

    Enabling the panel fetches constellations.json beside the page
    exactly once (cache mode no-store; the file changes with each
    build, so a browser-cached copy must not be served) and stores
    the parsed file in SKY_CONSTELLATIONS, which the panel then
    draws from without re-fetching.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__",
                              json.dumps(sorted(set(
                                  re.findall(r'id="([^"]+)"', cls.page)))))
                     .replace("__TZ_TABLE__",
                              json.dumps({"UTC": 0, "America/Phoenix": -7}))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter (real clock; no service replies needed)."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def test_constellations_fetched_once_no_store(self):
        """Enabling the panel fetches the file once, no-store, and caches the parse.

        The file changes with each build (the star names were added
        after the first deployment); a force-cached fetch served a
        browser's stale copy, in which every star's tooltip fell
        back to its Hipparcos id, so the fetch must ask for
        no-store; the parsed file is still cached in
        SKY_CONSTELLATIONS for the session.
        """
        interp = self._interp()
        self.assertEqual(interp.evaljs("SKY_CONST_URL"), "constellations.json")
        interp.evaljs('$("sky-chk").checked = true; 0')
        interp.evaljs('$("sky-chk").dispatchEvent({ type: "change" }); 0')
        interp.evaljs(
            "(async function () {"
            "  for (var q = 0; q < 40; q++) await Promise.resolve();"
            "  try {"
            "    if (!SKY_CONSTELLATIONS)"
            "      throw new Error('SKY_CONSTELLATIONS not set');"
            "    if (SKY_CONSTELLATIONS.constellations.length !== 88)"
            "      throw new Error('constellations: ' + SKY_CONSTELLATIONS.constellations.length);"
            "    var hits = __fetchLog.filter(function (u) {"
            "      return u.indexOf('constellations') !== -1; });"
            "    if (hits.length !== 1)"
            "      throw new Error('fetches: ' + hits.length);"
            "    var opts = __fetchOptsLog.filter(function (o) {"
            "      return o.url.indexOf('constellations') !== -1; });"
            "    if (opts.length !== 1 || opts[0].cache !== 'no-store')"
            "      throw new Error('opts: ' + JSON.stringify(opts));"
            "    __svDone = true;"
            "  } catch (err) {"
            "    __svErr = String((err && err.message) || err);"
            "    __svDone = true;"
            "  }"
            "})(); 0")
        for _ in range(10):
            interp.evaljs("0")
        self.assertTrue(interp.evaljs("__svDone === true"),
                        "the async settle did not finish")
        self.assertIsNone(interp.evaljs(
            "(typeof __svErr === 'undefined') ? null : __svErr"))

    def test_sky_star_tooltip_on_hover(self):
        """Hovering a figure star shows its designation and magnitude.

        With the panel on and the constellation file fetched, a
        mousemove over Vega's projected point shows the tooltip with
        its name and V magnitude; mouseleave hides it. The view time
        is the first time in 2026-11-25 (UTC) when Vega is above 35
        deg of altitude at the LBT preset; the mock canvas reports
        left and top zero, so the mouse's client coordinates are the
        canvas coordinates.
        """
        interp = self._interp()
        interp.evaljs(
            "state.time_range.start = '2026-11-25 00:00'; 0")
        interp.evaljs("state.time_range.days = 2; 0")
        interp.evaljs('$("sky-chk").checked = true; 0')
        interp.evaljs('$("sky-chk").dispatchEvent({ type: "change" }); 0')
        interp.evaljs(
            "(async function () {"
            "  for (var q = 0; q < 40; q++) await Promise.resolve();"
            "  try {"
            "    if (!SKY_CONSTELLATIONS)"
            "      throw new Error('SKY_CONSTELLATIONS not set');"
            "    __svDone = true;"
            "  } catch (err) {"
            "    __svErr = String((err && err.message) || err);"
            "    __svDone = true;"
            "  }"
            "})(); 0")
        for _ in range(10):
            interp.evaljs("0")
        self.assertTrue(interp.evaljs("__svDone === true"),
                        "the async settle did not finish")
        self.assertIsNone(interp.evaljs(
            "(typeof __svErr === 'undefined') ? null : __svErr"))
        interp.evaljs(
            "(function () {"
            "  var c = SKY_VIEW.c, r = SKY_VIEW.r;"
            "  var s = startUtcMs(), e = endUtcMs();"
            "  var t = null;"
            "  for (var i = 0; i < 2880; i++) {"
            "    var ms = s + i * 60000;"
            "    if (ms > e) break;"
            "    var jd = jdFromUtcMs(ms);"
            "    if (skyPoint(279.2347, 38.7837, jd, 32.70131,"
            " -109.88906, c, r).alt > 35) { t = ms; break; }"
            "  }"
            "  if (t === null)"
            "    throw new Error('Vega never above 35 deg in the range');"
            "  state.options.skyTime = t;"
            "  drawSky();"
            "  var p = skyPoint(279.2347, 38.7837, jdFromUtcMs(t),"
            " 32.70131, -109.88906, c, r);"
            "  var ev = { type: 'mousemove', clientX: p.x, clientY: p.y };"
            "  ev.preventDefault = function () {};"
            "  $('sky-canvas').dispatchEvent(ev);"
            "})(); 0")
        tip = json.loads(interp.evaljs(
            "JSON.stringify((function () {"
            "  var out = null;"
            "  $('sky-panel').children.forEach(function (ch) {"
            "    if (ch.id === 'sky-star-tip') out = {"
            "      display: ch.style.display,"
            "      text: ch.textContent };"
            "  });"
            "  return out;"
            "})())"))
        self.assertIsNotNone(tip, "tooltip element not in the sky panel")
        self.assertEqual(tip["display"], "block")
        self.assertIn("Vega", tip["text"])
        self.assertIn("V 0.03", tip["text"])
        interp.evaljs(
            "(function () {"
            "  var ev = { type: 'mouseleave', clientX: 0, clientY: 0 };"
            "  ev.preventDefault = function () {};"
            "  $('sky-canvas').dispatchEvent(ev);"
            "})(); 0")
        tip2 = json.loads(interp.evaljs(
            "JSON.stringify((function () {"
            "  var out = null;"
            "  $('sky-panel').children.forEach(function (ch) {"
            "    if (ch.id === 'sky-star-tip') out = {"
            "      display: ch.style.display };"
            "  });"
            "  return out;"
            "})())"))
        self.assertEqual(tip2["display"], "none")

    def test_sky_star_click_opens_simbad(self):
        """Clicking a figure star opens its CDS Simbad page; other clicks do not.

        With the panel on and the constellation file fetched, a
        click at Vega's projected point opens the sim-id object page
        for its Hipparcos id in a new tab (the window.open stub
        records the request); a click at a point at least 8 px from
        every visible star (found by a 20 px grid scan of the 800
        by 500 canvas) opens nothing. The view time is the first
        time in 2026-11-25 (UTC) when Vega is above 35 deg of
        altitude at the LBT preset; the mock canvas reports left
        and top zero, so the mouse's client coordinates are the
        canvas coordinates.
        """
        interp = self._interp()
        interp.evaljs(
            "state.time_range.start = '2026-11-25 00:00'; 0")
        interp.evaljs("state.time_range.days = 2; 0")
        interp.evaljs('$("sky-chk").checked = true; 0')
        interp.evaljs('$("sky-chk").dispatchEvent({ type: "change" }); 0')
        interp.evaljs(
            "(async function () {"
            "  for (var q = 0; q < 40; q++) await Promise.resolve();"
            "  try {"
            "    if (!SKY_CONSTELLATIONS)"
            "      throw new Error('SKY_CONSTELLATIONS not set');"
            "    __svDone = true;"
            "  } catch (err) {"
            "    __svErr = String((err && err.message) || err);"
            "    __svDone = true;"
            "  }"
            "})(); 0")
        for _ in range(10):
            interp.evaljs("0")
        self.assertTrue(interp.evaljs("__svDone === true"),
                        "the async settle did not finish")
        self.assertIsNone(interp.evaljs(
            "(typeof __svErr === 'undefined') ? null : __svErr"))
        url = json.loads(interp.evaljs(
            "JSON.stringify(simbadHipUrl('91262'))"))
        self.assertEqual(
            url,
            "https://simbad.cfa.harvard.edu/simbad/sim-id?Ident=HIP+91262")
        interp.evaljs(
            "(function () {"
            "  var c = SKY_VIEW.c, r = SKY_VIEW.r;"
            "  var s = startUtcMs(), e = endUtcMs();"
            "  var t = null;"
            "  for (var i = 0; i < 2880; i++) {"
            "    var ms = s + i * 60000;"
            "    if (ms > e) break;"
            "    var jd = jdFromUtcMs(ms);"
            "    if (skyPoint(279.2347, 38.7837, jd, 32.70131,"
            " -109.88906, c, r).alt > 35) { t = ms; break; }"
            "  }"
            "  if (t === null)"
            "    throw new Error('Vega never above 35 deg in the range');"
            "  state.options.skyTime = t;"
            "  drawSky();"
            "  var p = skyPoint(279.2347, 38.7837, jdFromUtcMs(t),"
            " 32.70131, -109.88906, c, r);"
            "  var ev = { type: 'click', clientX: p.x, clientY: p.y };"
            "  ev.preventDefault = function () {};"
            "  $('sky-canvas').dispatchEvent(ev);"
            "})(); 0")
        self.assertEqual(
            json.loads(interp.evaljs("JSON.stringify(__opened)")),
            [[url, "_blank", "noopener"]],
            "click on the star did not open its Simbad page")
        interp.evaljs(
            "(function () {"
            "  var c = SKY_VIEW.c, r = SKY_VIEW.r;"
            "  var jd = jdFromUtcMs(state.options.skyTime);"
            "  var stars = SKY_CONSTELLATIONS.stars;"
            "  var vis = [];"
            "  for (var hip in stars) {"
            "    var sp = skyPoint(stars[hip][0], stars[hip][1], jd,"
            " 32.70131, -109.88906, c, r);"
            "    if (sp.alt >= 0) vis.push([sp.x, sp.y]);"
            "  }"
            "  var free = null;"
            "  for (var x = 10; x < 800 && free === null; x += 20) {"
            "    for (var y = 10; y < 450 && free === null; y += 20) {"
            "      var ok = true;"
            "      for (var i = 0; i < vis.length; i++) {"
            "        if (Math.abs(vis[i][0] - x) <= 8 &&"
            " Math.abs(vis[i][1] - y) <= 8) { ok = false; break; }"
            "      }"
            "      if (ok) free = [x, y];"
            "    }"
            "  }"
            "  if (!free) throw new Error('no free point found');"
            "  var ev = { type: 'click', clientX: free[0], clientY: free[1] };"
            "  ev.preventDefault = function () {};"
            "  $('sky-canvas').dispatchEvent(ev);"
            "})(); 0")
        self.assertEqual(
            len(json.loads(interp.evaljs("JSON.stringify(__opened)"))), 1,
            "a click away from every star opened a page")


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class SimbadNullFieldTests(unittest.TestCase):
    """Simbad numeric fields can legitimately be null.

    The V magnitude of a sim-coo row is null when Simbad has no
    photometry for it, and simbadParseRecord returns null for every
    field whose line is missing (parallax, proper motion, radial
    velocity). Since isFinite(null) is true (null coerces to 0),
    every reader and writer of these fields guards with
    ``x != null && isFinite(x)``, and normalizeState self-heals
    workspaces that stored ``mag: null`` etc. through the pre-fix
    unguarded stores.
    """

    @classmethod
    def setUpClass(cls):
        from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.stubs = (STUBS
                     .replace("__ALL_IDS__",
                              json.dumps(sorted(set(
                                  re.findall(r'id="([^"]+)"', cls.page)))))
                     .replace("__TZ_TABLE__",
                              json.dumps({"UTC": 0, "America/Phoenix": -7}))
                     .replace("__SIMBAD_BODY__", json.dumps(""))
                     .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                     .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                     .replace("__OPEN_METEO_BODY__",
                              json.dumps(json.dumps({}))))
        cls.script = script

    def _interp(self):
        """Page interpreter (real clock; no service replies needed)."""
        interp = dukpy.JSInterpreter()
        interp.evaljs(self.stubs + ";" + chr(10) + "0")
        interp.evaljs(self.script + ";" + chr(10) + "0")
        return interp

    def _state(self, interp, objects):
        interp.evaljs(
            "state = normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: " + json.dumps(objects) + ","
            " options: { finding: true },"
            " time_range: { start: '2026-11-25T00:00', days: 1 } }); 0")

    def test_cal_pick_score_null_v(self):
        """A candidate without a V magnitude (or a target without
        one) still earns a finite score; no r.v.toFixed throw."""
        interp = self._interp()
        for expr in (
                "calPickScore({v: null, spt: 'G2V'}, 5, {mag: 5, spec: 'G2V'})",
                "calPickScore({v: 5.1, spt: 'G2V'}, 5, {mag: null, spec: 'G2V'})",
                "calPickScore({v: null, spt: null}, 5, {mag: null, spec: null})",
        ):
            score = interp.evaljs(expr)
            self.assertTrue(0 <= score <= 1, (expr, score))

    def test_cal_pick_table_null_v_renders_dash(self):
        """The picker's table shows a dash in the V column for a
        candidate without a V magnitude (previously a
        'r.v.toFixed' crash) while a real V still renders."""
        interp = self._interp()
        self._state(interp, [{"name": "T", "ra": "12:00:00.0",
                              "dec": "+10:00:00.0", "mag": 5.0,
                              "spec": "G2V"}])
        interp.evaljs("calPick = { name: 'T', radius: 20 }; 0")
        html = json.loads(interp.evaljs(
            "(function () {"
            " var obj = state.objects[0];"
            " var t = { innerHTML: '',"
            "           querySelectorAll: function () { return []; } };"
            " renderCalPickTable(obj, t, ["
            "  { name: 'HD 100', raDeg: 180, dec: 10.05,"
            "    v: null, spt: 'G2V', distArcsec: 180, typ: 'star' },"
            "  { name: 'HD 200', raDeg: 180, dec: 10.1,"
            "    v: 5.2, spt: 'G0V', distArcsec: 360, typ: 'star' }"
            " ]);"
            " return JSON.stringify(t.innerHTML);"
            " })()"))
        rows = re.findall(r"<tr>(.*?)</tr>", html, re.S)
        self.assertGreaterEqual(len(rows), 3, html)

        def v_cell(name):
            for row in rows[1:]:
                if name in row:
                    return re.findall(r"<td>(.*?)</td>", row)[3]
            raise AssertionError("no row for " + name + " in " + html)

        self.assertEqual(v_cell("HD 100"), "\u2014", html)
        self.assertEqual(v_cell("HD 200"), "5.2", html)

    def test_normalize_state_strips_null_simbad_fields(self):
        """Legacy workspaces can carry mag: null, plx: null, ...
        written by the pre-fix unguarded stores; normalizeState
        strips them and keeps real numbers."""
        interp = self._interp()
        st = json.loads(interp.evaljs(
            "JSON.stringify(normalizeState({ observatory: {"
            " name: 'Mount Graham (LBT)', lat: 32.70131,"
            " lon: -109.88906, elevation_m: 3221.0,"
            " timezone: 'America/Phoenix',"
            " preset: 'Mount Graham (LBT)' },"
            " objects: ["
            " { name: 't', ra: '12:00:00', dec: '+10:00:00',"
            "   mag: null, plx: null, plxErr: null, pmRa: null,"
            "   pmDec: null, pmRaErr: null, pmDecErr: null, rv: null,"
            "   spec: 'G2V' },"
            " { name: 'u', ra: '13:00:00', dec: '+11:00:00',"
            "   mag: 5.1, plx: 2.0 }],"
            " time_range: { start: '2026-11-25T00:00', days: 1 } }))"))
        stripped = st["objects"][0]
        for field in ("mag", "plx", "plxErr", "pmRa", "pmDec",
                      "pmRaErr", "pmDecErr", "rv"):
            self.assertNotIn(field, stripped)
        self.assertEqual(stripped["spec"], "G2V")
        kept = st["objects"][1]
        self.assertEqual(kept["mag"], 5.1)
        self.assertEqual(kept["plx"], 2.0)

    def test_has_simbad_record_ignores_nulls(self):
        """Null does not count as a present Simbad field."""
        interp = self._interp()
        self.assertFalse(interp.evaljs(
            "hasSimbadRecord({ mag: null, plx: null, pmRa: null,"
            " rv: null, spec: null })"))
        self.assertTrue(interp.evaljs("hasSimbadRecord({ plx: 2.1 })"))
        self.assertTrue(interp.evaljs(
            "hasSimbadRecord({ mag: null, spec: 'G2V' })"))

    def test_target_detail_table_null_fields(self):
        """The detail table skips null plx/pm/rv (no .toFixed crash,
        no 'null' text) and still renders real values."""
        interp = self._interp()
        html = interp.evaljs(
            "targetDetailTable({ name: 't', spec: 'G2V', mag: null,"
            " plx: null, plxErr: null, pmRa: null, pmDec: null,"
            " pmRaErr: null, pmDecErr: null, rv: null })")
        self.assertIn("SpT", html)
        self.assertNotIn("null", html)
        self.assertNotIn("Parallax", html)
        good = interp.evaljs(
            "targetDetailTable({ name: 't', plx: 2.0, plxErr: 0.1 })")
        self.assertIn("Parallax", good)
        self.assertIn("2.00 \u00b1 0.10 mas", good)


if __name__ == "__main__":
    unittest.main()
