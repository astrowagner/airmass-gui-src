"""Tests for the SED model-spectrum fit (BT-Settl / BT-NextGen).

The SED panel fits a one-parameter scaling N = (R/d)^2 to a
theoretical spectrum fixed to the target's spectral-type
temperature. The model spectra are the SVO Theoretical Data Access
Service BT-Settl / BT-NextGen grid at log g = 4.5, [Fe/H] = 0.0,
alpha = 0 (Allard & Homeier 2012, 2012RSPTA.370.2765A), fetched
2026-11-28 from the hover2pi/btsettl GitHub mirror of the SVO grid
(the SVO/CDS hosts are not reachable from this machine) as
VOTables in angstrom / erg cm^-2 s^-1 A^-1 per unit stellar surface
area. The generator (tools/make_sed_model_grid.py) interpolated each
file onto the page's eight photometric pivot wavelengths (parsed out
of site.py) and a fixed 41-point curve grid (0.30-3.30 um) in
log-log space, converting fluxes to W m^-2 um^-1 by a factor of 10,
and rounded to 7 significant figures into
src/airmass_gui/sed_model_grid.json.

The spectral-class effective-temperature ranges are from the
Wikipedia "Spectral classification" article (read 2026-11-28),
interpolated linearly across a class, with the class midpoint for a
class without subtype.

This module tests the grid file itself (shape, source metadata,
manifest, and a re-parse of the preserved 10000 K source file), the
page's constants against astropy, and the page's JavaScript against
a real JS engine (dukpy): the spectral-type parsing and
temperature mapping, the grid lookup, the fit against an
independent Python closed form, the fit on the archived Vega
Simbad record (tests/fixtures/simbad_vega.txt), the unavailable-fit
messages, the status and detail-row text, and the page's own
documentation.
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
from test_weather_live import STUBS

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
    """The grid file, the manifest, and the embedded copy."""

    @classmethod
    def setUpClass(cls):
        cls.grid = json.loads(GRID_PATH.read_text(encoding="utf-8"))
        cls.manifest = MANIFEST_PATH.read_text(encoding="utf-8")
        page, _, _ = _page_script()
        cls.page = page

    def test_grid_shape_and_families(self):
        """46 models at the required Teffs; the families by file name."""
        models = self.grid["models"]
        self.assertEqual(sorted(models, key=int),
                         [str(t) for t in REQUIRED_TEFFS])
        self.assertEqual(len(models), 46)
        for teff in REQUIRED_TEFFS:
            m = models[str(teff)]
            self.assertEqual(m["teff_k"], teff)
            self.assertEqual(m["file"].split("-")[0],
                             "lte" + f"{teff // 100:03d}")
            expected_family = ("BT-Settl" if teff in (2300, 2500)
                               else "BT-NextGen")
            self.assertEqual(m["family"], expected_family)
            self.assertEqual(len(m["band_flux"]), 8)
            self.assertTrue(all(x > 0 for x in m["band_flux"]))
            self.assertEqual(len(m["curve"]), 41)
            for i, (pt, um) in enumerate(zip(m["curve"], CURVE_UM)):
                self.assertAlmostEqual(pt[0], um, places=6,
                                       msg=f"curve x {i} of {teff} K")
                self.assertGreater(pt[1], 0)
        self.assertEqual(
            self.grid["teff_pivots_um"],
            [PIVOTS[b] for b in "UBVRIJHK"])
        self.assertEqual(self.grid["source"]["reference"],
                         "2012RSPTA.370.2765A")
        self.assertEqual(self.grid["source"]["creator"],
                         "Allard, Homeier, 2012")
        self.assertEqual(self.grid["source"]["retrieved"], RETRIEVED)
        self.assertEqual(self.grid["source"]["logg"], 4.5)

    def test_manifest_lines(self):
        """One line per model: digest, file name, mirror URL, date."""
        lines = self.manifest.splitlines()
        self.assertEqual(len(lines), 46)
        names = []
        for line in lines:
            digest, name, url, date = line.split("  ")
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            self.assertRegex(name, r"^lte\d{3}-4\.5-0\.0.*\.xml$")
            self.assertEqual(url, MIRROR_HOST + name)
            self.assertEqual(date, RETRIEVED)
            names.append(name)
        self.assertEqual(names,
                         sorted(m["file"] for m in self.grid["models"].values()))
        fixture_digest = hashlib.sha256(
            FIXTURE_XML.read_bytes()).hexdigest()
        fixture_line = [l for l in lines
                       if l.split("  ")[1]
                       == "lte100-4.5-0.0a+0.0.BT-NextGen.7.dat.xml"]
        self.assertEqual(len(fixture_line), 1)
        self.assertEqual(fixture_line[0].split("  ")[0], fixture_digest)

    def test_band_flux_and_curve_match_source_fixture(self):
        """Re-parsing the preserved 10000 K file reproduces the grid.

        The fixture is one unedited copy of the source VOTable
        (tools/make_sed_model_grid.py byte-copied it), so re-reading
        it and interpolating at the pivots and curve points must
        match the grid's stored values within the 7-significant
        figure rounding.
        """
        lam, flux = _reparse_votable(FIXTURE_XML)
        model = self.grid["models"]["10000"]
        band = _interp_um(lam, flux,
                          np.asarray(self.grid["teff_pivots_um"]))
        for stored, fresh in zip(model["band_flux"], band):
            self.assertAlmostEqual(stored, fresh,
                                   delta=abs(fresh) * 1e-6)
        curve = _interp_um(lam, flux, np.asarray(CURVE_UM))
        for (u_stored, f_stored), f_fresh in zip(model["curve"], curve):
            self.assertAlmostEqual(f_stored, f_fresh,
                                   delta=abs(f_fresh) * 1e-6)

    def test_embedded_grid_matches_file(self):
        """The page's embedded grid is the grid file, unedited."""
        embedded = _embedded_json(self.page, "SED_MODEL_GRID")
        self.assertEqual(embedded, self.grid)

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
                      "2300\u201310000 K"):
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
                .replace("__OPEN_METEO_BODY__",
                         json.dumps(json.dumps({}))))
            cls.interp.evaljs(stubs + ";\n0")
            cls.interp.evaljs(script + ";\n0")

        def _js(self, expr):
            return self.interp.evaljs(expr)

        def test_parse_spec_type(self):
            """O-B-A-F-G-K letters, an optional (decimal) subtype,
            luminosity."""
            cases = {
                "A0V": {"letter": "A", "sub": 0, "lum": "V"},
                "F5III": {"letter": "F", "sub": 5, "lum": "III"},
                "B0.5V": {"letter": "B", "sub": 0.5, "lum": "V"},
                "G2.5III": {"letter": "G", "sub": 2.5, "lum": "III"},
                "M": {"letter": "M", "sub": None, "lum": None},
                "G 2": {"letter": "G", "sub": 2, "lum": None},
                "B9": {"letter": "B", "sub": 9, "lum": None},
                "XYZ": None,
                "": None,
                "A0Vjunk": None,
                "G.5": None,
            }
            for spec, expected in cases.items():
                got = self._js("JSON.stringify(parseSpecType(%s))"
                               % json.dumps(spec))
                self.assertEqual(json.loads(got), expected, msg=spec)

        def test_spec_teff(self):
            """Linear across a class, the midpoint without a subtype."""
            cases = {
                "A0": 10000.0,
                "A5": 8500.0,
                "G2.5": 6000.0 + (5300.0 - 6000.0) * 2.5 / 9,
                "B0.5": 33000.0 + (10000.0 - 33000.0) * 0.5 / 9,
                "A V": 8650.0,
                "F0": 7300.0,
                "F5III": 7300.0 + (6000.0 - 7300.0) * 5 / 9,
                "G": 5650.0,
                "M5": 3900.0 + (2300.0 - 3900.0) * 5 / 9,
                "M9": 2300.0,
                "B9": 10000.0,
                "O5": 50000.0 + (33000.0 - 50000.0) * 5 / 9,
                "XYZ": None,
            }
            for spec, expected in cases.items():
                got = self._js("specTeffK(%s)" % json.dumps(spec))
                if expected is None:
                    self.assertIsNone(got, msg=spec)
                else:
                    self.assertAlmostEqual(got, expected, places=6,
                                           msg=spec)

        def test_sed_model_for(self):
            """Nearest grid temperature; ties go to the cooler model."""
            cases = {
                10000: "10000",
                9700: "9600",     # tie: cooler wins
                7300: "7200",     # tie: cooler wins
                6577.78: "6600",
                3011.11: "3000",
                2477.8: "2500",
                8650: "8600",
                1950: None,       # below the grid
                10001: None,      # above the grid (just past)
                10500: None,
                float("nan"): None,
            }
            for teff, expected in cases.items():
                got = self._js("sedModelFor(%s)" % json.dumps(teff))
                if expected is None:
                    self.assertIsNone(got, msg=str(teff))
                else:
                    self.assertEqual(got, expected, msg=str(teff))

        def test_fit_self_consistency(self):
            """The JS fit equals an independent Python closed form.

            A synthetic A0V target at 10 pc (100 mas) with radius
            2.0 R_sun: each U-K band's magnitude is set so its flux
            is N_true times the 10000 K model flux at the pivot, with
            a per-band magnitude error; the fit must recover N, its
            error, the chi^2, and the radius from the distance.
            """
            grid = json.loads(GRID_PATH.read_text(encoding="utf-8"))
            band_flux = {b: f for b, f in
                         zip("UBVRIJHK",
                             grid["models"]["10000"]["band_flux"])}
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
                "JSON.stringify(sedModelFit('A0V', %s, 100, 5))" % bands))
            self.assertTrue(fit["ok"])
            self.assertEqual(fit["key"], "10000")
            self.assertEqual(fit["family"], "BT-NextGen")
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
            """The archived Vega record fits the 10000 K model.

            Vega's U-I magnitudes carry no stated error, so the fit
            uses only J, H, K; with the recorded 130.23 +/- 0.36 mas
            parallax the fitted radius must land near the literature
            ~2.3 R_sun.
            """
            fit = json.loads(self._js(
                "JSON.stringify((function () {"
                " var obj = simbadParseRecord(%s);"
                " return sedModelFit(obj.spec, sedBands(obj.fluxes),"
                " obj.plx, obj.plxErr);"
                "})())" % json.dumps(self.fixture)))
            self.assertTrue(fit["ok"])
            self.assertEqual(fit["key"], "10000")
            self.assertEqual(fit["family"], "BT-NextGen")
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
                                 grid["models"]["10000"]["band_flux"]))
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

        def test_model_status_text(self):
            """The status line names the model, fit, and radius.

            In the magnitude units it appends the note that the
            model curve plots in the flux units; in the flux units it
            does not.
            """
            fit = json.loads(self._js(
                "JSON.stringify((function () {"
                " var obj = simbadParseRecord(%s);"
                " return sedModelFit(obj.spec, sedBands(obj.fluxes),"
                " obj.plx, obj.plxErr);"
                "})())" % json.dumps(self.fixture)))
            fit_json = json.dumps(fit)
            status_mag = json.loads(self._js(
                "JSON.stringify(sedModelStatusText(JSON.parse(%s),"
                " 'mag'))" % json.dumps(fit_json)))
            status_flux = json.loads(self._js(
                "JSON.stringify(sedModelStatusText(JSON.parse(%s),"
                " 'flux'))" % json.dumps(fit_json)))
            d_pc = 1000.0 / 130.23
            grid = json.loads(GRID_PATH.read_text(encoding="utf-8"))
            band_flux = dict(zip("UBVRIJHK",
                                 grid["models"]["10000"]["band_flux"]))
            n_py, sigma_n_py, chi2_py = _closed_form(
                {"J": -0.177, "H": -0.029, "K": 0.129},
                {"J": 0.206, "H": 0.146, "K": 0.186}, band_flux,
                ["J", "H", "K"])
            r_sun = d_pc * PC_M * math.sqrt(n_py) / R_SUN_M
            sigma_r = r_sun * math.sqrt(
                0.25 * (sigma_n_py / n_py) ** 2
                + (d_pc * 0.36 / 130.23 / d_pc) ** 2)
            core = ("Model spectrum: BT-NextGen 10000 K "
                    "(log g 4.5, [Fe/H] 0.0); "
                    "\u03c7\u00b2/dof %.2f/2 over J, H, K; "
                    "N = (R/d)\u00b2 = %s; "
                    "R = %.2f \u00b1 %.2f R\u2299 "
                    "(d = %.2f \u00b1 %.2f pc)") % (
                        chi2_py / 2.0, _js_exp(n_py),
                        r_sun, sigma_r, d_pc, d_pc * 0.36 / 130.23)
            self.assertEqual(status_mag, core +
                             " The model curve plots in the flux units.")
            self.assertEqual(status_flux, core)

        def test_fit_unavailable(self):
            """The !ok texts for the four unavailable-fit cases."""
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
            fit = json.loads(self._js(
                "JSON.stringify(sedModelFit('XYZ', %s, 100, 5))"
                % bands_err))
            self.assertFalse(fit["ok"])
            self.assertEqual(fit["text"],
                             "Only one U\u2013K magnitude with a stated "
                             "error; need at least two for a fit.")
            fit = json.loads(self._js(
                "JSON.stringify(sedModelFit('O5', %s, 100, 5))"
                % bands_err))
            self.assertFalse(fit["ok"])
            self.assertEqual(fit["text"],
                             "Teff 40556 K is outside the model grid "
                             "(2300\u201310000 K).")
            fit = json.loads(self._js(
                "JSON.stringify(sedModelFit('A0V', %s, 100, 5))"
                % no_err))
            self.assertFalse(fit["ok"])
            self.assertEqual(fit["text"],
                             "No photometry with stated errors in "
                             "U\u2013K; no fit.")
            one_err = json.loads(self._js(
                "JSON.stringify(sedModelFit('A0V', %s, 100, 5))"
                % bands_err))
            self.assertFalse(one_err["ok"])
            self.assertEqual(one_err["text"],
                             "Only one U\u2013K magnitude with a stated "
                             "error; need at least two for a fit.")
            self.assertIsNone(self._js(
                "sedModelCurve({})"))
            self.assertIsNone(self._js(
                "sedModelCurve({ spec: 'A0V' })"))

        def test_grid_fit_no_spec(self):
            """Without a stated type the fit grid-searches the models.

            The Vega fixture's photometry (J, H, K with stated
            errors) fitted with a null spectral type must pick the
            10000 K model (gridFit true) and reproduce the
            spec-fixed fit's scaling, chi^2, and radius; the
            spec-fixed fit carries gridFit false.
            """
            fit = json.loads(self._js(
                "JSON.stringify((function () {"
                " var obj = simbadParseRecord(%s);"
                " var bands = sedBands(obj.fluxes);"
                " return {"
                "   grid: sedModelFit(null, bands, obj.plx, obj.plxErr),"
                "   spec: sedModelFit('A0V', bands, obj.plx, obj.plxErr)"
                "};"
                "})())" % json.dumps(self.fixture)))
            self.assertTrue(fit["grid"]["ok"])
            self.assertEqual(fit["grid"]["key"], "10000")
            self.assertEqual(fit["grid"]["family"], "BT-NextGen")
            self.assertTrue(fit["grid"]["gridFit"])
            self.assertEqual(fit["grid"]["bandsUsed"], ["J", "H", "K"])
            self.assertEqual(fit["grid"]["dof"], 2)
            for name in ("N", "sigmaN", "chi2", "rSun", "sigmaRSun"):
                self.assertAlmostEqual(fit["grid"][name],
                                       fit["spec"][name],
                                       delta=abs(fit["spec"][name]) * 1e-9,
                                       msg=name)
            self.assertFalse(fit["spec"]["gridFit"])

        def test_grid_fit_synthetic_two_band(self):
            """A no-type fit from noiseless data lands on its model.

            J and H magnitudes generated from the 5000 K model's
            band fluxes at a known scaling N with 0.03 mag errors:
            the grid search must pick the 5000 K model, report dof
            1, and recover N (no parallax, so no radius fields).
            """
            fit = json.loads(self._js(
                "JSON.stringify((function () {"
                " var N = 1e-16;"
                " var m = SED_MODEL_GRID.models['5000'].band_flux;"
                " var bands = [5, 6].map(function (i) {"
                "   var b = 'UBVRIJHK'.charAt(i);"
                "   return { band: b, um: SED_MODEL_GRID"
                ".teff_pivots_um[i],"
                "     mag: -2.5 * Math.log10(N * m[i] / sedFluxZeroUm(b)),"
                "     err: 0.03, ref: null };"
                " });"
                " return sedModelFit(null, bands, null, null);"
                "})())"))
            self.assertTrue(fit["ok"])
            self.assertEqual(fit["key"], "5000")
            self.assertTrue(fit["gridFit"])
            self.assertEqual(fit["bandsUsed"], ["J", "H"])
            self.assertEqual(fit["dof"], 1)
            self.assertAlmostEqual(fit["N"], 1e-16, delta=1e-16 * 1e-9)
            self.assertNotIn("dPc", fit)
            self.assertNotIn("rSun", fit)

        def test_grid_fit_unavailable_texts(self):
            """The no-type texts when the photometry cannot fit."""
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
                "JSON.stringify(sedModelFit(null, %s, 100, 5))"
                % bands_one))
            self.assertFalse(fit["ok"])
            self.assertEqual(fit["text"],
                             "Only one U\u2013K magnitude with a stated "
                             "error; need at least two for a fit.")
            fit = json.loads(self._js(
                "JSON.stringify(sedModelFit(null, %s, 100, 5))"
                % bands_none))
            self.assertFalse(fit["ok"])
            self.assertEqual(fit["text"],
                             "No photometry with stated errors in "
                             "U\u2013K; no fit.")

        def test_grid_fit_status_prefix(self):
            """The fitted-Teff status line carries (Teff fitted).

            The Vega fixture's photometry with a null type: in the
            flux units the status starts with the fitted prefix and
            carries no flux-units note; in the magnitude units it
            appends the note.
            """
            fit = json.loads(self._js(
                "JSON.stringify((function () {"
                " var obj = simbadParseRecord(%s);"
                " return sedModelFit(null, sedBands(obj.fluxes),"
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
                "Model spectrum (Teff fitted): BT-NextGen 10000 K"))
            self.assertNotIn("The model curve plots in the flux "
                             "units.", status_flux)
            self.assertTrue(status_mag.startswith(
                "Model spectrum (Teff fitted): BT-NextGen 10000 K"))
            self.assertTrue(status_mag.endswith(
                " The model curve plots in the flux units."))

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
                             "BT-NextGen 10000 K (log g 4.5, [Fe/H] 0.0)")
            self.assertEqual(rows[1][0], "Fit")
            self.assertTrue(rows[1][1].endswith("over J, H, K"))
            self.assertEqual(rows[2][0], "Radius (model)")
            self.assertTrue(rows[2][1].endswith(" pc)"))
            rows = json.loads(self._js(
                "JSON.stringify(sedModelDetailRows("
                "{ fluxes: { V: { value: 0.03, err: 0.02 } } }))"))
            self.assertEqual(rows,
                             [["Model",
                               "Only one U\u2013K magnitude with a "
                               "stated error; need at least two for "
                               "a fit."]])

        def test_model_for_obj_fluxes_only(self):
            """A photometric target without a type still carries a curve.

            The Vega fixture's photometry with a null type fits the
            10000 K model (gridFit true, the 41-point curve); an
            empty target gives null.
            """
            m = json.loads(self._js(
                "JSON.stringify((function () {"
                " var obj = simbadParseRecord(%s);"
                " obj.spec = null;"
                " return sedModelForObj(obj);"
                "})())" % json.dumps(self.fixture)))
            self.assertIsNotNone(m)
            self.assertEqual(m["fit"]["key"], "10000")
            self.assertTrue(m["fit"]["gridFit"])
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
                             "BT-NextGen 10000 K (log g 4.5, [Fe/H] 0.0)")
            self.assertEqual(rows[1][0], "Fit")
            self.assertTrue(rows[1][1].endswith("over J, H, K"))
            self.assertEqual(rows[2][0], "Radius (model)")
            self.assertTrue(rows[2][1].endswith(
                " pc)"))
            self.assertEqual(json.loads(self._js(
                "JSON.stringify(sedModelDetailRows({}))")), [])
            rows = json.loads(self._js(
                "JSON.stringify(sedModelDetailRows({ spec: 'O5' }))"))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][0], "Model")
            self.assertTrue(rows[0][1].startswith("Teff 40556 K"))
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
                          "Allard", "2300\u201310000 K",
                          "spectral type"):
                self.assertIn(token, self.page)
