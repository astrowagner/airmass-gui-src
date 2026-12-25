"""Tests for the SED model-spectrum fit (BT-Settl / BT-NextGen).

The SED panel fits a one-parameter scaling N = (R/d)^2 to the
minimum-chi^2 model of the theoretical-spectrum grid, which the
page fetches as sed_model_grid.json beside itself on first SED
use. The model spectra are the SVO Theoretical Data Access Service
BT-Settl / BT-NextGen grid, 157 models, 2300-10000 K at log g 4.0,
4.5, 5.0 (and log g 5.5 to 5000 K), [Fe/H] = 0.0, alpha = 0 (Allard
& Homeier 2012, 2012RSPTA.370.2765A), fetched 2026-11-28 from the
hover2pi/btsettl GitHub mirror of the SVO grid (the SVO/CDS hosts
are not reachable from this machine; the mirror carries no
metallicity slices, so [Fe/H] stays 0.0) as VOTables in angstrom /
erg cm^-2 s^-1 A^-1 per unit stellar surface area. The generator
(tools/make_sed_model_grid.py) interpolated each file onto the
page's eight photometric pivot wavelengths (parsed out of site.py)
and a fixed 41-point curve grid (0.30-3.30 um) in log-log space,
converting fluxes to W m^-2 um^-1 by a factor of 10, and rounded to
7 significant figures into src/airmass_gui/sed_model_grid.json.

This module tests the grid file itself (shape, source metadata,
manifest, and a re-parse of the preserved 10000 K log g 4.5 source
file), the page's constants against astropy, and the page's
JavaScript against a real JS engine (dukpy): the page's lazy grid
fetch, the grid search, the
fit against an independent Python closed form, the fit on the
archived Vega Simbad record (tests/fixtures/simbad_vega.txt), the
unavailable-fit messages, the status and detail-row text, and the
page's own documentation.
"""
import hashlib
import json
import math
import re
import tempfile
import unittest
from pathlib import Path

try:
    import dukpy
except ImportError:  # pragma: no cover
    dukpy = None

import numpy as np
from astropy import constants as const

from airmass_gui.site import build_site
from airmass_gui.workspace import new_workspace
from test_sed import FL, _js_exp
from test_site import _embedded_json
from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body

REPO_ROOT = Path(__file__).resolve().parents[1]
GRID_PATH = REPO_ROOT / "src" / "airmass_gui" / "sed_model_grid.json"
MANIFEST_PATH = REPO_ROOT / "tests" / "fixtures" / "sed_models_manifest.txt"
FIXTURE_XML = REPO_ROOT / "tests" / "fixtures" / "btsettl_lte100_4p5.xml"
VEGA_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "simbad_vega.txt"

RETRIEVED = "2026-11-28"
MIRROR_HOST = "https://raw.githubusercontent.com/hover2pi/btsettl/master/"

# The 46 effective temperatures (K) the grid must carry; lteNNN
# files name their Teff in hundreds (lte023 -> 2300 K).
REQUIRED_TEFFS = [2300, 2500, 2700, 2800, 3000, 3100, 3200, 3400,
                  3500, 3700, 3900, 4100, 4200, 4400, 4500, 4600,
                  4700, 4800, 5000, 5100, 5300, 5400, 5500, 5600,
                  5700, 5800, 5900, 6000, 6100, 6300, 6400, 6600,
                  6700, 6900, 7000, 7200, 7600, 7800, 8200, 8400,
                  8600, 8800, 9000, 9400, 9600, 10000]

# The eight photometric pivots (um), order U, B, V, R, I, J, H, K;
# the page's SED_VEGA_ZEROPOINTS values (see site.py).
PIVOTS = {"U": 0.3597, "B": 0.4377, "V": 0.5488, "R": 0.6515,
          "I": 0.7981, "J": 1.235, "H": 1.662, "K": 2.159}

# The curve grid: 41 points from 0.30 to 3.30 um in 0.075 um steps.
CURVE_UM = [0.30 + 0.075 * k for k in range(41)]

# The page's physical constants (site.py), mirrored here for the
# closed-form radius check.
R_SUN_M = 6.957e8
PC_M = 3.085677581e16

ROW_RE = re.compile(
    r"<TR>\s*<TD>([-+0-9.eE]+)</TD>\s*<TD>([-+0-9.eE]+)</TD>\s*</TR>")


def _grid_key_order(key):
    """The grid-search order: (Teff K, log g), ascending."""
    teff, logg = key.split("-")
    return (int(teff), float(logg))


def _reparse_votable(path):
    """Re-read a VOTable model file, as the generator did.

    Drops the lambda <= 0 placeholder rows, converts to um and
    W m^-2 um^-1 (factor 10), and collapses consecutive duplicate
    wavelengths (rounding) by keeping the first flux.
    """
    text = path.read_text(encoding="utf-8")
    lam = []
    flux = []
    for l_s, f_s in ROW_RE.findall(text):
        l = float(l_s)
        f = float(f_s)
        if l <= 0:
            continue
        lam.append(l / 10000.0)
        flux.append(f * 10.0)
    lam = np.asarray(lam)
    flux = np.asarray(flux)
    keep = np.concatenate(([True], lam[1:] != lam[:-1]))
    return lam[keep], flux[keep]


def _interp_um(lam_um, flux, targets_um):
    """Log-log interpolation of a model onto target wavelengths (um)."""
    return np.power(10.0, np.interp(np.log10(targets_um),
                                    np.log10(lam_um), np.log10(flux)))


