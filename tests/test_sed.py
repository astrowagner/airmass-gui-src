"""Live test for the target SED panel (dukpy).

Evaluates the built page's full script in a real JS engine (dukpy /
Duktape) with a fetch stub whose Simbad answers are the archived Vega
sim-id record (tests/fixtures/simbad_vega.txt). It drives the real
updateSedPanel path with an empty target list, a named target without
stored photometry, a target with stored photometry, and a repeat
lookup of the same name, and checks the status lines, the table rows,
the plotted band count, the fluxes stored on the target, the number
of Simbad fetches, and the CSV download.
"""
import json
import re
import tempfile
import unittest
from pathlib import Path

try:
    import dukpy
except ImportError:  # pragma: no cover
    dukpy = None

from airmass_gui.site import build_site
from airmass_gui.workspace import new_workspace
from test_weather_live import STUBS

VEGA_FIXTURE = Path(__file__).resolve().parent / "fixtures" / "simbad_vega.txt"

DRIVER = r"""
var __driverDone = false;
var __driverError = null;
var __probe = { noTargetsStatus: "", queryingShown: false, status: "",
                rows: [], simbad: 0, stored: null, plotted: 0, csv: "",
                blob: null, rows2: [], simbad2: 0, plotted2: 0, csv2: "",
                simbadRepeat: 0, plottedRepeat: 0 };

function __simbadCount() {
  return __fetchLog.filter(function (u) {
    return String(u).indexOf("simbad") !== -1;
  }).length;
}

function __rowTexts() {
  var wrap = $("sed-table-wrap");
  if (!wrap.children.length) return [];
  var out = [];
  for (var i = 0; i < wrap.children[0].children.length; i++) {
    var tr = wrap.children[0].children[i], cells = [];
    for (var j = 0; j < tr.children.length; j++)
      cells.push(tr.children[j].textContent);
    out.push(cells.join("|"));
  }
  return out;
}

async function __main() {
  var __sc = $("sed-chart");
  if (!__sc.getContext)
    __sc.getContext = function () { return __ctx; };

  state.objects.length = 0;
  state.options.sed = true;
  state.options.sedTarget = "0";
  updateSedPanel();
  __probe.noTargetsStatus = $("sed-status").textContent;

  state.objects.push({
    name: "Vega", ra: "18 36 56.34", dec: "+38 47 01.28",
    color: "#4d90fe"
  });
  updateSedPanel();
  __probe.queryingShown =
      $("sed-status").textContent.indexOf("Querying") !== -1;
  for (var q = 0; q < 200 &&
       $("sed-status").textContent.indexOf("Querying") !== -1; q++)
    await Promise.resolve();
  __probe.status = $("sed-status").textContent;
  __probe.rows = __rowTexts();
  __probe.simbad = __simbadCount();
  __probe.stored = state.objects[0].fluxes;
  __probe.plotted = drawSedCanvas(
      sedBands(state.objects[0].fluxes), state.objects[0].color);
  __probe.csv = sedCsv(state.objects[0], 0);
  __blobs.length = 0;
  $("sed-csv-btn").click();
  __probe.blob = __blobs.length
      ? { type: __blobs[0].type, text: __blobs[0].text } : null;

  state.objects.push({
    name: "Other", ra: "10 00 00", dec: "+20 00 00",
    color: "#ff4d4d",
    fluxes: { XX: { value: 1.5, err: null },
              V: { value: 0.03, err: 0.02 } }
  });
  state.options.sedTarget = "1";
  updateSedPanel();
  __probe.rows2 = __rowTexts();
  __probe.simbad2 = __simbadCount();
  __probe.plotted2 = drawSedCanvas(
      sedBands(state.objects[1].fluxes), state.objects[1].color);
  __probe.csv2 = sedCsv(state.objects[1], 1);

  state.objects.push({
    name: "Vega", ra: "18 36 56.34", dec: "+38 47 01.28",
    color: "#4d90fe"
  });
  state.options.sedTarget = "2";
  updateSedPanel();
  for (var r = 0; r < 200 &&
       $("sed-status").textContent.indexOf("Querying") !== -1; r++)
    await Promise.resolve();
  __probe.simbadRepeat = __simbadCount();
  __probe.plottedRepeat = drawSedCanvas(
      sedBands(state.objects[2].fluxes), state.objects[2].color);
}

__main().then(function () { __driverDone = true; },
              function (err) {
                __driverError = String((err && err.stack) || err);
                __driverDone = true;
              });
"""


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class TestSedLive(unittest.TestCase):
    """The SED panel against a stubbed Simbad sim-id record."""

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        cls.script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        cls.fixture = VEGA_FIXTURE.read_text(encoding="utf-8")
        cls.interp = dukpy.JSInterpreter()
        stubs = (
            STUBS
            .replace("__ALL_IDS__", json.dumps(cls.all_ids))
            .replace("__TZ_TABLE__", json.dumps(
                {"UTC": 0, "America/Phoenix": -7}))
            # Raw sim-id record text (no JSON layer on the Simbad path).
            .replace("__SIMBAD_BODY__", json.dumps(cls.fixture))
            # Double encoding: the page JSON.parses the stub text result.
            .replace("__OPEN_METEO_BODY__", json.dumps(json.dumps({}))))
        cls.interp.evaljs(stubs + ";\n0")
        cls.interp.evaljs(cls.script + ";\n0")

    def _driver_result(self):
        """Run the SED driver; return the probe report as a dict."""
        self.interp.evaljs(DRIVER + ";\n0")
        self.assertTrue(self.interp.evaljs("__driverDone === true"),
                        "driver did not finish")
        err = self.interp.evaljs("__driverError")
        self.assertIsNone(err, "driver error: %s" % err)
        return json.loads(self.interp.evaljs("JSON.stringify(__probe)"))

    def test_sed_panel_vega(self):
        """First use looks Vega up once, plots all 8 bands, and exports CSV."""
        info = self._driver_result()
        self.assertEqual(info["noTargetsStatus"],
                         "Add a target to plot its SED.")
        self.assertTrue(info["queryingShown"],
                        "no 'Querying' status while the lookup is in flight")
        self.assertEqual(info["status"], "")
        self.assertEqual(info["rows"], [
            "Band|Wavelength (\u00b5m)|Magnitude|Uncertainty",
            "U|0.365|0.03|-",
            "B|0.445|0.03|-",
            "V|0.55|0.03|-",
            "R|0.658|0.07|-",
            "I|0.794|0.1|-",
            "J|1.235|-0.177|0.206",
            "H|1.662|-0.029|0.146",
            "K|2.159|0.129|0.186",
        ])
        self.assertEqual(info["simbad"], 1,
                         "expected exactly one Simbad fetch")
        self.assertEqual(info["stored"], {
            "U": {"value": 0.03, "err": None},
            "B": {"value": 0.03, "err": None},
            "V": {"value": 0.03, "err": None},
            "R": {"value": 0.07, "err": None},
            "I": {"value": 0.1, "err": None},
            "J": {"value": -0.177, "err": 0.206},
            "H": {"value": -0.029, "err": 0.146},
            "K": {"value": 0.129, "err": 0.186},
        })
        self.assertEqual(info["plotted"], 8)
        for token in (
            "# Target: Vega",
            "# Coordinates: 18:36:56.34 / +38:47:01.28 "
            "(ICRS J2000, or of date with a stored ephemeris)",
            "# Photometry: CDS Simbad (lookup for Vega)",
            "band,wavelength_um,magnitude,magnitude_err",
            "U,0.365,0.03,",
            "V,0.55,0.03,",
            "J,1.235,-0.177,0.206",
            "K,2.159,0.129,0.186",
        ):
            self.assertIn(token, info["csv"])
        self.assertEqual(info["blob"]["type"], "text/csv")
        self.assertEqual(info["blob"]["text"], info["csv"])
        # A target with stored photometry plots without another fetch;
        # a band without a known effective wavelength sorts last and
        # is kept in the table and the CSV but not plotted.
        self.assertEqual(info["rows2"], [
            "Band|Wavelength (\u00b5m)|Magnitude|Uncertainty",
            "V|0.55|0.03|0.02",
            "XX|-|1.5|-",
        ])
        self.assertEqual(info["simbad2"], 1)
        self.assertEqual(info["plotted2"], 1)
        self.assertIn("XX,,1.5,", info["csv2"])
        self.assertIn("V,0.55,0.03,0.02", info["csv2"])

    def test_sed_panel_repeat_served_from_cache(self):
        """A second lookup of the same name is served from the cache."""
        info = self._driver_result()
        self.assertEqual(info["simbadRepeat"], 1,
                         "repeat lookup of the same name issued a new fetch")
        self.assertEqual(info["plottedRepeat"], 8)
