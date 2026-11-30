"""PDF export button test (dukpy-driven).

Evaluates the built page's full script in a JS engine (dukpy /
Duktape) with the smoke stubs, whose window.print records each call
and whose afterprint handler the driver fires by hand. It drives the
real PDF button path and checks that clicking it calls window.print
exactly once while the page is in the light theme (the chart canvas
THEME rebuilt from the light entry), and that the browser's
afterprint event restores the previous theme without a second print.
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
from test_weather_live import STUBS, sed_grid_stub_body, constellations_stub_body

DRIVER = r"""
var __driverDone = false;
var __driverError = null;
var __probe = { printed: 0, themeDuringPrint: "", canvasBgDuringPrint: "",
                themeAfter: "", printedAfter: 0 };

async function __main() {
  $("theme-sel").value = "dark";
  applyTheme("dark");
  $("pdf-btn").click();
  __probe.printed = __printed.length;
  __probe.themeDuringPrint = $("theme-sel").value;
  __probe.canvasBgDuringPrint = THEME.bg;
  __winHandlers["afterprint"]();
  __probe.themeAfter = $("theme-sel").value;
  __probe.printedAfter = __printed.length;
}

__main().then(function () { __driverDone = true; },
              function (err) {
                __driverError = String((err && err.stack) || err);
                __driverDone = true;
              });
"""


@unittest.skipUnless(dukpy is not None, "dukpy not installed")
class TestPdfExport(unittest.TestCase):
    """The PDF button prints in the light theme and restores the theme."""

    @classmethod
    def setUpClass(cls):
        with tempfile.TemporaryDirectory() as tmp:
            cls.page = build_site(new_workspace(),
                                  Path(tmp) / "index.html").read_text(
                encoding="utf-8")
        cls.script = re.findall(r"<script>(.*?)</script>", cls.page, re.S)[0]
        cls.all_ids = sorted(set(re.findall(r'id="([^"]+)"', cls.page)))
        cls.interp = dukpy.JSInterpreter()
        stubs = (
            STUBS
            .replace("__ALL_IDS__", json.dumps(cls.all_ids))
            .replace("__TZ_TABLE__", json.dumps(
                {"UTC": 0, "America/Phoenix": -7}))
            .replace("__SIMBAD_BODY__", json.dumps(""))
            .replace("__SED_GRID_BODY__", sed_grid_stub_body())
            .replace("__CONSTELLATIONS_BODY__", constellations_stub_body())
            .replace("__OPEN_METEO_BODY__", json.dumps(json.dumps({})))
        )
        cls.interp.evaljs(stubs + ";\n0")
        cls.interp.evaljs(cls.script + ";\n0")

    def test_pdf_button_prints_light_and_restores(self):
        """Clicking PDF prints once in the light theme; afterprint restores."""
        self.interp.evaljs(DRIVER + ";\n0")
        self.assertTrue(self.interp.evaljs("__driverDone === true"),
                        "driver did not finish")
        err = self.interp.evaljs("__driverError")
        self.assertIsNone(err, "driver error: %s" % err)
        probe = json.loads(self.interp.evaljs("JSON.stringify(__probe)"))
        self.assertEqual(probe["printed"], 1,
                         "window.print should be called exactly once")
        self.assertEqual(probe["themeDuringPrint"], "light",
                         "the page should print in the light theme")
        self.assertEqual(probe["canvasBgDuringPrint"], "#eff1f5",
                         "the chart canvas should be drawn from the light "
                         "theme entry")
        self.assertEqual(probe["themeAfter"], "dark",
                         "afterprint should restore the previous theme")
        self.assertEqual(probe["printedAfter"], 1,
                         "afterprint must not print again")