def _closed_form(mags, errs, band_flux, order):
    """The one-parameter least-squares scaling, in Python.

    Minimizes chi^2 = sum w_i (F_i - N M_i)^2 over the U-K bands in
    ``order`` (wavelength ascending), with the observed flux
    F_i = the band's Vega zero point (FL) scaled by 10^(-0.4 mag),
    the model flux per unit surface area M_i from band_flux, and the
    weight w_i = 1/sigma_F^2 with sigma_F = ln(10) * 0.4 * F *
    sigma_m (the magnitude error converted to a flux error).

    Returns:
        (N, sigmaN, chi2) tuple: the scaling, its standard
        deviation, and the chi^2 at the minimum.
    """
    ln10 = math.log(10.0)
    rows = []
    for b in order:
        f_obs = FL[b] * 10 ** (-0.4 * mags[b])
        m_mod = band_flux[b]
        sigma_f = ln10 * 0.4 * f_obs * errs[b]
        w = 1.0 / (sigma_f * sigma_f)
        rows.append((f_obs, m_mod, w))
    n = sum(f * m * w for f, m, w in rows) / \
        sum(m * m * w for f, m, w in rows)
    sigma_n = math.sqrt(1.0 / sum(m * m * w for f, m, w in rows))
    chi2 = sum(w * (f - n * m) ** 2 for f, m, w in rows)
    return n, sigma_n, chi2


def _page_script():
    """Build the page once and return its script and id list."""
    with tempfile.TemporaryDirectory() as tmp:
        page = build_site(new_workspace(),
                          Path(tmp) / "index.html").read_text(
            encoding="utf-8")
    script = re.findall(r"<script>(.*?)</script>", page, re.S)[0]
    all_ids = sorted(set(re.findall(r'id="([^"]+)"', page)))
    return page, script, all_ids


class TestSedModelGrid(unittest.TestCase):
    """The grid file, the manifest, and the page's lazy grid fetch."""

    @classmethod
    def setUpClass(cls):
        cls.grid = json.loads(GRID_PATH.read_text(encoding="utf-8"))
        cls.manifest = MANIFEST_PATH.read_text(encoding="utf-8")
        page, _, _ = _page_script()
        cls.page = page

    def test_grid_shape_and_families(self):
        """157 models: every Teff at log g 4.0, 4.5, 5.0, and 5.5 to
        5000 K."""
        models = self.grid["models"]
        expected = ([f"{t}-{g}" for t in REQUIRED_TEFFS
                     for g in ("4.0", "4.5", "5.0")]
                    + [f"{t}-5.5" for t in REQUIRED_TEFFS if t <= 5000])
        self.assertEqual(len(models), 157)
        self.assertEqual(sorted(models, key=_grid_key_order),
                         sorted(expected, key=_grid_key_order))
        counts = {}
        for key in models:
            logg = key.split("-")[1]
            counts[logg] = counts.get(logg, 0) + 1
        self.assertEqual(counts, {"4.0": 46, "4.5": 46, "5.0": 46,
                                  "5.5": 19})
        for key in expected:
            teff = int(key.split("-")[0])
            logg_str = key.split("-")[1]
            m = models[key]
            self.assertEqual(m["teff_k"], teff)
            self.assertEqual(m["logg"], float(logg_str))
            self.assertEqual(m["file"].split("-")[0],
                             "lte" + f"{teff // 100:03d}")
            self.assertEqual(m["file"].split("-")[1], logg_str)
            expected_family = ("BT-Settl" if teff in (2300, 2500)
                               else "BT-NextGen")
            self.assertEqual(m["family"], expected_family)
            self.assertEqual(len(m["band_flux"]), 8)
            self.assertTrue(all(x > 0 for x in m["band_flux"]))
            self.assertEqual(len(m["curve"]), 41)
            for i, (pt, um) in enumerate(zip(m["curve"], CURVE_UM)):
                self.assertAlmostEqual(pt[0], um, places=6,
                                       msg=f"curve x {i} of {key}")
                self.assertGreater(pt[1], 0)
        self.assertEqual(
            self.grid["teff_pivots_um"],
            [PIVOTS[b] for b in "UBVRIJHK"])
        self.assertEqual(self.grid["source"]["reference"],
                         "2012RSPTA.370.2765A")
        self.assertEqual(self.grid["source"]["creator"],
                         "Allard, Homeier, 2012")
        self.assertEqual(self.grid["source"]["retrieved"], RETRIEVED)
        self.assertEqual(self.grid["source"]["logg_values"],
                         [4.0, 4.5, 5.0, 5.5])
        self.assertNotIn("logg", self.grid["source"])

    def test_manifest_lines(self):
        """One line per model: digest, file name, mirror URL, date."""
        lines = self.manifest.splitlines()
        self.assertEqual(len(lines), 157)
        names = []
        for line in lines:
            digest, name, url, date = line.split("  ")
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            self.assertRegex(
                name, r"^lte\d{3}-(4\.0|4\.5|5\.0|5\.5)-0\.0.*\.xml$")
            self.assertEqual(url, MIRROR_HOST + name)
            self.assertEqual(date, RETRIEVED)
            names.append(name)
        self.assertEqual(names,
                         sorted(m["file"] for m in
                                self.grid["models"].values()))
        fixture_digest = hashlib.sha256(
            FIXTURE_XML.read_bytes()).hexdigest()
        fixture_line = [l for l in lines
                       if l.split("  ")[1]
                       == "lte100-4.5-0.0a+0.0.BT-NextGen.7.dat.xml"]
        self.assertEqual(len(fixture_line), 1)
        self.assertEqual(fixture_line[0].split("  ")[0], fixture_digest)

    def test_band_flux_and_curve_match_source_fixture(self):
        """Re-parsing the preserved 10000 K log g 4.5 file reproduces
        the grid.

        The fixture is one unedited copy of the source VOTable
        (tools/make_sed_model_grid.py byte-copied it), so re-reading
        it and interpolating at the pivots and curve points must
        match the grid's stored values within the 7-significant
        figure rounding.
        """
        lam, flux = _reparse_votable(FIXTURE_XML)
        model = self.grid["models"]["10000-4.5"]
        band = _interp_um(lam, flux,
                          np.asarray(self.grid["teff_pivots_um"]))
        for stored, fresh in zip(model["band_flux"], band):
            self.assertAlmostEqual(stored, fresh,
                                   delta=abs(fresh) * 1e-6)
        curve = _interp_um(lam, flux, np.asarray(CURVE_UM))
        for (u_stored, f_stored), f_fresh in zip(model["curve"], curve):
            self.assertAlmostEqual(f_stored, f_fresh,
                                   delta=abs(f_fresh) * 1e-6)

    def test_page_fetches_the_grid(self):
        """The page ships the grid beside itself, not embedded in it.

        The page no longer embeds the grid's JSON (the placeholder is
        gone, the grid variable starts null, the grid URL and loader
        are present) and the page stays under 611 KiB (raised from
        470 KiB: the sky view panel's code added ~8 KiB on
        2026-11-30; raised to 520 KiB for the sky view's time scale
        bar, its shading and constellation checkboxes, and the
        display checkboxes moved onto the chart; raised to 524 KiB
        for the weather report's Units dropdown (~1.1 KiB, same
        day); raised to 536 KiB for the sky view's Chart line, the
        dashed sky-time line on the airmass chart (~0.7 KiB, same
        day); raised to 540 KiB for the sky view's Today button and
        the sweep step recomputed per tick (~2.4 KiB); raised to
        541 KiB for the sky play's 2000x, 5000x, and 10000x speed
        options (~0.1 KiB); raised to 552 KiB for the sky view's
        Sun and Moon symbols (each with its own checkbox) and the
        day-sky background's twilight fade (~7.2 KiB); raised to 556 KiB
        for the sky scale bar's tiers by range and the darker
        day-sky tint (~3.3 KiB); raised to 557 KiB for the sky view's Earth-orbit inset (~3.7 KiB); raised to 558 KiB for the inset's solstice and equinox ticks and month labels (~1.3 KiB); raised to 563 KiB for the six single-color night themes and the viridis and inferno colormap themes (their THEMES entries, body filters, and dropdown options, ~4.3 KiB); raised to 564 KiB for the inverted viridis and inferno colormap themes (two more THEMES entries and dropdown options, ~0.7 KiB); raised to 565 KiB for the Display panel's Airmass chart checkbox (the checkbox and its state key, the now-tick guard, and the help text, ~1.1 KiB); raised to 566 KiB for the Grayscale (full) theme (its THEMES entry, body-wide grayscale filter, and dropdown option, ~0.65 KiB); raised to 568 KiB for the Sepia, Solarized, Nord, High contrast, and Plasma themes (five more THEMES entries and dropdown options, ~1.8 KiB); raised to 570 KiB for the Cotton Candy, RBG, and Red/White/Blue themes (three more THEMES entries and dropdown options, ~1.3 KiB); raised to 590 KiB for the reference/calibrator role feature (the two row sections with a per-row role toggle, the add-row role choice, and the per-target calibrator picker with its radius slider, dashed reference curves, hollow-square sky markers, and (ref) marks, ~19 KiB); raised to 591 KiB for the Targets rows' show/hide checkbox (the checkbox cell, the row grid's 16 px track, and the chart's hidden-target skips, ~1.4 KiB); raised to 595 KiB for hiding a target from every panel (the hidden-target skips in the sky view, observing windows, annual calendar, SED, and finding chart, the visible-target-only panel dropdowns with first-visible fallback, the all-hidden notes, and the SED CSV export's visible-target guard, ~4.5 KiB); raised to 606 KiB for the weather report's NWS point forecast (the US-site boxes, the two-step NWS fetch and per-day parser, the cached second table with caption, error, and loading notes, and the redraw hook, ~10 KiB); raised to 611 KiB for the weather report's Timeframe dropdown and hourly forecast table (the hourly variables in the open-meteo request, the timeframe state and dropdown, the next-48-hours table, and the source caption above the daily table, ~3.6 KiB); the page still ships the grid
        beside itself, not in it).
        """
        self.assertNotIn("__SED_MODELS__", self.page)
        self.assertIn("var SED_MODEL_GRID = null;", self.page)
        self.assertIn('var SED_GRID_URL = "sed_model_grid.json";',
                      self.page)
        self.assertIn("function sedModelGrid()", self.page)
        self.assertLess(len(self.page.encode("utf-8")), 611 * 1024)

    def test_page_constants_match_astropy(self):
        """The page's solar radius and parsec agree with astropy."""
        r_sun = float(re.search(r"var SED_R_SUN_M = ([0-9.eE+]+)",
                                self.page).group(1))
        pc = float(re.search(r"var SED_PC_M = ([0-9.eE+]+)",
                             self.page).group(1))
        self.assertAlmostEqual(r_sun, const.R_sun.value,
                               delta=const.R_sun.value * 1e-9)
        self.assertAlmostEqual(pc, const.pc.value,
                               delta=const.pc.value * 1e-9)

    def test_page_docs_name_the_models(self):
        """The Instructions and Extra details cite the grid and paper."""
        for token in ("BT-Settl", "2012RSPTA.370.2765A",
                      "2300&ndash;10000 K",
                      "Model spectrum (Teff, log g fitted)"):
            self.assertIn(token, self.page)


if dukpy is not None:
    @unittest.skipUnless(dukpy is not None, "dukpy not installed")
    class TestSedModelLive(unittest.TestCase):
        """The page's model-fit JavaScript, in a real JS engine."""

        @classmethod
        def setUpClass(cls):
            page, script, all_ids = _page_script()
            cls.page = page
            cls.fixture = VEGA_FIXTURE.read_text(encoding="utf-8")
            cls.interp = dukpy.JSInterpreter()
            stubs = (
                STUBS
                .replace("__ALL_IDS__", json.dumps(all_ids))
                .replace("__TZ_TABLE__", json.dumps(
                    {"UTC": 0, "America/Phoenix": -7}))
                .replace("__SIMBAD_BODY__", json.dumps(cls.fixture))
                .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                .replace("__OPEN_METEO_BODY__",
                         json.dumps(json.dumps({}))))
            cls.interp.evaljs(stubs + ";\n0")
            cls.interp.evaljs(script + ";\n0")
            cls.interp.evaljs(
                "var __gridDone = false;\n"
                "sedModelGrid().then("
                "function () { __gridDone = true; },"
                "function () { __gridDone = true; });\n0")
            for _ in range(20):
                if cls.interp.evaljs("__gridDone === true"):
                    break
                cls.interp.evaljs("0")

        def _js(self, expr):
            return self.interp.evaljs(expr)

        def test_fit_self_consistency(self):
            """The JS grid search and fit equal an independent Python
            closed form.

            A synthetic A0V target at 10 pc (100 mas) with radius
            2.0 R_sun: each U-K band's magnitude is set so its flux
            is N_true times the 10000 K log g 4.5 model flux at the
            pivot, with a per-band magnitude error; the search must
            pick that model, and the fit must recover N, its error,
            the chi^2, and the radius from the distance.
            """
            grid = json.loads(GRID_PATH.read_text(encoding="utf-8"))
            band_flux = {b: f for b, f in
                         zip("UBVRIJHK",
                             grid["models"]["10000-4.5"]["band_flux"])}
            d_pc = 10.0
            r_true = 2.0 * R_SUN_M
            n_true = (r_true / (d_pc * PC_M)) ** 2
            mags = {b: -2.5 * math.log10(n_true * band_flux[b] / FL[b])
                    for b in "UBVRIJHK"}
            errs = {"U": 0.02, "B": 0.03, "V": 0.01, "R": 0.04,
                    "I": 0.05, "J": 0.02, "H": 0.03, "K": 0.04}
            order = sorted(mags, key=lambda b: PIVOTS[b])
            n_py, sigma_n_py, chi2_py = _closed_form(mags, errs,
                                                     band_flux, order)
            bands = json.dumps([
                {"band": b, "um": PIVOTS[b], "mag": mags[b],
                 "err": errs[b], "ref": None}
                for b in "UBVRIJHK"
            ])
            fit = json.loads(self._js(
                "JSON.stringify(sedModelFit(%s, 100, 5))" % bands))
            self.assertTrue(fit["ok"])
            self.assertEqual(fit["key"], "10000-4.5")
            self.assertEqual(fit["family"], "BT-NextGen")
            self.assertEqual(fit["teffK"], 10000)
            self.assertEqual(fit["logg"], 4.5)
            self.assertNotIn("gridFit", fit)
            self.assertEqual(fit["bandsUsed"],
                             sorted("UBVRIJHK", key=lambda b: PIVOTS[b]))
            self.assertEqual(fit["dof"], 7)
            self.assertEqual(fit["dPc"], 10.0)
            self.assertEqual(fit["sigmaDPc"], 0.5)
            for name, py in (("N", n_py), ("sigmaN", sigma_n_py),
                             ("chi2", chi2_py)):
                self.assertAlmostEqual(fit[name], py, delta=abs(py) * 1e-9,
                                       msg=name)
            self.assertAlmostEqual(fit["N"], n_true,
                                   delta=abs(n_true) * 1e-9,
                                   msg="N vs the true scaling")
            r_sun = d_pc * PC_M * math.sqrt(n_py) / R_SUN_M
            self.assertAlmostEqual(fit["rSun"], r_sun,
                                   delta=abs(r_sun) * 1e-9)
            self.assertAlmostEqual(fit["rSun"], 2.0, delta=2.0 * 1e-6)
            sigma_r = r_sun * math.sqrt(
                0.25 * (sigma_n_py / n_py) ** 2
                + (0.5 / d_pc) ** 2)
            self.assertAlmostEqual(fit["sigmaRSun"], sigma_r,
                                   delta=abs(sigma_r) * 1e-9)

        def test_vega_fixture_fit(self):
            """The archived Vega record fits the 10000 K log g 5.0
            model.

            Vega's U-I magnitudes carry no stated error, so the fit
            uses only J, H, K; with the recorded 130.23 +/- 0.36 mas
            parallax the fitted radius must land near the literature
            ~2.3 R_sun.
            """
            fit = json.loads(self._js(
                "JSON.stringify((function () {"
                " var obj = simbadParseRecord(%s);"
                " return sedModelFit(sedBands(obj.fluxes),"
                " obj.plx, obj.plxErr);"
                "})())" % json.dumps(self.fixture)))
            self.assertTrue(fit["ok"])
            self.assertEqual(fit["key"], "10000-5.0")
            self.assertEqual(fit["family"], "BT-NextGen")
            self.assertEqual(fit["teffK"], 10000)
            self.assertEqual(fit["logg"], 5.0)
            self.assertEqual(fit["bandsUsed"], ["J", "H", "K"])
            self.assertEqual(fit["dof"], 2)
            d_pc = 1000.0 / 130.23
            self.assertAlmostEqual(fit["dPc"], d_pc, places=10)
            self.assertAlmostEqual(fit["sigmaDPc"], d_pc * 0.36 / 130.23,
                                   places=10)
            self.assertGreaterEqual(fit["chi2"], 0.0)
            self.assertGreater(fit["rSun"], 1.7)
            self.assertLess(fit["rSun"], 3.0)
            self.assertGreater(fit["sigmaRSun"], 0.0)

            # Independent Python closed form for the same inputs.
            grid = json.loads(GRID_PATH.read_text(encoding="utf-8"))
            band_flux = dict(zip("UBVRIJHK",
                                 grid["models"]["10000-5.0"]["band_flux"]))
            mags = {"J": -0.177, "H": -0.029, "K": 0.129}
            errs = {"J": 0.206, "H": 0.146, "K": 0.186}
            n_py, sigma_n_py, chi2_py = _closed_form(
                mags, errs, band_flux, ["J", "H", "K"])
            for name, py in (("N", n_py), ("sigmaN", sigma_n_py),
                             ("chi2", chi2_py)):
                self.assertAlmostEqual(fit[name], py,
                                       delta=abs(py) * 1e-9, msg=name)
            r_sun = d_pc * PC_M * math.sqrt(n_py) / R_SUN_M
            self.assertAlmostEqual(fit["rSun"], r_sun,
                                   delta=abs(r_sun) * 1e-9)
            sigma_r = r_sun * math.sqrt(
                0.25 * (sigma_n_py / n_py) ** 2
                + (fit["sigmaDPc"] / d_pc) ** 2)
            self.assertAlmostEqual(fit["sigmaRSun"], sigma_r,
                                   delta=abs(sigma_r) * 1e-9)

        def test_fit_searches_logg(self):
            """The grid search picks the right log g slice, not just
            the temperature.

            J, H, K magnitudes generated from the 3500 K log g 4.0
            model's band fluxes at a known scaling N with 0.03 mag
            errors: the search must pick the 3500 K, log g 4.0 model
            (its log g 4.5/5.0 siblings and other temperatures fit
            worse), report dof 2, and recover N (no parallax, so no
            radius fields).
            """
            fit = json.loads(self._js(
                "JSON.stringify((function () {"
                " var N = 1e-16;"
                " var m = SED_MODEL_GRID.models['3500-4.0'].band_flux;"
                " var bands = [5, 6, 7].map(function (i) {"
                "   var b = 'UBVRIJHK'.charAt(i);"
                "   return { band: b, um: SED_MODEL_GRID"
                ".teff_pivots_um[i],"
                "     mag: -2.5 * Math.log10(N * m[i] / sedFluxZeroUm(b)),"
                "     err: 0.03, ref: null };"
                " });"
                " return sedModelFit(bands, null, null);"
                "})())"))
            self.assertTrue(fit["ok"])
            self.assertEqual(fit["key"], "3500-4.0")
            self.assertEqual(fit["teffK"], 3500)
            self.assertEqual(fit["logg"], 4.0)
            self.assertEqual(fit["bandsUsed"], ["J", "H", "K"])
            self.assertEqual(fit["dof"], 2)
            self.assertAlmostEqual(fit["N"], 1e-16, delta=1e-16 * 1e-9)
            self.assertNotIn("dPc", fit)
            self.assertNotIn("rSun", fit)

        def test_model_status_text(self):
            """The status line names the model, fit, and radius.

            The line is identical in every plot unit; a second
            argument (the plot unit) is accepted and ignored, so
            older two-argument calls keep working.
            """
            fit = json.loads(self._js(
                "JSON.stringify((function () {"
                " var obj = simbadParseRecord(%s);"
                " return sedModelFit(sedBands(obj.fluxes),"
                " obj.plx, obj.plxErr);"
                "})())" % json.dumps(self.fixture)))
            fit_json = json.dumps(fit)
            status_one = json.loads(self._js(
                "JSON.stringify((function () {"
                " return sedModelStatusText(%s); })())"
                % fit_json))
            status_mag = json.loads(self._js(
                "JSON.stringify((function () {"
                " return sedModelStatusText(%s, 'mag'); })())"
                % fit_json))
            status_flux = json.loads(self._js(
                "JSON.stringify((function () {"
                " return sedModelStatusText(%s, 'flux'); })())"
                % fit_json))
            d_pc = 1000.0 / 130.23
            grid = json.loads(GRID_PATH.read_text(encoding="utf-8"))
            band_flux = dict(zip("UBVRIJHK",
                                 grid["models"]["10000-5.0"]["band_flux"]))
            n_py, sigma_n_py, chi2_py = _closed_form(
                {"J": -0.177, "H": -0.029, "K": 0.129},
                {"J": 0.206, "H": 0.146, "K": 0.186}, band_flux,
                ["J", "H", "K"])
            r_sun = d_pc * PC_M * math.sqrt(n_py) / R_SUN_M
            sigma_r = r_sun * math.sqrt(
                0.25 * (sigma_n_py / n_py) ** 2
                + (d_pc * 0.36 / 130.23 / d_pc) ** 2)
            core = ("Model spectrum (Teff, log g fitted): "
                    "BT-NextGen 10000 K (log g 5.0, [Fe/H] 0.0); "
                    "\u03c7\u00b2/dof %.2f/2 over J, H, K; "
                    "N = (R/d)\u00b2 = %s; "
                    "R = %.2f \u00b1 %.2f R\u2299 "
                    "(d = %.2f \u00b1 %.2f pc)") % (
                        chi2_py / 2.0, _js_exp(n_py),
                        r_sun, sigma_r, d_pc, d_pc * 0.36 / 130.23)
            self.assertEqual(status_one, core)
            self.assertEqual(status_mag, core)
            self.assertEqual(status_flux, core)

        def test_fit_unavailable(self):
            """The !ok texts for the unavailable-fit cases, and the
            error fallbacks: eight U-K bands with a single stated
            error fit all eight bands equally weighted (that error
            is ignored), as do eight with no stated error, while no
            U-K photometry at all, or a single U-K band, does not
            fit."""
            bands_err = json.dumps([
                {"band": b, "um": PIVOTS[b], "mag": 0.0,
                 "err": (0.02 if b == "J" else None), "ref": None}
                for b in "UBVRIJHK"
            ])
            no_err = json.dumps([
                {"band": b, "um": PIVOTS[b], "mag": 0.0,
                 "err": None, "ref": None}
                for b in "UBVRIJHK"
            ])
            no_uk = json.dumps([
                {"band": b, "um": u, "mag": 8.0,
                 "err": None, "ref": None}
                for b, u in (("F606W", 0.606), ("F814W", 0.814))
            ])
            single = json.dumps([
                {"band": "U", "um": PIVOTS["U"], "mag": 0.0,
                 "err": None, "ref": None}
            ])
            fit = json.loads(self._js(
                "JSON.stringify(sedModelFit(%s, 100, 5))"
                % bands_err))
            self.assertTrue(fit["ok"])
            self.assertEqual(fit["bandsUsed"], list("UBVRIJHK"))
            self.assertEqual(fit["dof"], 7)
            grid = json.loads(GRID_PATH.read_text(encoding="utf-8"))
            band_flux = dict(zip("UBVRIJHK",
                                 grid["models"][fit["key"]]["band_flux"]))
            nF = nM = 0.0
            for b in "UBVRIJHK":
                nF += FL[b] * band_flux[b]
                nM += band_flux[b] ** 2
            n_py = nF / nM
            chi2_py = sum((FL[b] - n_py * band_flux[b]) ** 2
                          for b in "UBVRIJHK")
            self.assertAlmostEqual(fit["N"], n_py, delta=abs(n_py) * 1e-12)
            self.assertAlmostEqual(fit["chi2"], chi2_py,
                                   delta=abs(chi2_py) * 1e-9)
            fit = json.loads(self._js(
                "JSON.stringify(sedModelFit(%s, 100, 5))"
                % no_err))
            self.assertTrue(fit["ok"])
            self.assertEqual(fit["bandsUsed"], list("UBVRIJHK"))
            self.assertEqual(fit["dof"], 7)
            self.assertGreater(fit["N"], 0.0)
            self.assertGreaterEqual(fit["chi2"], 0.0)
            fit = json.loads(self._js(
                "JSON.stringify(sedModelFit(%s, 100, 5))"
                % no_uk))
            self.assertFalse(fit["ok"])
            self.assertEqual(fit["text"],
                             "No U\u2013K photometry; no fit.")
            fit = json.loads(self._js(
                "JSON.stringify(sedModelFit(%s, 100, 5))"
                % single))
            self.assertFalse(fit["ok"])
            self.assertEqual(fit["text"],
                             "Only one U\u2013K magnitude; need at least "
                             "two for a fit.")
            self.assertIsNone(self._js(
                "sedModelCurve({})"))
            self.assertIsNone(self._js(
                "sedModelCurve({ spec: 'A0V' })"))

        def test_fit_ignores_spec(self):
            """The fit is from the photometry, not the stated type.

            The Vega fixture's photometry (J, H, K with stated
            errors) fitted with a stated spectral type ('A0V') must
            pick the same model and reproduce the type-less fit's
            scaling, chi^2, and radius; neither fit carries the old
            gridFit flag.
            """
            fit = json.loads(self._js(
                "JSON.stringify((function () {"
                " var obj = simbadParseRecord(%s);"
                " var bands = sedBands(obj.fluxes);"
                " return {"
                "   noSpec: sedModelFit(bands, obj.plx, obj.plxErr),"
                "   spec: sedModelForObj("
                "     { spec: 'A0V', fluxes: obj.fluxes, plx: obj.plx,"
                "       plxErr: obj.plxErr }).fit"
                "};"
                "})())" % json.dumps(self.fixture)))
            for side in ("noSpec", "spec"):
                self.assertTrue(fit[side]["ok"], msg=side)
                self.assertEqual(fit[side]["key"], "10000-5.0",
                                 msg=side)
                self.assertEqual(fit[side]["family"], "BT-NextGen",
                                 msg=side)
                self.assertEqual(fit[side]["bandsUsed"],
                                 ["J", "H", "K"], msg=side)
                self.assertEqual(fit[side]["dof"], 2, msg=side)
                self.assertNotIn("gridFit", fit[side], msg=side)
            for name in ("N", "sigmaN", "chi2", "rSun", "sigmaRSun"):
                self.assertAlmostEqual(fit["noSpec"][name],
                                       fit["spec"][name],
                                       delta=abs(fit["spec"][name]) * 1e-9,
                                       msg=name)

        def test_grid_fit_synthetic_two_band(self):
            """A fit from noiseless data lands on its model.

            J and H magnitudes generated from the 5000 K log g 4.5
            model's band fluxes at a known scaling N with 0.03 mag
            errors: the grid search must pick that model, report dof
            1, and recover N (no parallax, so no radius fields).
            """
            fit = json.loads(self._js(
                "JSON.stringify((function () {"
                " var N = 1e-16;"
                " var m = SED_MODEL_GRID.models['5000-4.5'].band_flux;"
                " var bands = [5, 6].map(function (i) {"
                "   var b = 'UBVRIJHK'.charAt(i);"
                "   return { band: b, um: SED_MODEL_GRID"
                ".teff_pivots_um[i],"
                "     mag: -2.5 * Math.log10(N * m[i] / sedFluxZeroUm(b)),"
                "     err: 0.03, ref: null };"
                " });"
                " return sedModelFit(bands, null, null);"
                "})())"))
            self.assertTrue(fit["ok"])
            self.assertEqual(fit["key"], "5000-4.5")
            self.assertNotIn("gridFit", fit)
            self.assertEqual(fit["bandsUsed"], ["J", "H"])
            self.assertEqual(fit["dof"], 1)
            self.assertAlmostEqual(fit["N"], 1e-16, delta=1e-16 * 1e-9)
            self.assertNotIn("dPc", fit)
            self.assertNotIn("rSun", fit)

        def test_grid_fit_unavailable_texts(self):
            """The error fallbacks for the one-error and
            no-error records.

            Eight U-K bands, only one stating an error,
            fits: that error is ignored and all eight
            bands are used, equally weighted, with dof
            7. Eight bands, none stating an error, fit
            the same way."""
            bands_one = json.dumps([
                {"band": b, "um": PIVOTS[b], "mag": 0.0,
                 "err": (0.02 if b == "J" else None), "ref": None}
                for b in "UBVRIJHK"
            ])
            bands_none = json.dumps([
                {"band": b, "um": PIVOTS[b], "mag": 0.0,
                 "err": None, "ref": None}
                for b in "UBVRIJHK"
            ])
            fit = json.loads(self._js(
                "JSON.stringify(sedModelFit(%s, 100, 5))"
                % bands_one))
            self.assertTrue(fit["ok"])
            self.assertEqual(fit["bandsUsed"], list("UBVRIJHK"))
            self.assertEqual(fit["dof"], 7)
            fit = json.loads(self._js(
                "JSON.stringify(sedModelFit(%s, 100, 5))"
                % bands_none))
            self.assertTrue(fit["ok"])
            self.assertEqual(fit["bandsUsed"], list("UBVRIJHK"))
            self.assertEqual(fit["dof"], 7)

        def test_fit_without_errors(self):
            """An error-less record fits, equally weighted.

            Eight U-K magnitudes generated noiselessly from the
            3500 K log g 4.5 model's band fluxes at the scaling
            N = 1e-16, none stating an error: the grid search
            must pick that model, fit all eight bands at equal
            weights, recover N, and agree with the equal-weight
            closed form (no parallax, so no radius fields).
            """
            grid = json.loads(GRID_PATH.read_text(encoding="utf-8"))
            band_flux = dict(zip("UBVRIJHK",
                                 grid["models"]["3500-4.5"]["band_flux"]))
            n_true = 1e-16
            mags = {b: -2.5 * math.log10(n_true * band_flux[b] / FL[b])
                    for b in "UBVRIJHK"}
            order = sorted(mags, key=lambda b: PIVOTS[b])
            nF = 0.0
            nM = 0.0
            for b in order:
                nF += FL[b] * 10 ** (-0.4 * mags[b]) * band_flux[b]
                nM += band_flux[b] ** 2
            n_py = nF / nM
            sigma_n_py = math.sqrt(1.0 / nM)
            chi2_py = sum(
                (FL[b] * 10 ** (-0.4 * mags[b])
                 - n_py * band_flux[b]) ** 2 for b in order)
            bands = json.dumps([
                {"band": b, "um": PIVOTS[b], "mag": mags[b],
                 "err": None, "ref": None}
                for b in "UBVRIJHK"])
            fit = json.loads(self._js(
                "JSON.stringify(sedModelFit(%s, null, null))" % bands))
            self.assertTrue(fit["ok"])
            self.assertEqual(fit["key"], "3500-4.5")
            self.assertEqual(fit["bandsUsed"], list("UBVRIJHK"))
            self.assertEqual(fit["dof"], 7)
            self.assertAlmostEqual(fit["N"], n_true, delta=n_true * 1e-9)
            self.assertLess(fit["chi2"], 1e-12)
            for name, py in (("N", n_py), ("sigmaN", sigma_n_py),
                             ("chi2", chi2_py)):
                self.assertAlmostEqual(fit[name], py,
                                       delta=abs(py) * 1e-9, msg=name)
            self.assertNotIn("dPc", fit)
            self.assertNotIn("rSun", fit)

        def test_fit_status_prefix(self):
            """The status line carries the (Teff, log g fitted)
            prefix and the fitted log g.

            The Vega fixture's photometry: the status starts with
            the fitted prefix in the flux units as in the magnitude
            units, and the two are identical (no flux-units note in
            either).
            """
            fit = json.loads(self._js(
                "JSON.stringify((function () {"
                " var obj = simbadParseRecord(%s);"
                " return sedModelFit(sedBands(obj.fluxes),"
                " obj.plx, obj.plxErr);"
                "})())" % json.dumps(self.fixture)))
            fit_json = json.dumps(fit)
            status_flux = json.loads(self._js(
                "JSON.stringify(sedModelStatusText(%s, 'flux'))"
                % fit_json))
            status_mag = json.loads(self._js(
                "JSON.stringify(sedModelStatusText(%s, 'mag'))"
                % fit_json))
            self.assertTrue(status_flux.startswith(
                "Model spectrum (Teff, log g fitted): "
                "BT-NextGen 10000 K (log g 5.0"))
            self.assertNotIn("The model curve plots in the flux "
                             "units.", status_flux)
            self.assertTrue(status_mag.startswith(
                "Model spectrum (Teff, log g fitted): "
                "BT-NextGen 10000 K (log g 5.0"))
            self.assertEqual(status_mag, status_flux,
                             "the status line differs by plot unit")

        def test_sed_model_band_flux(self):
            """sedModelBandFlux gives the model's per-band flux.

            A U-K band's entry of the grid model's band_flux (W
            m^-2 um^-1 per unit stellar surface area); a band
            outside U-K gives null.
            """
            grid = json.loads(GRID_PATH.read_text(encoding="utf-8"))
            val = self._js("sedModelBandFlux('10000-5.0', 'J')")
            self.assertTrue(math.isclose(
                val, grid["models"]["10000-5.0"]["band_flux"][5],
                rel_tol=1e-12))
            self.assertIsNone(
                self._js("sedModelBandFlux('10000-5.0', \"u'\")"))

        def test_model_detail_rows_fluxes_only(self):
            """The detail rows for photometry without a stated type."""
            rows = json.loads(self._js(
                "JSON.stringify((function () {"
                " var obj = simbadParseRecord(%s);"
                " obj.spec = null;"
                " return sedModelDetailRows(obj);"
                "})())" % json.dumps(self.fixture)))
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0][0], "Model")
            self.assertEqual(rows[0][1],
                             "BT-NextGen 10000 K (log g 5.0, [Fe/H] 0.0)")
            self.assertEqual(rows[1][0], "Fit")
            self.assertTrue(rows[1][1].endswith("over J, H, K"))
            self.assertEqual(rows[2][0], "Radius (model)")
            self.assertTrue(rows[2][1].endswith(" pc)"))
            rows = json.loads(self._js(
                "JSON.stringify(sedModelDetailRows("
                "{ fluxes: { V: { value: 0.03, err: 0.02 } } }))"))
            self.assertEqual(rows,
                             [["Model",
                               "Only one U\u2013K magnitude; need "
                               "at least two for a fit."]])

        def test_model_for_obj_fluxes_only(self):
            """A photometric target without a type still carries a
            curve.

            The Vega fixture's photometry with a null type fits the
            10000 K log g 5.0 model (the 41-point curve); an empty
            target gives null.
            """
            m = json.loads(self._js(
                "JSON.stringify((function () {"
                " var obj = simbadParseRecord(%s);"
                " obj.spec = null;"
                " return sedModelForObj(obj);"
                "})())" % json.dumps(self.fixture)))
            self.assertIsNotNone(m)
            self.assertEqual(m["fit"]["key"], "10000-5.0")
            self.assertNotIn("gridFit", m["fit"])
            self.assertEqual(len(m["curve"]), 41)
            self.assertIsNone(self._js("sedModelForObj({})"))

        def test_model_detail_rows(self):
            """The detail-table rows after the SpT row, per case."""
            rows = json.loads(self._js(
                "JSON.stringify((function () {"
                " var obj = simbadParseRecord(%s);"
                " return sedModelDetailRows(obj);"
                "})())" % json.dumps(self.fixture)))
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0][0], "Model")
            self.assertEqual(rows[0][1],
                             "BT-NextGen 10000 K (log g 5.0, [Fe/H] 0.0)")
            self.assertEqual(rows[1][0], "Fit")
            self.assertTrue(rows[1][1].endswith("over J, H, K"))
            self.assertEqual(rows[2][0], "Radius (model)")
            self.assertTrue(rows[2][1].endswith(
                " pc)"))
            self.assertEqual(json.loads(self._js(
                "JSON.stringify(sedModelDetailRows({}))")), [])
            # The table inserts them after the SpT row.
            table = self._js(
                "JSON.stringify(targetDetailTable("
                "{ name: 'Vega', spec: 'A0V', plx: 130.23, "
                "plxErr: 0.36, fluxes: {} }, ["
                "['Model', 'X'], ['Fit', 'Y']]))")
            table = json.loads(table)
            spT = table.index("<tr><th>SpT</th>")
            model = table.index("<tr><th>Model</th><td>X</td></tr>")
            fit = table.index("<tr><th>Fit</th><td>Y</td></tr>")
            parallax = table.index("<tr><th>Parallax</th>")
            self.assertLess(spT, model)
            self.assertLess(model, fit)
            self.assertLess(fit, parallax)

        def test_page_docs_name_the_models(self):
            """The Instructions and Extra details cite the grid."""
            for token in ("BT-Settl", "2012RSPTA.370.2765A",
                          "Allard", "2300&ndash;10000 K",
                          "Model spectrum (Teff, log g fitted)"):
                self.assertIn(token, self.page)

    @unittest.skipUnless(dukpy is not None, "dukpy not installed")
    class TestSedGridLoad(unittest.TestCase):
        """The page's lazy grid fetch, in a real JS engine."""

        @classmethod
        def setUpClass(cls):
            page, script, all_ids = _page_script()
            cls.interp = dukpy.JSInterpreter()
            stubs = (
                STUBS
                .replace("__ALL_IDS__", json.dumps(all_ids))
                .replace("__TZ_TABLE__", json.dumps(
                    {"UTC": 0, "America/Phoenix": -7}))
                .replace("__SIMBAD_BODY__", json.dumps(
                    VEGA_FIXTURE.read_text(encoding="utf-8")))
                .replace("__SED_GRID_BODY__", sed_grid_stub_body())
                .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
                .replace("__OPEN_METEO_BODY__",
                         json.dumps(json.dumps({}))))
            cls.interp.evaljs(stubs + ";\n0")
            cls.interp.evaljs(script + ";\n0")

        def _js(self, expr):
            return self.interp.evaljs(expr)

        def _reset_grid(self):
            """Drop the cached grid and every grid fetch record."""
            self._js("__fetchLog.length = 0; __fetchOptsLog.length = 0;"
                     " SED_MODEL_GRID = null; __sedGridPromise = null;"
                     " __gridFail = 0; 0")

        def _grid_fetches(self):
            return self._js(
                "__fetchLog.filter(function (u) {"
                " return String(u).indexOf('sed_model_grid') !== -1;"
                " }).length")

        def test_loads_once_and_caches(self):
            """Repeated calls fetch once, force-cached, and fit."""
            self._reset_grid()
            self._js("sedModelGrid(); sedModelGrid(); 0")
            self.assertEqual(self._grid_fetches(), 1)
            opts = self._js("JSON.stringify(__fetchOptsLog.filter("
                            "function (o) { return String(o.url).indexOf("
                            "'sed_model_grid') !== -1; }))")
            self.assertEqual(json.loads(opts)[0]["cache"],
                             "force-cache")
            self.assertIsNotNone(self._js("SED_MODEL_GRID"))
            fit = self._js(
                "JSON.stringify(sedModelFit(["
                "{band:'V',um:0.5488,mag:0.5,err:0.05,ref:null},"
                "{band:'J',um:1.235,mag:0.0,err:0.05,ref:null}],"
                " null, null))")
            self.assertTrue(json.loads(fit)["ok"])

        def test_failure_resets_and_retries(self):
            """A failed fetch clears the promise so a retry re-fetches."""
            self._reset_grid()
            self._js("__gridFail = 1; 0")
            self._js("var __gErr = null; sedModelGrid().then("
                     "function () {}, function (e) {"
                     " __gErr = String(e && e.message); }); 0")
            for _ in range(20):
                if self._js("__gErr !== null"):
                    break
                self._js("0")
            self.assertIn("HTTP 404", self._js("__gErr"))
            self.assertIsNone(self._js("SED_MODEL_GRID"))
            self.assertIsNone(self._js("__sedGridPromise"))
            self._js("__gridFail = 0; 0")
            self._js("sedModelGrid().then(function () {},"
                     " function () {}); 0")
            for _ in range(20):
                if self._js("SED_MODEL_GRID !== null"):
                    break
                self._js("0")
            self.assertIsNotNone(self._js("SED_MODEL_GRID"))
            self.assertEqual(self._grid_fetches(), 2)
